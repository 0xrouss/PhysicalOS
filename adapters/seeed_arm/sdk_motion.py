"""PhysicalOS bridge to the official Seeed SDK's separate Python runtime."""

import json
import os
from pathlib import Path
import subprocess

from . import motion


MOVE_POSE = "arm.move_pose.v1"
PICK = "arm.pick.v1"
POSITION = {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number"}}
JOINTS = {"type": "array", "minItems": 6, "maxItems": 6, "items": {"type": "number"}}


def arguments(required, **properties):
    return {"type": "object", "required": required, "properties": properties, "additionalProperties": False}


POSE = arguments(["position_m", "rpy_rad"], position_m=POSITION, rpy_rad=POSITION)
TARGET = arguments(["target_id", "position_m"], target_id={"type": "string", "maxLength": 64}, position_m=POSITION)
CONTRACTS = {
    motion.MOVE: arguments(["joints_rad"], joints_rad=JOINTS),
    MOVE_POSE: POSE,
    motion.HOME: motion.EMPTY,
    motion.GRIPPER: arguments(["action"], action={"enum": ["open", "close"]}),
    PICK: TARGET,
}
RESULT = arguments(["joints_rad", "gripper_rad", "stages"], joints_rad=JOINTS,
                   gripper_rad={"type": "number"}, stages={"type": "array", "items": {"type": "string"}})


class SDKMotion:
    def __init__(self, root, python, profile_path, home, check_attachment):
        self.root = Path(root).resolve(strict=True)
        # Keep the virtual environment's Python launcher, even when it is a symlink.
        self.python = Path(python).absolute()
        if not self.python.is_file():
            raise ValueError("Seeed SDK Python interpreter is missing")
        self.profile = json.loads(Path(profile_path).read_text())
        self.home = [home[joint]["motor_rad"] for joint in motion.AXIS_LIMITS]
        self.check_attachment = check_attachment
        self.active = None
        self.ready = None

    def contract(self):
        return {name: schema for name, schema in CONTRACTS.items()
                if (name != motion.GRIPPER or self.profile.get("gripper"))
                and (name != PICK or self.profile.get("gripper") and self.profile.get("pick"))}

    def result_schema(self, capability):
        return RESULT

    def invoke(self, **request):
        source_root = Path(__file__).resolve().parents[2]
        env = {key: value for key, value in os.environ.items() if not key.startswith("PHYSICAL_OS_")}
        env["PYTHONPATH"] = os.pathsep.join(map(str, (source_root, self.root)))
        with subprocess.Popen([str(self.python), "-m", "adapters.seeed_arm.sdk_worker"], cwd=self.root, env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            self.active = process
            try:
                payload = {**request, "profile": self.profile, "home": self.home}
                stdout, stderr = process.communicate(json.dumps(payload), timeout=request.get("budget_s", 5) + 1)
            except subprocess.TimeoutExpired as error:
                process.terminate()
                try:
                    process.communicate(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                raise OSError("Seeed SDK worker timed out; hardware watchdog remains armed") from error
            finally:
                self.active = None
        if process.returncode:
            raise OSError((stderr.strip().splitlines()[-1] if stderr.strip() else "Seeed SDK worker stopped")[:250])
        return json.loads(stdout)

    def available(self):
        self.check_attachment()
        if self.ready is None:
            self.ready = set(self.invoke(mode="probe")["capabilities"])
        return self.ready.copy()

    def run(self, capability, values, budget_s=18):
        self.check_attachment()
        return self.invoke(mode="execute", capability=capability, arguments=values, budget_s=budget_s)

    def stop(self):
        if (process := self.active) is not None and process.poll() is None:
            process.terminate()
