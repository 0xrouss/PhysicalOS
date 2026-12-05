import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from physical_os.app import create_app
from physical_os.storage import Settings, init_config


def test_voice_events_use_operator_auth_and_preserve_the_turn_cursor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    init_config()
    settings = Settings.load()
    path = "/api/operator/voice-events"
    event = {"turn_id": str(uuid4()), "type": "voice.transcription", "language": "es",
             "text": "¿Qué ves?", "details": {"source": "audio"}}
    operator = {"Authorization": f"Bearer {settings.operator_token}"}
    mcp = {"Authorization": f"Bearer {settings.mcp_token}"}
    with TestClient(create_app(settings), client=("127.0.0.1", 12345)) as client:
        assert client.get(path).status_code == 401
        assert client.post(path, json=event, headers=mcp).status_code == 401
        assert client.post(path, json={**event, "type": "operation.succeeded"}, headers=operator).status_code == 422
        saved = client.post(path, json=event, headers=operator)
        assert saved.status_code == 201
        cursor = saved.json()["event_id"]
        page = client.get(path, headers=operator).json()
        assert page["next_event_id"] == cursor
        assert page["has_more"] is False
        observed, = page["events"]
        assert {key: observed[key] for key in event} == event
        assert observed["event_id"] == cursor
        assert client.get(path, headers=operator, params={"after_event_id": cursor}).json() == {
            "events": [], "next_event_id": cursor, "has_more": False, "bridge_online": False,
        }


def test_openclaw_inventory_requires_a_successful_mcp_read(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import agent
    from adapters.voice.__main__ import Bridge

    args = SimpleNamespace(profile="simulation", agent="openclaw", openclaw_agent="main", openclaw_local=True)
    bridge = Bridge(args, None, None)
    turn_id = str(uuid4())
    events = []
    tool_names = []

    async def openclaw(text, language, mission_id, received_turn, agent_name, profile, local):
        assert (text, language, mission_id) == ("¿Qué hardware tengo?", "es", None)
        assert (received_turn, agent_name, profile, local) == (turn_id, "main", "simulation", True)
        return "Tienes una cámara.", tool_names

    async def publish(stage, text, **details):
        events.append((stage, text, details))

    monkeypatch.setattr(agent, "openclaw", openclaw)
    with pytest.raises(agent.NoAction, match="live inventory read"):
        asyncio.run(bridge.decide("¿Qué hardware tengo?", "es", turn_id, publish))
    assert not events

    # Without that read, the bridge answers from the live inventory instead.
    async def inventory():
        return [{"label": "SIMULATED pinecone-01", "capabilities": [{"name": "vision.capture.v1", "health": "ready"}]}]

    monkeypatch.setattr(bridge, "inventory", inventory)
    assert asyncio.run(bridge.choose("¿Qué hardware tengo?", "es", turn_id, publish)) == "pinecone-01 puede hacer fotos."
    assert events[-1] == ("decision", "physical_list", {"backend": "inventory"})
    events.clear()
    tool_names.append("physical_os__physical_list")
    assert asyncio.run(bridge.choose("¿Qué hardware tengo?", "es", turn_id, publish)) == "Tienes una cámara."
    assert events == [("decision", "physical_list", {"backend": "openclaw"})]


def test_warm_openclaw_streams_only_the_current_turn(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice.openclaw_acp import WarmOpenClaw

    class Stdin:
        def __init__(self):
            self.methods = []

        def write(self, line):
            self.methods.append(json.loads(line)["method"])

        async def drain(self):
            pass

    async def exercise():
        reader = asyncio.StreamReader()
        writer = Stdin()
        client = WarmOpenClaw(SimpleNamespace(stdin=writer, stdout=reader))

        def update(session, **event):
            return {"method": "session/update", "params": {"sessionId": session, "update": event}}

        packets = [
            {"id": 1, "result": {"sessionId": "current"}},
            update("old", sessionUpdate="agent_message_chunk", content={"type": "text", "text": "stale"}),
            update("current", sessionUpdate="tool_call", toolCallId="op", title="physical_os__physical_execute: input"),
            update("current", sessionUpdate="agent_message_chunk", content={"type": "text", "text": "Foto "}),
            update("current", sessionUpdate="agent_message_chunk", content={"type": "text", "text": "lista."}),
            {"id": 2, "result": {"stopReason": "end_turn"}},
            {"id": 3, "result": {}},
        ]
        reader.feed_data(b"".join((json.dumps(packet) + "\n").encode() for packet in packets))
        snippets, metrics = [], {}
        assert await client.turn("Haz una foto", metrics, snippets.append) == "Foto lista."
        assert snippets == ["Foto ", "Foto lista."]
        assert writer.methods == ["session/new", "session/prompt", "session/close"]
        assert metrics["tool_calls"] == 1
        assert metrics["tool_names"] == ["physical_os__physical_execute"]

    asyncio.run(exercise())


def test_openclaw_failures_fall_back_to_the_local_agent(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import agent
    from adapters.voice.__main__ import Bridge

    monkeypatch.delenv("VOICE_LLM_BASE_URL", raising=False)
    args = SimpleNamespace(profile="simulation", agent="openclaw", openclaw_agent="main", openclaw_local=True,
                           fallback="auto", openclaw_timeout=None)
    bridge = Bridge(args, None, None)
    calls = []
    failure = [agent.ToolError("[OpenClaw interruption] provider unavailable")]
    reachable = [True]

    async def decide(text, language, turn_id, publish, metrics=None, on_text=None, on_confirmed=None,
                     backend=None, key=None):
        calls.append((backend, key))
        if backend is None and failure:
            raise failure[0]
        return "Simulación: Foto capturada."

    async def model_reachable():
        return reachable[0]

    monkeypatch.setattr(bridge, "decide", decide)
    monkeypatch.setattr(agent, "model_reachable", model_reachable)
    monkeypatch.setattr(agent, "model_failed", lambda: None)
    metrics = {}
    reply = asyncio.run(bridge.choose("Haz una foto", "es", "t1", None, metrics))
    assert reply == "Modo local. Simulación: Foto capturada."
    assert calls == [(None, None), ("offline", "voice:t1:fallback")]
    assert metrics["fallback"] == "ToolError"

    # A refusal from PhysicalOS (MISSION_BUSY, stale epoch) is not a model outage.
    calls.clear()
    failure[0] = agent.PhysicalError("MISSION_BUSY")
    with pytest.raises(agent.PhysicalError):
        asyncio.run(bridge.choose("Haz una foto", "es", "t2", None, {}))
    assert calls == [(None, None)]

    # Without the model provider the turn skips OpenClaw instead of waiting for a timeout.
    calls.clear()
    reachable[0] = False
    assert asyncio.run(bridge.choose("Haz una foto", "es", "t3", None, {})).startswith("Modo local.")
    assert calls == [("offline", "voice:t3:fallback")]

    args.fallback = "none"
    reachable[0] = True
    failure[0] = agent.ToolError("down")
    with pytest.raises(agent.ToolError):
        asyncio.run(bridge.choose("Haz una foto", "es", "t4", None, {}))


def test_spoken_inventory_skips_technical_capability_names(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import agent

    devices = [{"label": "SIMULATED reBot Arm", "capabilities": [
        {"name": "arm.gripper.v1", "health": "ready"}, {"name": "arm.pick.v1", "health": "ready"},
    ]}]
    assert agent.inventory_reply(devices, "es") == "reBot Arm puede accionar la pinza."


def test_voice_closes_only_its_own_unfinished_mission(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import agent
    from adapters.voice.__main__ import Bridge

    calls = []
    open_goal = [agent.VOICE_GOAL + "Haz una foto"]

    async def call(name, **arguments):
        calls.append((name, arguments.get("action")))
        if name == "physical_status":
            return {"snapshot": {"goal_text": open_goal[0]}}
        if arguments.get("action") == "mission.create" and open_goal[0]:
            raise agent.PhysicalError("MISSION_BUSY", {"mission_id": "mission_old"})
        if arguments.get("action") == "mission.cancel":
            open_goal[0] = None
        return {"mission_id": "mission_new", "next_event_id": 0}

    bridge = Bridge(SimpleNamespace(profile="simulation", agent="offline"), None, None)
    monkeypatch.setattr(bridge, "call", call)
    assert asyncio.run(bridge.open_mission("voice:t", "simulation", "Abre la pinza"))["mission_id"] == "mission_new"
    assert calls == [("physical_execute", "mission.create"), ("physical_status", None),
                     ("physical_execute", "mission.cancel"), ("physical_execute", "mission.create")]

    calls.clear()
    open_goal[0] = "Document the object"
    with pytest.raises(agent.PhysicalError):
        asyncio.run(bridge.open_mission("voice:u", "simulation", "Abre la pinza"))
    assert ("physical_execute", "mission.cancel") not in calls


def test_bridge_reopens_the_mcp_session_after_a_server_restart(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import agent
    from adapters.voice.__main__ import Bridge

    class Link:
        def __init__(self):
            self.sessions = ["old", "new"]
            self.resets = []

        async def get(self):
            return self.sessions[0]

        def reset(self, session):
            self.resets.append(session)
            self.sessions.pop(0)

    used = []

    async def call(session, name, **arguments):
        used.append(session)
        if session == "old":
            raise RuntimeError("Session not found")
        if arguments.get("refuse"):
            raise agent.PhysicalError("MISSION_BUSY")
        return {"ok": True}

    monkeypatch.setattr(agent, "call", call)
    link = Link()
    bridge = Bridge(SimpleNamespace(), None, None, link=link)
    assert asyncio.run(bridge.call("physical_list")) == {"ok": True}
    assert used == ["old", "new"] and link.resets == ["old"]
    # A PhysicalOS refusal is an answer, not a broken session.
    with pytest.raises(agent.PhysicalError):
        asyncio.run(bridge.call("physical_execute", refuse=True))
    assert link.resets == ["old"]


def test_voice_reaches_declared_arm_functions_and_stops_without_a_model(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import agent

    names = ["arm.stop.v1", "arm.gripper.v1", "arm.home.v1", "arm.tool_state.v1", "arm.nudge.v1",
             "arm.wrist_rotate.v1", "arm.record.v1", "vision.capture.v1"]
    arm = {"device_id": "rebot-arm-01", "connection_epoch": 3, "capabilities": [
        {"name": name, "health": "ready", "declared_by_device": True, "input_schema": {"type": "object"}}
        for name in names]}
    choice = lambda text: (agent.offline_choice(text, [arm]) or {}).get("capability")
    assert agent.is_stop("¡Para el brazo!") and agent.is_stop("Stop.")
    assert not agent.is_stop("Haz una foto para mí") and choice("Haz una foto para mí") == "vision.capture.v1"
    assert agent.offline_choice("Cierra la pinza", [arm])["arguments"] == {"action": "close"}
    assert choice("Vuelve a la posición inicial") == "arm.home.v1"
    assert agent.offline_choice("Sube el brazo", [arm])["arguments"] == {"direction": "up", "cm": 1}
    declared = {option["capability"] for option in agent.declared_options([arm])}
    assert "arm.wrist_rotate.v1" in declared and "arm.record.v1" not in declared
    prompt = agent.warm_prompt("Cierra la pinza", "es", [arm], "t", "mission_1")
    assert '"close the gripper (cierra la pinza)"' in prompt and "never answer NO_REPLY" in prompt
    assert '"arguments":{"action":"close"},"connection_epoch":3' in prompt


def test_a_clear_command_openclaw_left_undone_runs_the_catalog_call(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import agent
    from adapters.voice.__main__ import Bridge

    bridge = Bridge(SimpleNamespace(profile="simulation", agent="openclaw", fallback="auto", openclaw_timeout=None),
                    None, None)
    calls, failed = [], []
    arm = {"device_id": "arm", "connection_epoch": 1, "capabilities": [
        {"name": "arm.gripper.v1", "health": "ready", "input_schema": {"type": "object"}}]}

    async def decide(text, language, turn_id, publish, metrics=None, on_text=None, on_confirmed=None,
                     backend=None, key=None):
        calls.append((backend, key))
        if backend is None:
            raise agent.NoAction("NO_REPLY")
        return "Simulación: Acción de la pinza completada."

    async def inventory():
        return [arm]

    async def reachable():
        return True

    monkeypatch.setattr(bridge, "decide", decide)
    monkeypatch.setattr(bridge, "inventory", inventory)
    monkeypatch.setattr(agent, "model_reachable", reachable)
    monkeypatch.setattr(agent, "model_failed", lambda: failed.append(True))
    metrics = {}
    assert asyncio.run(bridge.choose("Cierra la pinza", "es", "t", None, metrics)).startswith("Simulación")
    assert calls == [(None, None), ("catalog", "voice:t:catalog")] and metrics["fallback"] == "openclaw_no_action"
    assert not failed  # the model answered; it is not treated as unavailable
    calls.clear()
    assert asyncio.run(bridge.choose("Cuéntame un chiste", "es", "u", None, {})).startswith("No pude confirmar")
    assert calls == [(None, None)]
