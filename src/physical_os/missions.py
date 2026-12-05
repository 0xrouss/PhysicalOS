"""Mission progress, physical evidence and session-bound human decisions."""

from .models import (
    Cancel, CancelInteraction, CreateMission, HumanResponse, Invoke, ListInput, Note, Pause,
    RequestApproval, Resume,
)
from .storage import CAMERA, Problem, new_id, packed, utc_now


TERMINAL = {"completed", "cancelled"}
# The live console opens this mission for manual actions; an agent's mission.create supersedes it.
CONSOLE_GOAL = "Operator console session: manual actions from the PhysicalOS screen."
# capability.invoke without mission_id opens this mission; any later mission.create supersedes it.
QUICK_GOAL = "Agent quick actions: capability calls without a mission."
VOICE_GOAL = "Voice turn: "


def fixture_for(fixture_id):
    try:
        from .verification import load_fixture
        return load_fixture(fixture_id)
    except (ModuleNotFoundError, FileNotFoundError) as error:
        raise Problem("NO_VALID_EVIDENCE", "Install the verification module and mission fixture", True, 503) from error


class Missions:
    def __init__(self, store, registry, operations, settings):
        self.store, self.registry, self.operations, self.settings = store, registry, operations, settings
        self.operations.validate_view = self.accept_view
        self.operations.on_presentation_failure = self.presentation_failed
        self.registry.on_session_loss = self.session_lost
        self.on_inactive = None
        self.on_stop = None

    def get(self, mission_id):
        mission = self.store.one("SELECT * FROM missions WHERE mission_id=?", (mission_id,))
        if not mission:
            raise Problem("INVALID_ARGUMENT", "Unknown mission", status=404)
        return mission

    def latest(self):
        item = self.store.one("SELECT mission_id FROM missions ORDER BY rowid DESC LIMIT 1")
        return self.snapshot(item["mission_id"]) if item else None

    def view_rows(self, mission_id):
        return self.store.rows(
            """SELECT v.view, v.evidence_id, v.sha256, e.storage_path FROM mission_views v
               JOIN evidences e ON v.evidence_id=e.evidence_id WHERE v.mission_id=?""", (mission_id,),
        )

    def missing_files(self, views):
        return [view["evidence_id"] for view in views if not (self.store.files / view["storage_path"]).is_file()]

    def snapshot(self, mission_id):
        mission = self.get(mission_id)
        rows = self.view_rows(mission_id)
        accepted = {row["view"]: row["evidence_id"] for row in rows}
        missing = [view for view in fixture_for(mission["fixture_id"]).views if view not in accepted]
        pending = self.store.rows("SELECT * FROM interactions WHERE mission_id=? AND state='pending' ORDER BY rowid", (mission_id,))
        devices = self.registry.inventory(ListInput(online_only=False))["devices"]
        blockers = []
        if self.missing_files(rows):
            blockers.append("evidence_file_missing")
        if mission["status"] not in TERMINAL:
            if pending:
                blockers.append("waiting_for_human")
            has_camera = any(
                d["status"] == "online" and (mission["mode"] == "simulation" or not d["simulated"])
                and any(cap["name"] == CAMERA and cap["health"] == "ready" for cap in d["capabilities"]) for d in devices
            )
            if missing and not has_camera:
                blockers.append("no_camera_available")
        inflight = self.store.rows(
            """SELECT operation_id, device_id, capability, state, eligible_for_progress
               FROM operations WHERE mission_id=? AND state IN ('accepted','running','unknown') ORDER BY rowid""",
            (mission_id,),
        )
        evidence = self.store.rows(
            """SELECT evidence_id,operation_id,device_id,target_view,received_at,mime_type,width,height,simulated,validation
               FROM evidences WHERE mission_id=? AND evidence_id IN (SELECT evidence_id FROM mission_views)
               ORDER BY rowid""", (mission_id,),
        )
        return dict(mission, accepted_views=accepted, missing_views=missing, blockers=blockers,
                    shared_with_rules=self.has_rules(mission_id),
                    pending_interactions=pending, in_flight_operations=inflight, devices=devices, evidences=evidence)

    def _state(self, mission_id, status, reason=None):
        self.store.db.execute("UPDATE missions SET status=?,reason=?,updated_at=? WHERE mission_id=?",
                              (status, reason, utc_now(), mission_id))
        if status != "active" and self.on_inactive:
            self.on_inactive(mission_id, reason or status)
        self.store.event(f"mission.{status}", mission_id=mission_id, reason=reason)

    def _require(self, mission, *states):
        if mission["status"] not in states:
            raise Problem("MISSION_NOT_ACTIVE", f"Mission is {mission['status']}")

    def has_rules(self, mission_id):
        return self.store.one(
            "SELECT 1 FROM rules WHERE mission_id=? AND state IN ('active','fired') LIMIT 1", (mission_id,),
        ) is not None

    def _create(self, request, client):
        prior = self.store.one("SELECT * FROM missions WHERE status NOT IN ('completed','cancelled')")
        has_rules = prior and request.goal_text.startswith(VOICE_GOAL) and self.has_rules(prior["mission_id"])
        if prior and not has_rules and (
            prior["goal_text"] == QUICK_GOAL or prior["goal_text"] == CONSOLE_GOAL and client != "operator"
        ):
            self._state(prior["mission_id"], "cancelled", "superseded_by_agent")
            self.cancel_work(prior["mission_id"], "superseded_by_agent")
        elif prior:
            goal = " ".join(prior["goal_text"].split())[:80]
            raise Problem("MISSION_BUSY", f"Mission {prior['mission_id']} is still {prior['status']} (goal: {goal!r}). "
                          "Read it with physical_status and continue it, or close it with mission.cancel if it is obsolete.",
                          mission_id=prior["mission_id"])
        fixture = fixture_for(request.fixture_id)
        mission_id, now = new_id("mission"), utc_now()
        self.store.insert("missions", mission_id=mission_id, template_id=request.template_id, fixture_id=request.fixture_id,
                          object_id=fixture.object_id, goal_text=request.goal_text, mode=request.mode, status="active",
                          result_revision=0, created_at=now, updated_at=now)
        self.store.event("mission.created", mission_id=mission_id, mode=request.mode)
        return {"mission_id": mission_id, "state": "active"}

    def quick_mission(self, device_id, idempotency_key):
        """The open mission, or a new quick-actions mission in the device's mode, for a call without mission_id."""
        prior = self.store.one("SELECT mission_id FROM missions WHERE status NOT IN ('completed','cancelled')")
        if prior:
            return prior["mission_id"]
        return self.execute(self.quick_request(device_id, f"{idempotency_key}:quick-mission"))["mission_id"]

    def quick_request(self, device_id, key):
        mode = "simulation" if self.registry.device(device_id)["simulated"] else "physical"
        return CreateMission(action="mission.create", idempotency_key=key, template_id="document_three_views",
                             fixture_id="three_faces_v1", goal_text=QUICK_GOAL, mode=mode)

    def execute(self, request, client="mcp"):
        self.registry.expire()
        self.operations.expire()
        self.expire()
        if isinstance(request, Invoke) and request.capability == "arm.stop.v1" and self.on_stop:
            self.on_stop(request, client)

        def perform():
            result = self._apply(request, client)
            if client == "mcp":
                self.store.db.execute("UPDATE missions SET last_agent_activity_at=? WHERE mission_id=?",
                                      (utc_now(), result["mission_id"]))
            return result
        return self.operations.once(client, request, perform)

    def _apply(self, request, client):
        if isinstance(request, CreateMission):
            return self._create(request, client)
        mission_id = request.mission_id
        mission = self.get(mission_id)
        if isinstance(request, Note):
            for op_id in request.related_operation_ids:
                if self.operations.get(op_id)["mission_id"] != mission_id:
                    raise Problem("INVALID_ARGUMENT", "A related operation belongs to another mission", status=422)
            self.store.event("agent.note", mission_id=mission_id, text=request.text,
                             related_operation_ids=request.related_operation_ids)
            return {"mission_id": mission_id, "state": mission["status"]}
        if isinstance(request, (Pause, Cancel)):
            self._require(mission, "active", "paused", "awaiting_approval")
            state = "paused" if isinstance(request, Pause) else "cancelled"
            self._state(mission_id, state, request.reason)
            self.cancel_work(mission_id, request.reason)
            return {"mission_id": mission_id, "state": state}
        if isinstance(request, Resume):
            self._require(mission, "paused")
            self._state(mission_id, "active")
            return {"mission_id": mission_id, "state": "active"}
        if isinstance(request, CancelInteraction):
            interaction = self.store.one("SELECT * FROM interactions WHERE interaction_id=? AND mission_id=?",
                                         (request.interaction_id, mission_id))
            if not interaction or interaction["state"] != "pending":
                raise Problem("STALE_INTERACTION", "Interaction is no longer pending")
            self.close_interaction(interaction, "cancelled", request.reason)
            return {"mission_id": mission_id, "interaction_id": request.interaction_id, "state": "cancelled"}
        self._require(mission, "active")
        if isinstance(request, RequestApproval):
            views = self.view_rows(mission_id)
            if {v["view"] for v in views} != set(fixture_for(mission["fixture_id"]).views) or self.missing_files(views):
                raise Problem("APPROVAL_NOT_READY", "All verified images must be present before approval")
            queued = self._prompt(mission, request.device_id, None, "approval",
                                  {"prompt": "Approve the three verified photos?", "choices": [
                                      {"id": "approve", "label": "Approve"}, {"id": "reject", "label": "Reject"},
                                  ]}, request.idempotency_key)
            self._state(mission_id, "awaiting_approval")
            return queued
        assert isinstance(request, Invoke)
        arguments = request.arguments
        if request.capability == "ui.prompt.v1":
            return self._prompt(mission, request.device_id, request.connection_epoch, "guidance", arguments, request.idempotency_key)
        return self.operations.queue(mission, request.device_id, request.connection_epoch, request.capability,
                                     arguments, request.idempotency_key)

    def _prompt(self, mission, device_id, epoch, kind, arguments, key):
        queued = self.operations.queue(mission, device_id, epoch, "ui.prompt.v1", arguments, key)
        identifier = new_id("interaction")
        self.store.insert("interactions", interaction_id=identifier, mission_id=mission["mission_id"], kind=kind,
                          result_revision=mission["result_revision"] if kind == "approval" else None,
                          target_device_id=device_id, display_operation_id=queued["operation_id"], prompt=arguments["prompt"],
                          choices=arguments["choices"], state="pending", created_at=utc_now(),
                          expires_at=utc_now(self.settings.interaction_ms))
        self.store.event("interaction.pending", mission_id=mission["mission_id"], device_id=device_id,
                         operation_id=queued["operation_id"], interaction_id=identifier, kind=kind)
        return dict(queued, interaction_id=identifier)

    def accept_view(self, operation, evidence, inspection):
        from .verification import Reason, Verdict, evaluate_view
        mission_id, target = operation["mission_id"], evidence["target_view"]
        mission = self.get(mission_id)
        observed = {"detected_markers": evidence["detected_markers"]}
        if mission["mode"] == "physical" and evidence["simulated"]:
            return Verdict(False, Reason.SIMULATED_NOT_ALLOWED, observed).to_validation()
        if mission["status"] != "active" or not operation["eligible_for_progress"]:
            return {"accepted": False, "reason": "operation_ineligible", **observed}
        rows = self.view_rows(mission_id)
        verdict = evaluate_view(
            fixture_for(mission["fixture_id"]), target, inspection, evidence["sha256"],
            {view["view"]: view["evidence_id"] for view in rows}, {view["sha256"] for view in rows},
        )
        if verdict.accepted:
            self.store.insert("mission_views", mission_id=mission_id, view=target,
                              evidence_id=evidence["evidence_id"], sha256=evidence["sha256"])
            self.store.db.execute("UPDATE missions SET result_revision=result_revision+1,updated_at=? WHERE mission_id=?",
                                  (utc_now(), mission_id))
            self.store.event("view.accepted", mission_id=mission_id, device_id=operation["device_id"],
                             operation_id=operation["operation_id"], view=target, evidence_id=evidence["evidence_id"])
        return verdict.to_validation()

    def cancel_work(self, mission_id, reason):
        for op in self.store.rows(
            "SELECT * FROM operations WHERE mission_id=? AND state='accepted' AND capability!='ui.clear.v1'", (mission_id,),
        ):
            self.operations.transition(op, "cancelled")
        self.store.db.execute("UPDATE operations SET eligible_for_progress=0 WHERE mission_id=? AND state IN ('running','unknown')",
                              (mission_id,))
        for interaction in self.store.rows("SELECT * FROM interactions WHERE mission_id=? AND state='pending'", (mission_id,)):
            self.close_interaction(interaction, "cancelled", reason)

    def close_interaction(self, interaction, state, reason, *, clear=True):
        if interaction["state"] != "pending":
            return
        interaction_id = interaction["interaction_id"]
        mission_id, device_id = interaction["mission_id"], interaction["target_device_id"]
        op = self.operations.get(interaction["display_operation_id"])
        self.store.db.execute("UPDATE interactions SET state=? WHERE interaction_id=?", (state, interaction_id))
        self.store.bump_registry()
        self.store.event("interaction." + state, mission_id=mission_id, device_id=device_id, operation_id=op["operation_id"],
                         interaction_id=interaction_id, reason=reason)
        if op["state"] == "accepted":
            self.operations.transition(op, "cancelled")
        elif clear and op["dispatched_at"]:
            try:
                self.operations.queue(self.get(mission_id), device_id, op["connection_epoch"],
                                      "ui.clear.v1", {"interaction_id": interaction_id}, interaction_id)
            except Problem:
                # Closing the server-side interaction already invalidated the human response.
                pass
        if interaction["kind"] == "approval" and self.get(mission_id)["status"] == "awaiting_approval":
            self._state(mission_id, "active", reason)

    def presentation_failed(self, operation, reason):
        if operation["capability"] != "ui.prompt.v1":
            return
        interaction = self.store.one("SELECT * FROM interactions WHERE display_operation_id=?", (operation["operation_id"],))
        if interaction:
            self.close_interaction(interaction, "cancelled", reason, clear=reason != "device_error")

    def session_lost(self, device, reason):
        """Invalidate deliveries in the transaction that ends the device session."""
        args = (device["device_id"], device["connection_epoch"])
        for op in self.store.rows(
            """SELECT * FROM operations WHERE device_id=? AND connection_epoch=? AND state IN ('accepted','running','unknown')""",
            args,
        ):
            self.operations.invalidate_delivery(op, reason)
        for item in self.store.rows(
            """SELECT i.* FROM interactions i JOIN operations o ON i.display_operation_id=o.operation_id
               WHERE o.device_id=? AND o.connection_epoch=? AND i.state='pending'""", args,
        ):
            self.close_interaction(item, "cancelled", reason, clear=False)

    def recover(self):
        with self.store.transaction():
            for device in self.store.rows("SELECT * FROM devices WHERE status='online'"):
                self.registry.offline(device, "runtime_restarted")
            for operation in self.store.rows("SELECT * FROM operations WHERE state IN ('accepted','running','unknown')"):
                self.operations.invalidate_delivery(operation, "runtime_restarted", restarted=True)
            for mission in self.store.rows("SELECT * FROM missions WHERE status NOT IN ('completed','cancelled')"):
                self._state(mission["mission_id"], "paused", "runtime_restarted")
            for pending in self.store.rows("SELECT * FROM interactions WHERE state='pending'"):
                self.close_interaction(pending, "cancelled", "runtime_restarted", clear=False)
            for mission in self.store.rows("SELECT DISTINCT mission_id FROM mission_views"):
                mission_id = mission["mission_id"]
                absent = self.missing_files(self.view_rows(mission_id))
                if absent:
                    self.store.event("mission.evidence_missing", mission_id=mission_id, evidence_ids=absent)

    def expire(self):
        rows = self.store.rows("SELECT * FROM interactions WHERE state='pending' AND expires_at<=?", (utc_now(),))
        if rows:
            with self.store.transaction():
                for interaction in rows:
                    self.close_interaction(interaction, "expired", "interaction_expired")

    def respond(self, device_id, interaction_id, body: HumanResponse):
        self.registry.expire()
        self.expire()
        with self.store.transaction():
            self.registry.session(device_id, body)
            item = self.store.one("SELECT * FROM interactions WHERE interaction_id=?", (interaction_id,))
            if (not item or body.interaction_id != interaction_id or item["target_device_id"] != device_id
                    or item["display_operation_id"] != body.display_operation_id or item["delivered_boot_id"] != body.boot_id
                    or item["delivered_connection_epoch"] != body.connection_epoch or item["result_revision"] != body.result_revision):
                raise Problem("STALE_INTERACTION", "Response does not match the confirmed presentation")
            mission = self.get(item["mission_id"])
            if item["state"] == "responded" and item["answer"] == body.choice_id:
                return {"ok": True, "interaction_id": interaction_id, "state": "responded"}
            if item["state"] != "pending":
                raise Problem("STALE_INTERACTION", "Interaction is no longer pending")
            if body.choice_id not in {choice["id"] for choice in item["choices"]}:
                raise Problem("INVALID_ARGUMENT", "Unknown choice", status=422)
            if item["kind"] == "approval":
                if mission["status"] != "awaiting_approval" or body.result_revision != mission["result_revision"]:
                    raise Problem("STALE_INTERACTION", "Approval refers to an obsolete result")
                if body.choice_id == "approve" and self.missing_files(self.view_rows(mission["mission_id"])):
                    raise Problem("NO_VALID_EVIDENCE", "A verified image is missing")
            self.store.db.execute("UPDATE interactions SET state='responded',answered_at=?,answer=? WHERE interaction_id=?",
                                  (utc_now(), body.choice_id, interaction_id))
            self.registry.touch(device_id)
            self.store.bump_registry()
            self.store.event("interaction.responded", mission_id=item["mission_id"], device_id=device_id,
                             operation_id=body.display_operation_id, interaction_id=interaction_id, choice_id=body.choice_id)
            if item["kind"] == "approval":
                if body.choice_id == "approve":
                    self._state(item["mission_id"], "completed")
                else:
                    self._state(item["mission_id"], "cancelled", "review_rejected")
                self.cancel_work(item["mission_id"], "review_closed")
            return {"ok": True, "interaction_id": interaction_id, "state": "responded"}
