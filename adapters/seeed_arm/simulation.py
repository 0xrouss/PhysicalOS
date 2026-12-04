"""Kinematic B601-DM backend using the same Pinocchio planner as hardware."""

from time import monotonic

import numpy as np

from . import motion
from .sdk_motion import SDKMotion, TOOL_STATE
from .sdk_worker import GRIP_SPEED, TICK


HOME = [0.0, -0.75, -1.15, 0.25, 0.20, 0.0]


class SimulatedMotion(SDKMotion):
    def __init__(self, root, python):
        home = {joint: {"motor_rad": HOME[joint - 1]} for joint in motion.AXIS_LIMITS}
        super().__init__(root, python, None, home, lambda: None)
        self.current = HOME.copy()
        self.gripper = 0.0
        self.preview = None
        self.profile = {
            "speed_rad_s": 0.22,
            "arm_effort_nm": [27, 27, 27, 7, 7, 7],
            "gripper": {"open_rad": -0.4, "close_rad": 0, "contact_nm": 0.2},
            "control": {
                "table_z_m": 0.0,
                "joint_limits_rad": [[-2.5, 2.5], [-2.9, 0], [-3.14, 0], [-1.39, 1.57], [-1.57, 1.57], [-2.26, 2.26]],
                "poses_rad": {
                    "rest": [0.0, -0.80, -1.20, 0.25, 0.20, 0.0],
                    "wave": [0.0, -0.75, -1.15, 0.25, 0.20, 0.30],
                    "look_down": [0.0, -0.75, -1.15, 0.25, 0.40, 0.0],
                    "point_left": [0.3, *HOME[1:]],
                    "point_right": [-0.3, *HOME[1:]],
                },
            },
        }
        position = self.run(TOOL_STATE, {})["position_m"]
        self.profile["pick"] = {"target_id": "sim-part", "position_m": [*position[:2], position[2] - 0.05],
                                "rpy_rad": [0, 0, 0], "table_z_m": 0.0,
                                "position_only": True, "return_to_start": True}

    def positions(self):
        return dict(enumerate([*self.current, self.gripper], 1))

    def show(self):
        if self.preview:
            jaw = self.profile["gripper"]
            opening = (self.gripper - jaw["close_rad"]) / (jaw["open_rad"] - jaw["close_rad"])
            self.preview(self.current, opening)

    def run(self, capability, values, budget_s=18):
        deadline = monotonic() + budget_s
        result = self.invoke(mode="simulate", capability=capability, arguments=values,
                             joints_rad=self.current, gripper_rad=self.gripper, budget_s=budget_s)
        if capability == TOOL_STATE:
            return result
        steps = []
        grip = self.gripper
        for stage in result["waypoints"]:
            if "gripper_rad" in stage:
                target = stage["gripper_rad"]
                ticks = max(1, int(np.ceil(abs(target - grip) / (GRIP_SPEED * TICK))))
                steps.append((stage["name"], None, np.linspace(grip, target, ticks + 1)[1:]))
                grip = target
            else:
                steps.append((stage["name"], stage["joints_rad"], None))
        ticks = sum(len(joints if joints is not None else jaw) for _, joints, jaw in steps)
        if monotonic() + ticks * TICK > deadline:
            raise ValueError("Planned sequence exceeds the PhysicalOS command time budget")
        for _, joints, jaw in steps:
            samples = joints if joints is not None else jaw
            for sample in samples:
                if self.interrupted.wait(TICK):
                    raise InterruptedError("Simulated operation interrupted")
                if monotonic() >= deadline:
                    raise OSError("Simulated operation exceeded its command deadline")
                if joints is not None:
                    self.current = sample
                else:
                    self.gripper = float(sample)
                self.show()
        return {"joints_rad": self.current, "gripper_rad": self.gripper,
                "stages": [name for name, _, _ in steps]}
