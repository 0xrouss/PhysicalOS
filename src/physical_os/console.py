"""Operator console API: one snapshot, a change stream, evidence bytes and manual control.

Everything here reads the same registry, operations and missions services used by MCP.
Manual actions go through `Missions.execute` with the `operator` client, so they obey the
same validation, idempotency, busy-resource and session rules as the agent.
"""

import asyncio
from dataclasses import dataclass, field
import json
from ipaddress import ip_address
import secrets
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Path, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import Field, JsonValue, ValidationError

from .mcp_server import tool_catalog
from .missions import CONSOLE_GOAL, QUICK_GOAL
from .models import CLEAR, Contract, Id, ListInput, Text, execute_input
from .rules import WhenRequest
from .storage import Problem, utc_now


STAGES = ("connected", "identified", "deploying", "deployed", "registered", "capabilities",
          "unknown", "learning", "voice_usb", "error", "disconnected")
TRANSPORTS = ("usb", "network", "serial", "wifi")


@dataclass
class ConsoleState:
    """Volatile facts the database does not model: discovery attachments and device peers."""

    attachments: dict = field(default_factory=dict)
    peers: dict = field(default_factory=dict)
    transports: dict = field(default_factory=dict)

    logins: dict = field(default_factory=dict)

    def issue_login(self, token: str, ttl_seconds: float = 120) -> str:
        """One-time code that lets the demo command open an already signed-in console tab."""
        code = secrets.token_urlsafe(24)
        self.logins[code] = (token, monotonic() + ttl_seconds)
        return code

    def redeem_login(self, code: str) -> str | None:
        token, expires = self.logins.pop(code, (None, 0))
        return token if monotonic() < expires else None

    def prune(self, keep_seconds: float = 90) -> None:
        cutoff = monotonic() - keep_seconds
        for key in [k for k, item in self.attachments.items() if item["stage"] == "disconnected" and item["_t"] < cutoff]:
            self.attachments.pop(key)


class DiscoveryReport(Contract):
    connection: Annotated[str, Field(min_length=1, max_length=200)]
    stage: Literal[STAGES]
    transport: Literal[TRANSPORTS]
    interface: Annotated[str, Field(max_length=200)] = ""
    device_id: Annotated[str, Field(max_length=128)] = ""
    hardware: Annotated[str, Field(max_length=200)] = ""
    product: Annotated[str, Field(max_length=200)] = ""
    vid: Annotated[str, Field(max_length=8)] = ""
    pid: Annotated[str, Field(max_length=8)] = ""
    detail: Annotated[str, Field(max_length=500)] = ""
    capabilities: Annotated[list[Annotated[str, Field(max_length=128)]], Field(max_length=64)] = Field(default_factory=list)


class ControlRequest(Contract):
    action: Literal["create", "pause", "resume", "cancel", "request_approval", "note"]
    idempotency_key: Id
    mission_id: Id | None = None
    device_id: Id | None = None
    reason: Text | None = None
    text: Text | None = None


class InvokeRequest(Contract):
    device_id: Id
    capability: Annotated[str, Field(max_length=128)]
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    idempotency_key: Id


def peer_transport(host: str | None) -> str | None:
    """Coarse link classification from the address a device registered from."""
    try:
        address = ip_address(host or "")
    except ValueError:
        return None
    if address.is_loopback:
        return "host"
    if address.is_link_local:
        return "usb"
    return "lan"


def requested_by(client: str, key: str) -> str:
    if key.startswith(("voice:", "voice-")):
        return "voice"
    return {"mcp": "agent", "operator": "operator"}.get(client, client)


def _operations(store, limit: int = 80) -> list[dict]:
    rows = store.rows(
        """SELECT o.operation_id, o.mission_id, o.device_id, o.connection_epoch, o.capability, o.arguments,
                  o.idempotency_key, o.state, o.created_at, o.dispatched_at, o.finished_at, o.result, o.error,
                  e.evidence_id, e.validation, e.detected_markers, e.width, e.height, e.target_view,
                  e.simulated AS evidence_simulated
           FROM operations o LEFT JOIN evidences e ON e.operation_id=o.operation_id
           WHERE o.capability != ? AND o.idempotency_key NOT GLOB 'rule_*:observe*'
           ORDER BY o.rowid DESC LIMIT ?""", (CLEAR, limit),
    )
    if not rows:
        return rows
    marks = ",".join("?" for _ in rows)
    owners = {
        row["operation_id"]: (row["client"], row["key"])
        for row in store.db.execute(
            f"""SELECT client, key, json_extract(result, '$.operation_id') AS operation_id FROM idempotency_keys
                WHERE json_extract(result, '$.operation_id') IN ({marks})""",
            [row["operation_id"] for row in rows],
        )
    }
    interactions = {
        row["display_operation_id"]: row
        for row in store.rows(
            f"SELECT * FROM interactions WHERE display_operation_id IN ({marks})", tuple(r["operation_id"] for r in rows),
        )
    }
    for row in rows:
        client, key = owners.get(row["operation_id"], ("system", row["idempotency_key"]))
        row["requested_by"] = requested_by(client, key)
        row["evidence_simulated"] = bool(row["evidence_simulated"]) if row["evidence_id"] else None
        if row["operation_id"] in interactions:
            item = interactions[row["operation_id"]]
            row["interaction"] = {k: item[k] for k in ("interaction_id", "kind", "state", "answer", "prompt", "choices")}
        row.pop("idempotency_key")
    return rows


def _joint_map(result: dict) -> dict:
    """Read the joint encodings arm capabilities return, keyed by joint_id."""
    joints = {}
    if not isinstance(result, dict):
        return joints
    for item in result.get("joints") or []:
        if isinstance(item, dict) and isinstance(item.get("joint_id"), int) and isinstance(item.get("position_rad"), (int, float)):
            joints[item["joint_id"]] = float(item["position_rad"])
    for index, value in enumerate(result.get("joints_rad") or []):
        if isinstance(value, (int, float)):
            joints[index + 1] = float(value)
    if isinstance(result.get("gripper_rad"), (int, float)):
        joints[7] = float(result["gripper_rad"])
    if isinstance(result.get("joint_id"), int) and isinstance(result.get("position_rad"), (int, float)):
        joints[result["joint_id"]] = float(result["position_rad"])
    return joints


def _arms(store, devices: list[dict]) -> dict:
    """Fold recent arm results into the latest known joint state per device."""
    arms = {}
    for device in devices:
        names = [c["name"] for c in device["capabilities"]]
        if not any(name.startswith("arm.") for name in names):
            continue
        joints, updated, source = {}, None, None
        for cap in device["capabilities"]:
            live = _joint_map((cap.get("properties") or {}))
            if live:
                joints.update(live)
                updated, source = device["last_seen_at"], "heartbeat"
        ops = store.rows(
            """SELECT operation_id, capability, finished_at, result FROM operations
               WHERE device_id=? AND capability LIKE 'arm.%' AND state='succeeded' ORDER BY rowid DESC LIMIT 60""",
            (device["device_id"],),
        )
        folded = {}
        for op in reversed(ops):
            update = _joint_map((op["result"] or {}).get("result"))
            if update:
                folded.update(update)
                if not updated or op["finished_at"] > updated:
                    updated, source = op["finished_at"], op["operation_id"]
        arms[device["device_id"]] = {
            "joints": [{"joint_id": k, "position_rad": v} for k, v in sorted({**folded, **joints}.items())],
            "updated_at": updated, "source": source,
            "leader": any(j == 0 for j in {**folded, **joints}),
        }
    return arms


def _open_mission(store) -> dict | None:
    return store.one("SELECT * FROM missions WHERE status NOT IN ('completed','cancelled') ORDER BY rowid DESC LIMIT 1")


def _restart_paused_session(mission: dict | None) -> bool:
    """An unnamed session (console or agent quick actions) that only a runtime restart paused."""
    return bool(mission and mission["status"] == "paused" and mission.get("reason") == "runtime_restarted"
                and mission["goal_text"] in {CONSOLE_GOAL, QUICK_GOAL})


def snapshot(runtime, after_event_id: int = 0) -> dict:
    store, registry, missions = runtime.store, runtime.registry, runtime.missions
    console: ConsoleState = runtime.console
    console.prune()
    devices = registry.inventory(ListInput(online_only=False))["devices"]
    discovery = {}
    for item in sorted(console.attachments.values(), key=lambda item: item["updated_at"]):
        if item.get("device_id"):
            discovery[item["device_id"]] = item
    for device in devices:
        attachment = discovery.get(device["device_id"])
        peer = console.peers.get(device["device_id"])
        device["transport"] = attachment["transport"] if attachment else console.transports.get(device["device_id"])
        device["peer"] = peer_transport(peer)
        device["peer_address"] = peer if device["peer"] in {"lan", "usb"} else None
    latest = store.one("SELECT mission_id FROM missions ORDER BY rowid DESC LIMIT 1")
    mission = None
    if latest:
        mission = missions.snapshot(latest["mission_id"])
        mission.pop("devices", None)
    events = store.rows("""SELECT * FROM events WHERE event_id>? AND type!='capability.properties_changed'
                           ORDER BY event_id DESC LIMIT 200""", (after_event_id,))
    events.reverse()
    voice = store.rows("SELECT * FROM events WHERE type LIKE 'voice.%' ORDER BY event_id DESC LIMIT 40")
    voice.reverse()
    last_agent = store.one("SELECT max(last_agent_activity_at) AS at FROM missions")
    return {
        "schema_version": 1, "ok": True, "server_time": utc_now(), "profile": runtime.settings.profile,
        "registry_revision": store.revision(), "next_event_id": store.cursor(),
        "devices": devices, "arms": _arms(store, devices), "mission": mission,
        "operations": _operations(store), "events": events, "voice": voice,
        "rules": runtime.rules.active(), "rule_alerts": runtime.rules.alerts(),
        "discovery": sorted(({k: v for k, v in item.items() if k != "_t"} for item in console.attachments.values()),
                            key=lambda item: item["first_seen_at"]),
        "last_agent_activity_at": last_agent["at"] if last_agent else None,
        # The agent's whole surface: the same names MCP tools/list returns, however many devices are plugged in.
        "mcp_tools": list(tool_catalog()),
    }


router = APIRouter()


@router.get("/api/operator/state")
async def state(request: Request, after_event_id: int = 0):
    return snapshot(request.app.state.runtime, max(0, after_event_id))


@router.get("/api/operator/stream")
async def stream(request: Request, after_event_id: int = 0):
    """Server-sent events: one `change` message per batch of journal events, keepalives otherwise."""
    store = request.app.state.runtime.store
    cursor = max(0, after_event_id) or store.cursor()

    async def messages():
        nonlocal cursor
        yield f"event: hello\ndata: {json.dumps({'next_event_id': cursor})}\n\n"
        while not await request.is_disconnected():
            wake = store.changed
            events = store.rows("SELECT * FROM events WHERE event_id>? ORDER BY event_id LIMIT 100", (cursor,))
            if events:
                cursor = events[-1]["event_id"]
                yield f"event: change\ndata: {json.dumps({'events': events, 'next_event_id': cursor}, ensure_ascii=False)}\n\n"
                continue
            try:
                await asyncio.wait_for(wake.wait(), 10)
            except TimeoutError:
                yield ": keepalive\n\n"

    return StreamingResponse(messages(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/api/operator/preview/{device_id}")
async def preview(device_id: str, request: Request):
    """The camera's latest live-view frame; fetching it keeps the stream alive."""
    frame = request.app.state.runtime.previews.get(device_id)
    if frame is None:
        raise Problem("NO_VALID_EVIDENCE", "No live frame yet", True, 404)
    return Response(frame.jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store", "X-Frame-Seq": str(frame.seq)})


@router.get("/api/operator/evidence/{evidence_id}")
async def evidence(evidence_id: str, request: Request):
    store = request.app.state.runtime.store
    row = store.one("SELECT storage_path FROM evidences WHERE evidence_id=?", (evidence_id,))
    path = store.files / row["storage_path"] if row else None
    if path is None or not path.is_file():
        raise Problem("NO_VALID_EVIDENCE", "Evidence is unavailable", status=404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


def _execute(runtime, payload: dict) -> dict:
    try:
        request = execute_input.validate_python(payload)
    except ValidationError as error:
        from .mcp_server import validation_message
        raise Problem("INVALID_ARGUMENT", validation_message(error, payload.get("action")), status=422) from error
    return runtime.missions.execute(request, client="operator")


class LoginRequest(Contract):
    code: Annotated[str, Field(min_length=16, max_length=64)]


@router.post("/api/console/login")
async def login(body: LoginRequest, request: Request):
    """Exchange a single-use code printed by the demo command for the operator token (loopback by middleware)."""
    token = request.app.state.runtime.console.redeem_login(body.code)
    if token is None:
        raise Problem("UNAUTHORIZED", "The sign-in code is invalid, used or expired", status=401)
    return {"token": token}


@router.post("/api/operator/control")
async def control(body: ControlRequest, request: Request):
    runtime = request.app.state.runtime
    if body.action == "create":
        created = _execute(runtime, dict(action="mission.create", idempotency_key=body.idempotency_key,
                                         template_id="document_three_views", fixture_id="three_faces_v1",
                                         goal_text=body.text or CONSOLE_GOAL, mode=runtime.settings.profile))
        if runtime.voice_inbox.bridge_online():
            # A new mission starts a new voice conversation: «otra vez» must not reach back into the last one.
            runtime.voice_inbox.put({"input_id": str(uuid4()), "reset": True})
        return created
    if not body.mission_id:
        raise Problem("INVALID_ARGUMENT", "mission_id is required", status=422)
    payload = dict(action="mission." + body.action, idempotency_key=body.idempotency_key, mission_id=body.mission_id)
    if body.action in {"pause", "cancel"}:
        payload["reason"] = body.reason or "operator_request"
    elif body.action == "request_approval":
        payload["device_id"] = body.device_id or "operator-ui"
    elif body.action == "note":
        payload["text"] = body.text or ""
    return _execute(runtime, payload)


@router.delete("/api/operator/rules/{rule_id}")
async def cancel_rule(rule_id: Id, request: Request):
    return request.app.state.runtime.rules.execute(WhenRequest(action="cancel", rule_id=rule_id), client="operator")


@router.post("/api/operator/invoke")
async def invoke(body: InvokeRequest, request: Request):
    """Run one capability by hand. Opens a console mission when none is open."""
    runtime = request.app.state.runtime
    if body.capability == CLEAR:
        raise Problem("UNSUPPORTED_CAPABILITY", "Choose an agent-invocable capability", status=422)
    mission = _open_mission(runtime.store)
    created = None
    if mission is None:
        created = _execute(runtime, dict(action="mission.create", idempotency_key=f"console-{uuid4().hex}",
                                         template_id="document_three_views", fixture_id="three_faces_v1",
                                         goal_text=CONSOLE_GOAL, mode=runtime.settings.profile))
        mission = runtime.missions.get(created["mission_id"])
    elif _restart_paused_session(mission):
        # A restart pauses every open mission; for the console's own session that only left a stale banner.
        # The operator pressing an action is the explicit go-ahead, and nothing was in flight across the restart.
        _execute(runtime, dict(action="mission.resume", idempotency_key=f"console-resume-{uuid4().hex}",
                               mission_id=mission["mission_id"]))
        mission = runtime.missions.get(mission["mission_id"])
    device = runtime.registry.device(body.device_id)
    result = _execute(runtime, dict(action="capability.invoke", idempotency_key=body.idempotency_key,
                                    mission_id=mission["mission_id"], device_id=body.device_id,
                                    connection_epoch=device["connection_epoch"], capability=body.capability,
                                    arguments=body.arguments))
    return {**result, "mission_created": created is not None}


@router.get("/api/discovery/devices/{device_id}")
async def discovery_liveness(device_id: Annotated[str, Path(min_length=1, max_length=128)], request: Request):
    """Let the discovery daemon adopt an adapter that survived its restart (loopback by middleware)."""
    return {"ok": True, **request.app.state.runtime.registry.liveness(device_id)}


@router.post("/api/discovery/report")
async def discovery_report(body: DiscoveryReport, request: Request):
    """Display-only lifecycle report from the local discovery daemon (loopback by middleware)."""
    runtime = request.app.state.runtime
    console: ConsoleState = runtime.console
    now = utc_now()
    item = console.attachments.get(body.connection)
    if item is None or (item["stage"] == "disconnected" and body.stage != "disconnected"):
        item = {"connection": body.connection, "first_seen_at": now, "history": []}
        console.attachments[body.connection] = item
    fields = body.model_dump()
    for key in ("device_id", "hardware", "product", "vid", "pid", "interface", "transport"):
        if fields[key]:
            item[key] = fields[key]
    if body.capabilities:
        item["capabilities"] = body.capabilities
    if body.device_id:
        console.transports[body.device_id] = body.transport
    item.update(stage=body.stage, detail=body.detail, updated_at=now, _t=monotonic())
    item["history"] = [*item["history"], {"stage": body.stage, "at": now, "detail": body.detail}][-24:]
    store = runtime.store
    payload = {k: v for k, v in fields.items() if v not in ("", [])}
    # Discovery can report an identity before it registers, so it stays outside the devices foreign key.
    payload["device"] = payload.pop("device_id", None)
    with store.transaction():
        store.event("discovery." + body.stage, **payload)
    return {"ok": True}
