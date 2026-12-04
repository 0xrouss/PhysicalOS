"""Publish Seeed Studio reBot B601-DM status and telemetry in PhysicalOS."""

import argparse
import asyncio
from functools import partial
import json
import os
import re
import subprocess
import sys
from time import monotonic
from urllib.parse import quote
from uuid import uuid4

import httpx

from physical_os.models import Command, Registration

from . import active_can
from .pcan import USB_CHANNELS, reader as pcan_reader
from .telemetry import CAPABILITY as TELEMETRY
from .telemetry import OUTPUT_SCHEMA as TELEMETRY_OUTPUT_SCHEMA, simulated_telemetry
from .usb import BRIDGE_STATES, bridge_status


CAPABILITY = "robot.arm.bridge_status.v1"
INPUT_SCHEMA = {"type": "object", "additionalProperties": False}
CAPABILITY_CONTRACT = {
    "input_schema": INPUT_SCHEMA,
    "output_schema": {
        "type": "object",
        "properties": {"bridge_status": {"enum": list(BRIDGE_STATES)}},
        "required": ["bridge_status"],
        "additionalProperties": False,
    },
}
DEVICE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")


def capability(status):
    return {
        "name": CAPABILITY,
        "health": "ready" if status is not None else "unavailable",
        "properties": {"bridge_status": status or "unavailable"},
    }


async def read_status(probe):
    try:
        return await asyncio.to_thread(probe)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


async def post(client, route, body):
    response = await client.post(route, json=body)
    response.raise_for_status()
    return response.json()


def telemetry_capability(bridge, name):
    return {"name": name, "health": "ready" if bridge == "connected" else "unavailable"}


async def poll(client, path, registration, session, probe, telemetry, telemetry_name):
    command = (await post(client, path + "/poll", session))["command"]
    if command is None:
        return
    command = Command.model_validate(command)
    if (command.device_id != registration.device_id or command.boot_id != registration.boot_id
            or command.connection_epoch != registration.connection_epoch
            or command.arguments
            or (command.capability != CAPABILITY and (command.capability != telemetry_name or telemetry is None))):
        raise ValueError("Unexpected arm adapter command")

    operation = f"{path}/operations/{quote(command.operation_id, safe='')}"
    await post(client, operation + "/ack", session)
    status = await read_status(probe)
    if command.capability == CAPABILITY:
        result = {"bridge_status": status} if status is not None else None
        failure = ("USB_INVENTORY_UNAVAILABLE", "macOS USB inventory is unavailable")
    else:
        result = await read_status(telemetry) if status == "connected" else None
        failure = ("CAN_TELEMETRY_UNAVAILABLE", "The CAN telemetry channel is unavailable")
    outcome = {"result": result} if result is not None else {"error": {
        "code": failure[0], "message": failure[1], "retryable": True,
    }}
    await post(client, operation + "/result", {**session, **outcome})


async def run(client, probe, *, device_id, simulated, telemetry=None, telemetry_name=TELEMETRY):
    if not DEVICE_ID.fullmatch(device_id):
        raise ValueError("Use a provisioned lower-case device ID")

    boot_id = str(uuid4())
    path = f"/v1/devices/{device_id}"
    request = {
        "schema_version": 1,
        "device_id": device_id,
        "boot_id": boot_id,
        "label": ("SIMULATED " if simulated else "") + "reBot B601-DM monitor",
        "adapter_kind": "seeed_b601_dm",
        "metadata": {"transport": "usb-can", "model": "reBot Arm B601-DM"},
        "capabilities": [{**capability(None), **CAPABILITY_CONTRACT}],
    }
    if telemetry is not None:
        schema = active_can.OUTPUT_SCHEMA if telemetry_name == active_can.CAPABILITY else TELEMETRY_OUTPUT_SCHEMA
        request["capabilities"].append({
            **telemetry_capability(None, telemetry_name), "input_schema": INPUT_SCHEMA, "output_schema": schema,
        })
    registration = None
    while True:
        try:
            if registration is None:
                registration = Registration.model_validate(await post(client, "/v1/devices/register", request))
                if (registration.simulated != simulated or registration.virtual or registration.device_id != device_id
                        or registration.boot_id != boot_id
                        or min(registration.heartbeat_interval_ms, registration.poll_interval_ms) <= 0):
                    raise ValueError("Server registration does not match the adapter identity or mode")
                session = registration.model_dump(include={"boot_id", "connection_epoch"})
                next_heartbeat = next_poll = 0

            if monotonic() >= next_heartbeat:
                status = await read_status(probe)
                caps = [capability(status)]
                if telemetry is not None:
                    caps.append(telemetry_capability(status, telemetry_name))
                await post(client, path + "/heartbeat", {**session, "capabilities": caps})
                next_heartbeat = monotonic() + registration.heartbeat_interval_ms / 1000
            if monotonic() >= next_poll:
                await poll(client, path, registration, session, probe, telemetry, telemetry_name)
                next_poll = monotonic() + registration.poll_interval_ms / 1000
            await asyncio.sleep(max(0, min(next_heartbeat, next_poll) - monotonic()))
        except httpx.RequestError:
            await asyncio.sleep(0.5)
        except httpx.HTTPStatusError as error:
            status_code = error.response.status_code
            if status_code == 409 and error.response.json().get("error", {}).get("code") == "STALE_SESSION":
                registration = None
            elif status_code < 500:
                raise
            await asyncio.sleep(0.5)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true", help="Print USB bridge status")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--simulate", action="store_true", help="Use simulated bridge status and telemetry")
    mode.add_argument("--pcan-channel", choices=USB_CHANNELS, help="Read telemetry on a USB-CAN channel in listen-only mode")
    mode.add_argument("--motorbridge-channel", choices=USB_CHANNELS, help="Request telemetry with MotorBridge")
    parser.add_argument("--usb-location", type=lambda value: int(value, 16), help="Select a macOS USB location in hex")
    args = parser.parse_args()
    if not args.simulate and sys.platform != "darwin":
        parser.error("USB bridge detection requires macOS")

    probe = (lambda: "connected") if args.simulate else partial(bridge_status, args.usb_location)
    if args.probe:
        status = await read_status(probe)
        print(json.dumps({"bridge_status": status or "unavailable", "simulated": args.simulate}))
        return 0 if status is not None else 1

    try:
        telemetry = simulated_telemetry if args.simulate else None
        telemetry_name = TELEMETRY
        if args.pcan_channel:
            telemetry = pcan_reader(args.pcan_channel)
        if args.motorbridge_channel:
            telemetry = active_can.MotorBridge(args.motorbridge_channel).read
            telemetry_name = active_can.CAPABILITY
        async with httpx.AsyncClient(
            base_url=os.environ["PHYSICAL_OS_DEVICE_URL"],
            headers={"Authorization": "Bearer " + os.environ["PHYSICAL_OS_DEVICE_TOKEN"]},
            trust_env=False,
            timeout=3.0,
        ) as client:
            await run(client, probe, device_id=os.environ["PHYSICAL_OS_DEVICE_ID"],
                      simulated=args.simulate, telemetry=telemetry, telemetry_name=telemetry_name)
    except KeyError as error:
        parser.exit(1, f"Missing environment variable {error}\n")
    except httpx.HTTPStatusError as error:
        parser.exit(1, f"PhysicalOS returned HTTP {error.response.status_code}\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
