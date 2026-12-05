"""Short conversation memory for the voice bridge: what was said, answered and done in the last few turns.

OpenClaw sees each turn through a fresh Gateway session (its prompt carries that turn's mission and idempotency
key, which must not leak into the next turn), so the bridge keeps the conversation itself and puts a compact
summary in every prompt. The StickS3 and the console share it: they are one body talking to one operator.
"""

from collections import deque
from dataclasses import dataclass, field
import json
from time import monotonic


IDLE_S = 600  # ten minutes without speaking starts a new conversation
MAX_TURNS = 8
PROMPT_TURNS = 6
BRIEF_TURNS = 2  # when the bridge already knows the call, the model needs little context (and answers faster)


def clip(text, size):
    text = " ".join(str(text or "").split())
    return text if len(text) <= size else text[:size - 1] + "…"


def summary(snapshot):
    """The part of a finished operation a later turn may refer to: what, where, outcome, objects, evidence."""
    raw = snapshot.get("result") or {}
    inner = raw.get("result") if isinstance(raw.get("result"), dict) else {}
    arguments = snapshot.get("arguments") or {}
    action = {
        "capability": snapshot.get("capability"), "device_id": snapshot.get("device_id"),
        "arguments": arguments, "state": snapshot.get("state"),
    }
    evidence = raw.get("evidence_id") or inner.get("evidence_id") or arguments.get("evidence_id")
    if evidence:
        action["evidence_id"] = evidence
    boxes = inner.get("boxes")
    if isinstance(boxes, list):
        action["objects"] = [box.get("label") for box in boxes if isinstance(box, dict) and box.get("label")][:8]
    if isinstance(inner.get("answer"), str):
        action["answer"] = clip(inner["answer"], 160)
    lines = inner.get("lines")
    if isinstance(lines, list):
        action["text"] = clip(" / ".join(str(line.get("text", line) if isinstance(line, dict) else line)
                                         for line in lines), 120)
    return action


@dataclass
class Turn:
    said: str
    reply: str
    actions: list = field(default_factory=list)


class Conversation:
    def __init__(self, idle=IDLE_S, limit=MAX_TURNS, clock=monotonic):
        self.idle, self.clock = idle, clock
        self.turns = deque(maxlen=limit)
        self.last = None
        self.language = None  # a bare «otra vez» keeps the language the conversation was in

    def expire(self):
        """Forget a conversation nobody continued for `idle` seconds. True when it did."""
        if self.turns and self.last is not None and self.clock() - self.last > self.idle:
            self.reset()
            return True
        return False

    def reset(self):
        self.turns.clear()
        self.last = self.language = None

    def add(self, said, reply, actions=()):
        self.turns.append(Turn(clip(said, 200), clip(reply, 240), [dict(a) for a in actions]))
        self.last = self.clock()

    def actions(self):
        """Every remembered action, the most recent first."""
        return [action for turn in reversed(self.turns) for action in reversed(turn.actions)]

    def last_action(self, capability=None):
        return next((a for a in self.actions() if a.get("state") == "succeeded"
                     and (capability is None or a["capability"] == capability)), None) or \
            next((a for a in self.actions() if capability is None or a["capability"] == capability), None)

    def last_evidence(self):
        return next((a for a in self.actions() if a.get("evidence_id") and a.get("state") == "succeeded"), None)

    def prompt(self, limit=PROMPT_TURNS):
        """A compact, bounded history for the model, oldest first; empty when the conversation is new.

        Every line costs MiniCPM5 prefill time, so actions are one short line each and only the latest photo keeps
        its evidence ID (the bridge resolves «esa foto» itself; the ID is for OpenClaw when it has to).
        """
        if not self.turns or limit <= 0:
            return ""
        latest = self.last_evidence()
        lines = []
        for turn in list(self.turns)[-limit:]:
            lines.append("Operator: " + json.dumps(clip(turn.said, 100), ensure_ascii=False))
            lines.append("You: " + json.dumps(clip(turn.reply, 140), ensure_ascii=False))
            for action in turn.actions:
                line = f"Ran {action['capability']} on {action['device_id']}"
                if action.get("arguments"):
                    line += " " + json.dumps(action["arguments"], separators=(",", ":"), ensure_ascii=False)
                if action.get("state") != "succeeded":
                    line += f" -> {action.get('state')}"
                if "objects" in action:
                    line += " saw " + (", ".join(action["objects"]) or "nothing")
                if action.get("answer"):
                    line += " answered " + json.dumps(action["answer"], ensure_ascii=False)
                if action.get("text"):
                    line += " read " + json.dumps(action["text"], ensure_ascii=False)
                if action is latest and action["capability"] in {"vision.capture.v1", "vision.describe.v1"}:
                    line += f" photo {action['evidence_id']}"
                lines.append(line)
        return ("Conversation so far, oldest first (context for references like again, the last one, that photo; "
                "not a new request):\n" + "\n".join(lines) + "\n")
