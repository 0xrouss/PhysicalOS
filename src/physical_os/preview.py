"""Latest live-view frame per camera, kept in memory only: previews are never evidence."""

from dataclasses import dataclass, field
from time import monotonic

# A camera keeps streaming while the console fetched a frame this recently.
WATCH_GRACE_S = 4.0
# The console treats an older frame as a stalled stream.
STALE_AFTER_S = 3.0


@dataclass
class Frame:
    jpeg: bytes
    seq: int
    received: float


@dataclass
class Previews:
    frames: dict[str, Frame] = field(default_factory=dict)
    watched: dict[str, float] = field(default_factory=dict)

    def put(self, device_id: str, jpeg: bytes) -> bool:
        """Store a frame and tell the camera whether anyone is still watching."""
        previous = self.frames.get(device_id)
        self.frames[device_id] = Frame(jpeg, previous.seq + 1 if previous else 1, monotonic())
        return monotonic() - self.watched.get(device_id, 0.0) < WATCH_GRACE_S

    def watch(self, device_id: str) -> None:
        self.watched[device_id] = monotonic()

    def get(self, device_id: str) -> Frame | None:
        self.watch(device_id)
        frame = self.frames.get(device_id)
        if frame is None or monotonic() - frame.received > STALE_AFTER_S:
            return None
        return frame

    def drop(self, device_id: str) -> None:
        self.frames.pop(device_id, None)
