"""Mission transitions that cross the device HTTP and persistence boundaries."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest

from physical_os.app import create_app
from physical_os.models import execute_input
from physical_os.storage import CAMERA, Problem, Settings, init_config


def test_confirmed_human_revision_completes_verified_mission(tmp_path, monkeypatch):
    pytest.importorskip("physical_os.vision")
    from physical_os.markers import render_view_image
    from physical_os.verification import load_fixture

    monkeypatch.chdir(tmp_path)
    init_config()
    settings = Settings.load(profile="physical")
    app = create_app(settings)
    firmware = ["vision.capture.v1", "ui.prompt.v1", "ui.clear.v1"]
    fixture = load_fixture("three_faces_v1")

    async def exercise():
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
            headers={"Authorization": "Bearer " + settings.devices["m5-01"]["token"]},
        ) as client:
            device = "/v1/devices/m5-01"
            boot = str(uuid4())
            reply = await client.post("/v1/devices/register", json=dict(
                schema_version=1, device_id="m5-01", boot_id=boot, label="Test camera and screen",
                adapter_kind="test", capabilities=[dict(name=name, health="ready") for name in firmware],
            ))
            assert reply.is_success
            session = {"boot_id": boot, "connection_epoch": reply.json()["connection_epoch"]}
            runtime = app.state.runtime

            def execute(action, key, **fields):
                return runtime.missions.execute(execute_input.validate_python(dict(action=action, idempotency_key=key, **fields)))

            mission = execute("mission.create", "create", template_id="document_three_views", fixture_id="three_faces_v1",
                              goal_text="Test three views", mode="simulation")["mission_id"]

            def invoke(key, capability, arguments):
                return execute("capability.invoke", key, mission_id=mission, device_id="m5-01",
                               connection_epoch=session["connection_epoch"], capability=capability, arguments=arguments)

            with pytest.raises(Problem, match="verified images") as invalid:
                execute("mission.request_approval", "early", mission_id=mission, device_id="m5-01")
            assert invalid.value.detail["code"] == "APPROVAL_NOT_READY"

            guidance = invoke("guide", "ui.prompt.v1",
                              {"prompt": "Turn the object", "choices": [{"id": "ok", "label": "OK"}]})
            assert (await client.post(device + "/poll", json=session)).json()["command"]["interaction"]["kind"] == "guidance"
            done = await client.post(f"{device}/operations/{guidance['operation_id']}/result", json={
                **session, "result": {"displayed": True, "interaction_id": guidance["interaction_id"]},
            })
            assert done.is_success

            for seq, (view, accepted_count) in enumerate([("front", 1), ("front", 1), ("side", 2), ("back", 3)], 1):
                op = invoke(f"capture-{seq}", CAMERA, {"target_view": view, "verify_view": True})["operation_id"]
                assert (await client.post(device + "/poll", json=session)).json()["command"]["operation_id"] == op
                metadata = json.dumps(dict(session, schema_version=1, frame_seq=seq,
                                           width=320, height=240, mime_type="image/jpeg"))
                upload = await client.post(f"{device}/operations/{op}/image", files={
                    "metadata": (None, metadata, "application/json"),
                    "image": ("frame.jpg", render_view_image(fixture, view, (320, 240)), "image/jpeg"),
                })
                assert upload.is_success, upload.text
                assert len(runtime.missions.snapshot(mission)["accepted_views"]) == accepted_count

            execute("interaction.cancel", "obsolete", mission_id=mission, interaction_id=guidance["interaction_id"],
                    reason="Verified frame already received")
            clear = (await client.post(device + "/poll", json=session)).json()["command"]
            assert clear["capability"] == "ui.clear.v1"
            assert (await client.post(f"{device}/operations/{clear['operation_id']}/result", json={
                **session, "result": {"displayed": True, "interaction_id": guidance["interaction_id"]},
            })).is_success

            review = execute("mission.request_approval", "review", mission_id=mission, device_id="m5-01")
            display = (await client.post(device + "/poll", json=session)).json()["command"]
            revision = display["interaction"]["result_revision"]
            assert revision == 3
            answer = dict(session, interaction_id=review["interaction_id"], display_operation_id=review["operation_id"],
                          result_revision=revision, choice_id="approve")
            path = f"{device}/interactions/{review['interaction_id']}/response"
            assert (await client.post(path, json=answer)).json()["error"]["code"] == "STALE_INTERACTION"
            assert (await client.post(f"{device}/operations/{review['operation_id']}/result", json={
                **session, "result": {"displayed": True, "interaction_id": review["interaction_id"]},
            })).is_success
            assert (await client.post(path, json={**answer, "result_revision": revision - 1})).status_code == 409
            accepted = await client.post(path, json=answer)
            assert accepted.is_success
            assert (await client.post(path, json=answer)).json() == accepted.json()
            assert runtime.missions.snapshot(mission)["status"] == "completed"

    asyncio.run(exercise())
