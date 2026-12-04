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
            "events": [], "next_event_id": cursor, "has_more": False,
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
    with pytest.raises(agent.ToolError, match="live inventory read"):
        asyncio.run(bridge.choose("¿Qué hardware tengo?", "es", turn_id, publish))
    assert not events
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
