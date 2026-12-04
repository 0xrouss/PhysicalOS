"""Device HTTP endpoints and development providers speaking the same protocol."""

import asyncio
from ipaddress import ip_address
import json
from pathlib import Path
import secrets
from uuid import uuid4

from fastapi import APIRouter, Request
from pydantic import ValidationError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
import httpx

from .models import DeviceResult, Heartbeat, HumanResponse, ImageMetadata, Register, Session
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
    return request.app.state.runtime.registry.register(body, config)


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


async def serve_simulator(app, device_id: str) -> None:
    settings = app.state.runtime.settings
    provider = settings.identity(device_id)
    if not provider.get("simulated"):
        raise ValueError(f"Configure a simulated identity for {device_id}")
    boot_id, session = str(uuid4()), None
    capabilities = [{"name": name, "health": "ready", "properties": {}} for name in provider["capabilities"]]
    registration = dict(schema_version=1, device_id=device_id, boot_id=boot_id, label=f"SIMULATED {device_id}",
                        adapter_kind="fixture", capabilities=capabilities)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
                                 headers={"Authorization": f"Bearer {provider['token']}"}) as client:
        while True:
            if simulation_state(settings.data_dir, device_id)["online"]:
                if session is None:
                    response = await client.post("/v1/devices/register", json=registration)
                    response.raise_for_status()
                    session = {"boot_id": boot_id, "connection_epoch": response.json()["connection_epoch"]}
                heartbeat = await client.post(f"/v1/devices/{device_id}/heartbeat", json={**session, "capabilities": capabilities})
                if heartbeat.json().get("error", {}).get("code") == "STALE_SESSION":
                    session = None
                else:
                    heartbeat.raise_for_status()
            else:
                session = None
            await asyncio.sleep(settings.heartbeat_ms / 1000)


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


class BodyTooLarge(MultiPartException):
    pass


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
