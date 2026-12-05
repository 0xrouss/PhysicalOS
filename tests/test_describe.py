"""vision.describe.v1: a server-served capability on every ready camera, answered by MiniCPM-V or, offline, YOLO."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from physical_os.describe import MiniCPMV, VlmConfig, VlmUnavailable, fallback_answer, language, shrink
from physical_os.markers import render_view_image
from physical_os.models import DESCRIBE, DETECT
from physical_os.rules import WhenRequest
from physical_os.storage import CAMERA, utc_now
from physical_os.verification import load_fixture
from test_console import Device, run, settings_for

JPEG = render_view_image(load_fixture("three_faces_v1"), "front")


@pytest.mark.parametrize(("transition", "baseline", "changed"), [("yes_to_no", "YES", "NO"), ("no_to_yes", "NO", "YES")])
def test_yes_no_rule_uses_two_valid_readings_and_the_triggering_photo(tmp_path, monkeypatch, transition, baseline, changed):
    speech = AsyncMock()
    monkeypatch.setattr("physical_os.rules.say", speech)
    question = "¿Hay un móvil sobre la mesa?"
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        runtime = app.state.runtime
        camera = Device(client, settings, "cam-01")
        await camera.register([{"name": CAMERA, "health": "ready"}])
        model = runtime.operations.describer.model
        model.ask = AsyncMock(side_effect=[baseline, baseline, changed, "UNKNOWN", changed, VlmUnavailable("offline"),
                                          changed, changed])
        request = WhenRequest(action="create", when={"device_id": camera.id, "capability": DESCRIBE,
            "predicate": {"type": "yes_no", "question": question, "transition": transition}},
            then=[{"say": "Ha cambiado la mesa."}], language="es")
        rule = runtime.rules.execute(request)["rule"]
        assert rule["every_s"] == 3
        mission = runtime.missions.get(rule["mission_id"])
        with runtime.store.transaction():
            busy = runtime.operations.queue(mission, camera.id, None, CAMERA, {}, "other-capture")
        runtime.rules.tick()
        assert not runtime.store.rows("SELECT * FROM operations WHERE capability=?", (DESCRIBE,))
        with runtime.store.transaction():
            operation = runtime.operations.get(busy["operation_id"])
            runtime.operations.transition(operation, "cancelled")
        for seq in range(1, 9):
            with runtime.store.transaction():
                runtime.store.db.execute("UPDATE rules SET due_at=? WHERE rule_id=?", (utc_now(), rule["rule_id"]))
            runtime.rules.tick()
            row = runtime.store.one("SELECT sample_operation_id FROM rules")
            command = await camera.command()
            assert command["capability"] == CAMERA
            await upload(client, camera, command, seq)
            operation = await runtime.operations.describer.wait(row["sample_operation_id"], 1)
            assert operation["state"] == ("failed" if seq == 6 else "succeeded")
            runtime.rules.tick()
            if seq < 8:
                assert not runtime.rules.alerts()
        alert, = runtime.rules.alerts()
        evidence = operation["result"]["result"]["evidence_id"]
        assert alert["payload"]["evidence_id"] == evidence
        response = await client.get(f"/api/operator/evidence/{evidence}", headers=operator)
        assert response.content == JPEG
        assert all(call.args[0] == question and call.kwargs == {"yes_no": True} for call in model.ask.call_args_list)
        assert not runtime.store.rows("SELECT * FROM operations WHERE capability=?", (DETECT,))
        await asyncio.gather(*(task for _, task in runtime.rules.firings.values()))
        speech.assert_awaited_once_with("Ha cambiado la mesa.", "es")

    run(settings, exercise)


class FakeModel(MiniCPMV):
    def __init__(self, answer=None):
        super().__init__(VlmConfig(api_key="test", timeout_s=2))
        self.answer, self.calls = answer, []

    async def ask(self, question, images):
        self.calls.append((question, len(images)))
        if self.answer is None:
            raise VlmUnavailable("offline")
        return self.answer


async def upload(client, camera, command, seq):
    metadata = dict(camera.session, schema_version=1, frame_seq=seq, width=640, height=480, mime_type="image/jpeg")
    reply = await client.post(f"/v1/devices/{camera.id}/operations/{command['operation_id']}/image", headers=camera.auth, files={
        "metadata": (None, json.dumps(metadata), "application/json"), "image": ("f.jpg", JPEG, "image/jpeg")})
    assert reply.is_success, reply.text


async def finished(client, operator, op_id):
    for _ in range(100):
        state = (await client.get("/api/operator/state", headers=operator)).json()
        op = next(o for o in state["operations"] if o["operation_id"] == op_id)
        if op["state"] not in {"accepted", "running"}:
            return op
        await asyncio.sleep(0.05)
    raise AssertionError("describe did not finish")


def test_describe_takes_a_photo_and_answers_with_minicpm_v(tmp_path):
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        model = FakeModel("Una botella de agua Ganten, verde, a medio beber.")
        app.state.runtime.operations.describer.model = model
        camera = Device(client, settings, "cam-01")
        await camera.register([{"name": CAMERA, "health": "ready"}])
        state = (await client.get("/api/operator/state", headers=operator)).json()
        cap = next(c for c in state["devices"][0]["capabilities"] if c["name"] == DESCRIBE)
        assert cap["health"] == "ready" and cap["served_by"] == "physical_os" and "question" in cap["input_schema"]["properties"]

        queued = (await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="cam-01", capability=DESCRIBE, arguments={"question": "¿Qué tengo en la mano?"},
            idempotency_key="look-1"))).json()
        assert queued["ok"], queued
        command = await camera.command()
        # The camera only ever sees a plain photo.
        assert command["capability"] == CAMERA and command["arguments"] == {}
        await upload(client, camera, command, 1)
        op = await finished(client, operator, queued["operation_id"])
        result = op["result"]["result"]
        assert op["state"] == "succeeded" and result["answer"].startswith("Una botella") and not result["fallback"]
        assert result["evidence_id"].startswith("ev_") and model.calls == [("¿Qué tengo en la mano?", 1)]

        # «¿Y ahora qué ha cambiado?» sends the earlier photo too.
        again = (await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="cam-01", capability=DESCRIBE, idempotency_key="look-2",
            arguments={"question": "¿Y ahora qué ha cambiado?", "compare_evidence_id": result["evidence_id"]}))).json()
        await upload(client, camera, await camera.command(), 2)
        op = await finished(client, operator, again["operation_id"])
        assert op["result"]["result"]["compare_evidence_id"] == result["evidence_id"] and model.calls[-1][1] == 2

        bad = await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="cam-01", capability=DESCRIBE, arguments={"source": "evidence"}, idempotency_key="look-3"))
        assert bad.status_code == 422
    run(settings, exercise)


def test_describe_falls_back_to_local_detection_without_network(tmp_path):
    settings = settings_for(tmp_path)
    settings.devices["cam-01"]["capabilities"] = [CAMERA, DETECT]

    async def exercise(app, client, operator):
        app.state.runtime.operations.describer.model = FakeModel(None)
        camera = Device(client, settings, "cam-01")
        await camera.register([{"name": CAMERA, "health": "ready"}, {"name": DETECT, "health": "ready"}])
        queued = (await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="cam-01", capability=DESCRIBE, arguments={"question": "¿Qué ves?"}, idempotency_key="look-1"))).json()
        await upload(client, camera, await camera.command(), 1)
        for _ in range(50):
            reply = (await client.post(f"/v1/devices/cam-01/poll", headers=camera.auth, json=camera.session)).json()
            if reply["command"]:
                break
            await asyncio.sleep(0.05)
        detect = reply["command"]
        assert detect["capability"] == DETECT and detect["arguments"]["source"] == "evidence"
        box = {"label": "bottle", "score": 0.9, "x": 1, "y": 1, "w": 10, "h": 10}
        await camera.result(detect, {"model": "yolo", "width": 640, "height": 480, "inference_ms": 5, "truncated": False,
                                     "boxes": [box, dict(box, label="person")]})
        op = await finished(client, operator, queued["operation_id"])
        result = op["result"]["result"]
        assert result["fallback"] and result["labels"] == ["bottle", "person"]
        assert result["answer"] == "Sin conexión con MiniCPM-V; la detección local de la cámara ve: bottle, person."
    run(settings, exercise)


def test_language_shrink_and_fallback_text():
    assert language("¿Qué ves?") == "es" and language("What am I holding?") == "en" and language("这是什么") == "zh"
    assert fallback_answer("What do you see?", []) .startswith("MiniCPM-V is unreachable")
    import cv2
    import numpy as np
    big = cv2.imencode(".jpg", np.zeros((960, 1280, 3), np.uint8))[1].tobytes()
    small = cv2.imdecode(np.frombuffer(shrink(big), np.uint8), cv2.IMREAD_COLOR)
    assert small.shape[:2] == (480, 640)
