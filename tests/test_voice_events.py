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

    async def openclaw(text, language, mission_id, received_turn, agent_name, profile, local, history=""):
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
    assert asyncio.run(bridge.choose("¿Qué hardware tengo?", "es", turn_id, publish)) == "La cámara puede hacer fotos."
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
            update("current", sessionUpdate="tool_call_update", toolCallId="op", status="completed"),
            update("current", sessionUpdate="tool_call", toolCallId="list", title="physical_os__physical_list"),
            update("current", sessionUpdate="tool_call_update", toolCallId="list", status="failed"),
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
        assert metrics["tool_calls"] == 2
        assert metrics["tool_names"] == ["physical_os__physical_execute", "physical_os__physical_list"]
        assert metrics["successful_tool_names"] == ["physical_os__physical_execute"]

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
    reply = asyncio.run(bridge.choose("Haz una foto ahora", "es", "t1", None, metrics))
    assert reply == "Modo local. Simulación: Foto capturada."
    assert calls == [(None, None), ("offline", "voice:t1:fallback")]
    assert metrics["fallback"] == "ToolError"

    # A refusal from PhysicalOS (MISSION_BUSY, stale epoch) is not a model outage.
    calls.clear()
    failure[0] = agent.PhysicalError("MISSION_BUSY")
    with pytest.raises(agent.PhysicalError):
        asyncio.run(bridge.choose("Haz una foto ahora", "es", "t2", None, {}))
    assert calls == [(None, None)]

    # Without the model provider the turn skips OpenClaw instead of waiting for a timeout.
    calls.clear()
    reachable[0] = False
    assert asyncio.run(bridge.choose("Haz una foto ahora", "es", "t3", None, {})).startswith("Modo local.")
    assert calls == [("offline", "voice:t3:fallback")]

    args.fallback = "none"
    reachable[0] = True
    failure[0] = agent.ToolError("down")
    with pytest.raises(agent.ToolError):
        asyncio.run(bridge.choose("Haz una foto ahora", "es", "t4", None, {}))


def test_provider_probe_respects_openclaw_primary_and_fallbacks(monkeypatch, tmp_path):
    from adapters.voice import agent

    path = tmp_path / "openclaw.json"
    monkeypatch.setenv("OPENCLAW_CONFIG_PATH", str(path))
    config = {"agents": {"defaults": {"model": "modelbest/MiniCPM5"}},
              "models": {"providers": {"modelbest": {"baseUrl": "https://example.org:8443/v1"}}}}
    path.write_text(json.dumps(config))
    assert agent.provider_endpoint() == ("example.org", 8443)
    config["agents"]["defaults"]["model"] = {"primary": "openai/gpt-6-luna", "fallbacks": ["modelbest/MiniCPM5"]}
    path.write_text(json.dumps(config))
    assert agent.provider_endpoint() is None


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


def test_voice_stop_watching_handles_whisper_variant_without_a_model(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice.__main__ import Bridge

    calls = []
    bridge = Bridge(SimpleNamespace(profile="simulation", agent="openclaw"), None, None)

    async def call(name, **arguments):
        calls.append((name, arguments["action"]))
        return {"cancelled": 1}

    async def publish(*args, **kwargs):
        pass

    monkeypatch.setattr(bridge, "call", call)
    result = asyncio.run(bridge.choose("para debisilar", "es", "t", publish))
    assert result == "He parado la vigilancia."
    assert calls == [("physical_when", "cancel")]


def test_live_request_selects_preview_and_stop_only_closes_the_console(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import agent
    from adapters.voice.__main__ import Bridge

    camera = {"device_id": "pinecone-01", "connection_epoch": 1, "capabilities": [
        {"name": "vision.capture.v1", "health": "ready"}, {"name": agent.PREVIEW, "health": "ready"},
    ]}
    for transcript in ("Enséñame la cámara en directo", "Enséñame lo que ve", "Live"):
        choice = agent.offline_choice(transcript, [camera])
        assert choice == {"device_id": "pinecone-01", "capability": agent.PREVIEW, "arguments": {}}
        assert '"capability":"vision.preview.v1"' in agent.warm_prompt(transcript, "es", [camera], "t", "m")

    published = []
    bridge = Bridge(SimpleNamespace(profile="simulation", agent="openclaw"), None, None)

    async def publish(stage, text, **details):
        published.append((stage, text, details))

    reply = asyncio.run(bridge.choose("Para el directo", "es", "t", publish))
    assert reply == "He cerrado la vista en directo."
    assert published == [("decision", "Stop live", {"live": "stop"})]


def test_voice_drops_photo_only_rule_when_speaker_requested_an_alert(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice.__main__ import Bridge

    calls = []
    bridge = Bridge(SimpleNamespace(profile="simulation", agent="openclaw"), None, None)

    async def inventory():
        return []

    async def turn(prompt, metrics):
        assert '"say":' in prompt
        return "Regla creada."

    async def call(name, **arguments):
        assert name == "physical_when"
        calls.append(arguments)
        return {"receipt": {"rule": {"rule_id": "wrong", "then": [{"capability": "vision.capture.v1"}]}}}

    async def publish(*args, **kwargs):
        pass

    monkeypatch.setattr(bridge, "inventory", inventory)
    monkeypatch.setattr(bridge, "call", call)
    bridge.warm = SimpleNamespace(turn=turn)
    reply = asyncio.run(bridge.choose("Vigila la mesa y avísame si algo cambia.", "es", "t", publish))
    assert "cancelé la regla" in reply
    assert calls[-1]["action"] == "cancel" and calls[-1]["rule_id"] == "wrong"


@pytest.mark.parametrize(("phrase", "use_describe"), [
    ("Cuando aparezca un llavero azul sobre la mesa, avísame.", True),
    ("Usa MiniCPM-V y avísame si alguien coge la botella.", True),
    ("Avísame si alguien coge la botella.", False),
    ("Si sube la temperatura, avísame.", False),
])
def test_voice_rule_prompt_keeps_the_requested_observation_mode(monkeypatch, phrase, use_describe):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import agent

    assert agent.open_vocabulary_rule(phrase) is use_describe
    prompt = agent.rule_prompt(phrase, "es", [], "key")
    payload = next(line for line in prompt.splitlines() if line.startswith('{"action":'))
    when = json.loads(payload)["when"]
    assert when["capability"] == (agent.DESCRIBE if use_describe else agent.DETECT)


def test_voice_repairs_reversed_yes_no_transition(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice.__main__ import Bridge

    calls = []
    bridge = Bridge(SimpleNamespace(profile="simulation", agent="openclaw"), None, None)
    rule = {
        "rule_id": "reversed", "when": {"device_id": "cam", "capability": "vision.describe.v1",
            "predicate": {"type": "yes_no", "question": "¿Hay una botella?", "transition": "no_to_yes"}},
        "then": [{"say": "Han cogido la botella."}], "every_s": 3, "cooldown_s": 10,
        "once": True, "language": "es", "expires_in_s": 600,
    }

    async def inventory():
        return []

    async def turn(prompt, metrics):
        assert "exactly yes_to_no" in prompt
        return "Regla creada."

    async def call(name, **arguments):
        assert name == "physical_when"
        calls.append(arguments)
        if arguments["action"] == "list":
            return {"receipt": {"rule": rule}}
        return {"rule": {**rule, "rule_id": "corrected", "when": arguments.get("when", rule["when"])}}

    async def publish(*args, **kwargs):
        assert kwargs["rule_id"] == "corrected"

    monkeypatch.setattr(bridge, "inventory", inventory)
    monkeypatch.setattr(bridge, "call", call)
    bridge.warm = SimpleNamespace(turn=turn)
    reply = asyncio.run(bridge.choose("Usa MiniCPM-V y avísame si alguien coge la botella.", "es", "t", publish))
    assert reply.startswith("Regla creada")
    assert [item["action"] for item in calls] == ["list", "cancel", "create"]
    assert calls[-1]["when"]["predicate"]["transition"] == "yes_to_no"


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
    prompt = agent.warm_prompt("Cierra la pinza", "es", [arm], "t", "mission_1")
    assert '"capability":"arm.gripper.v1"' in prompt and "never answer NO_REPLY" in prompt
    assert '"arguments":{"action":"close"},"connection_epoch":3' in prompt
    assert "arm.wrist_rotate.v1" not in prompt and "arm.record.v1" not in prompt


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
    # Not an action and nothing usable from the model: ask again, never «No pude confirmar una acción».
    assert asyncio.run(bridge.choose("Cuéntame un chiste", "es", "u", None, {})) == (
        "No te he entendido bien. ¿Qué quieres que haga?")
    assert calls == [(None, None)]
    calls.clear()
    # An action OpenClaw left undone, with no catalog call to run: say what failed.
    assert asyncio.run(bridge.choose("Enciende la luz", "es", "v", None, {})) == (
        "No pude confirmar una acción del dispositivo: no se ejecutó ninguna operación.")
    calls.clear()
    metrics = {}
    assert asyncio.run(bridge.choose("Y ahora cómo cierra la pinza", "es", "w", None, metrics)) == (
        "No te he entendido bien. ¿Qué quieres que haga?")
    assert calls == [(None, None)] and "fallback" not in metrics


CAMERA = {"device_id": "pinecone-01", "label": "PineaCam", "connection_epoch": 2, "simulated": False, "capabilities": [
    {"name": "vision.capture.v1", "health": "ready", "input_schema": {"type": "object"}},
    {"name": "vision.detect.v1", "health": "ready", "input_schema": {"type": "object"}},
    {"name": "vision.ocr.v1", "health": "ready", "input_schema": {"type": "object"}}]}


class FakeBody:
    """PhysicalOS for one voice turn: missions, operations and their events, with scripted results."""

    def __init__(self, results):
        self.results = list(results)
        self.calls, self.events, self.snapshots = [], [], {}

    def accept(self, capability, arguments):
        operation_id = f"op{len(self.snapshots) + 1}"
        state, result, error = self.results.pop(0)
        self.snapshots[operation_id] = {
            "operation_id": operation_id, "capability": capability, "device_id": CAMERA["device_id"],
            "arguments": arguments, "state": state, "result": result and {"result": result}, "error": error,
            "created_at": "2026-12-05T10:00:00+00:00", "finished_at": "2026-12-05T10:00:01+00:00"}
        self.events.append({"type": "operation.accepted", "operation_id": operation_id})
        return operation_id

    async def call(self, name, **arguments):
        self.calls.append((name, arguments.get("action") or arguments.get("operation_id") or arguments.get("mission_id")))
        if name == "physical_list":
            return {"devices": [CAMERA]}
        if arguments.get("action") == "mission.create":
            return {"mission_id": "m1", "next_event_id": len(self.events)}
        if arguments.get("action") == "mission.cancel":
            return {}
        if arguments.get("action") == "capability.invoke":
            operation_id = self.accept(arguments["capability"], arguments["arguments"])
            return {"operation_id": operation_id, "state": "accepted"}
        if "operation_id" in arguments:
            return {"snapshot": self.snapshots[arguments["operation_id"]], "next_event_id": 1}
        cursor = arguments["after_event_id"]
        return {"events": self.events[cursor:], "next_event_id": len(self.events)}


class FakeGateway:
    def __init__(self, act=None, reply=""):
        self.act, self.reply, self.prompts, self.canceled = act, reply, [], False

    async def turn(self, prompt, metrics, on_text=None):
        self.prompts.append(prompt)
        try:
            if self.act:
                await self.act()
            return self.reply
        except asyncio.CancelledError:
            self.canceled = True
            raise


def voice_bridge(monkeypatch, body, gateway):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import agent
    from adapters.voice.__main__ import Bridge

    async def reachable():
        return True

    monkeypatch.setattr(agent, "model_reachable", reachable)
    args = SimpleNamespace(profile="physical", agent="openclaw", fallback="auto", openclaw_timeout=None)
    bridge = Bridge(args, None, None, warm=gateway)
    bridge.devices = [CAMERA]
    monkeypatch.setattr(bridge, "call", body.call)
    events = []

    async def publish(stage, text, **details):
        events.append((stage, text))

    return bridge, events, publish


@pytest.mark.parametrize("text, language, model, expected", [
    ("¡Muchas gracias!", "es", "¡De nada! Aquí estoy si necesitas algo más.", "¡De nada! Aquí estoy si necesitas algo más."),
    ("¿Me escuchas ahora mismo?", "es", "Sí, te oigo. ¿Qué quieres que haga?", "Sí, te oigo. ¿Qué quieres que haga?"),
    ("Hello there!", "en", "NO_REPLY", "Hi! What would you like me to do?"),
    ("你好", "zh", "你好！我能帮你做什么？", "你好！我能帮你做什么？"),
    ("¿Qué es PhysicalOS?", "es", "PhysicalOS conecta cámaras y brazos con agentes de IA.",
     "PhysicalOS conecta cámaras y brazos con agentes de IA."),
])
def test_small_talk_gets_a_short_answer_without_a_mission(monkeypatch, text, language, model, expected):
    body, gateway = FakeBody([]), FakeGateway(reply=model)
    bridge, events, publish = voice_bridge(monkeypatch, body, gateway)
    assert asyncio.run(bridge.choose(text, language, "t", publish, {})) == expected
    assert events == [("decision", "conversation")]
    assert not any(action == "mission.create" for _, action in body.calls)
    prompt, = gateway.prompts
    assert "Do not call any tool" in prompt and {"es": "Spanish", "en": "English", "zh": "Chinese"}[language] in prompt


@pytest.mark.parametrize("question, language, reply", [
    ("Te quiero preguntar qué funcionalidades puedo ejecutar con la cámara PineaCam01", "es",
     "La PineaCam puede hacer fotos y leer texto."),
    ("Qué funciones tiene la cámara que tenemos conectada", "es", "La PineaCam puede hacer fotos y leer texto."),
    ("Qué sabes hacer con la cámara", "es", "La PineaCam puede hacer fotos y leer texto."),
    ("¿Qué puedes hacer ahora mismo?", "es", "La PineaCam puede hacer fotos y leer texto."),
    ("Qué dispositivos hay", "es", "Hay una cámara PineaCam."),
    ("What can you do with the camera", "en", "The PineaCam can take photos and read text."),
    ("What devices are connected?", "en", "A PineaCam is connected."),
    ("摄像头有哪些功能", "zh", "PineaCam摄像头可以拍照和读文字。"),
    ("你能做什么？", "zh", "PineaCam摄像头可以拍照和读文字。"),
    ("摄像头能干嘛", "zh", "PineaCam摄像头可以拍照和读文字。"),
    ("连接了哪些设备", "zh", "连接了一台PineaCam摄像头。"),
])
def test_capabilities_question_summarizes_the_live_inventory(monkeypatch, question, language, reply):
    body, gateway = FakeBody([]), FakeGateway()
    bridge, events, publish = voice_bridge(monkeypatch, body, gateway)
    bridge.devices = []
    bridge.memory.add("Haz una foto", "No pude capturar la foto.", [])

    async def turn(prompt, metrics, on_text=None):
        assert "physical_os__physical_list" in prompt and '{"online_only":true,"detail":"summary"}' in prompt
        assert "two short spoken sentences" in prompt and "No pude capturar" not in prompt
        assert {"es": "Spanish", "en": "English", "zh": "Chinese"}[language] in prompt
        inventory = await body.call("physical_list", online_only=True)
        assert inventory["devices"] == [CAMERA]
        metrics["successful_tool_names"] = ["physical_os__physical_list"]
        return reply

    monkeypatch.setattr(gateway, "turn", turn)
    metrics = {}
    assert asyncio.run(bridge.choose(question, language, "t", publish, metrics)) == reply
    assert body.calls == [("physical_list", None)]
    assert events == [("decision", "physical_list")]
    assert "fallback" not in metrics


def test_warm_inventory_reads_live_hardware_if_openclaw_skips_the_tool(monkeypatch):
    body, gateway = FakeBody([]), FakeGateway(reply="No pude capturar la foto.")
    bridge, events, publish = voice_bridge(monkeypatch, body, gateway)
    bridge.devices = []
    metrics, spoken = {}, []
    reply = asyncio.run(bridge.choose("Qué funciones tiene la cámara", "es", "t", publish, metrics, spoken.append))
    assert reply == "PineaCam puede hacer fotos, detectar objetos, leer texto."
    assert body.calls == [("physical_list", None)] and events == [("decision", "physical_list")]
    assert "fallback" not in metrics and spoken == []


def test_a_real_action_and_a_failed_one_report_their_result(monkeypatch):
    body = FakeBody([("succeeded", {"evidence_id": "e1"}, None),
                     ("failed", None, {"code": "DEVICE_OFFLINE", "message": "Camera did not answer.", "retryable": True})])

    async def act():
        await body.call("physical_execute", action="capability.invoke", capability="vision.capture.v1",
                        arguments={"target_view": "front"})
        await asyncio.sleep(0.05)

    bridge, events, publish = voice_bridge(monkeypatch, body, FakeGateway(act, "Hecho."))
    assert asyncio.run(bridge.choose("Haz una foto", "es", "t1", publish, {})) == "Foto capturada."
    assert ("action", "vision.capture.v1") in events
    assert asyncio.run(bridge.choose("Haz una foto", "es", "t2", publish, {})) == (
        "No pude hacer fotos: Camera did not answer (DEVICE_OFFLINE).")


def test_one_detection_per_question_and_the_spoken_objects_are_the_real_ones(monkeypatch):
    body = FakeBody([("succeeded", {"boxes": [{"label": "bottle", "score": 0.41}]}, None),
                     ("succeeded", {"boxes": []}, None)])

    async def act():
        # MiniCPM5 called the detection twice; the bridge stops it after the first result.
        await body.call("physical_execute", action="capability.invoke", capability="vision.detect.v1",
                        arguments={"source": "frame"})
        await asyncio.sleep(5)
        await body.call("physical_execute", action="capability.invoke", capability="vision.detect.v1",
                        arguments={"source": "frame"})

    gateway = FakeGateway(act)
    bridge, events, publish = voice_bridge(monkeypatch, body, gateway)
    assert asyncio.run(bridge.choose("¿Qué objetos ves delante de la cámara?", "es", "t", publish, {})) == "Veo una botella."
    assert gateway.canceled and len(body.snapshots) == 1

    from adapters.voice import agent
    empty = {"capability": "vision.detect.v1", "state": "succeeded", "result": {"result": {"boxes": []}}}
    found = {**empty, "result": {"result": {"boxes": [{"label": "person"}, {"label": "person"}, {"label": "cup"}]}}}
    assert agent.best_snapshot([found, empty]) is found and agent.best_snapshot([empty, found]) is found
    assert agent.result_reply(found, "es", "physical") == "Veo 2 personas y una taza."
    assert agent.result_reply(empty, "es", "physical") == "No veo objetos claros."
    assert agent.result_reply(found, "en", "physical") == "I see 2 persons and a cup."


def test_photo_and_detection_in_one_phrase_run_both(monkeypatch):
    body = FakeBody([("succeeded", {"evidence_id": "e1"}, None),
                     ("succeeded", {"boxes": [{"label": "bottle", "score": 0.41}]}, None)])
    gateway = FakeGateway()
    bridge, events, publish = voice_bridge(monkeypatch, body, gateway)
    assert asyncio.run(bridge.choose("Haz una foto y dime qué ves", "es", "t", publish, {})) == (
        "Foto capturada. Veo una botella.")
    assert [s["capability"] for s in body.snapshots.values()] == ["vision.capture.v1", "vision.detect.v1"]
    assert not gateway.prompts


@pytest.mark.parametrize(("transcript", "capability", "result", "reply"), [
    ("Haz una foto", "vision.capture.v1", {"evidence_id": "e1"}, "Foto capturada."),
    ("¿Qué ves?", "vision.describe.v1", {"answer": "Veo una botella."}, "Veo una botella."),
])
def test_clear_camera_requests_execute_once_without_openclaw(monkeypatch, transcript, capability, result, reply):
    from adapters.voice import agent

    body, gateway = FakeBody([("succeeded", result, None)]), FakeGateway()
    bridge, _, publish = voice_bridge(monkeypatch, body, gateway)
    camera = {**CAMERA, "capabilities": [*CAMERA["capabilities"], {"name": agent.DESCRIBE, "health": "ready"}]}

    async def inventory():
        return [camera]

    monkeypatch.setattr(bridge, "inventory", inventory)
    assert asyncio.run(bridge.choose(transcript, "es", "t", publish, {})) == reply
    assert [s["capability"] for s in body.snapshots.values()] == [capability]
    assert not gateway.prompts
    assert not agent.camera_shortcut("¿Puedes hacer una foto lateral con la otra cámara?")


def test_initial_openclaw_prompts_do_not_scale_with_the_device_catalog():
    from adapters.voice import agent

    other = {"device_id": "sensor", "connection_epoch": 3, "capabilities": [{
        "name": "env.temperature.v1", "health": "ready", "declared_by_device": True,
        "properties": {"description": "A device-specific description"},
        "input_schema": {"type": "object"}, "output_schema": {"type": "number"},
    }]}
    for transcript in ("Haz una foto", "¿Qué temperatura hace?"):
        prompts = {agent.warm_prompt(transcript, "es", [CAMERA, *[other] * count], "t", "m")
                   for count in (0, 2, 5)}
        prompt, = prompts
        assert "A device-specific description" not in prompt and "env.temperature.v1" not in prompt
    prompts = {agent.rule_prompt("Si alguien coge la botella, avísame", "es", [CAMERA, *[other] * count], "k")
               for count in (0, 2, 5)}
    rule, = prompts
    assert "object_disappears" in rule and "env.temperature.v1" not in rule


def test_direct_llm_reads_a_declared_contract_only_when_it_asks(monkeypatch):
    import httpx
    from adapters.voice import agent

    requests = []
    lookups = []
    schema = {"type": "object", "properties": {"rgb": {"type": "array"}}}
    simulated_replies = iter([
        {"lookup": {"capability": "light.color.v1"}},
        {"capability": "light.color.v1", "arguments": {"rgb": [255, 0, 0]}},
    ])

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(next(simulated_replies))}}]})

    client = httpx.AsyncClient
    monkeypatch.setattr(agent.httpx, "AsyncClient",
                        lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setenv("VOICE_LLM_BASE_URL", "http://127.0.0.1:1234/v1")
    monkeypatch.setenv("VOICE_LLM_MODEL", "test")

    async def inventory(**filters):
        lookups.append(filters)
        return [{"device_id": "node", "label": "Light", "capabilities": [{
            "name": "light.color.v1", "health": "ready", "input_schema": schema,
        }]}]

    transcript = "Enciende la luz en rojo"
    assert asyncio.run(agent.llm_choice(transcript, inventory)) == {
        "capability": "light.color.v1", "arguments": {"rgb": [255, 0, 0]},
    }
    first, second = requests
    assert json.loads(first["messages"][1]["content"]) == {"transcript": transcript}
    assert "light.color.v1" not in json.dumps(first)
    assert first["response_format"] == second["response_format"]
    assert lookups == [{"device_id": None, "capability": "light.color.v1", "detail": "full"}]
    assert json.loads(second["messages"][1]["content"])["lookup_result"][0]["capabilities"][0]["input_schema"] == schema


def test_the_reply_language_follows_the_speaker(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import agent, audio

    assert agent.text_language("Can you hear me right now?", "es") == "en"
    assert agent.text_language("¿Me escuchas ahora mismo?", "en") == "es"
    assert agent.text_language("Haz una foto", "en") == "es"
    assert agent.text_language("你能听到我吗", "es") == "zh"
    assert [agent.spoken_language(code) for code in ("es", "gl", "en", "zh", "de")] == ["es", "es", "en", "zh", "en"]
    assert audio.VOICES["zh"] == "Tingting"
    assert not agent.small_talk("Hola, haz una foto") and agent.small_talk("¡Hola!")
