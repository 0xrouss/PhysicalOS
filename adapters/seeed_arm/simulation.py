"""Kinematic B601-DM backend using the same Pinocchio planner as hardware."""

from time import monotonic

import numpy as np

from . import gestures, motion
from .sdk_motion import CALIBRATE, GESTURE, RECORD, REPLAY, SDKMotion, TOOL_STATE
from .sdk_worker import GRIP_SPEED, RECORD_HZ, TICK


# The supported, folded rest measured on the venue arm (motor encoders, 2026-12-04).
HOME = [0.09, -0.04, -0.04, 0.01, -0.13, -0.72]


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
        received = monotonic()
        deadline = received + budget_s
        if capability == RECORD:
            return self.record(values, deadline)
        if capability == CALIBRATE:
            return self.calibrate(values, lambda: list(self.current))
        if capability in (GESTURE, REPLAY):
            return self.gesture(capability, values, received, deadline, budget_s)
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

    def wait(self, until, deadline):
        if until >= deadline:
            raise OSError("Simulated operation exceeded its command deadline")
        if self.interrupted.wait(max(0.0, until - monotonic())):
            raise InterruptedError("Simulated operation interrupted")

    def gesture(self, capability, values, received, deadline, budget_s):
        plan = self.invoke(mode="simulate", capability=capability, arguments=values, joints_rad=self.current,
                           gripper_rad=self.gripper, budget_s=budget_s)
        path = plan["gesture"]
        if monotonic() + plan["duration_s"] > deadline:
            raise ValueError("Gesture exceeds the PhysicalOS command time budget")
        jaw = self.profile["gripper"]
        start = monotonic()
        latency_ms = round((start - received) * 1000)
        openings = path["opening"] or [None] * len(path["joints_rad"])
        for index, (joints, opening) in enumerate(zip(path["joints_rad"], openings), 1):
            self.current = joints
            if opening is not None:
                self.gripper = jaw["close_rad"] + (jaw["open_rad"] - jaw["close_rad"]) * opening
            self.show()
            self.wait(start + index * TICK, deadline)
        return {"joints_rad": self.current, "gripper_rad": self.gripper, "stages": plan["stages"],
                "gesture": values["name"], "duration_s": round(monotonic() - start, 2),
                "speed_scale": float(values.get("speed_scale", 1.0)), "peak_speed_rad_s": plan["peak_speed_rad_s"],
                "start_latency_ms": latency_ms, "gripper_used": path["opening"] is not None}

    def record(self, values, deadline):
        duration = float(values.get("duration_s", 5))
        if not 1 <= duration <= 15:
            raise ValueError("Recording lasts 1–15 s")
        samples, start = [], monotonic()
        for index in range(int(duration * RECORD_HZ)):
            samples.append(list(self.current))
            self.wait(start + (index + 1) / RECORD_HZ, deadline)
        return self.save_recording(values, samples)
