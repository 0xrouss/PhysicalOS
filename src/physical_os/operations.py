"""Persistent per-resource dispatch and idempotent device completions."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import hashlib
import os
from pathlib import Path
import tempfile
from typing import TYPE_CHECKING

from pydantic import ValidationError

from .capability_schema import validate_instance
from .models import BUILTIN_CAPABILITIES, CLEAR, DESCRIBE, INFERENCE, INFERENCE_RESULTS, PREVIEW, PROMPT, PreviewResult, DeviceResult, ImageMetadata, Session, View, display_result
from .registry import Registry, resources
from .storage import CAMERA, Problem, Settings, Storage, new_id, packed, utc_now


if TYPE_CHECKING:
    from .verification import Observation


REBOT_STOP = "arm.stop.v1"
# A plain photo: the caller did not ask to check a mission view, so nothing was rejected.
NOT_REQUESTED = "not_requested"


def inspect_image(data: bytes, metadata: ImageMetadata, target_view: View | None) -> Observation:
    from .missions import fixture_for
    fixture = fixture_for("three_faces_v1")
    from .verification import Observation, Reason
    try:
        from .vision import OBSERVERS, ImageRejected, decode_jpeg
    except ModuleNotFoundError as error:
        raise Problem("NO_VALID_EVIDENCE", "Install the image verification module", True, 503) from error

    try:
        decoded = decode_jpeg(data)
    except ImageRejected as error:
        code = "PAYLOAD_TOO_LARGE" if error.reason == Reason.IMAGE_TOO_LARGE else "NO_VALID_EVIDENCE"
        raise Problem(code, str(error), status=413 if code == "PAYLOAD_TOO_LARGE" else 422) from error
    if (decoded.width, decoded.height) != (metadata.width, metadata.height):
        raise Problem("NO_VALID_EVIDENCE", "JPEG dimensions disagree with metadata", status=422)
    condition = fixture.condition(target_view)
    if condition is None:
        return Observation(width=decoded.width, height=decoded.height)
    observer = OBSERVERS.get(condition["type"])
    if observer is None:
        raise Problem("NO_VALID_EVIDENCE", "The fixture has no observer for this view", status=422)
    return observer.observe(decoded, condition)


def save_file(folder: Path, name: str, data: bytes) -> Path:
    final = folder / name
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            pending.replace(final)
        finally:
            pending.unlink(missing_ok=True)
    return final


class Operations:
    def __init__(self, store: Storage, registry: Registry, settings: Settings):
        self.store, self.registry, self.settings = store, registry, settings
        self.inspect = inspect_image
        self.validate_view: Callable[[dict, dict, Observation], dict] | None = None
        self.on_presentation_failure: Callable[[dict, str], None] | None = None
        from .describe import Describer
        self.describer = Describer(self)

    def get(self, op_id: str) -> dict:
        row = self.store.one("SELECT * FROM operations WHERE operation_id=?", (op_id,))
        if row is None:
            raise Problem("INVALID_ARGUMENT", "Unknown operation", status=404)
        return row

    def once(self, client: str, request, action: Callable[[], dict]) -> dict:
        digest = hashlib.sha256(packed(request.model_dump(mode="json")).encode()).hexdigest()
        with self.store.transaction():
            prior = self.store.one("SELECT * FROM idempotency_keys WHERE client=? AND key=?", (client, request.idempotency_key))
            if prior:
                if prior["request_hash"] != digest:
                    raise Problem("IDEMPOTENCY_CONFLICT", "Key already belongs to a different request")
                return prior["result"]
            result = {"schema_version": 1, "ok": True, **action(), "next_event_id": self.store.cursor()}
            self.store.insert("idempotency_keys", client=client, key=request.idempotency_key, request_hash=digest, result=result)
            return result

    def queue(self, mission: dict, device_id: str, epoch: int | None, capability: str, arguments: dict, key: str) -> dict:
        """Called inside the mutation transaction, including for server-generated prompts and clears."""
        device = self.registry.device(device_id)
        if epoch is not None and epoch != device["connection_epoch"]:
            raise Problem("STALE_SESSION", "Device session changed", True)
        if device["status"] != "online":
            raise Problem("DEVICE_OFFLINE", "Device is offline", True)
        if capability == DESCRIBE:
            # Served by PhysicalOS on top of the camera's own photo capability.
            camera = next((item for item in device["capabilities"] if item["name"] == CAMERA), None)
            source = arguments.get("source", "camera")
            if source == "camera" and (camera is None or camera["health"] != "ready"):
                raise Problem("CAPABILITY_UNAVAILABLE", "vision.describe.v1 needs a ready camera", True)
            if mission["mode"] == "physical" and device["simulated"]:
                raise Problem("NO_VALID_EVIDENCE", f"A physical mission requires a physical camera: {device_id} is simulated "
                              f"and {mission['mission_id']} is physical.")
            return self.describer.queue(mission, device, arguments, key)
        cap = next((item for item in device["capabilities"] if item["name"] == capability), None)
        if cap is None and capability not in BUILTIN_CAPABILITIES:
            raise Problem("UNSUPPORTED_CAPABILITY", "This device has not declared the capability", status=422)
        if cap is None or cap["health"] != "ready":
            raise Problem("CAPABILITY_UNAVAILABLE", "Capability is unavailable", True)
        if capability not in BUILTIN_CAPABILITIES:
            validate_instance(cap["input_schema"], arguments, "arguments")
        if capability in (CAMERA, *INFERENCE) and mission["mode"] == "physical" and device["simulated"]:
            message = "A physical mission requires a physical capture" if capability == CAMERA else "Inference requires a physical camera in this mission"
            raise Problem("NO_VALID_EVIDENCE", f"{message}: {device_id} is simulated and {mission['mission_id']} is physical. "
                          "Use a physical provider, or cancel this mission and create one with mode=simulation.")
        if capability in INFERENCE and arguments["source"] == "evidence":
            self.evidence_path(arguments["evidence_id"], mission["mode"])
        is_rebot = device["adapter_kind"] == "seeed_b601_dm"
        if is_rebot and device["simulated"] != (mission["mode"] == "simulation"):
            raise Problem("NO_VALID_EVIDENCE", f"The reBot and mission must use the same execution mode: {device_id} is "
                          f"{'simulated' if device['simulated'] else 'physical'} and {mission['mission_id']} is {mission['mode']}.")
        busy = self.registry.busy(device_id, device["connection_epoch"])
        if is_rebot and capability == REBOT_STOP:
            # An interrupt may enter while the arm command owns the device.
            stop = self.store.one(
                """SELECT 1 FROM operations WHERE device_id=? AND connection_epoch=? AND capability=?
                   AND state IN ('accepted','running','unknown')""", (device_id, device["connection_epoch"], REBOT_STOP)
            )
            if stop:
                raise Problem("DEVICE_BUSY", "An arm stop is already pending", True)
            for pending in self.store.rows(
                "SELECT * FROM operations WHERE device_id=? AND connection_epoch=? AND state='accepted'",
                (device_id, device["connection_epoch"]),
            ):
                self.transition(pending, "cancelled")
        elif capability != CLEAR and resources(capability, arguments) & busy:
            raise Problem("DEVICE_BUSY", "Device resource is reserved", True)
        op_id = new_id("op")
        self.store.insert("operations", operation_id=op_id, mission_id=mission["mission_id"], device_id=device_id,
                          boot_id=device["boot_id"], connection_epoch=device["connection_epoch"], capability=capability,
                          arguments=arguments, idempotency_key=key, state="accepted", eligible_for_progress=capability == CAMERA,
                          created_at=utc_now())
        self.store.bump_registry()
        self.store.event("operation.accepted", mission_id=mission["mission_id"], device_id=device_id, operation_id=op_id)
        return {"mission_id": mission["mission_id"], "operation_id": op_id, "state": "accepted"}

    def transition(self, op: dict, state: str, *, result=None, error=None, digest=None):
        self.store.db.execute("UPDATE operations SET state=?,finished_at=?,result=?,error=?,completion_hash=? WHERE operation_id=?",
                              (state, utc_now(), packed(result) if result is not None else None,
                               packed(error) if error is not None else None, digest, op["operation_id"]))
        self.store.bump_registry()
        self.store.event("operation." + state, mission_id=op["mission_id"], device_id=op["device_id"], operation_id=op["operation_id"])
        if op["state"] == "unknown":
            self.store.event("operation.reconciled", mission_id=op["mission_id"], device_id=op["device_id"],
                             operation_id=op["operation_id"], outcome=state)

    def expire(self):
        expired = self.store.rows("SELECT * FROM operations WHERE state='running' AND deadline_at<=?", (utc_now(),))
        if expired:
            with self.store.transaction():
                for op in expired:
                    self.transition(op, "unknown", error=Problem("operation_timeout", "Result was not confirmed in time").detail)
                    if self.on_presentation_failure:
                        self.on_presentation_failure(op, "presentation_timeout")

    def invalidate_delivery(self, op, reason, *, restarted=False):
        if op["state"] == "accepted":
            message = "Runtime restarted before dispatch" if restarted else "Device session ended before dispatch"
            code = "runtime_restarted_before_dispatch" if restarted else "device_disconnected_before_dispatch"
            self.transition(op, "cancelled" if restarted else "failed", error=Problem(code, message, True).detail)
        elif op["state"] == "running":
            self.transition(op, "unknown", error=Problem(reason, "The dispatched operation could have executed").detail)
        self.store.db.execute("UPDATE operations SET eligible_for_progress=0 WHERE operation_id=?", (op["operation_id"],))

    def poll(self, device_id: str, session: Session) -> dict:
        self.registry.expire()
        self.expire()
        with self.store.transaction():
            device = self.registry.session(device_id, session)
            self.registry.touch(device_id)
            ops = self.store.rows(
                "SELECT * FROM operations WHERE device_id=? AND connection_epoch=? AND state='accepted' ORDER BY rowid",
                (device_id, session.connection_epoch),
            )
            for op in ops:
                mission = self.store.one("SELECT status FROM missions WHERE mission_id=?", (op["mission_id"],))
                prompt = self.store.one("SELECT * FROM interactions WHERE display_operation_id=?", (op["operation_id"],))
                cap = op["capability"]
                if cap == CLEAR and self.store.one(
                    """SELECT 1 FROM operations WHERE device_id=? AND connection_epoch=? AND state IN ('running','unknown')
                       AND capability IN ('ui.display.v1','ui.prompt.v1','ui.clear.v1')""", (device_id, session.connection_epoch)
                ):
                    continue
                expected = "awaiting_approval" if prompt and prompt["kind"] == "approval" else "active"
                ready = any(c["name"] == cap and c["health"] == "ready" for c in device["capabilities"])
                if not ready or (cap != "ui.clear.v1" and mission["status"] != expected) or (
                    cap == "ui.prompt.v1" and (not prompt or prompt["state"] != "pending" or prompt["expires_at"] <= utc_now())
                ):
                    self.transition(op, "cancelled")
                    if self.on_presentation_failure:
                        self.on_presentation_failure(op, "presentation_unavailable")
                    continue
                timeout = self.settings.display_ms if cap in {"ui.display.v1", PROMPT, CLEAR} else self.settings.capture_ms
                self.store.db.execute("UPDATE operations SET state='running', dispatched_at=?, deadline_at=? WHERE operation_id=?",
                                      (utc_now(), utc_now(timeout), op["operation_id"]))
                self.store.event("operation.dispatched", mission_id=op["mission_id"], device_id=device_id, operation_id=op["operation_id"])
                command = {k: op[k] for k in ("operation_id", "mission_id", "device_id", "boot_id", "connection_epoch", "capability", "arguments")}
                command.update(schema_version=1, execution_timeout_ms=timeout)
                if prompt:
                    command["interaction"] = {k: prompt[k] for k in ("interaction_id", "kind", "result_revision")}
                return {"command": command}
        return {"command": None}

    def delivery(self, device_id: str, op_id: str, session: Session) -> dict:
        self.registry.session(device_id, session)
        op = self.get(op_id)
        if (op["device_id"], op["boot_id"], op["connection_epoch"]) != (device_id, session.boot_id, session.connection_epoch):
            raise Problem("STALE_SESSION", "Operation belongs to another session", True)
        if op["dispatched_at"] is None:
            raise Problem("INVALID_ARGUMENT", "Operation has not been dispatched")
        return op

    def ack(self, device_id: str, op_id: str, session: Session) -> dict:
        self.registry.expire()
        self.expire()
        with self.store.transaction():
            self.delivery(device_id, op_id, session)
            self.registry.touch(device_id)
            self.store.db.execute("UPDATE operations SET acknowledged_at=coalesce(acknowledged_at,?) WHERE operation_id=?", (utc_now(), op_id))
        return {"ok": True, "operation_id": op_id}

    def evidence_path(self, evidence_id: str, mode: str) -> Path:
        # An earlier mission's photo is allowed: a voice conversation opens one mission per turn, and «detect objects
        # in that photo» analyses the photo it already took. A physical mission still never reads a simulated one.
        evidence = self.store.one("SELECT * FROM evidences WHERE evidence_id=?", (evidence_id,))
        if evidence is None or (mode == "physical" and evidence["simulated"]):
            raise Problem("NO_VALID_EVIDENCE", "Evidence is unavailable in this mission", status=404)
        path = self.store.files / evidence["storage_path"]
        if not path.is_file():
            raise Problem("NO_VALID_EVIDENCE", "Evidence file is missing", status=404)
        return path

    def input_image(self, device_id: str, op_id: str, session: Session) -> Path:
        self.registry.expire()
        self.expire()
        op = self.delivery(device_id, op_id, session)
        if op["capability"] not in INFERENCE or op["arguments"]["source"] != "evidence" or op["state"] not in {"running", "unknown"}:
            raise Problem("INVALID_ARGUMENT", "Operation does not accept an input image", status=422)
        mission = self.store.one("SELECT mode FROM missions WHERE mission_id=?", (op["mission_id"],))
        return self.evidence_path(op["arguments"]["evidence_id"], mission["mode"])

    @staticmethod
    def previous(op: dict, digest: str) -> dict | None:
        if op["completion_hash"] is None:
            if op["state"] not in {"running", "unknown"}:
                raise Problem("IDEMPOTENCY_CONFLICT", "Operation is already closed")
            return None
        if op["completion_hash"] != digest:
            raise Problem("IDEMPOTENCY_CONFLICT", "Completed operation has a different result")
        return op["result"] or {"ok": True, "operation_id": op["operation_id"], "state": op["state"]}

    def result(self, device_id: str, op_id: str, body: DeviceResult) -> dict:
        self.registry.expire()
        self.expire()
        with self.store.transaction():
            op = self.delivery(device_id, op_id, body)
            capability = op["capability"]
            result = body.result
            payload = body.model_dump(mode="json")
            if body.error is None:
                try:
                    if capability == CAMERA:
                        # Preserve the legacy typed result envelope even though JPEGs complete captures.
                        display_result.validate_python(result)
                    elif capability in INFERENCE:
                        result = INFERENCE_RESULTS[capability].model_validate(result).model_dump(mode="json")
                    elif capability == PREVIEW:
                        result = PreviewResult.model_validate(result).model_dump(mode="json")
                    elif capability in BUILTIN_CAPABILITIES:
                        typed = display_result.validate_python(result)
                        payload["result"] = typed.model_dump(mode="json")
                        result = typed.model_dump(exclude_none=True)
                except ValidationError as error:
                    raise Problem("INVALID_ARGUMENT", "Result does not match the capability contract", status=422) from error
            try:
                digest = hashlib.sha256(packed(payload).encode()).hexdigest()
            except ValueError as error:
                raise Problem("INVALID_ARGUMENT", "Result must contain finite JSON values", status=422) from error
            self.registry.touch(device_id)
            previous = self.previous(op, digest)
            if previous is not None:
                return previous
            response = {"ok": True, "operation_id": op_id, "state": "failed" if body.error else "succeeded"}
            if body.error:
                self.transition(op, "failed", error=body.error.model_dump(), digest=digest)
                if self.on_presentation_failure:
                    self.on_presentation_failure(op, "device_error")
                return response
            if capability == CAMERA:
                raise Problem("NO_VALID_EVIDENCE", "Complete a capture by uploading its JPEG", status=422)
            if capability not in BUILTIN_CAPABILITIES or capability in INFERENCE or capability == PREVIEW:
                device = self.registry.device(device_id)
                if capability not in BUILTIN_CAPABILITIES:
                    cap = next(c for c in device["capabilities"] if c["name"] == capability)
                    validate_instance(cap["output_schema"], result, "result")
                response.update(result=result, simulated=device["simulated"])
                self.transition(op, "succeeded", result=response, digest=digest)
                return response
            if capability == PROMPT:
                interaction = self.store.one("SELECT * FROM interactions WHERE display_operation_id=?", (op_id,))
                if not interaction or not result.get("displayed") or result.get("interaction_id") != interaction["interaction_id"]:
                    raise Problem("STALE_INTERACTION", "Presentation does not match the prompt")
                if interaction["state"] == "pending" and interaction["expires_at"] > utc_now():
                    self.store.db.execute("UPDATE interactions SET delivered_boot_id=?,delivered_connection_epoch=? WHERE display_operation_id=?",
                                          (body.boot_id, body.connection_epoch, op_id))
            elif capability == CLEAR:
                if result.get("interaction_id") != op["arguments"]["interaction_id"]:
                    raise Problem("STALE_INTERACTION", "Clear result refers to a different prompt")
            elif not result.get("displayed"):
                raise Problem("INVALID_ARGUMENT", "Expected a confirmation that the message was displayed")
            response.update(result)
            self.transition(op, "succeeded", result=response, digest=digest)
            return response

    async def image(self, device_id: str, op_id: str, metadata: ImageMetadata, data: bytes) -> dict:
        if len(data) > self.settings.max_image_bytes:
            raise Problem("PAYLOAD_TOO_LARGE", "Image exceeds the byte limit", status=413)
        self.registry.expire()
        self.expire()
        op = self.delivery(device_id, op_id, metadata)
        if op["capability"] != CAMERA:
            raise Problem("INVALID_ARGUMENT", "Operation does not accept an image", status=422)
        sha = await asyncio.to_thread(lambda: hashlib.sha256(data).hexdigest())
        digest = hashlib.sha256((sha + packed(metadata.model_dump(mode="json"))).encode()).hexdigest()
        previous = self.previous(op, digest)
        if previous is not None:
            with self.store.transaction():
                self.delivery(device_id, op_id, metadata)
                self.registry.touch(device_id)
            return previous
        arguments = op["arguments"]
        # Only an explicit verify_view checks the fixture marker; any other capture is a plain photo.
        verify = bool(arguments.get("verify_view")) and arguments.get("target_view") is not None
        inspection = await asyncio.to_thread(self.inspect, data, metadata, arguments["target_view"] if verify else None)
        evidence_id = new_id("ev")
        writer = asyncio.create_task(asyncio.to_thread(save_file, self.store.files, f"{evidence_id}.jpg", data))
        path = self.store.files / f"{evidence_id}.jpg"
        committed = False
        try:
            await asyncio.shield(writer)
            self.registry.expire()
            self.expire()
            with self.store.transaction():
                op = self.delivery(device_id, op_id, metadata)
                previous = self.previous(op, digest)
                if previous is not None:
                    self.registry.touch(device_id)
                    return previous
                if self.store.one("SELECT 1 FROM evidences WHERE device_id=? AND boot_id=? AND connection_epoch=? AND frame_seq=?",
                                  (device_id, metadata.boot_id, metadata.connection_epoch, metadata.frame_seq)):
                    raise Problem("IDEMPOTENCY_CONFLICT", "Frame sequence already belongs to another operation")
                evidence = metadata.model_dump(mode="json", exclude={"schema_version"})
                evidence.update(evidence_id=evidence_id, operation_id=op_id, mission_id=op["mission_id"], device_id=device_id,
                                received_at=utc_now(), sha256=sha, storage_path=path.name, detected_markers=list(inspection.data.get("detected_markers", [])),
                                target_view=arguments.get("target_view") or "any", simulated=self.registry.device(device_id)["simulated"],
                                validation={"accepted": False, "reason": "unverified" if verify else NOT_REQUESTED})
                self.store.insert("evidences", **evidence)
                if verify and self.validate_view:
                    evidence["validation"] = self.validate_view(op, evidence, inspection)
                    self.store.db.execute("UPDATE evidences SET validation=? WHERE evidence_id=?", (packed(evidence["validation"]), evidence_id))
                response = dict(ok=True, operation_id=op_id, state="succeeded", evidence_id=evidence_id, validation=evidence["validation"])
                self.transition(op, "succeeded", result=response, digest=digest)
                self.registry.touch(device_id)
            committed = True
            return response
        finally:
            if not committed:
                if writer.done():
                    path.unlink(missing_ok=True)
                else:
                    # A client disconnect can cancel the handler before the worker publishes the file.
                    def cleanup(task):
                        if not task.cancelled():
                            task.exception()
                        path.unlink(missing_ok=True)
                    writer.add_done_callback(cleanup)
