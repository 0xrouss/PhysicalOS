"""Operator console API: snapshot, manual actions, evidence bytes, discovery stages and the stream."""

import asyncio
from concurrent.futures import Future
import json
from pathlib import Path
from queue import SimpleQueue
import secrets
import socket
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import uvicorn

from physical_os.app import create_app
from physical_os.mcp_server import _events
from physical_os.models import StatusInput, execute_input
from physical_os.storage import CAMERA, SCREEN, Settings


ROOT = Path(__file__).resolve().parents[1]
ARM = {item["name"]: item for item in json.loads((ROOT / "discovery/manifests/rebot-follower.json").read_text())["capabilities"]}


def settings_for(directory, port=8000):
    devices = {
        "cam-01": {"token": secrets.token_urlsafe(16), "simulated": False, "virtual": False, "capabilities": [CAMERA]},
        "arm-01": {"token": secrets.token_urlsafe(16), "simulated": False, "virtual": False,
                   "capabilities": ["arm.state.v1", "arm.move_joints.v1"]},
        "stick-01": {"token": secrets.token_urlsafe(16), "simulated": False, "virtual": False, "capabilities": SCREEN},
    }
    return Settings(data_dir=directory, profile="physical", host="127.0.0.1", port=port,
                    mcp_token=secrets.token_urlsafe(16), operator_token=secrets.token_urlsafe(16), devices=devices,
                    heartbeat_ms=500, offline_ms=4000, poll_ms=100, capture_ms=5000, display_ms=5000,
                    interaction_ms=60000, max_image_bytes=2 * 1024 * 1024)


class Device:
    def __init__(self, client, settings, device_id):
        self.client, self.id = client, device_id
        self.auth = {"Authorization": "Bearer " + settings.devices[device_id]["token"]}
        self.session = None

    async def register(self, capabilities):
        boot = str(uuid4())
        reply = await self.client.post("/v1/devices/register", headers=self.auth, json=dict(
            schema_version=1, device_id=self.id, boot_id=boot, label=f"Test {self.id}", adapter_kind="test",
            capabilities=capabilities))
        assert reply.is_success, reply.text
        self.session = {"boot_id": boot, "connection_epoch": reply.json()["connection_epoch"]}

    async def command(self):
        reply = await self.client.post(f"/v1/devices/{self.id}/poll", headers=self.auth, json=self.session)
        command = reply.json()["command"]
        await self.client.post(f"/v1/devices/{self.id}/operations/{command['operation_id']}/ack", headers=self.auth, json=self.session)
        return command

    async def result(self, command, result):
        reply = await self.client.post(f"/v1/devices/{self.id}/operations/{command['operation_id']}/result",
                                       headers=self.auth, json={**self.session, "result": result})
        assert reply.is_success, reply.text


def run(settings, exercise):
    app = create_app(settings)

    async def main():
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
        ) as client:
            await exercise(app, client, {"Authorization": "Bearer " + settings.operator_token})
    asyncio.run(main())


def test_console_requires_operator_token_and_loopback(tmp_path):
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        assert (await client.get("/api/operator/state")).status_code == 401
        mcp = {"Authorization": "Bearer " + settings.mcp_token}
        assert (await client.get("/api/operator/state", headers=mcp)).status_code == 401
        state = (await client.get("/api/operator/state", headers=operator)).json()
        assert state["ok"] and state["profile"] == "physical" and state["devices"] == [] and state["mission"] is None
        remote = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("192.0.2.9", 4000)), base_url="http://x")
        async with remote:
            assert (await remote.get("/api/operator/state", headers=operator)).status_code == 403
            assert (await remote.post("/api/discovery/report", json={})).status_code == 403
    run(settings, exercise)


def test_manual_capture_opens_console_mission_and_serves_evidence(tmp_path):
    pytest.importorskip("physical_os.vision")
    from physical_os.markers import render_view_image
    from physical_os.verification import load_fixture

    settings = settings_for(tmp_path)
    jpeg = render_view_image(load_fixture("three_faces_v1"), "front")

    async def exercise(app, client, operator):
        camera = Device(client, settings, "cam-01")
        await camera.register([{"name": CAMERA, "health": "ready"}])
        queued = (await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="cam-01", capability=CAMERA, arguments={"target_view": "front", "verify_view": True}, idempotency_key="manual-1"))).json()
        assert queued["ok"] and queued["mission_created"] and queued["state"] == "accepted"
        again = (await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="cam-01", capability=CAMERA, arguments={"target_view": "front", "verify_view": True}, idempotency_key="manual-1"))).json()
        assert again["operation_id"] == queued["operation_id"]
        command = await camera.command()
        metadata = dict(camera.session, schema_version=1, frame_seq=1, width=640, height=480, mime_type="image/jpeg")
        upload = await client.post(f"/v1/devices/cam-01/operations/{command['operation_id']}/image", headers=camera.auth, files={
            "metadata": (None, json.dumps(metadata), "application/json"), "image": ("f.jpg", jpeg, "image/jpeg")})
        assert upload.is_success, upload.text

        state = (await client.get("/api/operator/state", headers=operator)).json()
        op = state["operations"][0]
        assert op["operation_id"] == queued["operation_id"] and op["requested_by"] == "operator"
        assert op["validation"]["accepted"] and op["detected_markers"] == [10]
        assert state["mission"]["mode"] == "physical" and state["mission"]["accepted_views"]["front"] == op["evidence_id"]
        assert state["devices"][0]["peer"] == "host"
        image = await client.get(f"/api/operator/evidence/{op['evidence_id']}", headers=operator)
        assert image.headers["content-type"] == "image/jpeg" and image.content == jpeg
        assert (await client.get("/api/operator/evidence/ev_missing", headers=operator)).status_code == 404

        busy = await client.post("/api/operator/control", headers=operator, json=dict(action="create", idempotency_key="c1"))
        assert busy.json()["error"]["code"] == "MISSION_BUSY"
        mission_id = state["mission"]["mission_id"]
        for action in ("pause", "resume", "cancel"):
            reply = (await client.post("/api/operator/control", headers=operator, json=dict(
                action=action, mission_id=mission_id, idempotency_key=f"control-{action}"))).json()
            assert reply["ok"], reply
        assert (await client.get("/api/operator/state", headers=operator)).json()["mission"]["status"] == "cancelled"
    run(settings, exercise)


def test_plain_photo_succeeds_without_a_marker_check(tmp_path):
    from physical_os.markers import render_view_image
    from physical_os.verification import load_fixture

    settings = settings_for(tmp_path)
    # A photo with no visible marker: only verify_view may turn it into a rejection.
    jpeg = render_view_image(load_fixture("three_faces_v1"), "side")

    async def exercise(app, client, operator):
        camera = Device(client, settings, "cam-01")
        await camera.register([{"name": CAMERA, "health": "ready"}])
        for seq, arguments in enumerate(({}, {"target_view": "front"}), start=1):
            queued = (await client.post("/api/operator/invoke", headers=operator, json=dict(
                device_id="cam-01", capability=CAMERA, arguments=arguments, idempotency_key=f"plain-{seq}"))).json()
            assert queued["ok"], queued
            command = await camera.command()
            metadata = dict(camera.session, schema_version=1, frame_seq=seq, width=640, height=480, mime_type="image/jpeg")
            upload = await client.post(f"/v1/devices/cam-01/operations/{command['operation_id']}/image", headers=camera.auth, files={
                "metadata": (None, json.dumps(metadata), "application/json"), "image": ("f.jpg", jpeg, "image/jpeg")})
            assert upload.is_success, upload.text
            assert upload.json()["validation"] == {"accepted": False, "reason": "not_requested"}
        state = (await client.get("/api/operator/state", headers=operator)).json()
        assert [op["state"] for op in state["operations"]] == ["succeeded", "succeeded"]
        assert {op["target_view"] for op in state["operations"]} == {"any", "front"}
        assert state["mission"]["accepted_views"] == {}
    run(settings, exercise)


def test_manual_invoke_with_invalid_arguments_is_a_422_not_a_500(tmp_path):
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        camera = Device(client, settings, "cam-01")
        await camera.register([{"name": CAMERA, "health": "ready"}])
        for index, (arguments, expected) in enumerate((
                ({"verify_view": True}, "verify_view requires target_view"),
                ({"target_view": "top"}, "arguments.target_view has an invalid value"),
                ({"target_view": "front", "zoom": 2}, "arguments.zoom is not allowed"))):
            reply = await client.post("/api/operator/invoke", headers=operator, json=dict(
                device_id="cam-01", capability=CAMERA, arguments=arguments, idempotency_key=f"bad-{index}"))
            assert reply.status_code == 422, reply.text
            error = reply.json()["error"]
            assert error["code"] == "INVALID_ARGUMENT" and expected in error["message"], error
            assert "accepts exactly these fields" not in error["message"]
    run(settings, exercise)


def test_discovery_liveness_reflects_recent_heartbeats_on_loopback_only(tmp_path):
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        assert (await client.get("/api/discovery/devices/cam-01")).json() == {
            "ok": True, "device_id": "cam-01", "online": False, "heartbeat_age_ms": None}
        camera = Device(client, settings, "cam-01")
        await camera.register([{"name": CAMERA, "health": "ready"}])
        live = (await client.get("/api/discovery/devices/cam-01")).json()
        assert live["online"] and 0 <= live["heartbeat_age_ms"] < settings.offline_ms
        registry = app.state.runtime.registry
        registry.last_seen["cam-01"] -= settings.offline_ms / 1000 + 1
        assert (await client.get("/api/discovery/devices/cam-01")).json()["online"] is False
        remote = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("192.0.2.9", 4000)), base_url="http://x")
        async with remote:
            assert (await remote.get("/api/discovery/devices/cam-01")).status_code == 403
    run(settings, exercise)


def test_validation_message_tolerates_union_and_unknown_actions():
    from pydantic import ValidationError
    from physical_os.mcp_server import allowed_fields, validation_message

    assert allowed_fields(None) is None and allowed_fields(["x"]) is None and allowed_fields("nope") is None
    for payload in ({}, {"action": "nope"}, {"action": 7, "idempotency_key": "k"},
                    dict(action="capability.invoke", idempotency_key="k", mission_id="m", device_id="cam-01",
                         connection_epoch=1, capability=CAMERA, arguments={"target_view": "top"})):
        with pytest.raises(ValidationError) as caught:
            execute_input.validate_python(payload)
        for action in (None, payload.get("action")):
            message = validation_message(caught.value, action)
            assert message and len(message) <= 500


def test_arm_results_fold_into_joint_state_and_voice_keys_are_attributed(tmp_path):
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        arm = Device(client, settings, "arm-01")
        await arm.register([{"name": name, "health": "ready", "input_schema": ARM[name]["input_schema"],
                             "output_schema": ARM[name]["output_schema"]} for name in ("arm.state.v1", "arm.move_joints.v1")])
        await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="arm-01", capability="arm.state.v1", arguments={}, idempotency_key="voice:turn-1:1"))
        await arm.result(await arm.command(), {"joints": [{"joint_id": i, "position_rad": -0.1 * i} for i in range(1, 8)],
                                               "missing_joints": []})
        await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="arm-01", capability="arm.move_joints.v1", arguments={"joint_id": 3, "delta_rad": 0.2}, idempotency_key="k2"))
        await arm.result(await arm.command(), {"joint_id": 3, "position_rad": -0.1, "target_rad": -0.1})

        state = (await client.get("/api/operator/state", headers=operator)).json()
        joints = {j["joint_id"]: j["position_rad"] for j in state["arms"]["arm-01"]["joints"]}
        assert joints[3] == -0.1 and joints[7] == pytest.approx(-0.7) and not state["arms"]["arm-01"]["leader"]
        by = {op["capability"]: op["requested_by"] for op in state["operations"]}
        assert by == {"arm.state.v1": "voice", "arm.move_joints.v1": "operator"}
        caps = {c["name"]: c for c in state["devices"][0]["capabilities"]}
        assert caps["arm.move_joints.v1"]["input_schema"]["required"] == ["delta_rad"]
    run(settings, exercise)


def test_voice_stick_and_unknown_usb_report_different_stages(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from discovery import __main__ as daemon
    from discovery import adapters as discovery
    from discovery.macos import Interface

    lock = tmp_path / "serial.lock"
    lock.mkdir()
    monkeypatch.setattr(discovery, "SERIAL_LOCK", lock)
    monkeypatch.setattr(daemon, "SERIAL_LOCK", lock)

    def forbidden(*args):
        pytest.fail("USB descriptor classification must not probe, open or launch a serial device")

    monkeypatch.setattr(discovery, "serial_banner", forbidden)
    monkeypatch.setattr(discovery, "serial_in_use", forbidden)
    monkeypatch.setattr(discovery.Adapters, "stick_probe", forbidden)
    monkeypatch.setattr(discovery.Adapters, "launch", forbidden)
    reports = SimpleQueue()
    monkeypatch.setattr(daemon, "REPORTER", SimpleNamespace(queue=reports))
    adapters = discovery.Adapters({})
    stick = Interface("1:stick", "serial", "/dev/cu.usbmodem-simulated", "303a", "832b",
                      "StickS3_UiFlow2_", serial="simulated")
    other = Interface("2:other", "usb", "usb-simulated", "303a", "832b", "Other ESP32-S3")
    for interface in (stick, other):
        attachment = daemon.Attachment(interface, future=Future())
        attachment.future.set_result(adapters.identify(interface))
        daemon.advance(attachment, adapters, None, tmp_path, {interface.connection: attachment}, False)
        assert attachment.process is None
    unknown, = (tmp_path / "unknown").glob("*.json")
    assert json.loads(unknown.read_text())["product"] == other.product
    assert lock.is_dir()

    async def exercise(app, client, operator):
        while not reports.empty():
            reply = await client.post("/api/discovery/report", json=reports.get_nowait())
            assert reply.is_success, reply.text
        state = (await client.get("/api/operator/state", headers=operator)).json()
        items = {item["connection"]: item for item in state["discovery"]}
        voice = items[stick.connection]
        assert voice["stage"] == "voice_usb" and voice["hardware"] == "StickS3"
        assert "device_id" not in voice
        assert items[other.connection]["stage"] == "unknown"
        assert not state["devices"]

    run(settings_for(tmp_path), exercise)


def test_discovery_stages_are_kept_and_journaled_outside_mission_events(tmp_path):
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        base = dict(connection="42:en7", transport="network", interface="en7", vid="359f", pid="2200", product="maixcam2")
        for stage in ("connected", "identified", "deploying"):
            extra = {"device_id": "cam-01", "hardware": "PineaCam"} if stage != "connected" else {}
            assert (await client.post("/api/discovery/report", json={**base, "stage": stage, **extra})).json()["ok"]
        bad = await client.post("/api/discovery/report", json={**base, "stage": "exploded"})
        assert bad.status_code == 422
        camera = Device(client, settings, "cam-01")
        await camera.register([{"name": CAMERA, "health": "ready"}])
        await client.post("/api/discovery/report", json={**base, "stage": "capabilities", "device_id": "cam-01",
                                                         "capabilities": [CAMERA]})
        state = (await client.get("/api/operator/state", headers=operator)).json()
        [item] = state["discovery"]
        assert item["stage"] == "capabilities" and item["hardware"] == "PineaCam" and item["capabilities"] == [CAMERA]
        assert [h["stage"] for h in item["history"]] == ["connected", "identified", "deploying", "capabilities"]
        assert state["devices"][0]["transport"] == "network"
        types = [e["type"] for e in state["events"]]
        assert "discovery.connected" in types and "device.joined" in types
        journal = next(e for e in state["events"] if e["type"] == "discovery.identified")
        assert journal["device_id"] is None and journal["payload"]["device"] == "cam-01"

        await client.post("/api/discovery/report", json={**base, "stage": "disconnected", "device_id": "cam-01"})
        await client.post("/api/discovery/report", json={**base, "stage": "connected"})
        [item] = (await client.get("/api/operator/state", headers=operator)).json()["discovery"]
        assert item["stage"] == "connected" and [h["stage"] for h in item["history"]] == ["connected"]

        mission = app.state.runtime.missions.execute(execute_input.validate_python(dict(
            action="mission.create", idempotency_key="m", template_id="document_three_views",
            fixture_id="three_faces_v1", goal_text="g", mode="physical")))
        events, _, _ = _events(app.state.runtime.store, StatusInput(mission_id=mission["mission_id"]), 0)
        assert not any(e["type"].startswith("discovery.") for e in events)
    run(settings, exercise)


def test_stream_announces_journal_changes(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    settings = settings_for(tmp_path, port)
    server = uvicorn.Server(uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        url = f"http://127.0.0.1:{port}"
        operator = {"Authorization": "Bearer " + settings.operator_token}
        with httpx.Client(base_url=url, trust_env=False, timeout=5) as client:
            with client.stream("GET", "/api/operator/stream", headers=operator) as stream:
                assert stream.headers["content-type"].startswith("text/event-stream")
                lines = stream.iter_lines()
                assert next(lines).startswith("event: hello")
                with httpx.Client(base_url=url, trust_env=False) as other:
                    other.post("/api/discovery/report", json=dict(connection="c", stage="connected", transport="usb"))
                for line in lines:
                    if line.startswith("data:") and "discovery.connected" in line:
                        break
    finally:
        server.should_exit = True
        thread.join(5)


def test_discovery_reporter_queues_display_stages(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from discovery import __main__ as daemon
    from discovery.adapters import Probe
    from discovery.macos import Interface
    from queue import SimpleQueue

    class Fake:
        queue = SimpleQueue()

    previous, daemon.REPORTER = daemon.REPORTER, Fake()
    try:
        interface = Interface("7:en7", "network", "en7", "359f", "2200", "maixcam2")
        daemon.stage(interface, "identified", Probe({"hardware": "PineaCam"}, {}, "pinecone-01"))
        item = Fake.queue.get_nowait()
        assert item == {"connection": "7:en7", "stage": "identified", "transport": "network", "interface": "en7",
                        "product": "maixcam2", "vid": "359f", "pid": "2200", "detail": "", "capabilities": [],
                        "device_id": "pinecone-01", "hardware": "PineaCam"}
    finally:
        daemon.REPORTER = previous


def test_agent_mission_supersedes_the_console_session(tmp_path):
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        arm = Device(client, settings, "arm-01")
        await arm.register([{"name": "arm.state.v1", "health": "ready", "input_schema": ARM["arm.state.v1"]["input_schema"],
                             "output_schema": ARM["arm.state.v1"]["output_schema"]}])
        console = (await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="arm-01", capability="arm.state.v1", arguments={}, idempotency_key="read"))).json()
        missions = app.state.runtime.missions

        def create(key):
            return missions.execute(execute_input.validate_python(dict(
                action="mission.create", idempotency_key=key, template_id="document_three_views",
                fixture_id="three_faces_v1", goal_text="Agent mission", mode="physical")), client="mcp")
        agent = create("agent-1")
        old = missions.get(console["mission_id"])
        assert agent["state"] == "active" and old["status"] == "cancelled" and old["reason"] == "superseded_by_agent"
        assert app.state.runtime.store.one("SELECT state FROM operations WHERE operation_id=?",
                                           (console["operation_id"],))["state"] == "cancelled"
        # A real agent mission is never superseded, and console actions now join it.
        with pytest.raises(Exception, match="is still active"):
            create("agent-2")
        joined = (await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="arm-01", capability="arm.state.v1", arguments={}, idempotency_key="read-2"))).json()
        assert joined["mission_id"] == agent["mission_id"] and not joined["mission_created"]
    run(settings, exercise)


def test_heartbeat_joint_telemetry_drives_the_arm_view(tmp_path):
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        arm = Device(client, settings, "arm-01")
        state_cap = {"name": "arm.state.v1", "health": "ready", "input_schema": ARM["arm.state.v1"]["input_schema"],
                     "output_schema": ARM["arm.state.v1"]["output_schema"]}
        await arm.register([state_cap])
        for value in (0.1, 0.2):
            joints = [{"joint_id": i, "position_rad": value * i} for i in range(1, 8)]
            reply = await client.post("/v1/devices/arm-01/heartbeat", headers=arm.auth, json={
                **arm.session, "capabilities": [{"name": "arm.state.v1", "health": "ready", "properties": {"joints": joints}}]})
            assert reply.is_success, reply.text
        state = (await client.get("/api/operator/state", headers=operator)).json()
        live = state["arms"]["arm-01"]
        assert live["source"] == "heartbeat" and live["joints"][2]["position_rad"] == pytest.approx(0.6)
        types = [e["type"] for e in state["events"]]
        assert "capability.properties_changed" not in types and types.count("capability.health_changed") == 0
        journal = app.state.runtime.store.rows("SELECT type FROM events WHERE type='capability.properties_changed'")
        assert len(journal) == 2
    run(settings, exercise)


def test_demo_login_code_is_single_use(tmp_path):
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        code = app.state.runtime.console.issue_login(settings.operator_token)
        reply = await client.post("/api/console/login", json={"code": code})
        assert reply.json() == {"token": settings.operator_token}
        assert (await client.post("/api/console/login", json={"code": code})).status_code == 401
        expired = app.state.runtime.console.issue_login(settings.operator_token, ttl_seconds=-1)
        assert (await client.post("/api/console/login", json={"code": expired})).status_code == 401
    run(settings, exercise)


def test_plugging_in_a_device_adds_inventory_not_mcp_tools(tmp_path):
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        mcp = {"Authorization": "Bearer " + settings.mcp_token, "Accept": "application/json, text/event-stream",
               "Host": "127.0.0.1:8000"}
        hello = await client.post("/mcp", headers=mcp, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}})
        assert hello.is_success, hello.text
        session = {**mcp, **({"mcp-session-id": hello.headers["mcp-session-id"]} if "mcp-session-id" in hello.headers else {})}
        await client.post("/mcp", headers=session, json={"jsonrpc": "2.0", "method": "notifications/initialized"})

        async def served_tools():
            reply = await client.post("/mcp", headers=session, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            return [tool["name"] for tool in reply.json()["result"]["tools"]]

        before = (await client.get("/api/operator/state", headers=operator)).json()
        assert before["mcp_tools"] == await served_tools() == [
            "physical_list", "physical_execute", "physical_status", "physical_when"]
        online = lambda state: [d for d in state["devices"] if d["status"] == "online"]
        await Device(client, settings, "cam-01").register([{"name": CAMERA, "health": "ready"}])
        await Device(client, settings, "arm-01").register([{"name": "arm.state.v1", "health": "ready",
                                                             "input_schema": ARM["arm.state.v1"]["input_schema"],
                                                             "output_schema": ARM["arm.state.v1"]["output_schema"]}])
        after = (await client.get("/api/operator/state", headers=operator)).json()
        assert len(online(after)) == len(online(before)) + 2
        assert after["mcp_tools"] == before["mcp_tools"] == await served_tools()
    run(settings, exercise)


def test_console_session_paused_by_a_restart_resumes_on_the_next_manual_action(tmp_path):
    settings = settings_for(tmp_path)
    state_cap = {"name": "arm.state.v1", "health": "ready", "input_schema": ARM["arm.state.v1"]["input_schema"],
                 "output_schema": ARM["arm.state.v1"]["output_schema"]}

    async def exercise(app, client, operator):
        arm = Device(client, settings, "arm-01")
        await arm.register([state_cap])
        first = (await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="arm-01", capability="arm.state.v1", arguments={}, idempotency_key="before"))).json()
        missions = app.state.runtime.missions
        missions.recover()
        assert missions.get(first["mission_id"])["status"] == "paused"
        await arm.register([state_cap])
        again = await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="arm-01", capability="arm.state.v1", arguments={}, idempotency_key="after"))
        assert again.is_success, again.text
        assert again.json()["mission_id"] == first["mission_id"]
        assert missions.get(first["mission_id"])["status"] == "active"

        # A mission someone named stays paused until they resume it.
        named = missions.execute(execute_input.validate_python(dict(
            action="mission.create", idempotency_key="agent", template_id="document_three_views",
            fixture_id="three_faces_v1", goal_text="Agent mission", mode="physical")), client="mcp")
        missions.recover()
        await arm.register([state_cap])
        blocked = await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="arm-01", capability="arm.state.v1", arguments={}, idempotency_key="named"))
        assert not blocked.is_success
        assert missions.get(named["mission_id"])["status"] == "paused"
    run(settings, exercise)
