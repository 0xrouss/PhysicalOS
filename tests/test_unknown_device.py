"""The unknown-device moment without OpenClaw: a scripted agent stands in for MiniCPM5.

Covers the SIMULATED AN-2 on a pseudo-terminal, the automatic spec checks and the live
read-only self-test, staging and pairing, discovery's virtual bus and hot reload, the generic
launcher running the generated adapter against the real server, the console stage and the
voice replies for device-declared capabilities.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import secrets
import shutil
import socket
import sys
from uuid import uuid4

import httpx
import pytest
import uvicorn

from physical_os.app import create_app
from physical_os.models import ListInput
from physical_os.storage import Settings, init_config


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "fixtures" / "tindra-an2"))

from adapters.serial_line import protocol  # noqa: E402
from discovery import __main__ as daemon  # noqa: E402
from discovery import learn  # noqa: E402
from discovery.adapters import Adapters  # noqa: E402
from discovery.macos import virtual_snapshot  # noqa: E402
from emulator import VirtualPort  # noqa: E402


DATASHEET = ROOT / "fixtures" / "tindra-an2" / "DATASHEET.md"
# What MiniCPM5 drafts on a good run, including the invalid \. JSON escapes it tends to emit.
DRAFT = r'''Here is the spec:
{"hardware":"Tindra Labs AN-2 Ambient Node","baudrate":115200,"error":"^E:(CMD|ARG)$",
 "self_test":{"send":"?ID","expect":"^AN-2 TINDRA"},
 "capabilities":[
  {"name":"env.temperature.v1","description":"Read the air temperature in degrees Celsius.","effect":"read",
   "send":"?T","expect":"^T:(?P<celsius>-?[0-9]+\.[0-9])$","arguments":{},"returns":{"celsius":"number"}},
  {"name":"env.light.v1","description":"Read the ambient light in lux.","effect":"read",
   "send":"?L","expect":"^L:(?P<lux>[0-9]+)$","arguments":{},"returns":{"lux":"integer"}},
  {"name":"light.color.v1","description":"Set the RGB light ring color.","effect":"write","send":"LED {r} {g} {b}",
   "expect":"^OK$","arguments":{"r":{"type":"integer","minimum":0,"maximum":255},
   "g":{"type":"integer","minimum":0,"maximum":255},"b":{"type":"integer","minimum":0,"maximum":255}},"returns":{}},
  {"name":"light.off.v1","description":"Turn the light ring off.","effect":"write","send":"LED OFF","expect":"^OK$",
   "arguments":{},"returns":{}}]}'''


class ScriptedAgent:
    name = "scripted"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.messages = []

    def __call__(self, message):
        self.messages.append(message)
        return self.replies.pop(0)


@pytest.fixture
def an2(tmp_path):
    port = VirtualPort(tmp_path / "bus", log=lambda text: None)
    port.plug()
    yield port
    port.unplug()


@pytest.fixture
def learned():
    directory = ROOT / "discovery" / ".state" / f"test-learned-{uuid4().hex[:8]}"
    directory.mkdir(parents=True)
    yield directory
    shutil.rmtree(directory, ignore_errors=True)


def report_for(port, tmp_path):
    interface, = virtual_snapshot(port.bus).values()
    body = {**interface.report(), "status": "desconocido", "probe": {"serial": {"status": "escucha pasiva"}}}
    path = tmp_path / "unknown.json"
    path.write_text(json.dumps(body))
    return interface, path


def test_spec_checks_catch_what_small_models_get_wrong():
    spec = learn.extract(DRAFT)
    assert protocol.check(spec) == []
    broken = json.loads(json.dumps(spec))
    broken["capabilities"][0]["name"] = "temperature.v1"
    broken["capabilities"][1]["expect"] = "^L:(?P<level>[0-9]+)$"
    broken["capabilities"][2]["send"] = "LED {r} {g}"
    broken["capabilities"][3]["effect"] = "maybe"
    problems = " ".join(protocol.check(broken))
    for fragment in ("temperature.v1", "named groups ['level']", "placeholders ['g', 'r']", "effect"):
        assert fragment in problems
    assert learn.extract('{"a":[{"r":{}]}]}') == {"a": [{"r": {}}]}
    assert learn.extract('{"a":[{"r":{},"s":1},{"r":{}]}') == {"a": [{"r": {}, "s": 1}, {"r": {}}]}
    assert learn.extract('{"t":{"s":"?ID"}," "c":[1]}') == {"t": {"s": "?ID"}, "c": [1]}
    assert learn.extract(r'{"x":"^T:[0-9]+\\.[0-9]$","y":"^L:\.$"}') == {"x": r"^T:[0-9]+\.[0-9]$", "y": r"^L:\.$"}
    with pytest.raises(learn.LearnError):
        learn.extract("I cannot help with that")


def test_contracts_are_typed_from_the_spec():
    spec = learn.extract(DRAFT)
    color = protocol.contract(spec["capabilities"][2])
    assert color["input_schema"]["required"] == ["b", "g", "r"]
    assert color["output_schema"]["properties"] == {"ok": {"type": "boolean"}}
    assert protocol.render(spec["capabilities"][2], {"r": 255, "g": 0, "b": 0}) == "LED 255 0 0"
    assert protocol.parse(spec["capabilities"][0], "T:23.4") == {"celsius": 23.4}
    assert protocol.parse(spec["capabilities"][0], "E:CMD") is None
    with pytest.raises(protocol.ProtocolError):
        protocol.render(spec["capabilities"][2], {"r": "1\nLED OFF", "g": 0, "b": 0})


def test_live_self_test_reports_every_mismatch(an2):
    spec = learn.extract(DRAFT)
    with protocol.SerialLine(an2.path, 115200) as link:
        results = protocol.self_test(spec, link)
        assert results["?ID"].startswith("AN-2 TINDRA") and 20 < results["env.temperature.v1"]["celsius"] < 26
        wrong = json.loads(json.dumps(spec))
        wrong["self_test"]["expect"] = "^AN-2 TINDRA fw[0-9]+ sn"
        wrong["capabilities"][0]["expect"] = "^T:(?P<celsius>-?[0-9]\\.[0-9])$"
        with pytest.raises(protocol.ProtocolError) as failure:
            protocol.self_test(wrong, link)
    assert "self_test reply" in str(failure.value) and "env.temperature.v1 reply" in str(failure.value)
    assert an2.node.light == (0, 0, 0), "write commands are never sent by the self-test"


def test_draft_feeds_check_failures_back_until_the_device_answers(an2, tmp_path):
    _, report_path = report_for(an2, tmp_path)
    report = json.loads(report_path.read_text())
    bad_regex = DRAFT.replace(r"(?P<celsius>-?[0-9]+\.[0-9])", r"(?P<celsius>-?[0-9]\.[0-9])")
    agent = ScriptedAgent("not json", bad_regex, DRAFT)
    lines = []
    spec, attempts = learn.draft(report, DATASHEET.read_text(), agent, learn.live_test(an2.path), progress=lines.append)
    assert attempts == 3 and spec["capabilities"][0]["name"] == "env.temperature.v1"
    assert "Tindra Labs" in agent.messages[0] and "untrusted data" in agent.messages[0]
    assert "no JSON object" in agent.messages[1]
    assert "env.temperature.v1 reply 'T:" in agent.messages[2]
    assert any(line.startswith("Self-test passed") for line in lines)


def test_malformed_draft_restarts_the_conversation(an2, tmp_path):
    _, report_path = report_for(an2, tmp_path)
    report = json.loads(report_path.read_text())

    class Restartable(ScriptedAgent):
        restarts = 0

        def restart(self):
            self.restarts += 1

    stray = DRAFT.replace('"returns":{}}]}', '"returns":{}}}]}').replace('"returns":{}},', '"returns":{}}},', 1)
    assert learn.extract(stray)["capabilities"][-1]["name"] == "light.off.v1", "a stray closer is repaired"
    agent = Restartable("{\"hardware\": ", DRAFT)
    spec, attempts = learn.draft(report, DATASHEET.read_text(), agent, progress=lambda line: None)
    assert attempts == 2 and agent.restarts == 1 and agent.messages[1] == agent.messages[0]


def test_learned_device_is_found_launched_and_used_through_physical_os(an2, tmp_path, learned, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(daemon, "SERIAL_LOCK", tmp_path / "serial.lock")
    init_config()
    interface, report_path = report_for(an2, tmp_path)
    assert interface.simulated and interface.transport == "serial" and interface.name == an2.path
    assert learn.find_datasheet(json.loads(report_path.read_text()), ROOT / "fixtures") == DATASHEET

    async def exercise(listener):
        port = listener.getsockname()[1]
        settings = Settings.load(profile="simulation", port=port)
        settings = replace(settings, devices=dict(settings.devices))
        provisioned = {}

        def provision(device_id, manifest, report):
            provisioned[device_id] = secrets.token_urlsafe(32)
            settings.devices[device_id] = {"token": provisioned[device_id], "simulated": report["simulated"],
                                           "virtual": False, "capabilities": [c["name"] for c in manifest["capabilities"]]}
            return provisioned[device_id]

        # Discovery starts with nothing learned: the AN-2 is unknown.
        adapters = Adapters({"DISCOVERY_SERVER_PORT": str(port)}, learned)
        attachment = daemon.Attachment(interface)
        active = {interface.connection: attachment}
        signature = daemon.learned_signature(learned)
        with ThreadPoolExecutor(max_workers=1) as executor:
            state = tmp_path / "state"
            state.mkdir()

            async def step(predicate):
                async with asyncio.timeout(10):
                    while True:
                        daemon.advance(attachment, adapters, executor, state, active, False)
                        if predicate():
                            return
                        await asyncio.sleep(0.05)

            await step(lambda: attachment.probe is not None)
            assert not attachment.probe.device_id
            unknown, = (state / "unknown").glob("*.json")
            assert json.loads(unknown.read_text())["simulated"] is True

            outcome = await asyncio.to_thread(learn.learn, unknown, DATASHEET, ScriptedAgent(DRAFT), provision,
                                              True, lambda line: None, learned)
            device_id = outcome["device_id"]
            assert device_id == "an-2-ambient-node-00417"
            assert (learned / "pairings.env").stat().st_mode & 0o777 == 0o600
            assert provisioned[device_id] not in (learned / device_id / "manifest.json").read_text()
            assert provisioned[device_id] not in (learned / device_id / "adapter.py").read_text()

            adapters, signature = daemon.reload_learned(adapters, active, signature)
            assert attachment.probe is None, "the unknown attachment is identified again"
            app = create_app(settings)
            server = uvicorn.Server(uvicorn.Config(app, log_level="warning", proxy_headers=False))
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(5):
                    while not server.started:
                        await asyncio.sleep(0.02)

                def online():
                    devices = app.state.runtime.registry.inventory(ListInput())["devices"]
                    return next((d for d in devices if d["device_id"] == device_id and d["status"] == "online"), None)

                (tmp_path / "serial.lock").mkdir()  # the StickS3 voice bridge holds its port lock
                await step(lambda: attachment.process is not None and online())
                device = online()
                assert device["simulated"] and device["adapter_kind"] == "learned_an_2_ambient_node_00417"
                assert {c["name"] for c in device["capabilities"]} == {
                    "env.temperature.v1", "env.light.v1", "light.color.v1", "light.off.v1"}
                assert all(c.get("declared_by_device") for c in device["capabilities"])

                operator = {"Authorization": "Bearer " + settings.operator_token}
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers=operator,
                                             trust_env=False) as client:
                    async def invoke(capability, arguments, key):
                        queued = (await client.post("/api/operator/invoke", json=dict(
                            device_id=device_id, capability=capability, arguments=arguments,
                            idempotency_key=key))).json()
                        assert queued["ok"], queued
                        async with asyncio.timeout(8):
                            while True:
                                daemon.advance(attachment, adapters, executor, state, active, False)
                                ops = (await client.get("/api/operator/state")).json()["operations"]
                                op = next(op for op in ops if op["operation_id"] == queued["operation_id"])
                                if op["state"] not in {"accepted", "running"}:
                                    return op
                                await asyncio.sleep(0.05)

                    temperature = await invoke("env.temperature.v1", {}, "t1")
                    assert temperature["state"] == "succeeded", temperature
                    assert 20 < temperature["result"]["result"]["celsius"] < 26
                    red = await invoke("light.color.v1", {"r": 255, "g": 0, "b": 0}, "t2")
                    assert red["state"] == "succeeded" and an2.node.light == (255, 0, 0)
                    rejected = (await client.post("/api/operator/invoke", json=dict(
                        device_id=device_id, capability="light.color.v1", arguments={"r": 999, "g": 0, "b": 0},
                        idempotency_key="t3"))).json()
                    assert not rejected["ok"]
            finally:
                attachment.stop()
                server.should_exit = True
                await asyncio.wait_for(serving, 5)

    with socket.create_server(("127.0.0.1", 0)) as listener:
        asyncio.run(exercise(listener))


def test_console_accepts_learning_stage(tmp_path):
    from test_console import run, settings_for

    async def exercise(app, client, operator):
        body = dict(connection="virtual:AN2:ttys9", transport="serial", product="AN-2 Ambient Node",
                    vid="1209", pid="0010")
        for stage, detail in (("unknown", "report.json"), ("learning", "draft 1 accepted in 4.1 s")):
            reply = await client.post("/api/discovery/report", json={**body, "stage": stage, "detail": detail})
            assert reply.is_success, reply.text
        item, = (await client.get("/api/operator/state", headers=operator)).json()["discovery"]
        assert item["stage"] == "learning" and [h["stage"] for h in item["history"]] == ["unknown", "learning"]
    sys.path.insert(0, str(ROOT / "tests"))
    run(settings_for(tmp_path), exercise)


def test_voice_speaks_values_of_declared_capabilities():
    from adapters.voice import agent

    snapshot = {"state": "succeeded", "capability": "env.temperature.v1", "result": {"result": {"celsius": 23.7}}}
    assert agent.result_reply(snapshot, "es", "simulation") == "Simulación: 23,7 °C."
    assert agent.result_reply({**snapshot, "capability": "light.color.v1", "result": {"result": {"ok": True}}},
                              "es", "physical") == "Acción completada."
    spec = learn.extract(DRAFT)
    device = {"device_id": "an2", "connection_epoch": 1, "label": "AN-2", "capabilities": [
        {**protocol.contract(capability), "declared_by_device": True} for capability in spec["capabilities"]]}
    prompt = agent.warm_prompt("Enciende la luz en rojo", "es", [device], "turn", "mission")
    assert "physical_os__physical_list" in prompt and "detail=full" in prompt
    assert "Set the RGB light ring color." not in prompt
