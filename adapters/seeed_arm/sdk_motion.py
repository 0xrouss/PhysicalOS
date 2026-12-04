"""PhysicalOS bridge to the official Seeed SDK's separate Python runtime."""

import json
import os
from pathlib import Path
import subprocess
from threading import Event, Lock

from . import motion


MOVE_POSE = "arm.move_pose.v1"
PICK = "arm.pick.v1"
MOVE_JOINT = "arm.move_joint.v1"
NUDGE = "arm.nudge.v1"
NAMED_POSE = "arm.pose.v1"
MOVE_TO = "arm.move_to.v1"
WRIST = "arm.wrist_rotate.v1"
TOOL_STATE = "arm.tool_state.v1"
STOP = "arm.stop.v1"
POSE_NAMES = ("home", "rest", "wave", "look_down", "point_left", "point_right")
DIRECTIONS = ("forward", "back", "left", "right", "up", "down")
POSITION = {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number"}}
JOINTS = {"type": "array", "minItems": 6, "maxItems": 6, "items": {"type": "number"}}


def arguments(required, **properties):
    return {"type": "object", "required": required, "properties": properties, "additionalProperties": False}


POSE = arguments(["position_m", "rpy_rad"], position_m=POSITION, rpy_rad=POSITION)
TARGET = arguments(["target_id", "position_m"], target_id={"type": "string", "maxLength": 64}, position_m=POSITION)
DELTA = {"type": "number", "minimum": -15, "maximum": 15}
XYZ = arguments(["x", "y", "z"], **{axis: {"type": "number", "description": "Metres in the DM base frame"}
                                   for axis in "xyz"})
GRIPPER = {**arguments(["action"], action={"enum": ["open", "close", "percent"]},
                       percent={"type": "number", "minimum": 0, "maximum": 100}),
           "if": {"properties": {"action": {"const": "percent"}}},
           "then": {"required": ["percent"]}, "else": {"not": {"required": ["percent"]}}}
CONTRACTS = {
    motion.MOVE: arguments(["joints_rad"], joints_rad=JOINTS),
    MOVE_POSE: POSE,
    motion.HOME: motion.EMPTY,
    motion.GRIPPER: GRIPPER,
    PICK: TARGET,
    MOVE_JOINT: arguments(["joint", "delta_deg"], joint={"type": "integer", "minimum": 1, "maximum": 6},
                          delta_deg=DELTA),
    NUDGE: arguments(["direction", "cm"], direction={"enum": list(DIRECTIONS)},
                     cm={"type": "number", "exclusiveMinimum": 0, "maximum": 5}),
    NAMED_POSE: arguments(["name"], name={"enum": list(POSE_NAMES)}),
    MOVE_TO: XYZ,
    WRIST: arguments(["delta_deg"], delta_deg=DELTA),
    TOOL_STATE: motion.EMPTY,
    STOP: motion.EMPTY,
}
DESCRIPTIONS = {
    motion.MOVE: "Set six absolute joint angles in radians, ordered from base to wrist.",
    MOVE_POSE: "Move end_link to an XYZ position in metres and a roll, pitch, yaw orientation in radians.",
    motion.HOME: "Return all six joints to the recorded, supported home.",
    motion.GRIPPER: "Open, close, or set jaw opening as a percentage (0 closed, 100 open).",
    PICK: "Pick the commissioned target, lift it, then return and release it at the same location.",
    MOVE_JOINT: "Rotate one arm motor by a signed angle in degrees. Joint 1 is base; joint 6 is wrist roll.",
    NUDGE: "Move end_link a few centimetres along a DM base axis: forward +X, left +Y, up +Z.",
    NAMED_POSE: "Move to one recorded posture. Wave is a static raised-wrist posture.",
    MOVE_TO: "Move end_link to an absolute XYZ point in metres in the DM base frame; orientation may change.",
    WRIST: "Rotate the wrist roll (joint 6) by a signed angle in degrees.",
    TOOL_STATE: "Read six joint positions, jaw motor position and end_link XYZ in the DM base frame.",
    STOP: "Interrupt the current arm operation. Physical motion stays inhibited until the adapter is restarted.",
}
CONTRACTS = {name: {**schema, "description": DESCRIPTIONS[name]} for name, schema in CONTRACTS.items()}
RESULT = arguments(["joints_rad", "gripper_rad", "stages"], joints_rad=JOINTS,
                   gripper_rad={"type": "number"}, stages={"type": "array", "items": {"type": "string"}})
STATE_RESULT = arguments(["joints_rad", "gripper_rad", "position_m", "rpy_rad"], joints_rad=JOINTS,
                         position_m=POSITION, rpy_rad=POSITION,
                         gripper_rad={"type": "number"}, gripper_percent={"type": "number"})
REBOT_KIND = "seeed_b601_dm"
STOP_RESULT = arguments(["interrupt_requested"], interrupt_requested={"type": "boolean"})
CONTROL_CAPABILITIES = {MOVE_JOINT, NUDGE, NAMED_POSE, MOVE_TO, WRIST, STOP, TOOL_STATE}


class SDKMotion:
    def __init__(self, root, python, profile_path, home, check_attachment):
        self.root = Path(root).resolve(strict=True)
        # Keep the virtual environment's Python launcher, even when it is a symlink.
        self.python = Path(python).absolute()
        if not self.python.is_file():
            raise ValueError("Seeed SDK Python interpreter is missing")
        self.profile = json.loads(Path(profile_path).read_text()) if profile_path is not None else {}
        self.home = [home[joint]["motor_rad"] for joint in motion.AXIS_LIMITS]
        self.check_attachment = check_attachment
        self.active = None
        self.process_lock = Lock()
        self.interrupted = Event()
        self.ready = None

    def contract(self):
        contracts = {
            name: schema for name, schema in CONTRACTS.items()
            if (name != motion.GRIPPER or self.profile.get("gripper"))
            and (name != PICK or self.profile.get("gripper") and self.profile.get("pick"))
            and (name not in CONTROL_CAPABILITIES or self.profile.get("control"))
        }
        if NAMED_POSE in contracts:
            poses = self.profile["control"].get("poses_rad", {})
            contracts[NAMED_POSE] = {**contracts[NAMED_POSE],
                                    "properties": {"name": {"enum": ["home", *(p for p in POSE_NAMES[1:] if p in poses)]}}}
        return contracts

    def result_schema(self, capability):
        return {STOP: STOP_RESULT, TOOL_STATE: STATE_RESULT}.get(capability, RESULT)

    def properties(self, capability):
        result = {"description": DESCRIPTIONS[capability]}
        if capability == PICK and (pick := getattr(self, "profile", {}).get("pick")):
            result["target"] = {key: pick[key] for key in ("target_id", "position_m") if key in pick}
        return result

    def prepare(self):
        self.interrupted.clear()

    def invoke(self, **request):
        source_root = Path(__file__).resolve().parents[2]
        env = {key: value for key, value in os.environ.items() if not key.startswith("PHYSICAL_OS_")}
        env["PYTHONPATH"] = os.pathsep.join(map(str, (source_root, self.root)))
        with subprocess.Popen([str(self.python), "-m", "adapters.seeed_arm.sdk_worker"], cwd=self.root, env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            with self.process_lock:
                self.active = process
                if self.interrupted.is_set():
                    process.terminate()
            try:
                payload = {**request, "profile": self.profile, "home": self.home}
                stdout, stderr = process.communicate(json.dumps(payload), timeout=request.get("budget_s", 5) + 1)
            except subprocess.TimeoutExpired as error:
                self.stop()
                try:
                    process.communicate(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                raise OSError("Seeed SDK worker timed out; hardware watchdog remains armed") from error
            finally:
                with self.process_lock:
                    self.active = None
        if process.returncode:
            message = (stderr.strip().splitlines()[-1] if stderr.strip() else "Seeed SDK worker stopped")[:250]
            if process.returncode == 2:
                raise ValueError(message)
            raise OSError(message)
        return json.loads(stdout)

    def available(self):
        self.check_attachment()
        if self.ready is None:
            self.prepare()
            self.ready = set(self.invoke(mode="probe")["capabilities"])
        return self.ready.copy()

    def run(self, capability, values, budget_s=18):
        self.check_attachment()
        return self.invoke(mode="execute", capability=capability, arguments=values, budget_s=budget_s)

    def stop(self):
        with self.process_lock:
            if self.interrupted.is_set():
                return
            self.interrupted.set()
            if (process := self.active) is not None and process.poll() is None:
                process.terminate()
