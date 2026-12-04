"""`physical-os preflight` reads the live server without moving hardware."""

import asyncio
from pathlib import Path
import socket

import uvicorn

from physical_os import preflight
from physical_os.app import create_app
from physical_os.storage import Settings, init_config


def test_preflight_reads_server_console_mcp_and_mission(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    init_config()
    settings = Settings.load(profile="simulation")

    async def exercise(listener):
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(create_app(settings), log_level="warning", proxy_headers=False))
        running = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            wrong = [("old", "bad-mcp", "bad-operator")]
            results, session = await preflight.check_server(base, wrong)
            assert session is None and results[-1].level == "FALLO"
            results, session = await preflight.check_server(base, wrong + [(".env", settings.mcp_token, settings.operator_token)])
            assert [r.level for r in results] == ["OK", "OK", "OK"] and session[0] == ".env"
            assert preflight.check_mission(session[3]).level == "OK"
            results, devices = await preflight.check_mcp(base, settings.mcp_token)
            assert results[0].level == "OK"
            report = preflight.check_devices(devices, "simulation")
            assert report[0].area == "Dispositivos" and "simulados online" in report[1].detail
            ports = await preflight.check_port(listener.getsockname()[1])
            assert ports.level == "OK", ports
        finally:
            server.should_exit = True
            await asyncio.wait_for(running, 8)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        asyncio.run(exercise(listener))


def test_preflight_flags_an_open_mission_and_a_stopped_arm():
    mission = preflight.check_mission({"mission": {"mission_id": "mission_1", "status": "active", "goal_text": "Foto"}})
    assert mission.level == "AVISO" and "MISSION_BUSY" in mission.detail
    arm = {"device_id": "arm", "status": "online", "simulated": True, "capabilities": [
        {"name": "arm.nudge.v1", "health": "unavailable"}, {"name": "vision.capture.v1", "health": "ready"}]}
    levels = {(r.area, r.level) for r in preflight.check_devices([arm], "simulation")}
    assert ("Brazo", "AVISO") in levels and ("Cámara", "FALLO") not in levels
