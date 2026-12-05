"""Voice conversations: a turn can refer to what was said, done or seen a few turns earlier."""

import asyncio
import json
from pathlib import Path
import re
from types import SimpleNamespace
import sys

from fastapi.testclient import TestClient
import pytest

from physical_os.app import create_app
from physical_os.storage import Settings, init_config

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adapters.voice import agent  # noqa: E402
from adapters.voice.__main__ import Bridge, console_turns  # noqa: E402
from adapters.voice.memory import Conversation  # noqa: E402


def camera(device_id, label):
    return {"device_id": device_id, "label": label, "connection_epoch": 1, "simulated": False, "capabilities": [
        {"name": name, "health": "ready", "input_schema": {"type": "object"}}
        for name in ("vision.capture.v1", "vision.detect.v1", "vision.ocr.v1")]}


CAMERAS = [camera("pinecone-01", "PineaCam"), camera("pinecone-02", "PineaCam 2")]
INVENTORY = "Tengo una cámara PineaCam: puedo hacer fotos, detectar objetos y leer texto."


class Body:
    """PhysicalOS for a whole conversation: one mission per turn, operations with scripted results."""

    def __init__(self):
        self.events, self.snapshots, self.missions = [], {}, 0

    def result(self, capability, arguments, operation_id):
        if capability == "vision.capture.v1":
            return {"ok": True, "evidence_id": f"ev{operation_id}"}
        if capability == "vision.detect.v1":
            return {"result": {"boxes": [{"label": "bottle"}, {"label": "cup"}]}}
        return {"result": {"lines": [{"text": "PHYSICAL OS"}]}}

    async def call(self, name, **arguments):
        action = arguments.get("action")
        if name == "physical_list":
            return {"devices": CAMERAS}
        if action == "mission.create":
            self.missions += 1
            return {"mission_id": f"m{self.missions}", "next_event_id": len(self.events)}
        if action == "mission.cancel":
            return {}
        if action == "capability.invoke":
            operation_id = f"op{len(self.snapshots) + 1}"
            self.snapshots[operation_id] = {
                "operation_id": operation_id, "capability": arguments["capability"],
                "device_id": arguments["device_id"], "arguments": arguments["arguments"], "state": "succeeded",
                "result": self.result(arguments["capability"], arguments["arguments"], operation_id), "error": None,
                "created_at": "2026-12-05T10:00:00+00:00", "finished_at": "2026-12-05T10:00:01+00:00"}
            self.events.append({"type": "operation.accepted", "operation_id": operation_id})
            return {"operation_id": operation_id, "state": "accepted"}
        if "operation_id" in arguments:
            return {"snapshot": self.snapshots[arguments["operation_id"]], "next_event_id": 1}
        cursor = arguments["after_event_id"]
        return {"events": self.events[cursor:], "next_event_id": len(self.events)}

    def ran(self):
        return [(s["capability"], s["device_id"], s["arguments"]) for s in self.snapshots.values()]


class Gateway:
    """MiniCPM5 behind OpenClaw: copies the exact call the prompt gives it, otherwise answers in words."""

    def __init__(self, body, obey=True, replies=None):
        self.body, self.obey, self.replies, self.prompts = body, obey, list(replies or []), []

    async def turn(self, prompt, metrics, on_text=None):
        self.prompts.append(prompt)
        if "This is an inventory question." in prompt:
            await self.body.call("physical_list", online_only=True)
            metrics["successful_tool_names"] = ["physical_os__physical_list"]
        exact = re.search(r"with exactly these fields and no others: (\{.*\})", prompt)
        if exact and self.obey:
            await self.body.call("physical_execute", **json.loads(exact.group(1)))
            await asyncio.sleep(0.05)
            return "Hecho."
        return self.replies.pop(0) if self.replies else "NO_REPLY"


def conversation(monkeypatch, gateway=None, down=False):
    async def reachable():
        return not down

    monkeypatch.setattr(agent, "model_reachable", reachable)
    monkeypatch.setattr(agent, "model_failed", lambda seconds=30: None)
    body = Body()
    gateway = gateway(body) if gateway else Gateway(body)
    args = SimpleNamespace(profile="physical", agent="openclaw", fallback="offline", openclaw_timeout=None,
                           language="auto", no_speech=True)
    bridge = Bridge(args, None, None, warm=None if down else gateway)
    bridge.gateway_down = down
    bridge.devices = CAMERAS
    monkeypatch.setattr(bridge, "call", body.call)
    log = []

    async def publish(turn_id, language, stage, text, **details):
        if stage == "response":
            log.append(text)

    monkeypatch.setattr(bridge, "publish", publish)

    def say(text):
        asyncio.run(bridge.turn(text=text, origin="console", speak=False))
        return log[-1]

    return bridge, body, gateway, say


def test_the_last_action_you_said_runs_after_the_capabilities_answer(monkeypatch):
    """The owner's example: «¿Qué cosas sabes hacer?» then «ejecuta la última acción que has dicho»."""
    bridge, body, gateway, say = conversation(monkeypatch, lambda body: Gateway(body, replies=[INVENTORY]))
    assert say("¿Qué cosas sabes hacer?") == INVENTORY
    assert say("Vale, pues ejecuta la última acción que has dicho") == "Texto leído: PHYSICAL OS."
    assert body.ran() == [("vision.ocr.v1", "pinecone-01", {"source": "frame"})]
    second = gateway.prompts[1]
    # OpenClaw sees the conversation and the call the reference means.
    assert "Conversation so far" in second and json.dumps(INVENTORY, ensure_ascii=False) in second
    assert "the last action you mentioned is vision.ocr.v1" in second
    # «La primera» is the first one named.
    assert say("Y ahora la primera que has dicho") == "Foto capturada."
    assert body.ran()[-1] == ("vision.capture.v1", "pinecone-01", {"target_view": "front"})


def test_again_that_photo_and_the_other_camera(monkeypatch):
    bridge, body, gateway, say = conversation(monkeypatch)
    assert say("Haz una foto") == "Foto capturada."
    assert say("Ahora detecta objetos en esa foto") == "Veo una botella y una taza."
    assert body.ran()[-1] == ("vision.detect.v1", "pinecone-01", {"source": "evidence", "evidence_id": "evop1"})
    assert say("Hazlo otra vez") == "Veo una botella y una taza."
    assert body.ran()[-1] == ("vision.detect.v1", "pinecone-01", {"source": "evidence", "evidence_id": "evop1"})
    assert say("Repite la foto") == "Foto capturada."
    assert body.ran()[-1] == ("vision.capture.v1", "pinecone-01", {"target_view": "front"})
    assert say("Y ahora con la otra cámara") == "Foto capturada."
    assert body.ran()[-1] == ("vision.capture.v1", "pinecone-02", {"target_view": "front"})
    assert say("Lee el texto de esa foto") == "Texto leído: PHYSICAL OS."
    assert body.ran()[-1] == ("vision.ocr.v1", "pinecone-02", {"source": "evidence", "evidence_id": "evop5"})
    # Each turn is still its own mission; only the conversation carries over.
    assert body.missions == 6


def test_what_did_you_see_answers_from_the_conversation_without_a_mission(monkeypatch):
    bridge, body, gateway, say = conversation(
        monkeypatch, lambda body: Gateway(body, replies=["Antes vi una botella y una taza."]))
    say("¿Qué objetos ves?")
    missions = body.missions
    assert say("¿Qué has visto antes?") == "Antes vi una botella y una taza."
    assert body.missions == missions
    prompt = gateway.prompts[-1]
    assert "Do not call any tool" in prompt and 'saw bottle, cup' in prompt


def test_openclaw_left_the_reference_undone_so_the_catalog_runs_it(monkeypatch):
    bridge, body, gateway, say = conversation(monkeypatch, lambda body: Gateway(body, obey=False))
    say("Haz una foto")  # OpenClaw stays silent: the catalog takes the photo
    assert say("Otra vez") == "Foto capturada."
    assert [capability for capability, _, _ in body.ran()] == ["vision.capture.v1", "vision.capture.v1"]


def test_plan_b_without_internet_uses_the_conversation_too(monkeypatch):
    bridge, body, gateway, say = conversation(monkeypatch, down=True)
    assert say("¿Qué objetos ves?") == "Modo local. Veo una botella y una taza."
    assert say("Otra vez") == "Modo local. Veo una botella y una taza."
    assert say("Con la otra cámara") == "Modo local. Veo una botella y una taza."
    assert [device for _, device, _ in body.ran()] == ["pinecone-01", "pinecone-01", "pinecone-02"]
    assert say("¿Qué has visto antes?") == "Modo local. Antes vi una botella y una taza."


def test_stop_never_waits_for_the_conversation(monkeypatch):
    bridge, body, gateway, say = conversation(monkeypatch)
    say("Haz una foto")
    assert agent.referenced_choice("Para", bridge.memory, CAMERAS) is None
    assert agent.referenced_choice("stop", bridge.memory, CAMERAS) is None


def test_the_conversation_is_short_forgets_after_ten_quiet_minutes_and_on_a_new_mission(monkeypatch):
    now = [0.0]
    memory = Conversation(clock=lambda: now[0])
    for index in range(20):
        memory.add(f"frase {index} " + "x" * 400, "respuesta " + "y" * 400,
                   [{"capability": "vision.capture.v1", "device_id": "pinecone-01",
                     "arguments": {"target_view": "front"}, "state": "succeeded", "evidence_id": f"ev{index}"}])
    assert len(memory.turns) == 8 and memory.last_evidence()["evidence_id"] == "ev19"
    assert len(memory.prompt()) < 2200  # about 550 tokens at most, whatever was said
    now[0] = 599
    assert not memory.expire() and memory.turns
    now[0] = 1200
    assert memory.expire() and not memory.turns and memory.prompt() == ""

    bridge, body, gateway, say = conversation(monkeypatch)
    say("Haz una foto")

    class Inbox:
        def __init__(self):
            self.items = [{"input": {"input_id": "r", "reset": True}}]

        async def get(self, path, params=None, timeout=None):
            if not self.items:
                raise asyncio.CancelledError
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: self.items.pop(0))

    bridge.http = Inbox()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(console_turns(bridge))
    assert not bridge.memory.turns
    # Nothing to repeat any more: «otra vez» is not a device order on its own.
    assert agent.referenced_choice("Otra vez", bridge.memory, CAMERAS) is None


def test_new_mission_in_the_console_resets_the_voice_conversation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    init_config()
    settings = Settings.load()
    with TestClient(create_app(settings), client=("127.0.0.1", 12345)) as client:
        operator = {"Authorization": f"Bearer {settings.operator_token}"}
        assert client.get("/api/operator/voice-input/next", params={"wait_ms": 0}, headers=operator).json() == {
            "input": None}
        created = client.post("/api/operator/control", json={"action": "create", "idempotency_key": "k1"},
                              headers=operator)
        assert created.status_code == 200, created.text
        item = client.get("/api/operator/voice-input/next", params={"wait_ms": 0}, headers=operator).json()["input"]
        assert item["reset"] is True


def test_the_last_action_named_in_a_long_minicpm_list(monkeypatch):
    """MiniCPM5's real answer listed arm functions too; the last one named is the tool state, not detection."""
    said = ("Puedo capturar fotos, detectar la escena, mover el brazo, abrir o cerrar la pinza y consultar el estado "
            "de la herramienta.")
    memory = Conversation()
    memory.add("¿Qué cosas sabes hacer?", said)
    arm = {"device_id": "rebot-arm-01", "connection_epoch": 1, "capabilities": [
        {"name": "arm.tool_state.v1", "health": "ready", "input_schema": {"type": "object"}}]}
    choice = agent.referenced_choice("Ejecuta la última acción que has dicho", memory, [*CAMERAS, arm])
    assert (choice["capability"], choice["device_id"], choice["arguments"]) == ("arm.tool_state.v1", "rebot-arm-01", {})
    first = agent.referenced_choice("Haz la primera que has dicho", memory, [*CAMERAS, arm])
    assert first["capability"] == "vision.capture.v1"
    # A function that needs a choice (which direction?) is left to OpenClaw, with the conversation in its prompt.
    memory.add("¿Y el brazo?", "Puedo abrir la pinza o mover el brazo.")
    assert agent.referenced_choice("Haz la última que has dicho", memory, [*CAMERAS, arm]) is None
    assert agent.discovery("¿Qué cosas sabes hacer?")


def test_a_reference_that_cannot_run_says_why(monkeypatch):
    bridge, body, gateway, say = conversation(monkeypatch)
    one = CAMERAS[:1]
    bridge.devices = one

    async def single(name, **arguments):
        if name == "physical_list":
            return {"devices": one}
        return await body.call(name, **arguments)

    monkeypatch.setattr(bridge, "call", single)
    say("Haz una foto")
    assert say("Y ahora con la otra cámara") == "No hay otro dispositivo que pueda hacer fotos; solo pinecone-01."
    # A function that still needs a detail: OpenClaw is told to ask for it, with the conversation.
    gateway.replies = ["¿Qué mensaje quieres que muestre?"]
    bridge.memory.add("¿Qué sabes hacer?", "Puedo hacer fotos y mostrar mensajes en la pantalla.")
    assert say("Ejecuta la última que has dicho") == "¿Qué mensaje quieres que muestre?"
    assert "ui.display.v1" in gateway.prompts[-1] and "ask for it" in gateway.prompts[-1]


def test_the_screen_is_the_last_action_minicpm_named(monkeypatch):
    """Real MiniCPM5 answer: the last thing named was showing information on the screen, not moving the arm."""
    memory = Conversation()
    memory.add("¿Qué cosas sabes hacer?", "Tengo una PineaCam, un brazo robótico y una pantalla: puedo hacer fotos, "
               "detectar objetos, leer texto, mover el brazo y mostrar información en pantalla.")
    assert agent.mentioned(memory.turns[-1].reply) == "ui.display.v1"
    reply, note = agent.reference_gap("Ejecuta la última acción que has dicho", memory, CAMERAS, "es")
    assert "ui.display.v1" in note and reply == "La que dije fue mostrar mensajes. ¿Cómo quieres que lo haga exactamente?"
    assert agent.mentioned("I can take photos, read text and show messages on the screen.") == "ui.display.v1"
    assert agent.mentioned("Tengo una pantalla: puedo hacer fotos y leer texto.") == "vision.ocr.v1"


def test_a_silent_model_still_gets_the_missing_detail_asked(monkeypatch):
    bridge, body, gateway, say = conversation(monkeypatch, lambda body: Gateway(body, replies=[
        "Tengo una cámara y una pantalla: puedo tomar fotos, leer texto y mostrar información.", ""]))
    say("¿Qué cosas sabes hacer?")
    assert say("Vale, pues ejecuta la última acción que has dicho") == (
        "La que dije fue mostrar mensajes. ¿Cómo quieres que lo haga exactamente?")
    assert not body.ran()


def test_open_questions_use_describe_and_and_now_compares(monkeypatch):
    from physical_os.models import COMMAND_ARGUMENTS, DESCRIBE
    seeing = [dict(device, capabilities=[*device["capabilities"], {
        "name": DESCRIBE, "health": "ready", "input_schema": COMMAND_ARGUMENTS[DESCRIBE].json_schema()}])
        for device in CAMERAS]
    monkeypatch.setattr(sys.modules[__name__], "CAMERAS", seeing)
    answers = iter(["Una botella de agua Ganten, verde, a medio beber.", "Ahora la botella está tapada."])

    def result(self, capability, arguments, operation_id, original=Body.result):
        if capability == DESCRIBE:
            return {"result": {"answer": next(answers), "evidence_id": f"ev{operation_id}"}}
        return original(self, capability, arguments, operation_id)

    monkeypatch.setattr(Body, "result", result)
    bridge, body, gateway, say = conversation(monkeypatch)
    bridge.devices = seeing
    assert say("¿Qué tengo en la mano?") == "Una botella de agua Ganten, verde, a medio beber."
    assert body.ran()[-1] == (DESCRIBE, "pinecone-01", {"question": "¿Qué tengo en la mano?"})
    assert say("¿Y ahora qué ha cambiado?") == "Ahora la botella está tapada."
    assert body.ran()[-1] == (DESCRIBE, "pinecone-01", {"question": "¿Y ahora qué ha cambiado?", "compare_evidence_id": "evop1"})
    # Counting stays with the detector.
    assert agent.offline_choice("Cuenta los objetos", seeing) is None or \
        agent.offline_choice("Cuenta los objetos", seeing)["capability"] != DESCRIBE
