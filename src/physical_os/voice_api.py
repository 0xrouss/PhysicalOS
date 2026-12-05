"""Local operator feed for voice turns, and the console's own way in to the voice bridge.

The voice bridge (`python -m adapters.voice`) owns speech-to-text, OpenClaw, its local plan B and the reply audio.
The console does not repeat any of that: it hands typed text or recorded audio to this inbox and the bridge takes
it as one more turn, exactly like a phrase from the StickS3.
"""

import asyncio
import base64
from collections import deque
from dataclasses import dataclass, field
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from .storage import Problem


router = APIRouter(prefix="/api/operator/voice-events")
inputs = APIRouter(prefix="/api/operator/voice-input")
MAX_AUDIO = 1_000_000  # ~10 s of browser Opus or AAC is tens of kB
BRIDGE_SEEN_S = 30  # a bridge long-polls every 20 s at most
INPUT_TTL_S = 20  # an order nobody picked up is not run later by surprise


@dataclass
class VoiceInbox:
    """Console input waiting for the voice bridge. In memory: a restart drops pending orders on purpose."""
    pending: deque = field(default_factory=deque)
    arrived: asyncio.Event = field(default_factory=asyncio.Event)
    last_poll: float | None = None

    def bridge_online(self) -> bool:
        return self.last_poll is not None and monotonic() - self.last_poll < BRIDGE_SEEN_S

    def put(self, item: dict) -> None:
        self.pending.append((monotonic(), item))
        self.arrived.set()

    async def take(self, wait_s: float) -> dict | None:
        self.last_poll = monotonic()
        deadline = monotonic() + wait_s
        while True:
            while self.pending:
                queued, item = self.pending.popleft()
                if monotonic() - queued < INPUT_TTL_S:
                    return item
            self.arrived.clear()
            remaining = deadline - monotonic()
            if remaining <= 0:
                return None
            try:
                await asyncio.wait_for(self.arrived.wait(), remaining)
            except TimeoutError:
                return None
            finally:
                self.last_poll = monotonic()


class TextInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=500)
    speak: bool = True


class VoiceEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn_id: UUID
    type: Literal["voice.transcription", "voice.decision", "voice.action", "voice.response"]
    language: Literal["es", "en", "zh"]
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
        "bridge_online": request.app.state.runtime.voice_inbox.bridge_online(),
    }


@inputs.post("", status_code=202)
async def submit(request: Request, speak: bool = Query(True)):
    """Typed text (JSON) or a recording (audio/*) from the console, for the voice bridge to run as a turn."""
    inbox = request.app.state.runtime.voice_inbox
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    item = {"input_id": str(uuid4()), "origin": "console"}
    if kind == "application/json":
        try:
            typed = TextInput.model_validate_json(await request.body())
        except ValidationError:
            raise Problem("INVALID_ARGUMENT", "Send text between 1 and 500 characters", status=422) from None
        text = " ".join(typed.text.split())
        if not text:
            raise Problem("INVALID_ARGUMENT", "Send text between 1 and 500 characters", status=422)
        item.update(text=text, speak=typed.speak)
    elif kind.startswith("audio/"):
        data = await request.body()
        if not 0 < len(data) <= MAX_AUDIO:
            raise Problem("INVALID_ARGUMENT", "Recording is empty or longer than about ten seconds", status=413)
        item.update(audio=base64.b64encode(data).decode(), mime=kind, speak=speak)
    else:
        raise Problem("INVALID_ARGUMENT", "Send JSON text or an audio recording", status=415)
    if not inbox.bridge_online():
        raise Problem("VOICE_BRIDGE_OFFLINE", "The voice bridge is not running", status=503)
    inbox.put(item)
    return {"input_id": item["input_id"]}


@inputs.get("/next")
async def take(request: Request, wait_ms: int = Query(20000, ge=0, le=20000)):
    """Long poll for the voice bridge: the next console input, or null after `wait_ms`."""
    return {"input": await request.app.state.runtime.voice_inbox.take(wait_ms / 1000)}
