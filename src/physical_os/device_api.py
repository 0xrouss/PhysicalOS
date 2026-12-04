"""Device HTTP endpoints and development providers speaking the same protocol."""

import asyncio
from ipaddress import ip_address
import json
from pathlib import Path
import secrets
from uuid import uuid4

from fastapi import APIRouter, Request
import httpx

from .models import Heartbeat, Register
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
