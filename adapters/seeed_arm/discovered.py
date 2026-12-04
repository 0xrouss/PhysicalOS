"""Expose read-only reBot peripherals launched by PhysicalOS discovery."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
from time import monotonic
from uuid import uuid4

import cv2
import httpx
import numpy as np

from discovery.macos import usb_snapshot
from physical_os.models import CaptureArgs, Command, Registration

from . import active_can, leader
from .__main__ import DEVICE_ID, INPUT_SCHEMA, post
from .telemetry import JOINTS as FOLLOWER_JOINTS


STATE = "arm.state.v1"
CAMERA = "vision.capture.v1"
KINDS = {"follower": "seeed_b601_dm", "leader": "seeed_rebot_102", "wrist": "seeed_rebot_wrist"}
DEVICES = {
    "follower": ("usb", "0c72", "000c", "XCAN-USB"),
    "leader": ("serial", "1a86", "7523", "USB Serial"),
    "wrist": ("usb", "1e45", "8022", "USB HD Camera"),
}
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "joints": {"type": "array", "minItems": 1, "maxItems": 7, "items": {
            "type": "object",
            "properties": {"joint_id": {"type": "integer", "minimum": 0, "maximum": 7},
                           "position_rad": {"type": "number"}},
            "required": ["joint_id", "position_rad"], "additionalProperties": False,
        }},
        "missing_joints": {"type": "array", "maxItems": 6, "uniqueItems": True,
                           "items": {"type": "integer", "minimum": 0, "maximum": 7}},
    },
    "required": ["joints", "missing_joints"], "additionalProperties": False,
}


def joint_state(positions):
    samples = [{"joint_id": joint, "position_rad": position}
               for joint, position in positions.items() if position is not None]
    if not samples:
        raise OSError("No joint responded to the read-only query")
    return {"joints": samples, "missing_joints": [joint for joint in positions if positions[joint] is None]}


def device_reader(role, channel, simulated):
    if simulated:
        if role == "wrist":
            from adapters.sim.__main__ import fixture_images
            return lambda view: decode_jpeg(fixture_images()[view])
        joints = leader.JOINTS if role == "leader" else FOLLOWER_JOINTS
        return lambda _: joint_state({joint: joint * 0.02 for joint in joints})

    connection = os.environ["REBOT_USB_CONNECTION"]
    port = os.environ["PHYSICAL_OS_DEVICE_PORT"]

    def read(_):
        snapshot = usb_snapshot()
        current = snapshot.get(connection)
        if (current is None or current.name != port
                or (current.transport, current.vid, current.pid, current.product) != DEVICES[role]):
            raise OSError("The paired reBot USB attachment has changed")
        if role == "wrist":
            unique_id = f"0x{int(current.location, 16):x}{current.vid}{current.pid}"
            picture = subprocess.run(
                ["/usr/bin/swift", str(Path(__file__).with_name("wrist.swift")), unique_id],
                capture_output=True, check=False, timeout=16,
            )
            if picture.returncode:
                raise OSError(picture.stderr.decode(errors="replace").strip()[:240] or "Wrist camera capture failed")
            return decode_jpeg(picture.stdout)
        if os.environ.get("REBOT_READ_APPROVED") != "1":
            raise OSError("Read-only motor-bus self-test awaits local operator approval")
        if role == "leader":
            return joint_state(leader.read(port))

        # PCBUSB channel numbers are not IOKit locations. With multiple identical
        # bridges there is no verified channel-to-attachment mapping.
        if sum((item.vid, item.pid, item.product) == DEVICES[role][1:] for item in snapshot.values()) != 1:
            raise OSError("Multiple XCAN-USB bridges; cannot verify the PCBUSB channel")
        result = active_can.MotorBridge(channel).read()
        positions = {joint: None for joint in FOLLOWER_JOINTS}
        positions.update((item["joint_id"], item["position_rad"]) for item in result["joints"])
        return joint_state(positions)

    return read


def decode_jpeg(jpeg):
    if not jpeg.startswith(b"\xff\xd8") or len(jpeg) > 2 * 1024 * 1024:
        raise OSError("Wrist camera did not return a supported JPEG")
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise OSError("Wrist camera JPEG could not be decoded")
    height, width = image.shape[:2]
    return jpeg, width, height


async def run(client, read, role, device_id, label, simulated=False):
    if not DEVICE_ID.fullmatch(device_id):
        raise ValueError("Use a provisioned lower-case device ID")
    name = CAMERA if role == "wrist" else STATE
    properties = {"position_hint": "wrist", "output_mime_types": ["image/jpeg"]} if name == CAMERA else {}
    contract = {} if name == CAMERA else {"input_schema": INPUT_SCHEMA, "output_schema": OUTPUT_SCHEMA}
    path = f"/v1/devices/{device_id}"
    boot = str(uuid4())
    registration = None
    ready = False
    next_probe = 0
    frame = 0
    last_error = None
    probe = None

    def capability():
        return {"name": name, "health": "ready" if ready else "unavailable", "properties": properties}

    async def sample(view):
        nonlocal ready, next_probe, last_error
        try:
            result = await asyncio.to_thread(read, view)
        except (OSError, ValueError, ImportError, subprocess.SubprocessError) as error:
            ready = False
            next_probe = monotonic() + 15
            message = str(error) or type(error).__name__
            if message != last_error:
                print(f"self-test unavailable: {message}", flush=True)
            last_error = message
            return None
        ready = True
        last_error = None
        return result

    while True:
        try:
            if registration is None:
                registration = Registration.model_validate(await post(client, "/v1/devices/register", {
                    "schema_version": 1, "device_id": device_id, "boot_id": boot,
                    "label": label, "adapter_kind": KINDS[role], "metadata": {"rebot_role": role},
                    "capabilities": [{**capability(), **contract}],
                }))
                if (registration.simulated != simulated or registration.virtual or registration.device_id != device_id
                        or registration.boot_id != boot):
                    raise ValueError("Server registration does not match the reBot identity or mode")
                session = registration.model_dump(include={"boot_id", "connection_epoch"})
                mode = "SIMULATED" if simulated else "PHYSICAL"
                print(f"registered device={device_id} epoch={registration.connection_epoch} mode={mode}", flush=True)
                next_heartbeat = 0
            if monotonic() >= next_heartbeat:
                if probe is not None and probe.done():
                    await probe
                    probe = None
                if not ready and probe is None and monotonic() >= next_probe:
                    probe = asyncio.create_task(sample("front"))
                await post(client, path + "/heartbeat", {**session, "capabilities": [capability()]})
                next_heartbeat = monotonic() + registration.heartbeat_interval_ms / 1000

            data = (await post(client, path + "/poll", session))["command"]
            if data is not None:
                command = Command.model_validate(data)
                if (command.device_id != device_id or command.boot_id != boot or command.capability != name
                        or command.connection_epoch != registration.connection_epoch):
                    raise ValueError("Unexpected reBot command")
                view = CaptureArgs.model_validate(command.arguments).target_view if name == CAMERA else None
                if name == STATE and command.arguments:
                    raise ValueError("arm.state.v1 expects empty arguments")
                operation = f"{path}/operations/{command.operation_id}"
                await post(client, operation + "/ack", session)
                result = await sample(view)
                if result is None:
                    await post(client, operation + "/result", {**session, "error": {
                        "code": "REBOT_READ_UNAVAILABLE", "message": "Unable to read the paired reBot peripheral",
                        "retryable": True,
                    }})
                    next_heartbeat = 0
                elif name == CAMERA:
                    frame += 1
                    jpeg, width, height = result
                    metadata = {**session, "schema_version": 1, "frame_seq": frame,
                                "width": width, "height": height, "mime_type": "image/jpeg"}
                    response = await client.post(operation + "/image", files={
                        "metadata": (None, json.dumps(metadata), "application/json"),
                        "image": ("wrist.jpg", jpeg, "image/jpeg"),
                    })
                    response.raise_for_status()
                else:
                    await post(client, operation + "/result", {**session, "result": result})
            await asyncio.sleep(registration.poll_interval_ms / 1000)
        except httpx.RequestError:
            await asyncio.sleep(0.5)
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 409 and error.response.json().get("error", {}).get("code") == "STALE_SESSION":
                registration = None
            elif error.response.status_code < 500:
                raise
            await asyncio.sleep(0.5)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=KINDS)
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--motorbridge-channel", default="PCAN_USBBUS1", choices=["PCAN_USBBUS1"])
    args = parser.parse_args()
    try:
        reader = device_reader(args.role, args.motorbridge_channel, args.simulate)
        async with httpx.AsyncClient(
            base_url=os.environ["PHYSICAL_OS_DEVICE_URL"],
            headers={"Authorization": "Bearer " + os.environ["PHYSICAL_OS_DEVICE_TOKEN"]},
            trust_env=False, timeout=4,
        ) as client:
            await run(client, reader, args.role, os.environ["PHYSICAL_OS_DEVICE_ID"],
                      os.environ["PHYSICAL_OS_DEVICE_LABEL"], args.simulate)
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"reBot configuration error: {error}\n")
    except httpx.HTTPStatusError as error:
        parser.exit(1, f"Device API HTTP {error.response.status_code}\n")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
