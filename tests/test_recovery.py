"""Recover live device work without repeating a physical command."""

import asyncio
import json
from time import monotonic
from uuid import uuid4

import httpx
import pytest

from physical_os.app import create_app
from physical_os.models import execute_input
from physical_os.storage import CAMERA, Problem, Settings, init_config, utc_now


def test_reconcile_current_epoch_and_resume_saved_mission(tmp_path, monkeypatch):
    pytest.importorskip("physical_os.vision")
    from physical_os.markers import render_view_image
    from physical_os.verification import load_fixture

    monkeypatch.chdir(tmp_path)
    init_config()
    settings = Settings.load(profile="physical")
    fixture = load_fixture("three_faces_v1")
    pine_id, other_id = "pinecone-01", "m5-01"
    boots = {name: str(uuid4()) for name in [pine_id, other_id]}

    async def device_post(client, name, suffix, **kwargs):
        headers = {"Authorization": f"Bearer {settings.devices[name]['token']}"}
        path = suffix if suffix == "/v1/devices/register" else f"/v1/devices/{name}{suffix}"
        return await client.post(path, headers=headers, **kwargs)

    async def register(client, name, *capabilities):
        reply = await device_post(client, name, "/v1/devices/register", json={
            "schema_version": 1, "device_id": name, "boot_id": boots[name], "label": name,
            "adapter_kind": "test", "capabilities": [dict(name=cap, health="ready") for cap in capabilities],
        })
        assert reply.is_success
        return {"boot_id": boots[name], "connection_epoch": reply.json()["connection_epoch"]}

    def execute(runtime, action, key, **kwargs):
        request = execute_input.validate_python(dict(action=action, idempotency_key=key, **kwargs))
        return runtime.missions.execute(request)

    async def upload(client, device, session, op, seq, view):
        meta = json.dumps(dict(session, schema_version=1, frame_seq=seq, width=320, height=240, mime_type="image/jpeg"))
        return await device_post(client, device, f"/operations/{op}/image", files={
            "metadata": (None, meta, "application/json"),
            "image": ("fixture.jpg", render_view_image(fixture, view, (320, 240)), "image/jpeg"),
        })

    async def exercise():
        app = create_app(settings)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
        ) as client:
            runtime = app.state.runtime
            pine = await register(client, pine_id, CAMERA)
            other = await register(client, other_id, CAMERA, "ui.prompt.v1")
            mission = execute(runtime, "mission.create", "create", mode="simulation", template_id="document_three_views",
                              fixture_id=fixture.fixture_id, goal_text="Test restart")["mission_id"]

            def invoke(name, session, key, capability, arguments):
                return execute(runtime, "capability.invoke", key, mission_id=mission, device_id=name,
                               connection_epoch=session["connection_epoch"], capability=capability, arguments=arguments)

            front = invoke(pine_id, pine, "front", CAMERA, {"target_view": "front", "verify_view": True})["operation_id"]
            assert (await device_post(client, pine_id, "/poll", json=pine)).json()["command"]["operation_id"] == front
            with monkeypatch.context() as clock:
                clock.setattr("physical_os.operations.utc_now", lambda ms=0: utc_now(ms + settings.capture_ms + 1000))
                assert (await device_post(client, pine_id, "/poll", json=pine)).json()["command"] is None
                assert runtime.operations.get(front)["state"] == "unknown"
                with pytest.raises(Problem) as busy:
                    invoke(pine_id, pine, "second-key", CAMERA, {"target_view": "front", "verify_view": True})
                assert busy.value.detail["code"] == "DEVICE_BUSY"
            assert (await upload(client, pine_id, pine, front, 1, "front")).json()["validation"]["accepted"]
            assert runtime.operations.get(front)["state"] == "succeeded"
            assert runtime.store.one("SELECT 1 FROM events WHERE type='operation.reconciled' AND operation_id=?", (front,))

            lost = invoke(pine_id, pine, "lost-camera", CAMERA, {"target_view": "side", "verify_view": True})["operation_id"]
            assert (await device_post(client, pine_id, "/poll", json=pine)).json()["command"]["operation_id"] == lost
            with monkeypatch.context() as clock:
                expired_time = monotonic() + settings.offline_ms / 1000 + 1
                clock.setattr("physical_os.registry.monotonic", lambda: expired_time)
                assert (await device_post(client, pine_id, "/poll", json=pine)).json()["error"]["code"] == "STALE_SESSION"
                assert runtime.operations.get(lost)["state"] == "unknown"
                assert list(runtime.missions.snapshot(mission)["accepted_views"]) == ["front"]
            previous = pine
            pine = await register(client, pine_id, CAMERA)
            other = await register(client, other_id, CAMERA, "ui.prompt.v1")
            assert pine["connection_epoch"] == previous["connection_epoch"] + 1
            assert (await upload(client, pine_id, previous, lost, 2, "side")).json()["error"]["code"] == "STALE_SESSION"

            dispatched = invoke(pine_id, pine, "side", CAMERA, {"target_view": "side", "verify_view": True})["operation_id"]
            assert (await device_post(client, pine_id, "/poll", json=pine)).json()["command"]["operation_id"] == dispatched
            guide = invoke(other_id, other, "guide", "ui.prompt.v1",
                           {"prompt": "Please rotate", "choices": [{"id": "ok", "label": "OK"}]})
            assert (await device_post(client, other_id, "/poll", json=other)).json()["command"]["operation_id"] == guide["operation_id"]
            pending = invoke(other_id, other, "back", CAMERA, {"target_view": "back", "verify_view": True})["operation_id"]

        restarted = create_app(settings)
        async with restarted.router.lifespan_context(restarted), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=restarted), base_url="http://127.0.0.1",
        ) as client:
            runtime = restarted.state.runtime
            snapshot = runtime.missions.snapshot(mission)
            assert snapshot["status"] == "paused" and snapshot["reason"] == "runtime_restarted"
            assert list(snapshot["accepted_views"]) == ["front"] and not snapshot["pending_interactions"]
            assert runtime.operations.get(dispatched)["state"] == "unknown"
            assert runtime.operations.get(pending)["error"]["code"] == "runtime_restarted_before_dispatch"
            assert (await upload(client, pine_id, pine, dispatched, 2, "side")).json()["error"]["code"] == "STALE_SESSION"
            newer = await register(client, pine_id, CAMERA)
            assert newer["connection_epoch"] == pine["connection_epoch"] + 1
            assert (await device_post(client, pine_id, "/poll", json=newer)).json()["command"] is None
            resumed = execute(runtime, "mission.resume", "resume", mission_id=mission)
            assert resumed["mission_id"] == mission and resumed["state"] == "active"
            assert runtime.missions.snapshot(mission)["accepted_views"] == snapshot["accepted_views"]

    asyncio.run(exercise())
