"""Exercise the learned reBot manifests and an arm reading over MCP."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import secrets
import socket

import httpx2
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from physical_os.app import create_app
from physical_os.storage import Settings, init_config


ROOT = Path(__file__).resolve().parents[1]


def test_fashion_star_ignores_request_echo_and_invalid_reply(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from adapters.seeed_arm.leader import angle_request, read_angle

    class Port:
        def reset_input_buffer(self):
            pass

        def write(self, request):
            assert request == bytes.fromhex("12 4c 0a 01 00 69")
            packet = bytes.fromhex("05 1c 0a 03 00 86 03 b7")
            self.data = iter(request + packet[:-1] + b"\x00" + packet)
            return len(request)

        def read(self, count):
            return bytes([next(self.data)])

    assert angle_request(6).hex() == "124c0a01066f"
    assert abs(read_angle(Port(), 0) - 1.574287) < 0.000001


def test_discovered_simulated_rebot_through_mcp(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT))
    from adapters.seeed_arm.discovered import CAMERA, DEVICES, INPUT_SCHEMA, OUTPUT_SCHEMA, STATE
    from discovery import __main__ as daemon
    from discovery.adapters import Adapters
    from discovery.macos import Interface

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PHYSICAL_OS_HEARTBEAT_MS", "100")
    monkeypatch.setenv("PHYSICAL_OS_POLL_MS", "50")
    init_config()
    token = secrets.token_urlsafe(32)
    device_id = "rebot-sim-arm"
    transport, vid, pid, product = DEVICES["follower"]
    interface = Interface("12:usb-02120000", transport, "usb-02120000", vid, pid, product, location="02120000")

    async def exercise(listener):
        port = listener.getsockname()[1]
        settings = Settings.load(profile="simulation", port=port)
        settings.devices[device_id] = {"token": token, "simulated": True, "virtual": False, "capabilities": [STATE]}
        server = uvicorn.Server(uvicorn.Config(create_app(settings), log_level="warning", proxy_headers=False))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        adapters = Adapters({"DISCOVERY_DEVICE_IDS": device_id, "DISCOVERY_DEVICE_REBOT_SIM_ARM_TOKEN": token,
                             "DISCOVERY_DEVICE_REBOT_SIM_ARM_USB_LOCATION": interface.location,
                             "DISCOVERY_SERVER_PORT": str(port)})
        for role, descriptors in DEVICES.items():
            match = dict(zip(("transport", "vid", "pid", "product"), descriptors))
            manifest = next(item for item in adapters.manifests if item["match"] == match)
            declaration = manifest["capabilities"][0]
            assert declaration["name"] == (CAMERA if role == "wrist" else STATE)
            if role != "wrist":
                assert declaration["input_schema"] == INPUT_SCHEMA
                assert declaration["output_schema"] == OUTPUT_SCHEMA
        manifest = adapters.identify(interface).manifest
        manifest["entrypoint"] = ["{python}", "-m", "adapters.seeed_arm.discovered", "follower", "--simulate"]
        attachment = daemon.Attachment(interface)
        active = {interface.connection: attachment}
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    await asyncio.sleep(0.02)
                async with (
                    httpx2.AsyncClient(headers={"Authorization": f"Bearer {settings.mcp_token}"}, trust_env=False) as client,
                    streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=client) as streams,
                    ClientSession(*streams) as session,
                ):
                    await session.initialize()
                    await session.list_tools()

                    async def call(name, data):
                        reply = await session.call_tool(name, data)
                        assert not reply.is_error, reply.structured_content
                        return reply.structured_content

                    with ThreadPoolExecutor(max_workers=1) as executor:
                        while True:
                            daemon.advance(attachment, adapters, executor, tmp_path, active, False)
                            devices = (await call("physical_list", {"capability": STATE}))["devices"]
                            if devices and devices[0]["capabilities"][0]["health"] == "ready":
                                break
                            await asyncio.sleep(0.05)
                    device, = devices
                    assert device["simulated"] and device["capabilities"][0]["declared_by_device"]
                    mission = await call("physical_execute", {
                        "action": "mission.create", "idempotency_key": "rebot-mission", "mode": "simulation",
                        "template_id": "document_three_views", "fixture_id": "three_faces_v1", "goal_text": "Read reBot joints",
                    })
                    operation = await call("physical_execute", {
                        "action": "capability.invoke", "idempotency_key": "rebot-state", "mission_id": mission["mission_id"],
                        "device_id": device_id, "connection_epoch": device["connection_epoch"],
                        "capability": STATE, "arguments": {},
                    })
                    while True:
                        status = await call("physical_status", {"operation_id": operation["operation_id"], "wait_ms": 250})
                        if status["snapshot"]["state"] == "succeeded":
                            break
                        await asyncio.sleep(0.05)
                    reading = status["snapshot"]["result"]
                    assert reading["simulated"]
                    assert len(reading["result"]["joints"]) == 7 and not reading["result"]["missing_joints"]
        finally:
            attachment.stop()
            server.should_exit = True
            await asyncio.wait_for(serving, 5)

    with socket.create_server(("127.0.0.1", 0)) as listener:
        asyncio.run(exercise(listener))
