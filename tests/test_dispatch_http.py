import asyncio
import json
from uuid import uuid4

import cv2
import httpx
import numpy as np
import pytest

from physical_os.app import create_app
from physical_os.models import execute_input
from physical_os.storage import CAMERA, Settings, init_config, utc_now


def test_concurrent_poll_and_upload_retries_have_one_physical_result(tmp_path, monkeypatch):
    pytest.importorskip("physical_os.vision", reason="The mission stage uses the team vision module")
    monkeypatch.chdir(tmp_path)
    init_config()
    settings = Settings.load(profile="physical")
    app = create_app(settings)
    async def exercise():
        route = "/v1/devices/pinecone-01"
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
            headers={"Authorization": "Bearer " + settings.devices["pinecone-01"]["token"]},
        ) as client:
            boot = str(uuid4())
            reg = await client.post("/v1/devices/register", json={"schema_version": 1, "boot_id": boot,
                "device_id": "pinecone-01", "label": "PineaCam", "adapter_kind": "pinecone",
                "capabilities": [{"name": CAMERA, "health": "ready"}]})
            session = {"boot_id": boot, "connection_epoch": reg.json()["connection_epoch"]}
            runtime = app.state.runtime
            with runtime.store.transaction():
                runtime.store.insert("missions", mission_id="m", template_id="document_three_views",
                    fixture_id="three_faces_v1", object_id="demo-object-01", goal_text="Photograph object",
                    mode="physical", status="active", result_revision=0, created_at=utc_now(), updated_at=utc_now())
            action = execute_input.validate_python({"action": "capability.invoke", "idempotency_key": "frame",
                "mission_id": "m", "device_id": "pinecone-01", "connection_epoch": 1,
                "capability": CAMERA, "arguments": {"target_view": "front"}})
            def enqueue():
                return runtime.operations.queue({"mission_id":"m","mode":"physical"}, "pinecone-01", 1,
                                                CAMERA, {"target_view":"front"}, "frame")
            first = runtime.operations.once("agent", action, enqueue)
            assert runtime.operations.once("agent", action, enqueue) == first
            polls = await asyncio.gather(*(client.post(route + "/poll", json=session) for _ in range(2)))
            commands = [r.json()["command"] for r in polls]
            assert commands.count(None) == 1
            op = first["operation_id"]
            assert next(c for c in commands if c)["operation_id"] == op
            endpoint = f"{route}/operations/{op}"
            assert (await client.post(endpoint + "/ack", json=session)).is_success
            assert (await client.post(endpoint + "/result", json={**session,"result":{"displayed":True}})).status_code == 422
            photo = cv2.imencode(".jpg", np.full((6, 8, 3), 255, np.uint8))[1].tobytes()
            metadata = json.dumps({**session,"schema_version":1,"frame_seq":1,"width":8,"height":6,"mime_type":"image/jpeg"})
            def upload(data):
                return client.post(endpoint + "/image", files={"metadata":(None,metadata,"application/json"),
                                                              "image":("capture.jpg",data,"image/jpeg")})
            a, b = await asyncio.gather(upload(photo), upload(photo))
            assert a.is_success and b.json()["evidence_id"] == a.json()["evidence_id"]
            assert (await upload(photo+b"altered")).json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    asyncio.run(exercise())
