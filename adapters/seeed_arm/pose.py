"""Teach a local reBot home from stationary encoders with the drives disabled."""

import argparse
from datetime import datetime, timezone
import json
from math import isfinite
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep

from discovery.adapters import Adapters, HERE, read_env
from discovery.macos import usb_snapshot

from .active_can import MotorBridge, read_feedback
from .telemetry import JOINTS


def capture(open_joints):
    with open_joints() as motors:
        def sample():
            states = read_feedback(motors)
            if set(states) != set(JOINTS) or any(
                state.status_code != 0 or abs(state.vel) > 0.025 for state in states.values()
            ):
                raise OSError("Every reBot motor must report disabled, stationary and fault-free")
            readings = {joint: {"motor_rad": states[joint].pos,
                                "output_rad": motors[joint].damiao_get_param_f32(81, 100)} for joint in JOINTS}
            if not all(isfinite(value) for values in readings.values() for value in values.values()):
                raise OSError("The reBot returned a non-finite encoder reading")
            return readings

        first = sample()
        sleep(0.3)
        final = sample()
        if any(abs(value - first[joint][field]) > 0.006
               for joint, readings in final.items() for field, value in readings.items()):
            raise OSError("The reBot pose moved between encoder readings")
    return final


def write_home(path, device_id, location, joints):
    body = {"schema_version": 1, "device_id": device_id, "usb_location": location,
            "recorded_at": datetime.now(timezone.utc).isoformat(), "joints": joints}
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(body, stream, indent=2, allow_nan=False)
            stream.write("\n")
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def load_home(path, device_id, location):
    body = json.loads(path.read_text())
    if (body["schema_version"] != 1 or body["device_id"] != device_id or body["usb_location"] != location
            or set(body["joints"]) != {str(joint) for joint in JOINTS}):
        raise ValueError("The home file does not match the paired reBot follower")
    joints = {}
    for joint in JOINTS:
        readings = body["joints"][str(joint)]
        if any(type(readings[field]) not in {int, float} or not isfinite(readings[field])
               for field in ("motor_rad", "output_rad")):
            raise ValueError("The home file requires finite encoder readings for every joint")
        joints[joint] = readings
    return joints


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("device_id", help="Follower identity provisioned in discovery/.env")
    parser.add_argument("--output", required=True, type=Path, help="Local home configuration file")
    args = parser.parse_args()
    try:
        if os.environ.get("REBOT_READ_APPROVED") != "1" or os.environ.get("REBOT_MOTION_APPROVED") == "1":
            raise ValueError("Run teach-home with approved read-only access")
        inventory = usb_snapshot()
        bridges = [item for item in inventory.values()
                   if (item.transport, item.vid, item.pid, item.product) == ("usb", "0c72", "000c", "XCAN-USB")]
        if len(bridges) != 1:
            raise ValueError("Teaching requires exactly one paired XCAN-USB bridge")
        bridge, = bridges
        pairing = Adapters(read_env(HERE / ".env")).identify(bridge)
        if pairing.device_id != args.device_id or pairing.manifest.get("adapter_kind") != "seeed_b601_dm":
            raise ValueError("The requested follower is not paired to the attached XCAN-USB bridge")
        if usb_snapshot().get(bridge.connection) != bridge:
            raise OSError("The paired follower attachment has changed")
        joints = capture(MotorBridge("PCAN_USBBUS1").open_joints)
        write_home(args.output, args.device_id, bridge.location, joints)
        print(json.dumps(joints, indent=2))
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"reBot home capture failed: {error}\n")


if __name__ == "__main__":
    main()
