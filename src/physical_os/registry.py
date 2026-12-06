"""Server-owned device sessions, capability health and resource availability."""

from collections.abc import Callable
from time import monotonic

from .capability_schema import check_schema
from .models import BUILTIN_CAPABILITIES, COMMAND_ARGUMENTS, DESCRIBE, INFERENCE, DescribeResult, PREVIEW, INFERENCE_RESULTS, Heartbeat, ListInput, PreviewResult, Register, Session
from .storage import CAMERA, SCREEN, Problem, Settings, Storage, packed, utc_now


def resources(capability: str, arguments: dict) -> set[str]:
    if capability == CAMERA:
        return {"camera"}
    if capability == PREVIEW:
        # The camera adapter serves captures from the live stream, so a preview never blocks a photo.
        return {"preview"}
    if capability in SCREEN:
        return {"display"}
    if capability == DESCRIBE:
        # The photo it takes reserves the camera; the model call itself holds nothing on the device.
        return set()
    if capability in INFERENCE:
        return {"camera", "npu"} if arguments["source"] == "frame" else {"npu"}
    return {"device"}


class Registry:
    def __init__(self, storage: Storage, settings: Settings):
        self.store = storage
        self.settings = settings
        self.last_seen: dict[str, float] = {}
        self.on_session_loss: Callable[[dict, str], None] | None = None

    def device(self, device_id: str) -> dict:
        row = self.store.one("SELECT * FROM devices WHERE device_id=?", (device_id,))
        if row is None:
            raise Problem("DEVICE_OFFLINE", "Device has not registered", True)
        return row

    def session(self, device_id: str, session: Session) -> dict:
        device = self.device(device_id)
        if (device["status"] != "online" or device["boot_id"] != session.boot_id
                or device["connection_epoch"] != session.connection_epoch):
            raise Problem("STALE_SESSION", "Register the current device session", True)
        return device

    def touch(self, device_id: str) -> None:
        self.last_seen[device_id] = monotonic()
        self.store.db.execute("UPDATE devices SET last_seen_at=? WHERE device_id=?", (utc_now(), device_id))

    def liveness(self, device_id: str) -> dict:
        """Whether this server has heard a heartbeat from the device within the offline window."""
        self.expire()
        seen = self.last_seen.get(device_id)
        row = self.store.one("SELECT status FROM devices WHERE device_id=?", (device_id,))
        age = None if seen is None else int((monotonic() - seen) * 1000)
        online = bool(row and row["status"] == "online" and age is not None and age < self.settings.offline_ms)
        return {"device_id": device_id, "online": online, "heartbeat_age_ms": age}

    @staticmethod
    def _check_capabilities(names: set, allowed) -> None:
        allowed = set(allowed)
        if CAMERA in allowed:
            # Any identity allowed to take photos may also show them live in the console.
            allowed.add(PREVIEW)
        if not names <= allowed:
            raise Problem("UNSUPPORTED_CAPABILITY", "Capability is outside this device's registration", status=422)

    def register(self, raw: Register, identity: dict) -> dict:
        self.expire()
        args = raw.model_dump(mode="json", exclude_none=True)
        capabilities = args["capabilities"]
        self._check_capabilities({c["name"] for c in capabilities}, identity["capabilities"])
        schemas = self._declared_schemas(capabilities)
        for cap in capabilities:
            name = cap["name"]
            if name in BUILTIN_CAPABILITIES and ("input_schema" in cap or "output_schema" in cap):
                raise Problem("INVALID_ARGUMENT", f"{name} uses the built-in contract", status=422)
        for name, (input_schema, output_schema) in schemas.items():
            if input_schema is None or output_schema is None:
                raise Problem("INVALID_ARGUMENT", f"{name} requires input_schema and output_schema", status=422)
            check_schema(input_schema, "input_schema")
            check_schema(output_schema, "output_schema")
        with self.store.transaction():
            previous = self.store.one("SELECT * FROM devices WHERE device_id=?", (raw.device_id,))
            if previous and previous["status"] == "disabled":
                raise Problem("DEVICE_OFFLINE", "Device is disabled")
            if not previous and self.store.db.execute("SELECT count(*) FROM devices").fetchone()[0] >= 32:
                raise Problem("DEVICE_BUSY", "Device inventory is full")
            same = previous and previous["status"] == "online" and previous["boot_id"] == raw.boot_id
            if same and packed(self._declared_schemas(previous["capabilities"])) != packed(schemas):
                raise Problem("INVALID_ARGUMENT", "Start a new device session to change declared contracts", status=422)
            if previous and previous["status"] == "online" and not same and self.on_session_loss:
                self.on_session_loss(previous, "session_replaced")
            epoch = previous["connection_epoch"] if same else (previous["connection_epoch"] + 1 if previous else 1)
            changed = not same or any(previous[k] != args[k] for k in ("capabilities", "label", "adapter_kind", "metadata"))
            self.store.db.execute(
                """INSERT INTO devices VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(device_id) DO UPDATE SET boot_id=excluded.boot_id, connection_epoch=excluded.connection_epoch,
                   label=excluded.label, adapter_kind=excluded.adapter_kind, capabilities=excluded.capabilities,
                   metadata=excluded.metadata, status=excluded.status, last_seen_at=excluded.last_seen_at,
                   simulated=excluded.simulated, virtual=excluded.virtual""",
                (raw.device_id, raw.boot_id, epoch, raw.label, raw.adapter_kind, packed(capabilities), packed(raw.metadata),
                 "online", utc_now(), identity["simulated"], identity["virtual"]),
            )
            self.touch(raw.device_id)
            if changed:
                self.store.bump_registry()
                self.store.event("capability.health_changed" if same else "device.joined", device_id=raw.device_id,
                                 connection_epoch=epoch)
        return dict(schema_version=1, device_id=raw.device_id, boot_id=raw.boot_id, connection_epoch=epoch,
                    simulated=identity["simulated"], virtual=identity["virtual"], registry_revision=self.store.revision(),
                    heartbeat_interval_ms=self.settings.heartbeat_ms, poll_interval_ms=self.settings.poll_ms,
                    offline_after_ms=self.settings.offline_ms)

    def heartbeat(self, device_id: str, request: Heartbeat) -> dict:
        self.expire()
        with self.store.transaction():
            device = self.session(device_id, request)
            updates = {item.name: item.model_dump(mode="json", exclude_none=True) for item in request.capabilities}
            self._check_capabilities(set(updates), [c["name"] for c in device["capabilities"]])
            caps = []
            for cap in device["capabilities"]:
                update = updates.get(cap["name"], {})
                for field in ("input_schema", "output_schema"):
                    if field in update and packed(update[field]) != packed(cap.get(field)):
                        raise Problem("INVALID_ARGUMENT", "Heartbeat cannot change declared contracts", status=422)
                caps.append({**cap, **update})
            if caps != device["capabilities"]:
                health = {cap["name"]: cap["health"] for cap in device["capabilities"]}
                changed = [cap["name"] for cap in caps if cap["health"] != health.get(cap["name"])]
                self.store.db.execute("UPDATE devices SET capabilities=? WHERE device_id=?", (packed(caps), device_id))
                self.store.bump_registry()
                # Property-only updates (live telemetry) are journaled separately from health changes.
                self.store.event("capability.health_changed" if changed else "capability.properties_changed",
                                 device_id=device_id)
            self.touch(device_id)
        return {"ok": True}

    @staticmethod
    def _declared_schemas(capabilities):
        return {c["name"]: (c.get("input_schema"), c.get("output_schema"))
                for c in capabilities if c["name"] not in BUILTIN_CAPABILITIES}

    def expire(self) -> None:
        cutoff = monotonic() - self.settings.offline_ms / 1000
        expired = [key for key, seen in self.last_seen.items() if seen <= cutoff]
        if expired:
            with self.store.transaction():
                for key in expired:
                    device = self.device(key)
                    self.offline(device, "heartbeat_expired")
                    if self.on_session_loss:
                        self.on_session_loss(device, "device_offline")

    def offline(self, device: dict, reason: str) -> None:
        device_id = device["device_id"]
        self.store.db.execute("UPDATE devices SET status='offline' WHERE device_id=?", (device_id,))
        self.last_seen.pop(device_id, None)
        self.store.bump_registry()
        self.store.event("device.offline", device_id=device_id, connection_epoch=device["connection_epoch"], reason=reason)

    def busy(self, device_id: str, epoch: int) -> set[str]:
        ops = self.store.rows(
            "SELECT capability,arguments FROM operations WHERE device_id=? AND connection_epoch=? AND state IN ('accepted','running','unknown')",
            (device_id, epoch),
        )
        taken = {resource for op in ops for resource in resources(op["capability"], op["arguments"])}
        if self.store.one("SELECT 1 FROM interactions WHERE target_device_id=? AND state='pending'", (device_id,)):
            taken.add("display")
        return taken

    def inventory(self, request: ListInput) -> dict:
        self.expire()
        visible = []
        for device in self.store.rows("SELECT * FROM devices ORDER BY device_id"):
            if request.device_id is not None and device["device_id"] != request.device_id:
                continue
            if device["simulated"] and self.settings.profile == "physical":
                continue
            if request.online_only and device["status"] != "online":
                continue
            caps = [c for c in device["capabilities"] if c["name"] != "ui.clear.v1"]
            wanted = CAMERA if request.capability == DESCRIBE else request.capability
            if request.capability and not any(c["name"] == wanted for c in caps):
                continue
            for cap in caps:
                name = cap["name"]
                if name in INFERENCE:
                    cap.update(input_schema=COMMAND_ARGUMENTS[name].json_schema(),
                               output_schema=INFERENCE_RESULTS[name].model_json_schema())
                elif name == PREVIEW:
                    cap.update(input_schema=COMMAND_ARGUMENTS[name].json_schema(), output_schema=PreviewResult.model_json_schema(),
                               properties={**cap.get("properties", {}), "description":
                                           "Open this camera's live video in the operator console Result panel "
                                           "for requests such as «en directo», «enséñame lo que ve» or «show the live feed»."})
                elif name not in BUILTIN_CAPABILITIES:
                    cap["declared_by_device"] = True
            camera = next((c for c in caps if c["name"] == CAMERA), None)
            if camera is not None and not any(c["name"] == DESCRIBE for c in caps):
                caps.append({"name": DESCRIBE, "health": camera["health"], "served_by": "physical_os",
                             "properties": {"description": "Open questions about what the camera sees, answered by "
                                            "MiniCPM-V from a new photo: «¿qué ves?», «¿qué tengo en la mano?», «¿qué ha cambiado?»."},
                             "input_schema": COMMAND_ARGUMENTS[DESCRIBE].json_schema(),
                             "output_schema": DescribeResult.model_json_schema()})
            if request.detail == "summary":
                device = {field: device[field] for field in
                          ("device_id", "label", "simulated", "status", "connection_epoch")}
                caps = [
                    {"name": cap["name"], "health": cap["health"], "properties": {
                        field: value for field, value in (cap.get("properties") or {}).items()
                        if field in {"description", "effect", "read_only"}
                    }}
                    for cap in caps
                ]
            device.update(schema_version=1, capabilities=caps,
                          busy_resources=sorted(self.busy(device["device_id"], device["connection_epoch"])))
            visible.append(device)
        return {"schema_version": 1, "ok": True, "registry_revision": self.store.revision(), "devices": visible}
