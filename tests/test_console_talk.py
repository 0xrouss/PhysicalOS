"""The console's Talk box: typed or recorded orders reach the voice bridge and run as StickS3-like turns."""

import asyncio
import base64
from pathlib import Path
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from physical_os.app import create_app
from physical_os.storage import Settings, init_config

PATH = "/api/operator/voice-input"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    init_config()
    settings = Settings.load()
    with TestClient(create_app(settings), client=("127.0.0.1", 12345)) as client:
        client.operator = {"Authorization": f"Bearer {settings.operator_token}"}
        client.mcp = {"Authorization": f"Bearer {settings.mcp_token}"}
        yield client


def test_console_input_needs_the_operator_token_and_a_listening_bridge(client):
    assert client.post(PATH, json={"text": "wave at the judges"}).status_code == 401
    assert client.post(PATH, json={"text": "wave at the judges"}, headers=client.mcp).status_code == 401
    assert client.get(PATH + "/next", params={"wait_ms": 0}).status_code == 401
    events = client.get("/api/operator/voice-events", headers=client.operator).json()
    assert events["bridge_online"] is False

    # Nobody would answer: refuse now instead of running the order whenever a bridge starts.
    refused = client.post(PATH, json={"text": "wave at the judges"}, headers=client.operator)
    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "VOICE_BRIDGE_OFFLINE"

    assert client.get(PATH + "/next", params={"wait_ms": 0}, headers=client.operator).json() == {"input": None}
    assert client.get("/api/operator/voice-events", headers=client.operator).json()["bridge_online"] is True


def test_console_text_and_audio_queue_in_order_for_the_bridge(client):
    client.get(PATH + "/next", params={"wait_ms": 0}, headers=client.operator)
    typed = client.post(PATH, json={"text": "  wave   at the judges ", "speak": False}, headers=client.operator)
    assert typed.status_code == 202
    recording = b"\x1aE\xdf\xa3 fake webm"
    spoken = client.post(PATH, params={"speak": 1}, content=recording,
                         headers={**client.operator, "Content-Type": "audio/webm;codecs=opus"})
    assert spoken.status_code == 202

    first = client.get(PATH + "/next", params={"wait_ms": 0}, headers=client.operator).json()["input"]
    assert first == {"input_id": typed.json()["input_id"], "origin": "console", "text": "wave at the judges",
                     "speak": False}
    second = client.get(PATH + "/next", params={"wait_ms": 0}, headers=client.operator).json()["input"]
    assert second["input_id"] == spoken.json()["input_id"]
    assert (second["mime"], second["speak"], base64.b64decode(second["audio"])) == ("audio/webm", True, recording)
    assert client.get(PATH + "/next", params={"wait_ms": 0}, headers=client.operator).json() == {"input": None}


def test_console_input_rejects_what_the_bridge_cannot_use(client):
    client.get(PATH + "/next", params={"wait_ms": 0}, headers=client.operator)
    assert client.post(PATH, json={"text": "   "}, headers=client.operator).status_code == 422
    assert client.post(PATH, json={"text": "x" * 501}, headers=client.operator).status_code == 422
    assert client.post(PATH, json={"text": "hi", "run": "rm"}, headers=client.operator).status_code == 422
    assert client.post(PATH, content=b"", headers={**client.operator, "Content-Type": "audio/webm"}).status_code == 413
    assert client.post(PATH, content=b"x" * 1_000_001,
                       headers={**client.operator, "Content-Type": "audio/webm"}).status_code == 413
    assert client.post(PATH, content=b"hi", headers={**client.operator, "Content-Type": "text/plain"}).status_code == 415


def test_stale_console_input_is_dropped(monkeypatch):
    from physical_os import voice_api

    inbox = voice_api.VoiceInbox()
    clock = [100.0]
    monkeypatch.setattr(voice_api, "monotonic", lambda: clock[0])
    inbox.put({"text": "old"})
    clock[0] += voice_api.INPUT_TTL_S + 1
    inbox.put({"text": "new"})
    assert asyncio.run(inbox.take(0)) == {"text": "new"}


class FakeOperator:
    """The operator API as the bridge sees it: console inputs to take, voice events to publish."""

    def __init__(self, inputs):
        self.inputs = list(inputs)
        self.events = []

    async def get(self, path, params=None, timeout=None):
        assert path == "/api/operator/voice-input/next"
        if not self.inputs:
            raise asyncio.CancelledError
        item = self.inputs.pop(0)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"input": item})

    async def post(self, path, json):
        assert path == "/api/operator/voice-events"
        self.events.append(json)
        return SimpleNamespace(raise_for_status=lambda: None)


def test_bridge_runs_console_input_like_a_stick_turn_with_the_same_stt(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import __main__ as voice, audio

    recording = b"webm bytes"
    http = FakeOperator([
        None,  # long poll timed out
        {"input_id": "i1", "origin": "console", "text": "wave at the judges", "speak": False},
        {"input_id": "i2", "origin": "console", "audio": base64.b64encode(recording).decode(),
         "mime": "audio/webm", "speak": True},
    ])
    args = SimpleNamespace(language="auto", no_speech=False, model=Path("ggml-small.bin"), agent="offline")
    bridge = voice.Bridge(args, http, None)
    decoded, heard, spoken, played = [], [], [], []

    def decode_recording(data, mime):
        decoded.append((data, mime))
        return b"\0\0" * audio.RATE  # one second of PCM, like a StickS3 recording

    def transcribe(pcm, model, language):
        heard.append((len(pcm), model, language))
        return "wave at the judges", "en"

    async def choose(text, language, turn_id, publish, metrics=None, on_text=None, on_confirmed=None):
        await publish("action", "arm.gesture.v1", capability="arm.gesture.v1", arguments={"name": "wave"})
        return "Simulation: gesture completed."

    class Played:
        returncode = 0

        async def wait(self):
            return 0

    async def afplay(*command):
        played.append(command[0])
        return Played()

    monkeypatch.setattr(audio, "decode_recording", decode_recording)
    monkeypatch.setattr(audio, "transcribe", transcribe)
    monkeypatch.setattr(audio, "speak", lambda text, language: spoken.append(text) or b"RIFF")
    monkeypatch.setattr(voice.asyncio, "create_subprocess_exec", afplay)
    monkeypatch.setattr(bridge, "choose", choose)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(voice.console_turns(bridge))

    assert decoded == [(recording, "audio/webm")]
    assert heard == [(audio.RATE * 2, Path("ggml-small.bin"), "auto")]
    typed, recorded = http.events[:3], http.events[3:]
    assert [(e["type"], e["text"]) for e in typed] == [
        ("voice.transcription", "wave at the judges"), ("voice.action", "arm.gesture.v1"),
        ("voice.response", "Simulation: gesture completed."),
    ]
    assert typed[0]["details"]["origin"] == typed[2]["details"]["origin"] == "console"
    assert typed[0]["details"]["source"] == "text"
    assert recorded[0]["details"]["source"] == "audio" and recorded[0]["details"]["origin"] == "console"
    assert "whisper_ms" in recorded[0]["details"]
    # The typed order asked for silence; the recorded one is spoken on the Mac.
    assert spoken == ["Simulation: gesture completed."]
    assert played == ["afplay"]


@pytest.mark.parametrize(("flags", "env", "mac_speaker", "exit_code"), [
    ([], "0", False, 0),
    (["--mac-speaker"], "0", True, 0),
    ([], "1", True, 0),
    (["--mac-speaker"], "0", True, 1),
])
def test_stick_speaker_routing(monkeypatch, tmp_path, flags, env, mac_speaker, exit_code):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import __main__ as voice, audio

    model = tmp_path / "model.bin"
    model.touch()
    monkeypatch.setattr(sys, "argv", ["voice", "--usb", "test-port", "--model", str(model),
                                     "--agent", "offline", "--profile", "simulation", "--language", "en", *flags])
    monkeypatch.setenv("PHYSICAL_OS_VOICE_MAC_SPEAKER", env)
    monkeypatch.setenv("PHYSICAL_OS_MCP_TOKEN", "mcp-token")
    monkeypatch.setenv("PHYSICAL_OS_OPERATOR_TOKEN", "operator-token")
    http = FakeOperator([])
    packets, played = [], []
    reply = "The gesture is complete."
    wav = b"RIFF"

    async def send(phase, **fields):
        packets.append((phase, fields))

    async def choose(*args):
        return reply

    async def wait():
        return exit_code

    async def afplay(executable, path):
        played.append((executable, path.read_bytes()))
        return SimpleNamespace(returncode=exit_code, wait=wait)

    async def run(args):
        bridge = voice.Bridge(args, http, None)
        monkeypatch.setattr(bridge, "choose", choose)
        await bridge.turn(pcm=b"\0\0" * audio.RATE, send=send)

    monkeypatch.setattr(voice, "run", run)
    monkeypatch.setattr(voice, "load_dotenv", lambda: None)
    monkeypatch.setattr(audio, "transcribe", lambda *args: ("Wave", "en"))
    monkeypatch.setattr(audio, "speak", lambda *args: wav)
    monkeypatch.setattr(audio, "duration", lambda _: 0)
    monkeypatch.setattr(voice.asyncio, "create_subprocess_exec", afplay)
    voice.main()

    assert packets[:3] == [("transcribing", {}), ("thinking", {}), ("reply", {"text": reply})]
    assert packets[-1] == ("done", {})
    if mac_speaker:
        assert packets[3:-1] == []
        assert played == [("afplay", wav)]
    else:
        assert packets[3:-1] == [("audio_begin", {"length": len(wav)}),
                                 ("audio", {"data": base64.b64encode(wav).decode()}), ("audio_end", {})]
        assert played == []
    response = http.events[-1]
    assert (response["type"], response["text"], response["details"]["origin"]) == ("voice.response", reply, "stick")
    assert response["details"].get("tts_error", False) == bool(exit_code)


def test_stick_and_console_turns_never_overlap(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import __main__ as voice

    bridge = voice.Bridge(SimpleNamespace(), None, None)
    active, overlaps = [], []

    async def turn(**kwargs):
        if active:
            overlaps.append(kwargs["origin"])
        active.append(kwargs["origin"])
        await asyncio.sleep(0.01)
        active.pop()

    monkeypatch.setattr(bridge, "_turn", turn)

    async def both():
        await asyncio.gather(bridge.turn(text="hi", send=object()), bridge.turn(text="hola", origin="console"))

    asyncio.run(both())
    assert overlaps == []


def test_a_catalog_phrase_gives_openclaw_the_complete_call(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import json
    from adapters.voice import agent

    arm = {"device_id": "rebot-arm-01", "connection_epoch": 2, "capabilities": [{
        "name": agent.GESTURE, "health": "ready", "input_schema": {"type": "object"},
        "properties": {"gestures": [{"name": "wave", "phrases": {"en": ["wave"]}}]}}]}
    prompt = agent.warm_prompt("wave at the judges", "en", [arm], "t1", "mission_1")
    line = next(line for line in prompt.splitlines() if "exactly these fields and no others" in line)
    assert json.loads(line[line.index("{"):]) == {
        "action": "capability.invoke", "mission_id": "mission_1", "idempotency_key": "voice:t1:invoke",
        "capability": agent.GESTURE, "device_id": "rebot-arm-01", "arguments": {"name": "wave"}, "connection_epoch": 2,
    }


def test_the_bridge_warms_the_gateway_before_taking_orders(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice import __main__ as voice, agent

    prompts = []

    class Warm:
        async def turn(self, prompt, metrics, on_text=None):
            prompts.append(prompt)
            metrics["tool_names"] = []
            return "OK"

    asyncio.run(voice.warm_up(Warm()))
    assert prompts and "Do not call any tool" in prompts[0]

    class Down:
        async def turn(self, prompt, metrics, on_text=None):
            raise agent.ToolError("Gateway gone")

    asyncio.run(voice.warm_up(Down()))  # a failed warm-up only costs speed


def test_the_demo_bridge_uses_its_gateway_and_falls_back_to_openclaw_per_turn(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.sim import console_voice

    settings = SimpleNamespace(data_dir=tmp_path, host="127.0.0.1", port=8000, mcp_token="m")
    command, env, mode = console_voice.bridge_command(settings, {"OPENCLAW_GATEWAY_PORT": "1234"})
    assert "--openclaw-warm" in command and "--console" in command and env["OPENCLAW_GATEWAY_PORT"] == "1234"
    assert mode.startswith("OpenClaw Gateway")

    monkeypatch.setattr(console_voice, "voice_environment", lambda settings: {"MODELBEST_API_KEY": "k"})
    command, _, mode = console_voice.bridge_command(settings)
    assert "--openclaw-local" in command and mode.startswith("OpenClaw per turn")

    monkeypatch.setattr(console_voice, "voice_environment", lambda settings: {})
    command, _, mode = console_voice.bridge_command(settings)
    assert command[-2:] == ["--agent", "offline"] and "plan B" in mode
    # Without a key there is no Gateway to start.
    assert asyncio.run(console_voice.start_gateway(settings, None)) == (None, None)
