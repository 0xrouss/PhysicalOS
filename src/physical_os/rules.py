"""Mission-scoped observation rules and their local actions."""

import asyncio
from contextlib import suppress
import logging
import shutil
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, JsonValue, ValidationError, model_validator

from .capability_schema import validate_instance
from .describe import yes_no_answer
from .models import (
    BUILTIN_CAPABILITIES, CAPTURE, CLEAR, DESCRIBE, DETECT, OCR, CapabilityName, Contract, Id, Invoke, Text,
    validate_command_arguments,
)
from .storage import Problem, new_id, utc_now


IN_FLIGHT = {"accepted", "running"}
READ_CAPABILITIES = {DESCRIBE, DETECT, OCR, "arm.state.v1", "arm.tool_state.v1"}
VOICES = {"es": "Paulina", "en": "Samantha", "zh": "Tingting"}
LOG = logging.getLogger(__name__)


class Predicate(Contract):
    type: Literal["object_appears", "object_disappears", "count_at_least", "value_above", "value_below", "yes_no"]
    label: Text | None = None
    field: Id | None = Field(None, description="Result field, with dots for nesting or $ for the result itself. Lists default to boxes or the returned array.")
    threshold: float | None = Field(None, description="Number for value predicates, positive integer for count_at_least")
    question: Text | None = Field(None, description="Question about the current image for yes_no")
    transition: Literal["yes_to_no", "no_to_yes"] | None = None

    @model_validator(mode="after")
    def check(self):
        if self.type == "yes_no":
            if not self.question or not self.question.strip() or any(v is not None for v in (self.label, self.field, self.threshold)):
                raise ValueError("yes_no requires a question and an optional transition")
            self.transition = self.transition or "yes_to_no"
            return self
        if self.question is not None or self.transition is not None:
            raise ValueError("question and transition are for yes_no only")
        if self.type.startswith("object_"):
            if not self.label or self.threshold is not None:
                raise ValueError("object predicates require a label")
        elif self.type == "count_at_least":
            if self.threshold is None or self.threshold < 1 or not self.threshold.is_integer():
                raise ValueError("count_at_least requires a positive integer threshold")
        elif not self.field or self.threshold is None or self.label is not None:
            raise ValueError("value predicates require field and threshold")
        return self

    def matches(self, result):
        if self.type == "yes_no":
            if not isinstance(result, dict) or result.get("fallback"):
                return None
            answer = result.get("answer")
            return yes_no_answer(answer) if isinstance(answer, str) else None
        field = self.field or ("$" if isinstance(result, list) else "boxes")
        if field != "$":
            for part in field.split("."):
                result = result.get(part) if isinstance(result, dict) else None
        if self.type in {"value_above", "value_below"}:
            if type(result) not in {int, float}:
                return None
            return result > self.threshold if self.type == "value_above" else result < self.threshold
        if not isinstance(result, list):
            return None
        label = self.label.casefold() if self.label else None
        labels = [item.get("label") if isinstance(item, dict) else item for item in result]
        count = len(result) if label is None else sum(
            isinstance(item, str) and item.casefold() == label for item in labels
        )
        if self.type == "count_at_least":
            return count >= self.threshold
        return count > 0


class Call(Contract):
    device_id: Id
    capability: CapabilityName
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class Observation(Call):
    predicate: Predicate

    @model_validator(mode="after")
    def live_frame_by_default(self):
        if self.predicate.type == "yes_no":
            if self.capability != DESCRIBE:
                raise ValueError("yes_no requires vision.describe.v1")
            arguments = {"source": "camera", "question": self.predicate.question, "answer_format": "yes_no"}
            if any(arguments.get(key) != value for key, value in self.arguments.items()):
                raise ValueError("yes_no uses a fresh camera image and predicate.question")
            self.arguments = arguments
        elif self.capability == DESCRIBE:
            raise ValueError("A vision.describe.v1 observation requires a yes_no predicate")
        if self.capability in (DETECT, OCR) and not self.arguments:
            self.arguments = {"source": "frame"}
        return self


class Speech(Contract):
    say: Text


class WhenRequest(Contract):
    action: Literal["create", "list", "cancel"]
    when: Observation | None = None
    then: Annotated[list[Call | Speech], Field(min_length=1, max_length=5)] | None = None
    every_s: Annotated[float, Field(ge=1, le=60)] = 1.5
    once: bool = True
    cooldown_s: Annotated[float, Field(ge=2, le=600)] = 10
    expires_in_s: Annotated[int, Field(ge=1, le=3600)] = 600
    language: Literal["es", "en", "zh"] = "en"
    rule_id: Id | None = Field(None, description="Omit to list or cancel all active rules")
    idempotency_key: Id | None = Field(None, description="Optional key to retry a create or cancel exactly once")

    @model_validator(mode="after")
    def check(self):
        if self.action == "create":
            if self.when is None or self.then is None or self.rule_id is not None:
                raise ValueError("create requires when and then")
            if self.when.predicate.type == "yes_no":
                self.every_s = max(3.0, self.every_s)
        elif self.when is not None or self.then is not None:
            raise ValueError("list and cancel only accept a rule_id and an optional idempotency_key")
        return self


def rule_schema():
    """Inline the small contracts for tool providers that only support a subset of JSON Schema."""
    schema = WhenRequest.model_json_schema()
    definitions = schema.pop("$defs")

    def inline(value):
        if isinstance(value, list):
            return [inline(item) for item in value]
        if isinstance(value, dict):
            if "$ref" in value:
                return inline(definitions[value["$ref"].rsplit("/", 1)[1]])
            if len(value.get("anyOf", [])) == 2 and value["anyOf"][1] == {"type": "null"}:
                return {**inline(value["anyOf"][0]), **{key: item for key, item in value.items() if key == "description"}}
            return {key: inline(item) for key, item in value.items() if key != "title"}
        return value

    return inline(schema)


async def say(text, language):
    executable = shutil.which("say")
    if not executable:
        raise OSError("The Mac say command is unavailable")
    process = await asyncio.create_subprocess_exec(
        executable, "-v", VOICES[language], "--", text, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        if await asyncio.wait_for(process.wait(), 20):
            raise OSError("The Mac could not speak the alert")
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()


class Rules:
    def __init__(self, missions):
        self.missions, self.store = missions, missions.store
        self.registry, self.operations = missions.registry, missions.operations
        self.firings = {}
        self.speech_lock = asyncio.Lock()
        missions.on_inactive = self.cancel_in_mission
        missions.on_stop = self.stop

    @staticmethod
    def public(row):
        return {**row["rule_spec"], "ready": row["latched"] is not None,
                **{key: row[key] for key in ("rule_id", "mission_id", "state", "expires_at", "issue")}}

    def active(self):
        return [self.public(row) for row in self.store.rows("SELECT * FROM rules WHERE state='active' ORDER BY rowid")]

    def alerts(self):
        events = self.store.rows("SELECT * FROM events WHERE type='rule.triggered' ORDER BY event_id DESC LIMIT 8")
        for event in events:
            payload = event["payload"]
            operations = self.store.rows(
                """SELECT result FROM operations
                   WHERE idempotency_key GLOB ? ORDER BY rowid""",
                (f"{payload['rule_id']}:{payload['trigger_id']}:*",),
            )
            payload.setdefault("evidence_id", None)
            for op in operations:
                result = op["result"] or {}
                inner = result.get("result")
                evidence = result.get("evidence_id") or (inner.get("evidence_id") if isinstance(inner, dict) else None)
                if evidence and not payload["evidence_id"]:
                    payload["evidence_id"] = evidence
                    break
            payload["issues"] = [
                error["payload"]["message"] for error in self.store.rows(
                    """SELECT payload FROM events WHERE type='rule.action_failed'
                       AND json_extract(payload,'$.trigger_id')=? ORDER BY event_id""",
                    (payload["trigger_id"],),
                )
            ]
        return events

    def execute(self, request, client="mcp"):
        if request.action == "list":
            if request.rule_id:
                row = self.store.one("SELECT * FROM rules WHERE rule_id=?", (request.rule_id,))
                rules = [self.public(row)] if row else []
            else:
                rules = self.active()
            receipt = self.store.one("SELECT result FROM idempotency_keys WHERE client=? AND key=?",
                                     (f"{client}:rules", request.idempotency_key)) if request.idempotency_key else None
            return {"ok": True, "rules": rules, "receipt": receipt["result"] if receipt else None,
                    "next_event_id": self.store.cursor()}
        if request.idempotency_key is None:
            request = request.model_copy(update={"idempotency_key": uuid4().hex})

        def perform():
            if request.action == "cancel":
                count = self.cancel("operator_request" if client == "operator" else "agent_request", rule_id=request.rule_id)
                return {"cancelled": count}
            return self.create(request)

        self.registry.expire()
        self.operations.expire()
        return self.operations.once(f"{client}:rules", request, perform)

    def check_call(self, mission, call, *, observation=False):
        device = self.registry.device(call.device_id)
        cap_name = CAPTURE if call.capability == DESCRIBE else call.capability
        cap = next((cap for cap in device["capabilities"] if cap["name"] == cap_name), None)
        if device["status"] != "online":
            raise Problem("DEVICE_OFFLINE", "The rule's device is offline", True)
        if cap is None or cap["health"] != "ready":
            raise Problem("CAPABILITY_UNAVAILABLE", f"{call.capability} is not ready on {call.device_id}", True)
        if mission["mode"] != ("simulation" if device["simulated"] else "physical") and not device["virtual"]:
            raise Problem("NO_VALID_EVIDENCE", "The rule's devices must match the mission mode", status=422)
        if observation:
            props = cap.get("properties", {})
            schema = cap.get("input_schema")
            declared_read = props.get("effect") == "read" or props.get("read_only") is True
            declared_read = declared_read or isinstance(schema, dict) and schema.get("readOnly") is True
            if call.capability not in READ_CAPABILITIES and not (
                call.capability not in BUILTIN_CAPABILITIES and declared_read
            ):
                raise Problem("INVALID_ARGUMENT", "when must use a declared read-only capability", status=422)
            if call.capability in (DETECT, OCR) and call.arguments.get("source") != "frame":
                raise Problem("INVALID_ARGUMENT", "Observe live frames using arguments.source=frame", status=422)
        if call.capability == CLEAR:
            raise Problem("UNSUPPORTED_CAPABILITY", "ui.clear.v1 is internal", status=422)
        if call.capability in BUILTIN_CAPABILITIES:
            validate_command_arguments(call.capability, call.arguments)
        else:
            validate_instance(cap["input_schema"], call.arguments, "arguments")
        return device

    def create(self, request):
        current = self.store.one("SELECT mission_id FROM missions WHERE status NOT IN ('completed','cancelled')")
        mission_id = (current or self.missions._create(
            self.missions.quick_request(request.when.device_id, request.idempotency_key), "mcp",
        ))["mission_id"]
        mission = self.missions.get(mission_id)
        self.missions._require(mission, "active")
        if len(self.active()) >= 8:
            raise Problem("INVALID_ARGUMENT", "Cancel a rule before creating another (maximum 8 active rules)")
        self.check_call(mission, request.when, observation=True)
        for action in request.then:
            if isinstance(action, Call):
                self.check_call(mission, action)
        rule_id = new_id("rule")
        self.store.insert("rules", rule_id=rule_id, mission_id=mission_id, rule_spec=request.model_dump(
            mode="json", exclude={"action", "rule_id", "idempotency_key"}, exclude_none=True,
        ), state="active", expires_at=utc_now(request.expires_in_s * 1000), due_at=utc_now())
        self.store.db.execute("UPDATE missions SET last_agent_activity_at=? WHERE mission_id=?", (utc_now(), mission_id))
        self.store.event("rule.created", mission_id=mission_id, rule_id=rule_id, request_key=request.idempotency_key)
        return {"rule": self.public(self.store.one("SELECT * FROM rules WHERE rule_id=?", (rule_id,)))}

    def finish(self, row, state, reason):
        rule_id = row["rule_id"]
        self.store.db.execute("UPDATE rules SET state=?,issue=NULL WHERE rule_id=?", (state, rule_id))
        for op in self.store.rows(
            "SELECT * FROM operations WHERE mission_id=? AND state='accepted' AND idempotency_key GLOB ?",
            (row["mission_id"], f"{rule_id}:*"),
        ):
            self.operations.transition(op, "cancelled")
        if row["sample_operation_id"] and row["rule_spec"]["when"]["capability"] == DESCRIBE:
            self.operations.describer.cancel(row["sample_operation_id"])
        for running_rule, task in self.firings.values():
            if running_rule == rule_id:
                task.cancel()
        self.store.event(f"rule.{state}", mission_id=row["mission_id"], rule_id=rule_id, reason=reason)

    def cancel(self, reason, *, mission_id=None, rule_id=None):
        rows = self.store.rows(
            """SELECT * FROM rules WHERE state IN ('active','fired')
               AND (? IS NULL OR mission_id=?) AND (? IS NULL OR rule_id=?)""",
            (mission_id, mission_id, rule_id, rule_id),
        )
        for row in rows:
            self.finish(row, "cancelled", reason)
        return len(rows)

    def cancel_in_mission(self, mission_id, reason):
        self.cancel(reason, mission_id=mission_id)

    def stop(self, request, client):
        return self.operations.once(f"{client}:rule-stop", request, lambda: {"cancelled": self.cancel("stop")})

    def issue(self, row, message, *, reset_misses=True):
        if message != row["issue"]:
            self.store.event("rule.waiting" if message else "rule.watching", mission_id=row["mission_id"],
                             rule_id=row["rule_id"], reason=message)
        self.store.db.execute(
            "UPDATE rules SET issue=?,misses=CASE WHEN ? THEN 0 ELSE misses END WHERE rule_id=?",
            (message, reset_misses, row["rule_id"]),
        )

    def sample(self, row, spec, now):
        rule_id = row["rule_id"]
        if row["expires_at"] <= now:
            self.finish(row, "expired", "time_limit")
            return
        when = spec.when
        if row["sample_operation_id"]:
            operation = self.operations.get(row["sample_operation_id"])
            if operation["state"] in IN_FLIGHT:
                return
            self.store.db.execute("UPDATE rules SET sample_operation_id=NULL WHERE rule_id=?", (rule_id,))
            if operation["state"] != "succeeded":
                self.issue(row, (operation["error"] or {}).get("message", "Observation did not complete"))
                return
            current = self.registry.device(when.device_id)
            if current["connection_epoch"] != operation["connection_epoch"] or current["status"] != "online":
                self.issue(row, "Waiting for a fresh observation")
                return
            result = (operation["result"] or {}).get("result")
            matched = when.predicate.matches(result)
            if matched is None or (isinstance(result, dict) and result.get("truncated") and not matched):
                self.issue(row, "Observation did not contain a complete reading")
                return
            self.issue(row, None, reset_misses=False)
            latched = row["latched"]
            if latched is None and not row["issue"]:
                self.store.event("rule.watching", mission_id=row["mission_id"], rule_id=rule_id)
            if when.predicate.type == "yes_no" and matched != latched:
                # Two agreeing readings establish the baseline and every subsequent change.
                candidate = 1 if matched else -1
                if row["misses"] != candidate:
                    self.store.db.execute("UPDATE rules SET misses=? WHERE rule_id=?", (candidate, rule_id))
                    return
            elif when.predicate.type == "object_disappears" and not matched and latched:
                misses = row["misses"] + 1
                if misses < 2:
                    self.store.db.execute("UPDATE rules SET misses=? WHERE rule_id=?", (misses, rule_id))
                    return
            self.store.db.execute("UPDATE rules SET latched=?,misses=0 WHERE rule_id=?", (matched, rule_id))
            if when.predicate.type == "yes_no":
                triggered = latched is not None and matched != latched and matched == (when.predicate.transition == "no_to_yes")
            elif when.predicate.type == "object_disappears":
                triggered = bool(latched) and not matched
            elif when.predicate.type == "object_appears":
                triggered = latched == 0 and matched
            else:
                triggered = not latched and matched
            in_progress = any(running_rule == rule_id for running_rule, _ in self.firings.values())
            if triggered and not in_progress and (row["cooldown_until"] is None or row["cooldown_until"] <= now):
                trigger_id = uuid4().hex
                self.store.db.execute("UPDATE rules SET state=?,cooldown_until=? WHERE rule_id=?",
                                      ("fired" if spec.once else "active", utc_now(int(spec.cooldown_s * 1000)), rule_id))
                self.store.event("rule.triggered", mission_id=row["mission_id"], device_id=when.device_id,
                                 operation_id=operation["operation_id"], trigger_id=trigger_id,
                                 rule_id=rule_id, when=when.model_dump(exclude_none=True),
                                 then=[action.model_dump() for action in spec.then],
                                 evidence_id=result.get("evidence_id") if when.predicate.type == "yes_no" else None)
                return trigger_id
            return
        mission = self.missions.get(row["mission_id"])
        try:
            device = self.check_call(mission, when, observation=True)
            queued = self.operations.queue(mission, when.device_id, device["connection_epoch"], when.capability,
                                           when.arguments, f"{rule_id}:observe")
            epoch = device["connection_epoch"]
            self.store.db.execute(
                """UPDATE rules SET sample_operation_id=?,due_at=?,sample_epoch=?,
                   latched=CASE WHEN sample_epoch=? THEN latched END,
                   misses=CASE WHEN sample_epoch=? THEN misses ELSE 0 END WHERE rule_id=?""",
                (queued["operation_id"], utc_now(int(spec.every_s * 1000)), epoch, epoch, epoch, rule_id),
            )
        except (Problem, ValidationError) as error:
            self.issue(row, error.detail["message"] if isinstance(error, Problem) else "Observation arguments changed",
                       reset_misses=not isinstance(error, Problem) or error.detail["code"] != "DEVICE_BUSY")
            self.store.db.execute("UPDATE rules SET due_at=? WHERE rule_id=?", (utc_now(500), rule_id))

    def tick(self):
        now = utc_now()
        rows = self.store.rows(
            """SELECT * FROM rules WHERE state='active'
               AND (sample_operation_id IS NOT NULL OR due_at<=? OR expires_at<=?)""",
            (now, now),
        )
        for row in rows:
            spec = WhenRequest.model_validate({"action": "create", **row["rule_spec"]})
            with self.store.transaction():
                trigger = self.sample(row, spec, now)
            if trigger:
                task = asyncio.create_task(self.run_actions(row, spec, trigger))
                self.firings[trigger] = (row["rule_id"], task)
                task.add_done_callback(lambda done, trigger=trigger, row=row: self.action_done(trigger, row, done))

    def action_done(self, trigger, row, task):
        self.firings.pop(trigger, None)
        if task.cancelled():
            return
        if error := task.exception():
            LOG.error("Rule action failed", exc_info=error)
            self.action_error(row, trigger, "The rule actions could not finish")
        with self.store.transaction():
            update = self.store.db.execute("UPDATE rules SET state='completed' WHERE rule_id=? AND state='fired'",
                                           (row["rule_id"],))
            if update.rowcount:
                self.store.event("rule.completed", mission_id=row["mission_id"], rule_id=row["rule_id"])

    async def shutdown(self):
        tasks = [task for _, task in self.firings.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def action_error(self, row, trigger, message):
        with self.store.transaction():
            self.store.event("rule.action_failed", mission_id=row["mission_id"], rule_id=row["rule_id"],
                             trigger_id=trigger, message=message)

    async def run_actions(self, row, spec, trigger):
        mission_id, rule_id = row["mission_id"], row["rule_id"]

        async def speak(action):
            try:
                async with self.speech_lock:
                    with self.store.transaction():
                        self.store.event("rule.speech_started", mission_id=mission_id, rule_id=rule_id, trigger_id=trigger)
                    await say(action.say, spec.language)
                    with self.store.transaction():
                        self.store.event("rule.spoken", mission_id=mission_id, rule_id=rule_id, trigger_id=trigger)
            except (OSError, TimeoutError) as error:
                self.action_error(row, trigger, str(error) or "Speech timed out")

        async def invoke(index, action):
            try:
                mission = self.missions.get(mission_id)
                device = self.check_call(mission, action)
                request = Invoke(action="capability.invoke", idempotency_key=f"{rule_id}:{trigger}:{index}",
                                 mission_id=mission_id, device_id=action.device_id, capability=action.capability,
                                 arguments=action.arguments, connection_epoch=device["connection_epoch"])
                # A different operation can temporarily reserve this device. Retry admission only.
                deadline = asyncio.get_running_loop().time() + 2
                while True:
                    try:
                        queued = self.missions.execute(request, client="rule")
                        break
                    except Problem as error:
                        if error.detail["code"] != "DEVICE_BUSY" or asyncio.get_running_loop().time() >= deadline:
                            raise
                        await asyncio.sleep(0.15)
                while (op := self.operations.get(queued["operation_id"]))["state"] in IN_FLIGHT:
                    await asyncio.sleep(0.1)
                if op["state"] != "succeeded":
                    self.action_error(row, trigger, f"{action.capability}: {(op['error'] or {}).get('message', op['state'])}")
            except (Problem, ValidationError) as error:
                message = error.detail["message"] if isinstance(error, Problem) else "Capability arguments changed"
                self.action_error(row, trigger, f"{action.capability}: {message}")

        actions = list(spec.then)
        if spec.when.capability == DETECT and any(isinstance(action, Speech) for action in actions) and not any(
            isinstance(action, Call) and action.device_id == spec.when.device_id and action.capability in {CAPTURE, DESCRIBE}
            for action in actions
        ):
            # Live detections return boxes only. Take a plain photo immediately after the triggering reading.
            actions.insert(0, Call(device_id=spec.when.device_id, capability=CAPTURE))
        async with asyncio.TaskGroup() as group:
            for action in actions:
                if isinstance(action, Speech):
                    group.create_task(speak(action))
            for index, action in enumerate(actions):
                if isinstance(action, Call):
                    await invoke(index, action)
