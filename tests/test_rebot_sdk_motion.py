import asyncio
from contextlib import suppress
import os
from pathlib import Path
import socket
from threading import Event
from types import SimpleNamespace

import httpx
import httpx2
import numpy as np
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from physical_os.app import create_app
from physical_os.storage import Settings, init_config

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("failure", [None, "lost_feedback", "empty_gripper"])
def test_one_sdk_session_holds_all_axes_and_restores_the_gripper(monkeypatch, failure):
    monkeypatch.syspath_prepend(str(ROOT))
    from adapters.seeed_arm import sdk_worker as worker

    events = []
    now = [0.0]
    monkeypatch.setattr(worker, "monotonic", lambda: now[0])
    monkeypatch.setattr(worker, "sleep", lambda duration: now.__setitem__(0, now[0] + duration))

    class Motor:
        def __init__(self, joint):
            self.joint = joint
            self.enabled = False
            self.pos = 0.0
            self.torque = 0.0
            self.registers = {9: 0 if joint == 7 else 2000, 10: 2}

        def enable(self):
            events.append(("enable", self.joint))
            self.enabled = True

        def disable(self):
            events.append(("disable", self.joint))
            self.enabled = False

        def damiao_get_param_u32(self, register, timeout):
            return self.registers[register]

        def damiao_get_param_f32(self, register, timeout):
            return 0.8

        def damiao_write_param_u32(self, register, value):
            assert not self.enabled
            self.registers[register] = value

        def send_force_pos(self, target, speed, current):
            assert current == 0.10
            self.pos = min(target, 0.035) if failure != "empty_gripper" else target
            self.torque = 0.3 if self.pos < target else 0.0

    motors = {joint: Motor(joint) for joint in range(1, 8)}

    def feedback(selected, timeout=0.2):
        return {joint: SimpleNamespace(pos=motor.pos, vel=0.0, torq=motor.torque, status_code=int(motor.enabled))
                for joint, motor in selected.items()
                if not (failure == "lost_feedback" and joint == 4 and now[0] >= 0.04 and motor.enabled)}

    def send_joints(q, vlim):
        assert len(q) == len(vlim) == 6
        events.append(("send", tuple(q)))
        for joint, target in enumerate(q, 1):
            motors[joint].pos = target

    monkeypatch.setattr(worker, "read_feedback", feedback)
    arm = SimpleNamespace(groups={"arm": SimpleNamespace(send_pos_vel=send_joints)})
    profile = {"speed_rad_s": 0.15, "arm_effort_nm": [1] * 6,
               "gripper": {"open_rad": 0.0, "close_rad": 0.1, "contact_nm": 0.2}}
    plan = [("approach", np.full((3, 6), 0.01)), ("open", None), ("close", None),
            ("lift", np.full((3, 6), 0.02)), ("open", None), ("home", np.zeros((3, 6)))]
    if failure:
        with pytest.raises(OSError, match="stale feedback" if failure == "lost_feedback" else "without confirming a grasp"):
            worker.run(plan, arm, motors, feedback(motors), profile, 15, require_object=True)
    else:
        result = worker.run(plan, arm, motors, feedback(motors), profile, 15, require_object=True)
        assert result["stages"] == [name for name, _ in plan]
        assert result["joints_rad"] == [0] * 6
        assert result["gripper_rad"] == pytest.approx(0, abs=0.015)
    assert [joint for event, joint in events if event == "enable"] == list(range(1, 8))
    assert events[-7:] == [("disable", joint) for joint in range(1, 8)]
    assert motors[7].registers == {9: 0, 10: 2}


def test_registered_sdk_pick_runs_as_one_mcp_operation(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from adapters.seeed_arm import discovered
    from adapters.seeed_arm.sdk_motion import CONTRACTS, PICK, SDKMotion, STOP

    class SimulatedSDK(SDKMotion):
        def __init__(self):
            self.calls = []
            self.interrupted = Event()

        def contract(self):
            return {name: CONTRACTS[name] for name in (PICK, STOP)}

        def available(self):
            return {PICK, STOP}

        def prepare(self):
            self.interrupted.clear()

        def stop(self):
            self.interrupted.set()

        def run(self, capability, values, budget_s):
            self.calls.append((capability, values, budget_s))
            if values["target_id"] == "interrupt":
                if not self.interrupted.wait(2):
                    raise RuntimeError("MCP stop was never delivered")
                raise OSError("Interrupted during simulated pick")
            return {"joints_rad": [0] * 6, "gripper_rad": 0, "stages": ["approach", "close", "lift", "open", "home"]}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PHYSICAL_OS_POLL_MS", "30")
    monkeypatch.setenv("PHYSICAL_OS_HEARTBEAT_MS", "50")
    init_config()
    settings = Settings.load("simulation")
    device_id, token = "sim-rebot-sdk", "sim-rebot-sdk-token"
    settings.devices[device_id] = {"token": token, "simulated": True, "virtual": False,
                                   "capabilities": [discovered.STATE, PICK, STOP]}
    sdk = SimulatedSDK()
    arguments = {"target_id": "test-part", "position_m": [0.2, 0.0, 0.02]}

    async def exercise(listener):
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(create_app(settings), log_level="warning", proxy_headers=False))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(8):
                while not server.started:
                    await asyncio.sleep(0.01)
                async with (
                    httpx.AsyncClient(base_url=url, headers={"Authorization": f"Bearer {token}"}, trust_env=False) as device,
                    httpx2.AsyncClient(headers={"Authorization": f"Bearer {settings.mcp_token}"}, trust_env=False) as mcp_client,
                    streamable_http_client(url + "/mcp", http_client=mcp_client) as streams,
                    ClientSession(*streams) as session,
                ):
                    await session.initialize()
                    await session.list_tools()
                    adapter = asyncio.create_task(discovered.run(device, lambda view: {}, "follower", device_id,
                                                                 "Simulated reBot", simulated=True, actuator=sdk))
                    try:
                        async def call(tool, values):
                            result = await session.call_tool(tool, values)
                            assert not result.is_error, result.structured_content
                            return result.structured_content

                        while True:
                            providers = (await call("physical_list", {"capability": PICK}))["devices"]
                            if providers and any(c["name"] == PICK and c["health"] == "ready"
                                                 for c in providers[0]["capabilities"]):
                                break
                            await asyncio.sleep(0.02)
                        mission = await call("physical_execute", {"action": "mission.create", "idempotency_key": "mission",
                            "mode": "simulation", "template_id": "document_three_views", "fixture_id": "three_faces_v1",
                            "goal_text": "Test an atomic reBot pick"})
                        operation = await call("physical_execute", {"action": "capability.invoke", "idempotency_key": "pick",
                            "mission_id": mission["mission_id"], "device_id": device_id,
                            "connection_epoch": providers[0]["connection_epoch"], "capability": PICK, "arguments": arguments})
                        while True:
                            status = (await call("physical_status", {"operation_id": operation["operation_id"],
                                                                      "wait_ms": 100}))["snapshot"]
                            if status["state"] not in {"accepted", "running"}:
                                break
                        assert status["state"] == "succeeded", status
                        assert status["result"]["simulated"]
                        assert status["result"]["result"]["stages"][-1] == "home"
                        assert len(sdk.calls) == 1
                        assert sdk.calls[0][:2] == (PICK, arguments)
                        delivery = {"action": "capability.invoke", "mission_id": mission["mission_id"], "device_id": device_id,
                                    "connection_epoch": providers[0]["connection_epoch"]}
                        moving = await call("physical_execute", {**delivery, "idempotency_key": "pick-to-stop",
                            "capability": PICK, "arguments": {**arguments, "target_id": "interrupt"}})
                        while len(sdk.calls) < 2:
                            await asyncio.sleep(0.01)
                        stop = await call("physical_execute", {**delivery, "idempotency_key": "stop",
                            "capability": STOP, "arguments": {}})
                        while True:
                            stopped = (await call("physical_status", {"operation_id": stop["operation_id"],
                                                                       "wait_ms": 100}))["snapshot"]
                            if stopped["state"] not in {"accepted", "running"}:
                                break
                        assert stopped["result"]["result"] == {"interrupt_requested": True}
                        while True:
                            interrupted = (await call("physical_status", {"operation_id": moving["operation_id"],
                                                                           "wait_ms": 100}))["snapshot"]
                            if interrupted["state"] not in {"accepted", "running"}:
                                break
                        assert interrupted["state"] == "failed"
                        assert sdk.interrupted.is_set()
                    finally:
                        adapter.cancel()
                        with suppress(asyncio.CancelledError):
                            await adapter
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, 5)

    with socket.create_server(("127.0.0.1", 0)) as listener:
        asyncio.run(exercise(listener))


def test_official_dm_model_and_all_actions_over_mcp(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from adapters.seeed_arm.rehearsal import simulate

    sdk, python = os.environ.get("REBOT_SDK_ROOT"), os.environ.get("REBOT_SDK_PYTHON")
    if not (sdk and python):
        pytest.skip("Set REBOT_SDK_ROOT and REBOT_SDK_PYTHON to run the official DM model")
    asyncio.run(simulate(sdk, python))
