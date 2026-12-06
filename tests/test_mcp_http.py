"""The real MCP client must be able to discover tools and read native JPEG content."""

import asyncio
import base64
from contextlib import asynccontextmanager
from pathlib import Path
import runpy
import secrets
import socket

import httpx
import httpx2
import pytest
import uvicorn
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from physical_os.app import create_app
from physical_os.models import DESCRIBE, DETECT, OCR
from physical_os.storage import CAMERA, Settings, init_config


def test_sdk_gets_camera_events_and_images_over_streamable_http(tmp_path, monkeypatch):
    pytest.importorskip("physical_os.vision")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PHYSICAL_OS_POLL_MS", "40")
    monkeypatch.setenv("PHYSICAL_OS_HEARTBEAT_MS", "100")
    init_config()
    settings = Settings.load(profile="simulation")

    async def exercise(listener):
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
        app = create_app(settings)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", proxy_headers=False))
        running = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            auth = {"Authorization": "Bearer " + settings.mcp_token}
            async with httpx2.AsyncClient(headers=auth, trust_env=False) as client, streamable_http_client(url, http_client=client) as streams:
                async with ClientSession(*streams) as session:
                    await session.initialize()
                    tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                    assert set(tools) == {"physical_list", "physical_execute", "physical_status", "physical_when"}
                    assert (await session.call_tool("physical_when", {"action": "list"})).structured_content["rules"] == []
                    assert tools["physical_execute"].annotations.read_only_hint is False
                    inventory = (await session.call_tool("physical_list", {"capability": CAMERA})).structured_content
                    provider = next(device for device in inventory["devices"] if device["device_id"] == "sim-camera-01")
                    assert provider["simulated"] and provider["status"] == "online"
                    describe = next(cap for cap in provider["capabilities"] if cap["name"] == DESCRIBE)
                    assert describe["input_schema"]["type"] == "object" and "output_schema" in describe
                    lookup = {"device_id": provider["device_id"], "capability": DESCRIBE, "detail": "summary"}
                    Draft202012Validator(tools["physical_list"].input_schema).validate(lookup)
                    summary, = (await session.call_tool("physical_list", lookup)).structured_content["devices"]
                    assert summary["connection_epoch"] == provider["connection_epoch"]
                    assert next(cap for cap in summary["capabilities"] if cap["name"] == DESCRIBE) == {
                        "name": DESCRIBE, "health": "ready", "properties": describe["properties"],
                    }
                    assert (await session.call_tool("physical_list", {**lookup, "device_id": "missing"})
                            ).structured_content["devices"] == []
                    create = dict(action="mission.create", idempotency_key="create", mode="simulation",
                                  template_id="document_three_views", fixture_id="three_faces_v1", goal_text="Test native image")
                    Draft202012Validator(tools["physical_execute"].input_schema).validate(create)
                    invalid_create = await session.call_tool("physical_execute", {k: v for k, v in create.items() if k != "goal_text"})
                    assert invalid_create.is_error
                    assert "goal_text is required" in invalid_create.structured_content["error"]["message"]
                    mission = (await session.call_tool("physical_execute", create)).structured_content["mission_id"]
                    action = dict(action="capability.invoke", idempotency_key="capture", mission_id=mission,
                                  device_id=provider["device_id"], connection_epoch=provider["connection_epoch"],
                                  capability=CAMERA, arguments={"target_view": "front"})
                    # OpenClaw can send odd arguments; each one is a 422 INVALID_ARGUMENT naming the field, never a crash.
                    for arguments, expected in (({"verify_view": True}, "verify_view requires target_view"),
                                                ({"target_view": "top"}, "arguments.target_view has an invalid value"),
                                                ({"target_view": "front", "zoom": 2}, "arguments.zoom is not allowed"),
                                                ("front", "arguments has an invalid value")):
                        odd = await session.call_tool("physical_execute", {**action, "arguments": arguments})
                        assert odd.is_error and odd.structured_content["error"]["code"] == "INVALID_ARGUMENT"
                        assert expected in odd.structured_content["error"]["message"], odd.structured_content
                    for payload in ({}, {"action": ["capability.invoke"], "idempotency_key": "odd"}, {"action": "nope"}):
                        odd = await session.call_tool("physical_execute", payload)
                        assert odd.is_error and odd.structured_content["error"]["code"] == "INVALID_ARGUMENT"
                    capture = (await session.call_tool("physical_execute", action)).structured_content
                    op_id = capture["operation_id"]
                    conflict = await session.call_tool("physical_execute", {**action, "arguments": {"target_view": "back"}})
                    assert conflict.is_error and conflict.structured_content["error"]["code"] == "IDEMPOTENCY_CONFLICT"
                    event_id = capture["next_event_id"]
                    async with asyncio.timeout(6):
                        while True:
                            status = (await session.call_tool("physical_status", {
                                "operation_id": op_id, "after_event_id": event_id, "wait_ms": 550,
                            })).structured_content
                            event_id = status["next_event_id"]
                            if status["snapshot"]["state"] == "succeeded":
                                break
                    assert any(event["type"] == "operation.succeeded" for event in status["events"])
                    result = await session.call_tool("physical_status", {"operation_id": op_id, "include_images": True})
                    image, = [block for block in result.content if block.type == "image"]
                    assert image.mime_type == "image/jpeg"
                    jpeg = base64.b64decode(image.data)
                    assert jpeg.startswith(b"\xff\xd8") and len(jpeg) <= 512 * 1024
                    invalid = await session.call_tool("physical_status", {"mission_id": mission, "include_images": True})
                    assert invalid.is_error and invalid.structured_content["error"]["code"] == "INVALID_ARGUMENT"
                    # Small models copy fields from other actions; the error lists the accepted ones.
                    mixed = await session.call_tool("physical_execute", {
                        "action": "mission.create", "idempotency_key": "mixed", "template_id": "document_three_views",
                        "fixture_id": "three_faces_v1", "goal_text": "Again", "mode": "simulation",
                        "device_id": "sim-camera-01", "capability": "vision.capture.v1"})
                    message = mixed.structured_content["error"]["message"]
                    assert message.startswith("mission.create accepts exactly these fields: idempotency_key, action, ")
                    assert "device_id is not allowed" in message
                    busy = (await session.call_tool("physical_execute", {
                        "action": "mission.create", "idempotency_key": "busy", "template_id": "document_three_views",
                        "fixture_id": "three_faces_v1", "goal_text": "Again", "mode": "simulation"})).structured_content
                    assert busy["error"]["code"] == "MISSION_BUSY" and busy["error"]["mission_id"] == mission
                    assert mission in busy["error"]["message"]
                    # Without mission_id, an invocation joins the open mission.
                    quick = dict(action, idempotency_key="quick-1")
                    quick.pop("mission_id")
                    joined = (await session.call_tool("physical_execute", quick)).structured_content
                    assert joined["ok"] and joined["mission_id"] == mission
                    await session.call_tool("physical_execute", {"action": "mission.cancel", "idempotency_key": "close",
                                                                 "mission_id": mission, "reason": "done"})
                    # With none open, it opens a quick-actions mission in the provider's mode ...
                    async with asyncio.timeout(6):
                        for attempt in range(100):
                            opened = (await session.call_tool("physical_execute", dict(
                                quick, idempotency_key=f"quick-2-{attempt}"))).structured_content
                            # The camera may still be finishing the cancelled capture (DEVICE_BUSY, retryable).
                            if opened["ok"] or not opened["error"]["retryable"]:
                                break
                            await asyncio.sleep(0.05)
                    assert opened["ok"] and opened["mission_id"] != mission, opened
                    snapshot = (await session.call_tool("physical_status", {"mission_id": opened["mission_id"]})).structured_content
                    assert snapshot["snapshot"]["mode"] == "simulation"
                    # ... that a real mission.create replaces instead of answering MISSION_BUSY.
                    replaced = (await session.call_tool("physical_execute", dict(create, idempotency_key="after-quick"))).structured_content
                    assert replaced["ok"] and replaced["mission_id"] != opened["mission_id"]
        finally:
            server.should_exit = True
            await asyncio.wait_for(running, 8)

    with socket.create_server(("127.0.0.1", 0)) as listener:
        asyncio.run(exercise(listener))


def test_device_declared_temperature_and_pineacam_inference_over_mcp(tmp_path):
    root = Path(__file__).resolve().parents[1]
    simulator = runpy.run_path(str(root / "adapters/sim/__main__.py"))
    sensor_path = root / "skills/learn-unknown-device/examples/serial_sensor.py"
    sensor = runpy.run_path(str(sensor_path))
    report = sensor_path.with_name("unknown-sensor.json")
    _, celsius = sensor["self_test"](report)
    temperature = sensor["TEMPERATURE"]
    device_id = sensor["DEVICE_ID"]
    token = secrets.token_urlsafe(32)

    @asynccontextmanager
    async def serve(listener):
        settings = simulator["simulation_settings"](tmp_path, listener.getsockname()[1])
        settings.devices[device_id] = {"token": token, "simulated": True, "virtual": False, "capabilities": [temperature]}
        server = uvicorn.Server(uvicorn.Config(create_app(settings), log_level="warning", proxy_headers=False))
        running = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            yield settings
        finally:
            server.should_exit = True
            await asyncio.wait_for(running, 8)

    async def exercise(listener):
        async with serve(listener) as settings:
            url = f"http://127.0.0.1:{settings.port}"
            camera = simulator["Device"](settings, "pinecone-01", simulator["fixture_images"]())
            sensor_endpoint = f"/v1/devices/{device_id}"
            async with (
                camera.client,
                httpx.AsyncClient(base_url=url, headers={"Authorization": f"Bearer {token}"}, trust_env=False) as serial,
                httpx2.AsyncClient(headers={"Authorization": f"Bearer {settings.mcp_token}"}, trust_env=False) as client,
                streamable_http_client(url + "/mcp", http_client=client) as streams,
                ClientSession(*streams) as session,
            ):
                await session.initialize()
                registration = await sensor["run"](serial, report, once=True)
                serial_session = registration.model_dump(include={"boot_id", "connection_epoch"})
                await camera.register()
                tools = {tool.name: tool for tool in (await session.list_tools()).tools}

                async def mcp(name, arguments, *, error=None):
                    result = await session.call_tool(name, arguments)
                    assert result.is_error == bool(error), result.structured_content
                    if error:
                        assert result.structured_content["error"]["code"] == error
                    return result.structured_content

                mission = await mcp("physical_execute", dict(
                    action="mission.create", idempotency_key="create", mode="simulation",
                    template_id="document_three_views", fixture_id="three_faces_v1", goal_text="Read temperature and infer",
                ))
                devices = (await mcp("physical_list", {"capability": temperature}))["devices"]
                provider, = devices
                declaration, = provider["capabilities"]
                assert declaration["declared_by_device"] is True
                assert declaration["input_schema"]["additionalProperties"] is False
                assert declaration["output_schema"]["required"] == ["celsius"]
                assert provider["simulated"]

                def invoke(capability, arguments, target=device_id, epoch=registration.connection_epoch):
                    return dict(action="capability.invoke", idempotency_key=capability, mission_id=mission["mission_id"],
                                device_id=target, connection_epoch=epoch, capability=capability, arguments=arguments)

                Draft202012Validator(tools["physical_execute"].input_schema).validate(invoke(temperature, {}))
                await mcp("physical_execute", invoke(temperature, {"unexpected": True}), error="INVALID_ARGUMENT")
                await mcp("physical_execute", invoke("env.other.v1", {}), error="UNSUPPORTED_CAPABILITY")
                heartbeat = await serial.post(sensor_endpoint + "/heartbeat", json={**serial_session, "capabilities": [{
                    "name": temperature, "health": "ready", "output_schema": {},
                }]})
                assert heartbeat.status_code == 422
                reading = await mcp("physical_execute", invoke(temperature, {}))
                endpoint = f"{sensor_endpoint}/operations/{reading['operation_id']}"
                command = (await serial.post(sensor_endpoint + "/poll", json=serial_session)).json()["command"]
                assert command["capability"] == temperature and command["arguments"] == {}
                assert (await serial.post(endpoint + "/ack", json=serial_session)).is_success
                bad_completion = await serial.post(endpoint + "/result", json={**serial_session, "result": {"celsius": "hot"}})
                assert bad_completion.status_code == 422
                completion = {**serial_session, "result": {"celsius": celsius}}
                first = await serial.post(endpoint + "/result", json=completion)
                assert first.is_success and (await serial.post(endpoint + "/result", json=completion)).json() == first.json()
                status = (await mcp("physical_status", {"operation_id": reading["operation_id"]}))["snapshot"]
                assert status["result"]["result"] == {"celsius": celsius} and status["result"]["simulated"]
                assert status["evidences"] == [] and not status["eligible_for_progress"]

                async def camera_operation(capability, arguments):
                    request = invoke(capability, arguments, camera.name, camera.session["connection_epoch"])
                    operation = await mcp("physical_execute", request)
                    command = (await camera.post(camera.path + "/poll", json=camera.session))["command"]
                    assert command["operation_id"] == operation["operation_id"]
                    if arguments.get("source") == "evidence":
                        denied = await camera.client.get(f"{camera.path}/operations/{operation['operation_id']}/input-image",
                                                         headers={"X-Boot-Id": camera.session["boot_id"],
                                                                  "X-Connection-Epoch": str(camera.session["connection_epoch"] + 1)})
                        assert denied.status_code == 409
                    await camera.execute(command, camera.session)
                    return (await mcp("physical_status", {"operation_id": operation["operation_id"]}))["snapshot"]

                evidence = await camera_operation(CAMERA, {"target_view": "front", "verify_view": True})
                await mcp("physical_execute", invoke(OCR, {"source": "frame", "evidence_id": "unexpected"},
                                                     camera.name, camera.session["connection_epoch"]), error="INVALID_ARGUMENT")
                await mcp("physical_execute", invoke(OCR, {"source": "evidence", "evidence_id": "missing"},
                                                     camera.name, camera.session["connection_epoch"]), error="NO_VALID_EVIDENCE")
                for capability, arguments, field in [
                    (DETECT, {"source": "frame"}, "boxes"),
                    (OCR, {"source": "evidence", "evidence_id": evidence["result"]["evidence_id"]}, "lines"),
                ]:
                    snapshot = await camera_operation(capability, arguments)
                    assert snapshot["state"] == "succeeded" and snapshot["result"]["result"][field]
                    assert snapshot["result"]["simulated"] and snapshot["evidences"] == []
                    assert not snapshot["eligible_for_progress"]

    with socket.create_server(("127.0.0.1", 0)) as listener:
        asyncio.run(exercise(listener))
