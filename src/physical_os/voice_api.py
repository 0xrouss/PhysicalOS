"""Local operator feed for voice turns."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, JsonValue


router = APIRouter(prefix="/api/operator/voice-events")


class VoiceEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn_id: UUID
    type: Literal["voice.transcription", "voice.decision", "voice.action", "voice.response"]
    language: Literal["es", "en"]
    text: str = Field(min_length=1, max_length=700)
    details: dict[str, JsonValue] = Field(default_factory=dict)


@router.post("", status_code=201)
async def publish(event: VoiceEvent, request: Request):
    store = request.app.state.runtime.store
    payload = event.model_dump(mode="json", exclude={"type"})
    with store.transaction():
        store.event(event.type, **payload)
        event_id = store.cursor()
    return {"event_id": event_id}


@router.get("")
async def read(request: Request, after_event_id: int = Query(0, ge=0)):
    store = request.app.state.runtime.store
    rows = store.rows(
        "SELECT event_id, type, created_at, payload FROM events "
        "WHERE event_id>? AND type LIKE 'voice.%' ORDER BY event_id LIMIT 101",
        (after_event_id,),
    )
    events = [
        {"event_id": row["event_id"], "type": row["type"], "created_at": row["created_at"], **row["payload"]}
        for row in rows[:100]
    ]
    return {
        "events": events,
        "next_event_id": events[-1]["event_id"] if events else after_event_id,
        "has_more": len(rows) > 100,
    }
