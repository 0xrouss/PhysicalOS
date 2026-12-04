import asyncio
from uuid import uuid4

import httpx

from physical_os.app import create_app
from physical_os.models import ListInput
from physical_os.storage import Settings, init_config


def test_device_presence_is_session_bound_and_classified_by_server(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    init_config()
    settings = Settings.load(profile="physical")
    app = create_app(settings)
    now = [10.0]
    monkeypatch.setattr("physical_os.registry.monotonic", lambda: now[0])
    body = {"schema_version": 1, "device_id": "pinecone-01", "boot_id": str(uuid4()), "label": "PineaCam",
            "adapter_kind": "pinecone", "capabilities": [{"name": "vision.capture.v1", "health": "ready", "properties": {}}]}
    root = "/v1/devices"
    async def exercise():
        async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("192.0.2.5", 1234)),
                                                                      base_url="http://localhost") as client:
            client.headers["authorization"] = "Bearer " + settings.devices["pinecone-01"]["token"]
            reply = (await client.post(root + "/register", json=body)).json()
            assert reply["connection_epoch"] == 1 and not reply["simulated"]
            assert (await client.post(root + "/register", json=body)).json()["registry_revision"] == reply["registry_revision"]
            old = {"boot_id": body["boot_id"], "connection_epoch": 1, "capabilities": body["capabilities"]}
            assert (await client.post(root + "/pinecone-01/heartbeat", json=old)).status_code == 200
            now[0] += 8.001
            assert app.state.runtime.registry.inventory(ListInput())["devices"] == []
            assert (await client.post(root + "/register", json=body)).json()["connection_epoch"] == 2
            assert (await client.post(root + "/pinecone-01/heartbeat", json=old)).json()["error"]["code"] == "STALE_SESSION"
            assert (await client.post(root + "/register", json={**body, "device_id": "m5-01"})).status_code == 401
            client.headers["authorization"] = "Bearer " + settings.mcp_token
            response = await client.post("/mcp", headers={"X-Forwarded-For": "127.0.0.1"}, json={})
            assert response.status_code == 403
    asyncio.run(exercise())
