from uuid import uuid4

from fastapi.testclient import TestClient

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
