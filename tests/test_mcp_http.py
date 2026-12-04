"""The real MCP client must be able to discover tools and read native JPEG content."""

import asyncio
import base64
import socket

import httpx2
import pytest
import uvicorn
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from physical_os.app import create_app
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
                    assert set(tools) == {"physical_list", "physical_execute", "physical_status"}
                    assert tools["physical_execute"].annotations.read_only_hint is False
                    inventory = (await session.call_tool("physical_list", {"capability": CAMERA})).structured_content
                    provider = next(device for device in inventory["devices"] if device["device_id"] == "sim-camera-01")
                    assert provider["simulated"] and provider["status"] == "online"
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
        finally:
            server.should_exit = True
            await asyncio.wait_for(running, 8)

    with socket.create_server(("127.0.0.1", 0)) as listener:
        asyncio.run(exercise(listener))
