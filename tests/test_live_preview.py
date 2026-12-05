"""Console live view: vision.preview.v1 frames from the camera to the operator API."""

import json
from pathlib import Path
import socket
import threading
import time

import httpx
import uvicorn

from physical_os.app import create_app
from physical_os.markers import render_view_image
from physical_os.models import PREVIEW
from physical_os.storage import CAMERA
from physical_os.verification import load_fixture
from test_console import Device, run, settings_for

ROOT = Path(__file__).resolve().parents[1]
JPEG = render_view_image(load_fixture("three_faces_v1"), "front")


def frame_headers(session):
    return {"X-Boot-Id": session["boot_id"], "X-Connection-Epoch": str(session["connection_epoch"]),
            "Content-Type": "image/jpeg"}


def test_preview_frames_reach_the_operator_and_report_watching(tmp_path):
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        camera = Device(client, settings, "cam-01")
        # An identity allowed to take photos may also declare the live view.
        await camera.register([{"name": CAMERA, "health": "ready"}, {"name": PREVIEW, "health": "ready"}])
        queued = (await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="cam-01", capability=PREVIEW, arguments={"seconds": 30}, idempotency_key="live-1"))).json()
        assert queued["ok"], queued
        command = await camera.command()
        assert command["capability"] == PREVIEW and command["arguments"] == {"seconds": 30}
        await camera.result(command, {"streaming": True, "seconds": 30, "fps": 8})
        # A photo is not blocked while the camera streams.
        photo = (await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="cam-01", capability=CAMERA, arguments={}, idempotency_key="photo-1"))).json()
        assert photo["ok"], photo

        assert (await client.get("/api/operator/preview/cam-01", headers=operator)).status_code == 404
        url = "/v1/devices/cam-01/preview"
        first = await client.post(url, headers={**camera.auth, **frame_headers(camera.session)}, content=JPEG)
        assert first.json() == {"ok": True, "watching": True}  # the 404 above counted as watching
        frame = await client.get("/api/operator/preview/cam-01", headers=operator)
        assert frame.status_code == 200 and frame.content == JPEG and frame.headers["x-frame-seq"] == "1"
        assert frame.headers["cache-control"] == "no-store"

        stale = {**camera.session, "connection_epoch": camera.session["connection_epoch"] + 1}
        assert (await client.post(url, headers={**camera.auth, **frame_headers(stale)}, content=JPEG)).status_code == 409
        assert (await client.post(url, headers={**camera.auth, **frame_headers(camera.session)}, content=b"nope")).status_code == 422
        assert (await client.post(url, headers=frame_headers(camera.session), content=JPEG)).status_code == 401
        assert (await client.get("/api/operator/preview/cam-01")).status_code == 401

        bad = await client.post("/api/operator/invoke", headers=operator, json=dict(
            device_id="cam-01", capability=PREVIEW, arguments={"seconds": 999}, idempotency_key="live-2"))
        assert bad.status_code == 422
    run(settings, exercise)


def test_preview_needs_a_declared_live_view(tmp_path):
    settings = settings_for(tmp_path)

    async def exercise(app, client, operator):
        camera = Device(client, settings, "cam-01")
        await camera.register([{"name": CAMERA, "health": "ready"}])
        reply = await client.post("/v1/devices/cam-01/preview", headers={**camera.auth, **frame_headers(camera.session)}, content=JPEG)
        assert reply.status_code == 422 and reply.json()["error"]["code"] == "UNSUPPORTED_CAPABILITY"
        screen = Device(client, settings, "stick-01")
        refused = await client.post("/v1/devices/register", headers=screen.auth, json=dict(
            schema_version=1, device_id="stick-01", boot_id="3cc536c8-3893-4985-90b6-9c5e0abc448c", label="Stick",
            adapter_kind="test", capabilities=[{"name": PREVIEW, "health": "ready"}]))
        assert refused.status_code == 422
    run(settings, exercise)


def test_pinecone_adapter_streams_and_serves_captures_from_the_stream(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "adapters/pinecone"))
    import adapter as pinecone
    # The fixture path validates with Pillow, which the server environment does not ship.
    monkeypatch.setattr(pinecone, "capture_jpeg", lambda _fixture, timeout: JPEG)

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    settings = settings_for(tmp_path, port)
    fixture = tmp_path / "frame.jpg"
    fixture.write_bytes(JPEG)
    server = uvicorn.Server(uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    stop = threading.Event()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        url = f"http://127.0.0.1:{port}"
        device = pinecone.Adapter(pinecone.DeviceAPI(url, settings.devices["cam-01"]["token"]), "cam-01", "Cam",
                                  None, stop, inference=())
        # A physical identity whose camera stream replays one JPEG instead of running MaixPy.
        device.preview.fixture = fixture
        threading.Thread(target=device.run, daemon=True).start()
        operator = {"Authorization": "Bearer " + settings.operator_token}
        with httpx.Client(base_url=url, trust_env=False, timeout=5, headers=operator) as client:
            def wait(check, seconds=10):
                deadline = time.monotonic() + seconds
                while time.monotonic() < deadline:
                    value = check()
                    if value:
                        return value
                    time.sleep(0.1)
                raise AssertionError("timed out")

            def ready():
                devices = client.get("/api/operator/state").json()["devices"]
                caps = {c["name"]: c["health"] for d in devices if d["device_id"] == "cam-01" for c in d["capabilities"]}
                return caps.get(PREVIEW) == "ready"
            wait(ready)
            assert client.post("/api/operator/invoke", json=dict(device_id="cam-01", capability=PREVIEW,
                                                                  arguments={"seconds": 20}, idempotency_key="live")).json()["ok"]
            frame = wait(lambda: (r := client.get("/api/operator/preview/cam-01")).status_code == 200 and r)
            assert frame.content == JPEG
            assert device.preview.active()
            queued = client.post("/api/operator/invoke", json=dict(device_id="cam-01", capability=CAMERA,
                                                                   arguments={}, idempotency_key="photo")).json()
            op = wait(lambda: next((o for o in client.get("/api/operator/state").json()["operations"]
                                    if o["operation_id"] == queued["operation_id"] and o["state"] == "succeeded"), None))
            assert op["validation"]["reason"] == "not_requested"
            # Without a viewer the camera stops on its own after the grace period.
            wait(lambda: not device.preview.active(), seconds=15)
    finally:
        stop.set()
        server.should_exit = True
