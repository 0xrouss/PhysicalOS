"""Device HTTP endpoints and development providers speaking the same protocol."""

import asyncio
from ipaddress import ip_address
import json
from pathlib import Path
import logging
import secrets
from time import monotonic
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from pydantic import ValidationError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
import httpx

from .models import PREVIEW, DeviceResult, Heartbeat, HumanResponse, ImageMetadata, Register, Session
from .storage import CAMERA, Problem


def loopback(request: Request) -> bool:
    try:
        return request.client is not None and ip_address(request.client.host).is_loopback
    except ValueError:
        return False


def authorized(request: Request, expected: str) -> bool:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return bool(expected and scheme.lower() == "bearer" and secrets.compare_digest(value.encode(), expected.encode()))


def identity(request: Request, device_id: str) -> dict:
    config = request.app.state.runtime.settings.identity(device_id)
    if not authorized(request, config.get("token", "")) or (device_id == "operator-ui" and not loopback(request)):
        raise Problem("UNAUTHORIZED", "Device credentials are required", status=401)
    return config


router = APIRouter(prefix="/v1/devices")


@router.post("/register")
async def register(request: Request, body: Register):
    config = identity(request, body.device_id)
    runtime = request.app.state.runtime
    registration = runtime.registry.register(body, config)
    if request.client is not None:
        runtime.console.peers[body.device_id] = request.client.host
    return registration


@router.post("/{device_id}/heartbeat")
async def heartbeat(device_id: str, body: Heartbeat, request: Request):
    identity(request, device_id)
    return request.app.state.runtime.registry.heartbeat(device_id, body)


SIMULATORS = {"sim-camera-01": "front", "sim-m5-01": "side"}


def simulation_state(directory: Path, device_id: str) -> dict:
    path = directory / f"{device_id}.json"
    if path.is_file():
        return json.loads(path.read_text())
    return {"online": True, "view": SIMULATORS[device_id]}


def _fixture_jpeg(directory: Path, view: str) -> bytes:
    from .markers import render_view_image
    from .missions import fixture_for

    generated = directory / "fixtures" / f"{view}.jpg"
    if generated.is_file():
        return generated.read_bytes()
    return render_view_image(fixture_for("three_faces_v1"), view)


async def _simulate_operation(client, device, session, command, directory, view, frame_seq):
    endpoint = f"{device}/operations/{command['operation_id']}"
    ack = await client.post(endpoint + "/ack", json=session)
    if not ack.is_success:
        return
    if command["capability"] != CAMERA:
        displayed = {"displayed": True}
        if command["capability"] == "ui.prompt.v1":
            displayed["interaction_id"] = command["interaction"]["interaction_id"]
        elif command["capability"] == "ui.clear.v1":
            displayed["interaction_id"] = command["arguments"]["interaction_id"]
        await client.post(endpoint + "/result", json=dict(session, result=displayed))
        return
    try:
        jpeg = await asyncio.to_thread(_fixture_jpeg, directory, view)
    except (OSError, Problem, ModuleNotFoundError) as error:
        logging.getLogger(__name__).warning("Cannot load simulated fixtures: %s", error)
        await client.post(endpoint + "/result", json=dict(session, error={
            "code": "NO_VALID_EVIDENCE", "message": "Simulated fixture could not be loaded", "retryable": True,
        }))
        return
    metadata = dict(session, schema_version=1, frame_seq=frame_seq, captured_at_device=None,
                    width=640, height=480, mime_type="image/jpeg")
    await client.post(endpoint + "/image", files={
        "metadata": (None, json.dumps(metadata), "application/json"),
        "image": ("simulated.jpg", jpeg, "image/jpeg"),
    })


async def serve_simulator(app, device_id: str) -> None:
    settings = app.state.runtime.settings
    provider = settings.identity(device_id)
    if not provider.get("simulated"):
        logging.getLogger(__name__).warning("Configure a simulated identity for %s", device_id)
        return
    boot_id, session = str(uuid4()), None
    frame_seq, next_heartbeat = 0, 0.0
    device = f"/v1/devices/{device_id}"
    capabilities = [{"name": name, "health": "ready", "properties": {}} for name in provider["capabilities"]]
    registration = dict(schema_version=1, device_id=device_id, boot_id=boot_id, label=f"SIMULATED {device_id}",
                        adapter_kind="fixture", capabilities=capabilities)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
                                 headers={"Authorization": f"Bearer {provider['token']}"}) as client:
        while True:
            state = simulation_state(settings.data_dir, device_id)
            if not state["online"]:
                session = None
                await asyncio.sleep(settings.poll_ms / 1000)
                continue
            if session is None:
                response = await client.post("/v1/devices/register", json=registration)
                response.raise_for_status()
                session = {"boot_id": boot_id, "connection_epoch": response.json()["connection_epoch"]}
                next_heartbeat = 0
            if monotonic() >= next_heartbeat:
                heartbeat = await client.post(device + "/heartbeat", json={**session, "capabilities": capabilities})
                next_heartbeat = monotonic() + settings.heartbeat_ms / 1000
                if heartbeat.json().get("error", {}).get("code") == "STALE_SESSION":
                    session = None
                    continue
                heartbeat.raise_for_status()
            reply = await client.post(device + "/poll", json=session)
            if reply.json().get("error", {}).get("code") == "STALE_SESSION":
                session = None
                continue
            reply.raise_for_status()
            command = reply.json()["command"]
            if command:
                frame_seq += command["capability"] == CAMERA
                await _simulate_operation(client, device, session, command, settings.data_dir, state["view"], frame_seq)
            await asyncio.sleep(settings.poll_ms / 1000)


@router.post("/{device_id}/poll")
async def poll(device_id: str, body: Session, request: Request):
    identity(request, device_id)
    return request.app.state.runtime.operations.poll(device_id, body)


@router.post("/{device_id}/operations/{op_id}/ack")
async def ack(device_id: str, op_id: str, body: Session, request: Request):
    identity(request, device_id)
    return request.app.state.runtime.operations.ack(device_id, op_id, body)


@router.post("/{device_id}/operations/{op_id}/result")
async def result(device_id: str, op_id: str, body: DeviceResult, request: Request):
    identity(request, device_id)
    return request.app.state.runtime.operations.result(device_id, op_id, body)


@router.get("/{device_id}/operations/{op_id}/input-image")
async def input_image(device_id: str, op_id: str, request: Request):
    identity(request, device_id)
    try:
        session = Session.model_validate({
            "boot_id": request.headers["X-Boot-Id"],
            "connection_epoch": int(request.headers["X-Connection-Epoch"]),
        })
    except (KeyError, ValueError) as error:
        raise Problem("INVALID_ARGUMENT", "Supply the device session headers", status=422) from error
    path = request.app.state.runtime.operations.input_image(device_id, op_id, session)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


class BodyTooLarge(MultiPartException):
    pass


def session_headers(request: Request) -> Session:
    try:
        return Session.model_validate({
            "boot_id": request.headers["X-Boot-Id"],
            "connection_epoch": int(request.headers["X-Connection-Epoch"]),
        })
    except (KeyError, ValueError) as error:
        raise Problem("INVALID_ARGUMENT", "Supply the device session headers", status=422) from error


@router.post("/{device_id}/preview")
async def preview_frame(device_id: str, request: Request):
    """One live-view JPEG from the current session; the reply says whether the console still watches."""
    identity(request, device_id)
    runtime = request.app.state.runtime
    device = runtime.registry.session(device_id, session_headers(request))
    if not any(cap["name"] == PREVIEW for cap in device["capabilities"]):
        raise Problem("UNSUPPORTED_CAPABILITY", "This device has not declared vision.preview.v1", status=422)
    if request.headers.get("content-type") != "image/jpeg":
        raise Problem("INVALID_ARGUMENT", "Send the frame as image/jpeg", status=422)
    limit = runtime.settings.max_image_bytes
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise Problem("PAYLOAD_TOO_LARGE", "Preview frame exceeds the size limit", status=413)
    if not (body.startswith(b"\xff\xd8") and body.endswith(b"\xff\xd9")):
        raise Problem("INVALID_ARGUMENT", "Preview frame is not a JPEG", status=422)
    return {"ok": True, "watching": runtime.previews.put(device_id, bytes(body))}


@router.post("/{device_id}/operations/{op_id}/image")
async def image(device_id: str, op_id: str, request: Request):
    identity(request, device_id)
    runtime = request.app.state.runtime
    limit = runtime.settings.max_image_bytes
    # Bound the whole stream, including uploads without Content-Length.
    async def bounded():
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > limit + 16384:
                raise BodyTooLarge("Image request exceeds the size limit")
            yield chunk

    parser = MultiPartParser(request.headers, bounded(), max_files=1, max_fields=1, max_part_size=8192)
    try:
        form = await parser.parse()
    except BodyTooLarge as error:
        raise Problem("PAYLOAD_TOO_LARGE", "Image request exceeds the size limit", status=413) from error
    except (MultiPartException, ValueError) as error:
        raise Problem("INVALID_ARGUMENT", "Invalid multipart image request", status=422) from error
    try:
        image = form.get("image")
        raw = form.get("metadata")
        if not isinstance(image, UploadFile) or image.content_type != "image/jpeg" or not isinstance(raw, str):
            raise Problem("INVALID_ARGUMENT", "Supply JPEG image and JSON metadata parts", status=422)
        try:
            metadata = ImageMetadata.model_validate_json(raw)
        except ValidationError as error:
            raise Problem("INVALID_ARGUMENT", "Invalid image metadata", status=422) from error
        return await runtime.operations.image(device_id, op_id, metadata, await image.read(limit + 1))
    finally:
        await form.close()


@router.post("/{device_id}/interactions/{interaction_id}/response")
async def human_response(device_id: str, interaction_id: str, body: HumanResponse, request: Request):
    identity(request, device_id)
    return request.app.state.runtime.missions.respond(device_id, interaction_id, body)
