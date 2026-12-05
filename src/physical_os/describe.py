"""vision.describe.v1: a camera photo answered by MiniCPM-V, served by PhysicalOS for every ready camera.

The camera adapter does not know this capability. The server queues a plain ``vision.capture.v1`` on the
camera (or reuses a stored photo), sends the JPEG and the question to MiniCPM-V through ModelBest's
OpenAI-compatible API, and completes the describe operation with the answer and the photo's evidence ID.
Without network or a key it falls back to the camera's local object detection and says so.

Configuration (environment or the server's ``.env``): ``MODELBEST_API_KEY`` (required for MiniCPM-V),
``PHYSICAL_OS_VLM_MODEL`` (default MiniCPM-V-4.7-35B-A3B), ``PHYSICAL_OS_VLM_BASE_URL`` and
``PHYSICAL_OS_VLM_TIMEOUT_S``. The key is never logged or returned.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import logging
import os
import re
import time
from typing import TYPE_CHECKING

from dotenv import dotenv_values
import httpx

from .models import CAPTURE, DESCRIBE, DETECT, DescribeResult
from .storage import Problem, new_id, utc_now

if TYPE_CHECKING:
    from .operations import Operations

log = logging.getLogger(__name__)

DEFAULT_MODEL = "MiniCPM-V-4.7-35B-A3B"
DEFAULT_BASE_URL = "https://api.modelbest.cn/v1"
MAX_SIDE = 640
JPEG_QUALITY = 80
# Reject nearly featureless frames before treating model output as evidence of absence.
MIN_YES_NO_DETAIL = 8
TERMINAL = {"succeeded", "failed", "unknown", "cancelled"}
SYSTEM_PROMPT = (
    "You are the eyes of a robot assistant looking through its camera. Answer the user's question about the photo "
    "in one or two short, natural sentences, in the same language as the question. Be concrete: name objects, "
    "brands, colours, text and how many people you see. Do not mention that it is a photo or an image."
)
COMPARE_PROMPT = (
    "The first image is what the camera saw before; the second is what it sees now. Answer the question by "
    "saying what changed between them, in one or two short sentences, in the same language as the question."
)
YES_NO_PROMPT = (
    "First check that the part of the scene named in the question is visible and clear. If it is out of frame, "
    "obscured, too blurry to inspect, or otherwise ambiguous, reply UNKNOWN. Use NO only if you can clearly "
    "inspect that area and verify the condition is false. Use YES if it is true. "
    "Use these English tokens regardless of the question's language. Do not add explanation."
)


def yes_no_answer(answer: str) -> bool | None:
    return {"YES": True, "SI": True, "SÍ": True, "NO": False}.get(answer.strip().upper().rstrip(".。"))


@dataclass(frozen=True)
class VlmConfig:
    api_key: str
    model: str = DEFAULT_MODEL
    base_url: str = DEFAULT_BASE_URL
    timeout_s: float = 8.0

    @classmethod
    def load(cls) -> VlmConfig:
        values = {**dotenv_values(".env"), **os.environ}
        return cls(values.get("MODELBEST_API_KEY") or "", values.get("PHYSICAL_OS_VLM_MODEL") or DEFAULT_MODEL,
                   (values.get("PHYSICAL_OS_VLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/"),
                   float(values.get("PHYSICAL_OS_VLM_TIMEOUT_S") or 8))


class VlmUnavailable(RuntimeError):
    pass


def language(text: str) -> str:
    if re.search(r"[一-鿿]", text):
        return "zh"
    if re.search(r"[¿¡ñáéíóú]|\b(qué|que|ves|hay|tengo|cuánt|describe|dime|mira|ahora|esto|esta|este|color|pone)\b", text, re.I):
        return "es"
    return "en"


def shrink(jpeg: bytes, *, require_detail: bool = False) -> bytes:
    """At most MAX_SIDE pixels on the long side, JPEG quality 80: fewer tokens and a faster upload."""
    import cv2
    import numpy as np
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise Problem("NO_VALID_EVIDENCE", "The photo does not decode", status=422)
    height, width = image.shape[:2]
    scale = MAX_SIDE / max(height, width)
    if scale < 1:
        image = cv2.resize(image, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
    if require_detail:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        if cv2.Laplacian(gray, cv2.CV_32F).var() < MIN_YES_NO_DETAIL:
            raise Problem("NO_VALID_EVIDENCE", "The camera image lacks enough detail for a yes/no reading", True)
    ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    if not ok:
        raise Problem("NO_VALID_EVIDENCE", "The photo could not be re-encoded", status=422)
    return buffer.tobytes()


class MiniCPMV:
    """ModelBest's OpenAI-compatible chat completions with image_url content parts."""

    def __init__(self, config: VlmConfig | None = None):
        self.config = config or VlmConfig.load()

    @property
    def model(self) -> str:
        return self.config.model

    async def ask(self, question: str, images: list[bytes], *, yes_no: bool = False) -> str:
        if not self.config.api_key:
            raise VlmUnavailable("MODELBEST_API_KEY is not configured")
        parts = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(image).decode()}}
                 for image in images]
        system = YES_NO_PROMPT if yes_no else SYSTEM_PROMPT + (" " + COMPARE_PROMPT if len(images) > 1 else "")
        body = {"model": self.config.model, "max_tokens": 12 if yes_no else 160, "temperature": 0 if yes_no else 0.2, "messages": [
            {"role": "system", "content": system}, {"role": "user", "content": [*parts, {"type": "text", "text": question}]}]}
        try:
            async with httpx.AsyncClient(timeout=self.config.timeout_s) as client:
                response = await client.post(f"{self.config.base_url}/chat/completions", json=body,
                                             headers={"Authorization": f"Bearer {self.config.api_key}"})
            response.raise_for_status()
            answer = response.json()["choices"][0]["message"]["content"]
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as error:
            # Never include the request (it carries the key) in the message.
            raise VlmUnavailable(f"{type(error).__name__}: {str(error)[:200]}") from None
        if not isinstance(answer, str) or not answer.strip():
            raise VlmUnavailable("Empty answer")
        return answer.strip()[:1000]


FALLBACK_TEXT = {
    "es": ("Sin conexión con MiniCPM-V; la detección local de la cámara ve: {labels}.",
           "Sin conexión con MiniCPM-V, y la detección local de la cámara no reconoce ningún objeto."),
    "en": ("MiniCPM-V is unreachable; the camera's local detection sees: {labels}.",
           "MiniCPM-V is unreachable, and the camera's local detection recognises no objects."),
    "zh": ("无法连接 MiniCPM-V；摄像头本地检测看到：{labels}。", "无法连接 MiniCPM-V，摄像头本地检测没有识别到物体。"),
}


def fallback_answer(question: str, labels: list[str]) -> str:
    found, none = FALLBACK_TEXT[language(question)]
    if not labels:
        return none
    counts: dict[str, int] = {}
    for label in labels:
        counts[label] = counts.get(label, 0) + 1
    return found.format(labels=", ".join(f"{n} {label}" if n > 1 else label for label, n in counts.items()))


class Describer:
    """Queues and completes vision.describe.v1 operations for one Operations instance."""

    def __init__(self, operations: Operations, model: MiniCPMV | None = None):
        self.operations = operations
        self.model = model or MiniCPMV()
        self.tasks: dict[str, asyncio.Task] = {}

    def queue(self, mission: dict, device: dict, arguments: dict, key: str) -> dict:
        """Inside the mutation transaction: a running describe operation plus, for a new photo, a capture."""
        ops = self.operations
        store = ops.store
        if arguments.get("source", "camera") == "evidence":
            ops.evidence_path(arguments["evidence_id"], mission["mode"])
        if arguments.get("compare_evidence_id"):
            ops.evidence_path(arguments["compare_evidence_id"], mission["mode"])
        if arguments.get("source", "camera") == "camera" and "camera" in ops.registry.busy(
            device["device_id"], device["connection_epoch"],
        ):
            raise Problem("DEVICE_BUSY", "Device resource is reserved", True)
        op_id = new_id("op")
        timeout_ms = ops.settings.capture_ms + int(self.model.config.timeout_s * 1000) + 25_000
        store.insert("operations", operation_id=op_id, mission_id=mission["mission_id"], device_id=device["device_id"],
                     boot_id=device["boot_id"], connection_epoch=device["connection_epoch"], capability=DESCRIBE,
                     arguments=arguments, idempotency_key=key, state="accepted", eligible_for_progress=False,
                     created_at=utc_now())
        store.event("operation.accepted", mission_id=mission["mission_id"], device_id=device["device_id"], operation_id=op_id)
        capture = None
        if arguments.get("source", "camera") == "camera":
            capture = ops.queue(mission, device["device_id"], device["connection_epoch"], CAPTURE, {}, f"{key}:photo")["operation_id"]
        # The server runs it; the camera never receives this command.
        store.db.execute("UPDATE operations SET state='running', dispatched_at=?, deadline_at=? WHERE operation_id=?",
                         (utc_now(), utc_now(timeout_ms), op_id))
        store.bump_registry()
        store.event("operation.dispatched", mission_id=mission["mission_id"], device_id=device["device_id"], operation_id=op_id)
        self.start(op_id, capture)
        result = {"mission_id": mission["mission_id"], "operation_id": op_id, "state": "accepted"}
        if capture:
            result["capture_operation_id"] = capture
        return result

    def start(self, op_id: str, capture: str | None) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            log.warning("vision.describe.v1 %s queued without an event loop", op_id)
            return
        # Run after the caller's transaction commits.
        task = loop.create_task(self.run(op_id, capture))
        self.tasks[op_id] = task
        task.add_done_callback(lambda _: self.tasks.pop(op_id, None))

    def cancel(self, op_id: str) -> None:
        op = self.operations.get(op_id)
        if op["state"] == "running":
            self.operations.transition(op, "cancelled")
        if task := self.tasks.get(op_id):
            task.cancel()

    async def shutdown(self) -> None:
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def wait(self, op_id: str, timeout_s: float) -> dict:
        deadline = time.monotonic() + timeout_s
        while True:
            changed = self.operations.store.changed
            op = self.operations.get(op_id)
            if op["state"] in TERMINAL:
                return op
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return op
            try:
                await asyncio.wait_for(changed.wait(), min(0.5, remaining))
            except TimeoutError:
                pass

    def finish(self, op_id: str, *, result: dict | None = None, error: Problem | None = None) -> None:
        ops = self.operations
        with ops.store.transaction():
            op = ops.get(op_id)
            if op["state"] != "running":
                return
            if error is not None:
                ops.transition(op, "failed", error=error.detail)
            else:
                device = ops.registry.device(op["device_id"])
                response = {"ok": True, "operation_id": op_id, "state": "succeeded", "result": result,
                            "simulated": bool(device["simulated"])}
                ops.transition(op, "succeeded", result=response)

    def photo(self, evidence_id: str):
        row = self.operations.store.one("SELECT storage_path FROM evidences WHERE evidence_id=?", (evidence_id,))
        if row is None:
            raise Problem("NO_VALID_EVIDENCE", "The photo is unavailable", status=404)
        return self.operations.store.files / row["storage_path"]

    async def run(self, op_id: str, capture: str | None) -> None:
        started = time.monotonic()
        try:
            op = self.operations.get(op_id)
            arguments = op["arguments"]
            question = arguments.get("question") or "Describe what you see."
            if capture:
                taken = await self.wait(capture, self.operations.settings.capture_ms / 1000 + 5)
                if taken["state"] != "succeeded" or not (taken["result"] or {}).get("evidence_id"):
                    reason = (taken.get("error") or {}).get("message") or f"the photo ended {taken['state']}"
                    raise Problem("NO_VALID_EVIDENCE", f"The camera could not take the photo: {reason}"[:500], True)
                evidence_id = taken["result"]["evidence_id"]
            else:
                evidence_id = arguments["evidence_id"]
            earlier = arguments.get("compare_evidence_id")
            paths = [self.photo(e) for e in (earlier, evidence_id) if e]
            yes_no = arguments.get("answer_format") == "yes_no"
            images = await asyncio.to_thread(lambda: [shrink(path.read_bytes(), require_detail=yes_no) for path in paths])
            result = {"evidence_id": evidence_id, "model": self.model.model, "fallback": False}
            if earlier:
                result["compare_evidence_id"] = earlier
            try:
                if yes_no:
                    result["answer"] = await self.model.ask(question, images, yes_no=True)
                else:
                    result["answer"] = await self.model.ask(question, images)
            except VlmUnavailable as error:
                log.warning("MiniCPM-V unavailable for %s: %s", op_id, error)
                if yes_no:
                    raise Problem("CAPABILITY_UNAVAILABLE", "MiniCPM-V could not answer the yes/no question", True) from error
                labels = await self.detect(op, evidence_id)
                result.update(answer=fallback_answer(question, labels), fallback=True, labels=labels,
                              model="local-detection")
            result["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
            self.finish(op_id, result=DescribeResult.model_validate(result).model_dump(mode="json", exclude_none=True))
        except Problem as error:
            self.finish(op_id, error=error)
        except Exception as error:  # noqa: BLE001 - a background task must always close its operation.
            log.exception("vision.describe.v1 %s failed", op_id)
            self.finish(op_id, error=Problem("DEVICE_ERROR", f"Describe failed: {type(error).__name__}", True))

    async def detect(self, op: dict, evidence_id: str) -> list[str]:
        """Plan B without network: the camera's own object detection on the same photo."""
        ops = self.operations
        device = ops.registry.device(op["device_id"])
        if not any(c["name"] == DETECT and c["health"] == "ready" for c in device["capabilities"]):
            raise Problem("CAPABILITY_UNAVAILABLE", "MiniCPM-V is unreachable and this camera has no local detection", True)
        with ops.store.transaction():
            mission = ops.store.one("SELECT * FROM missions WHERE mission_id=?", (op["mission_id"],))
            queued = ops.queue(mission, op["device_id"], None, DETECT, {"source": "evidence", "evidence_id": evidence_id},
                               f"{op['idempotency_key']}:detect")
        done = await self.wait(queued["operation_id"], ops.settings.capture_ms / 1000 + 5)
        if done["state"] != "succeeded":
            raise Problem("CAPABILITY_UNAVAILABLE", "MiniCPM-V is unreachable and local detection did not finish", True)
        boxes = ((done["result"] or {}).get("result") or {}).get("boxes") or []
        return [str(box["label"]) for box in boxes][:20]
