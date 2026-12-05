"""Expose reBot peripherals and the optional DM controller."""

import argparse
import asyncio
from contextlib import nullcontext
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

from . import active_can, leader, motion, pose
from .sdk_motion import REBOT_KIND, SDKMotion, STOP, TOOL_STATE
from .__main__ import DEVICE_ID, INPUT_SCHEMA, post
from .telemetry import JOINTS as FOLLOWER_JOINTS


STATE = "arm.state.v1"
TELEMETRY_S = 0.1
CAMERA = "vision.capture.v1"
KINDS = {"follower": REBOT_KIND, "leader": "seeed_rebot_102", "wrist": "seeed_rebot_wrist"}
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


def paired_attachment(role):
    connection = os.environ["REBOT_USB_CONNECTION"]
    port = os.environ["PHYSICAL_OS_DEVICE_PORT"]
    snapshot = usb_snapshot()
    current = snapshot.get(connection)
    if (current is None or current.name != port
            or (current.transport, current.vid, current.pid, current.product) != DEVICES[role]):
        raise OSError("The paired reBot USB attachment has changed")
    # PCBUSB channel numbers are not IOKit locations. Verify that only the
    # paired bridge could be addressed by the configured PCBUSB channel.
    if role == "follower" and sum(
        (item.vid, item.pid, item.product) == DEVICES[role][1:] for item in snapshot.values()
    ) != 1:
        raise OSError("Multiple XCAN-USB bridges; cannot verify the PCBUSB channel")
    return current


def device_reader(role, channel, simulated):
    if simulated:
        if role == "wrist":
            from adapters.sim.__main__ import fixture_images
            return lambda view: decode_jpeg(fixture_images()[view])
        joints = leader.JOINTS if role == "leader" else FOLLOWER_JOINTS
        return lambda _: joint_state({joint: joint * 0.02 for joint in joints})

    def read(_):
        current = paired_attachment(role)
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
            return joint_state(leader.read(current.name))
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


async def run(client, read, role, device_id, label, simulated=False, actuator=None):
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
    motion_health = set()
    motion_contracts = actuator.contract() if actuator else {}
    motion_inhibited = False

    def capability():
        live = dict(properties)
        if name == STATE and callable(getattr(actuator, "positions", None)):
            # Kinematic followers publish joints with every heartbeat so viewers can animate without polling.
            live["joints"] = [{"joint_id": joint, "position_rad": round(float(value), 5)}
                              for joint, value in actuator.positions().items()]
        return {"name": name, "health": "ready" if ready else "unavailable", "properties": live}

    def motion_caps(declare=False):
        return [
            {"name": operation, "health": "ready" if operation in motion_health else "unavailable",
             "properties": actuator.properties(operation) if isinstance(actuator, SDKMotion) else {},
             **({"input_schema": schema, "output_schema": actuator.result_schema(operation)
                 if isinstance(actuator, SDKMotion) else motion.RESULT} if declare else {})}
            for operation, schema in motion_contracts.items()
        ]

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

    async def poll():
        data = (await post(client, path + "/poll", session))["command"]
        if data is None:
            return None
        command = Command.model_validate(data)
        if (command.device_id != device_id or command.boot_id != boot
                or command.capability not in {name, *motion_contracts}
                or command.connection_epoch != registration.connection_epoch):
            raise ValueError("Unexpected reBot command")
        return command

    async def stop_operation(command, *, interrupted):
        nonlocal motion_inhibited
        operation = f"{path}/operations/{command.operation_id}"
        # Request interruption before network acknowledgements can delay it.
        actuator.stop()
        motion_inhibited = not simulated
        await post(client, operation + "/ack", session)
        await post(client, operation + "/result", {**session, "result": {"interrupt_requested": interrupted}})

    async def sdk_operation(command):
        interval = min(registration.poll_interval_ms / 1000, 0.1)
        budget = command.execution_timeout_ms / 1000 - 0.8
        actuator.prepare()
        task = asyncio.create_task(asyncio.to_thread(actuator.run, command.capability, command.arguments, budget))
        heartbeat = monotonic()
        # Joint telemetry rides on heartbeats; send them faster while a published model is moving.
        period = registration.heartbeat_interval_ms / 1000
        if callable(getattr(actuator, "positions", None)):
            period = min(period, TELEMETRY_S)
        try:
            while not task.done():
                await asyncio.wait([task], timeout=interval)
                if not task.done() and monotonic() >= heartbeat:
                    await post(client, path + "/heartbeat", {**session, "capabilities": [capability(), *motion_caps()]})
                    heartbeat = monotonic() + period
                if not task.done() and STOP in motion_health:
                    if stop := await poll():
                        if stop.capability != STOP:
                            raise OSError("Only an arm stop may be delivered during a running command")
                        await stop_operation(stop, interrupted=not task.done())
            return await task
        finally:
            if not task.done():
                actuator.stop()
                await asyncio.gather(task, return_exceptions=True)

    while True:
        try:
            if registration is None:
                registration = Registration.model_validate(await post(client, "/v1/devices/register", {
                    "schema_version": 1, "device_id": device_id, "boot_id": boot,
                    "label": label, "adapter_kind": KINDS[role], "metadata": {"rebot_role": role},
                    "capabilities": [{**capability(), **contract}, *motion_caps(declare=True)],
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
                if actuator and ready and (not motion_inhibited or isinstance(actuator, SDKMotion)):
                    try:
                        motion_health = await asyncio.to_thread(actuator.available)
                        if motion_inhibited:
                            motion_health &= {STOP, TOOL_STATE}
                    except (OSError, ValueError):
                        motion_health = set()
                else:
                    motion_health = set()
                await post(client, path + "/heartbeat", {**session, "capabilities": [capability(), *motion_caps()]})
                next_heartbeat = monotonic() + registration.heartbeat_interval_ms / 1000

            command = await poll()
            if command is not None:
                if command.capability == STOP:
                    await stop_operation(command, interrupted=False)
                    next_heartbeat = 0
                    continue
                view = (CaptureArgs.model_validate(command.arguments).target_view or "front") if name == CAMERA else None
                if command.capability == STATE and command.arguments:
                    raise ValueError("arm.state.v1 expects empty arguments")
                operation = f"{path}/operations/{command.operation_id}"
                await post(client, operation + "/ack", session)
                if command.capability in motion_contracts:
                    try:
                        if command.capability not in motion_health:
                            raise OSError("Movement preflight is unavailable")
                        if isinstance(actuator, SDKMotion):
                            reading = await sdk_operation(command)
                        else:
                            reading = await asyncio.to_thread(actuator.run, command.capability, command.arguments)
                        outcome = {"result": reading}
                    except ValueError as error:
                        if not isinstance(actuator, SDKMotion):
                            motion_inhibited = True
                            motion_health.clear()
                        outcome = {"error": {"code": "REBOT_INVALID_TARGET", "message": str(error), "retryable": False}}
                    except (OSError, httpx.HTTPError) as error:
                        print(f"self-test unavailable: reBot movement stopped: {error}", flush=True)
                        outcome = {"error": {"code": "REBOT_MOTION_STOPPED", "message": str(error), "retryable": False}}
                        motion_health &= {STOP, TOOL_STATE}
                        motion_inhibited = not simulated
                    await post(client, operation + "/result", {**session, **outcome})
                    next_heartbeat = 0
                    continue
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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--simulate", action="store_true", help="Use the existing read-only peripheral fixtures")
    mode.add_argument("--simulate-dm", action="store_true", help="Run the official kinematic DM follower")
    parser.add_argument("--meshcat", action="store_true", help="Show the simulated DM joints and jaw in MeshCat")
    parser.add_argument("--motorbridge-channel", default="PCAN_USBBUS1", choices=["PCAN_USBBUS1"])
    args = parser.parse_args()
    if args.meshcat and not args.simulate_dm:
        parser.error("--meshcat requires --simulate-dm")
    try:
        simulated = args.simulate or args.simulate_dm
        reader = device_reader(args.role, args.motorbridge_channel, simulated)
        actuator = None
        view = nullcontext()
        if args.simulate_dm:
            if args.role != "follower":
                raise ValueError("The DM model applies to the follower peripheral")
            from .simulation import SimulatedMotion

            actuator = SimulatedMotion(os.environ["REBOT_SDK_ROOT"], os.environ["REBOT_SDK_PYTHON"])
            reader = lambda _: joint_state(actuator.positions())
            if args.meshcat:
                from .meshcat_view import preview

                view = preview(actuator.root, actuator.python)
        if args.role == "follower" and not simulated and os.environ.get("REBOT_MOTION_APPROVED") == "1":
            if os.environ.get("REBOT_READ_APPROVED") != "1":
                raise ValueError("The read-only self-test requires local approval before arming movement")

            def open_paired_joints():
                paired_attachment("follower")
                return active_can.MotorBridge(args.motorbridge_channel).open_joints()

            base_reference = os.environ.get("REBOT_BASE_REFERENCE_RAD")
            grip_reference = os.environ.get("REBOT_GRIPPER_REFERENCE_RAD")
            supported_home = None
            if home_file := os.environ.get("REBOT_HOME_FILE"):
                attachment = paired_attachment("follower")
                home = pose.load_home(Path(home_file), os.environ["PHYSICAL_OS_DEVICE_ID"], attachment.location)
                if base_reference is not None:
                    raise ValueError("Choose the home file or the separate base reference")
                base_reference = home[motion.BASE_JOINT]["motor_rad"]
                if os.environ.get("REBOT_PASSIVE_SUPPORT_APPROVED") == "1":
                    supported_home = home
            sdk_options = [os.environ.get(key) for key in ("REBOT_SDK_ROOT", "REBOT_SDK_PYTHON", "REBOT_SDK_PROFILE")]
            if any(sdk_options):
                if not all(sdk_options) or not supported_home:
                    raise ValueError("SDK motion requires all three SDK settings and a paired, supported home")
                actuator = SDKMotion(*sdk_options, supported_home, lambda: paired_attachment("follower"))
            else:
                actuator = motion.Motion(
                    open_paired_joints, float(base_reference) if base_reference else None,
                    float(grip_reference) if grip_reference else None,
                    temporary_gripper_watchdog=os.environ.get("REBOT_GRIPPER_WATCHDOG_APPROVED") == "1",
                    factory_base_demo=os.environ.get("REBOT_FACTORY_BASE_DEMO_APPROVED") == "1",
                    supported_home=supported_home,
                    factory_loaded_axes=os.environ.get("REBOT_FACTORY_LOADED_AXES_APPROVED") == "1",
                    factory_loaded_speed=float(os.environ.get("REBOT_FACTORY_LOADED_SPEED_RAD_S", motion.BASE_DEMO_SPEED)),
                )
        with view as publish:
            if publish:
                actuator.preview = publish
                actuator.show()
            async with httpx.AsyncClient(
                base_url=os.environ["PHYSICAL_OS_DEVICE_URL"],
                headers={"Authorization": "Bearer " + os.environ["PHYSICAL_OS_DEVICE_TOKEN"]},
                trust_env=False, timeout=4,
            ) as client:
                await run(client, reader, args.role, os.environ["PHYSICAL_OS_DEVICE_ID"],
                          os.environ["PHYSICAL_OS_DEVICE_LABEL"], simulated, actuator)
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"reBot configuration error: {error}\n")
    except httpx.HTTPStatusError as error:
        parser.exit(1, f"Device API HTTP {error.response.status_code}\n")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
