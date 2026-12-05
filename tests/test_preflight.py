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


def test_preflight_copies_the_voice_script_only_to_the_micropython_stick(tmp_path, monkeypatch):
    import hashlib

    lock = tmp_path / "lock"
    monkeypatch.setattr(preflight, "STICK_LOCK", lock)
    monkeypatch.setattr(preflight.glob, "glob", lambda pattern: ["/dev/cu.usbmodemA", "/dev/cu.usbmodemB"])
    expected = hashlib.sha256(preflight.STICK_SCRIPT.read_bytes()).hexdigest()
    flash = {"/dev/cu.usbmodemB": "old"}
    calls = []

    async def mpremote(port, *command, timeout=15):
        calls.append((port, command[0]))
        assert lock.is_dir()
        if port == "/dev/cu.usbmodemA":
            return 1, "could not enter raw repl"  # another serial device
        if command[0] == "exec":
            return 0, "MPY esp32"
        if command[0] == "sha256sum":
            return 0, flash[port]
        flash[port] = expected
        return 0, ""

    monkeypatch.setattr(preflight, "mpremote", mpremote)
    result, = asyncio.run(preflight.check_stick())
    assert result.level == "OK" and "copiado y verificado" in result.detail
    assert ("/dev/cu.usbmodemB", "cp") in calls and ("/dev/cu.usbmodemA", "cp") not in calls
    assert not lock.exists()
    result, = asyncio.run(preflight.check_stick())
    assert "actualizado" in result.detail and calls.count(("/dev/cu.usbmodemB", "cp")) == 1
    flash["/dev/cu.usbmodemB"] = "old"
    result, = asyncio.run(preflight.check_stick(copy=False))
    assert result.level == "FALLO"
    lock.mkdir()
    result, = asyncio.run(preflight.check_stick())
    assert "puente de voz" in result.detail


def test_preflight_does_not_fail_openclaw_while_the_gateway_owns_its_state(tmp_path, monkeypatch):
    config = tmp_path / "openclaw.json"
    config.write_text("{}")
    outputs = {"--version": (0, "OpenClaw 2026.12.2"), "doctor": (1, "Cannot admit mcp.doctor --probe ...: "
               "This operation requires exclusive offline state ownership.")}

    async def run(*command, timeout=10, env=None):
        return outputs["doctor" if "doctor" in command else "--version"]

    async def listeners(port):
        return {1: ("node", ["127.0.0.1:18793"])}

    monkeypatch.setattr(preflight, "run", run)
    monkeypatch.setattr(preflight, "listeners", listeners)
    monkeypatch.setattr(preflight.shutil, "which", lambda name: "/usr/local/bin/openclaw")
    env = {"OPENCLAW_CONFIG_PATH": str(config), "PHYSICAL_OS_MCP_TOKEN": "t", "PHYSICAL_OS_MCP_URL": "u"}
    levels = {r.area: r.level for r in asyncio.run(preflight.check_openclaw(env))}
    assert levels == {"OpenClaw": "OK", "OpenClaw MCP": "AVISO", "Gateway": "OK"}
