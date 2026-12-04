"""Verify the bridge probe and the read-only capability without a live CAN bus."""

import asyncio
from contextlib import suppress
from pathlib import Path
import socket

import httpx
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import uvicorn

from physical_os.app import create_app
from physical_os.storage import Settings, init_config


ROOT = Path(__file__).resolve().parents[1]


def test_usb_bridge_requires_the_exact_device_and_disambiguates_ports(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from adapters.seeed_arm import usb

    first = {
        "IOObjectClass": "IOUSBHostDevice", "idVendor": 0x0C72, "idProduct": 0x000C,
        "USB Product Name": "XCAN-USB", "locationID": 0x00100000,
    }
    second = {**first, "locationID": 0x00200000}
    other = {**first, "USB Product Name": "PCAN-USB", "locationID": 0x00300000}
    interface = {**second, "IOObjectClass": "IOUSBHostInterface"}
    tree = [other, {**first, "IORegistryEntryChildren": [interface]}]
    monkeypatch.setattr(usb, "usb_tree", lambda: tree)

    assert usb.bridge_status() == "connected"
    assert usb.bridge_status(other["locationID"]) == "disconnected"
    tree.append(second)
    assert usb.bridge_status() == "ambiguous"
    assert usb.bridge_status(first["locationID"]) == "connected"
    tree[:] = [other, interface]
    assert usb.bridge_status() == "disconnected"


def test_bridge_adapter_publishes_inventory_and_returns_fresh_status_over_mcp(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from adapters.seeed_arm.__main__ import CAPABILITY, TELEMETRY, run
    from adapters.seeed_arm.telemetry import simulated_telemetry

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PHYSICAL_OS_HEARTBEAT_MS", "75")
    monkeypatch.setenv("PHYSICAL_OS_OFFLINE_MS", "1500")
    monkeypatch.setenv("PHYSICAL_OS_POLL_MS", "40")
    init_config()
    settings = Settings.load("simulation")
    device_id = "sim-arm-01"
    token = "test-bridge-token"
    settings.devices[device_id] = {
        "token": token, "simulated": True, "virtual": False, "capabilities": [CAPABILITY, TELEMETRY],
    }
    bridge = {"status": "connected"}

    async def exercise(listener):
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(create_app(settings), log_level="warning", proxy_headers=False))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            async with (
                httpx.AsyncClient(base_url=url, trust_env=False, headers={"Authorization": f"Bearer {token}"}) as device,
                httpx2.AsyncClient(trust_env=False, headers={"Authorization": "Bearer " + settings.mcp_token}) as client,
                streamable_http_client(url + "/mcp", http_client=client) as streams,
                ClientSession(*streams) as session,
            ):
                await session.initialize()
                worker = asyncio.create_task(run(
                    device, lambda: bridge["status"], device_id=device_id, simulated=True, telemetry=simulated_telemetry,
                ))
                try:
                    async def mcp(tool, arguments):
                        result = await session.call_tool(tool, arguments)
                        assert not result.is_error, result.structured_content
                        return result.structured_content

                    async def wait_for_status(status):
                        async with asyncio.timeout(5):
                            while True:
                                listed = (await mcp("physical_list", {"capability": CAPABILITY}))["devices"]
                                for provider in listed:
                                    properties = next(cap["properties"] for cap in provider["capabilities"]
                                                      if cap["name"] == CAPABILITY)
                                    if properties.get("bridge_status") == status:
                                        return provider
                                await asyncio.sleep(0.025)

                    provider = await wait_for_status("connected")
                    assert provider["device_id"] == device_id and provider["simulated"] and not provider["virtual"]
                    mission = await mcp("physical_execute", {
                        "action": "mission.create", "idempotency_key": "test-arm-mission", "mode": "simulation",
                        "template_id": "document_three_views", "fixture_id": "three_faces_v1", "goal_text": "Read the USB bridge",
                    })
                    async def read_device(capability):
                        operation = await mcp("physical_execute", {
                            "action": "capability.invoke", "idempotency_key": capability, "mission_id": mission["mission_id"],
                            "device_id": device_id, "connection_epoch": provider["connection_epoch"],
                            "capability": capability, "arguments": {},
                        })
                        async with asyncio.timeout(5):
                            while True:
                                result = await mcp("physical_status", {"operation_id": operation["operation_id"]})
                                status = result["snapshot"]
                                if status["state"] not in {"accepted", "running"}:
                                    break
                                await asyncio.sleep(0.025)
                        assert status["state"] == "succeeded"
                        assert status["result"]["simulated"] is True
                        assert not status["evidences"]
                        return status["result"]["result"]

                    telemetry = await read_device(TELEMETRY)
                    assert [joint["joint_id"] for joint in telemetry["joints"]] == [1]
                    assert telemetry["missing_joints"] == [2, 3, 4, 5, 6, 7]
                    assert telemetry["joints"][0]["mos_temperature_c"] == 45

                    bridge["status"] = "disconnected"
                    disconnected = await wait_for_status("disconnected")
                    assert next(cap["health"] for cap in disconnected["capabilities"] if cap["name"] == TELEMETRY) == "unavailable"
                    assert await read_device(CAPABILITY) == {"bridge_status": "disconnected"}
                finally:
                    worker.cancel()
                    with suppress(asyncio.CancelledError):
                        await worker
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, 5)

    with socket.create_server(("127.0.0.1", 0)) as listener:
        asyncio.run(exercise(listener))
