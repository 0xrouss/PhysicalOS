"""Use the Seeed B601-DM SDK in its supported Python interpreter."""

from contextlib import redirect_stdout
import json
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import numpy as np

from . import geometry, motion
from .active_can import read_feedback
from .sdk_motion import CONTRACTS, MOVE_POSE, PICK


ARM = tuple(motion.AXIS_LIMITS)
FINGERS = motion.GRIPPER_JOINT
TICK = 0.02
GRIP_SPEED = 0.25
GRIP_SETTLE_S = 2.0


class Planner:
    def __init__(self, model, urdf):
        from reBotArm_control_py.kinematics.robot_model import get_arm_joint_count

        self.model = model
        self.frame = model.getFrameId("end_link")
        if get_arm_joint_count(model, self.frame) != len(ARM):
            raise ValueError("The official DM model must contain six serial arm joints")
        self.data = model.createData()
        self.urdf = urdf
        self.limits = np.radians([motion.AXIS_LIMITS[joint] for joint in ARM])

    def joints(self, values):
        q = np.asarray(values, dtype=float)
        if q.shape != (6,) or not np.isfinite(q).all() or np.any(q < self.limits[:, 0]) or np.any(q > self.limits[:, 1]):
            raise ValueError("A trajectory point is outside the B601-DM joint limits")
        return q

    def fk(self, q):
        import pinocchio as pin
        from reBotArm_control_py.kinematics import compute_fk
        from reBotArm_control_py.kinematics.robot_model import pad_q_for_model

        position, orientation, _ = compute_fk(self.model, pad_q_for_model(self.model, q, 6), "end_link")
        return pin.SE3(orientation, position)

    def ik(self, cartesian, seed, *, position_only=False):
        from reBotArm_control_py.kinematics.inverse_kinematics import pos_rot_to_se3, solve_ik

        target = pos_rot_to_se3(np.asarray(cartesian["position_m"], dtype=float),
                                **dict(zip(("roll", "pitch", "yaw"), cartesian["rpy_rad"])))
        result = solve_ik(self.model, self.data, self.frame, target, seed, controlled_joints=6,
                          position_only=position_only)
        if not result.success:
            raise ValueError("Seeed inverse kinematics did not converge for this target")
        return self.joints(result.q[:6])

    def path(self, start, target, speed):
        from reBotArm_control_py.kinematics.robot_model import pad_q_for_model
        from reBotArm_control_py.trajectory.clik_tracker import track_trajectory
        from reBotArm_control_py.trajectory.sampler import TrajPlanParams, plan_cartesian_geodesic_trajectory

        duration = max(0.45, float(np.max(np.abs(target - start))) * 2 / speed)
        cartesian = plan_cartesian_geodesic_trajectory(self.fk(start), self.fk(target), duration, TrajPlanParams(dt=TICK))
        tracked = track_trajectory(self.model, self.frame, cartesian.trajectory,
                                   pad_q_for_model(self.model, start, 6), controlled_joints=6)
        if not tracked or any(not point.ik_success for point in tracked):
            raise ValueError("Seeed trajectory tracking did not converge")
        trajectory = np.asarray([self.joints(point.q[:6]) for point in tracked])
        if np.max(np.abs(trajectory[-1] - target)) > 0.02:
            raise ValueError("Seeed trajectory ends outside joint tolerance")
        if np.max(np.abs(np.diff(np.vstack((start, trajectory)), axis=0))) > speed * TICK * 1.25:
            raise ValueError("Seeed trajectory exceeds the configured joint speed")
        return trajectory

    def joint_path(self, start, target, speed):
        ticks = max(1, int(np.ceil(np.max(np.abs(target - start)) / (speed * TICK))))
        # Joint limits are convex, so each interpolated sample stays between the checked endpoints.
        return np.linspace(self.joints(start), self.joints(target), ticks + 1)[1:]

    def plan(self, command, args, current, home, profile):
        points = []
        table_floor = None
        if command == motion.HOME:
            points = [("home", home)]
        elif command == motion.MOVE:
            points = [("move", self.joints(args["joints_rad"]))]
        elif command == MOVE_POSE:
            points = [("pose", self.ik(args, current))]
        elif command == motion.GRIPPER:
            points = [(args["action"], None)]
        elif command == PICK:
            import pinocchio as pin

            pick = profile["pick"]
            requested = np.asarray(args["position_m"], dtype=float)
            commissioned = np.asarray(pick["position_m"], dtype=float)
            if (args["target_id"] != pick["target_id"] or requested.shape != (3,) or commissioned.shape != (3,)
                    or not np.isfinite(requested).all() or not np.isfinite(commissioned).all()
                    or np.linalg.norm(requested - commissioned) > 0.002):
                raise ValueError("Pick target does not match the commissioned position in base coordinates")
            position_only = pick.get("position_only", False)
            grasp = self.ik({"position_m": commissioned, "rpy_rad": pick["rpy_rad"]}, current,
                            position_only=position_only)
            orientation = pin.rpy.matrixToRpy(self.fk(grasp).rotation)
            above = self.ik({"position_m": commissioned + [0, 0, 0.05], "rpy_rad": orientation}, grasp,
                            position_only=position_only)
            jaws = geometry.table_clearance(self.urdf, grasp)
            table_floor = float(pick["table_z_m"]) + 0.010
            if not np.isfinite(table_floor) or jaws["nominal_minimum_clearance_m"] < table_floor:
                raise ValueError("The official jaw mesh is less than 10 mm above the configured table at grasp")
            final_name, final_pose = ("return", current) if pick.get("return_to_start") else ("home", home)
            points = [("approach", above), ("open", None), ("lower", grasp), ("close", None),
                      ("lift", above), ("lower", grasp), ("open", None), ("retract", above), (final_name, final_pose)]
        stages = []
        interpolate = self.path if command == MOVE_POSE else self.joint_path
        for name, target in points:
            try:
                path = None if target is None else interpolate(current, target, profile["speed_rad_s"])
            except ValueError as error:
                raise ValueError(f"Stage {name}: {error}") from error
            stages.append((name, path))
            if target is not None:
                if table_floor is not None:
                    for q in path:
                        tool = self.fk(q)
                        jaws = geometry.finger_heights(self.urdf, tool.rotation[2], tool.translation[2])
                        if min(values[0] for values in jaws.values()) < table_floor:
                            raise ValueError(f"Stage {name}: jaw clearance falls below 10 mm")
                current = target
        return stages


def gripper_endpoints(profile):
    positions = {name: float(profile["gripper"][f"{name}_rad"]) for name in ("open", "close")}
    if (not np.isfinite(list(positions.values())).all()
            or not 0.03 <= abs(positions["open"] - positions["close"]) <= 4.72
            or not 0 < float(profile["gripper"]["contact_nm"]) <= 0.7):
        raise ValueError("The local gripper endpoints are missing or invalid")
    return positions


def run(plan, arm, motors, initial, profile, budget_s, *, require_object=False):
    """Command every arm motor continuously across all stages on one SDK connection."""
    deadline = monotonic() + budget_s
    arm_group = arm.groups["arm"]
    arm_motors = {joint: motors[joint] for joint in ARM}
    gripper_used = any(path is None for _, path in plan)
    endpoints = gripper_endpoints(profile) if gripper_used else {}
    controlled = {**arm_motors, **({FINGERS: motors[FINGERS]} if gripper_used else {})}
    speed = profile["speed_rad_s"]
    q = np.array([initial[joint].pos for joint in ARM])
    grip = initial[FINGERS].pos
    original_mode = watchdog = None
    stages = []
    grasp_confirmed = not require_object

    for joint, motor in controlled.items():
        if initial[joint].status_code != 0 or abs(initial[joint].vel) > 0.025:
            raise OSError("Every controlled drive must start disabled and stationary")
        timeout = motor.damiao_get_param_u32(motion.WATCHDOG_REGISTER, 60)
        mode = motor.damiao_get_param_u32(motion.MODE_REGISTER, 60)
        if joint == FINGERS:
            watchdog, original_mode = timeout, mode
            if mode not in {2, motion.FORCE_POS} or timeout != 0 and not 1000 <= timeout <= motion.WATCHDOG_100_MS:
                raise OSError("Unexpected gripper mode or watchdog")
            if not min(endpoints.values()) - 0.03 <= grip <= max(endpoints.values()) + 0.03:
                raise OSError("Gripper is outside its commissioned range")
        elif (not 1000 <= timeout <= motion.WATCHDOG_100_MS or mode != 2
              or not 0 < motor.damiao_get_param_f32(3, 60) <= 0.81):
            raise OSError("Arm axes need the factory POS_VEL protection and a 50–100 ms watchdog")

    required_s = 0.25
    predicted_grip = grip
    for name, path in plan:
        if path is None:
            required_s += abs(endpoints[name] - predicted_grip) / GRIP_SPEED + GRIP_SETTLE_S
            predicted_grip = endpoints[name]
        else:
            required_s += 0.25 + len(path) * TICK
    if required_s > budget_s - 0.5:
        raise ValueError("Planned sequence exceeds the PhysicalOS command time budget")

    def send():
        arm_group.send_pos_vel(q, vlim=np.full(6, speed))
        if gripper_used:
            motors[FINGERS].send_force_pos(grip, GRIP_SPEED, motion.SUPPORTED_CURRENT_RATIO)

    def tick():
        started = monotonic()
        if started >= deadline:
            raise OSError("Motion exceeded its command deadline")
        send()
        states = read_feedback(controlled, timeout=0.030)
        if len(states) != len(controlled) or any(state.status_code != 1 for state in states.values()):
            raise OSError("Drive fault or stale feedback during coordinated motion")
        if any(abs(states[joint].pos - target) > 0.05 or abs(states[joint].vel) > speed + 0.12 or
               abs(states[joint].torq) > profile["arm_effort_nm"][joint - 1] for joint, target in zip(ARM, q)):
            raise OSError("Tracking, speed or effort limit exceeded during coordinated motion")
        sleep(max(0, TICK - (monotonic() - started)))
        return states

    try:
        if gripper_used:
            if watchdog == 0:
                motion.Motion.set_volatile_register(motors[FINGERS], motion.WATCHDOG_REGISTER, motion.WATCHDOG_100_MS)
            if original_mode != motion.FORCE_POS:
                motion.Motion.set_volatile_register(motors[FINGERS], motion.MODE_REGISTER, motion.FORCE_POS)
        send()
        for motor in controlled.values():
            motor.enable()
            send()
        # Check feedback for the measured setpoints before starting the first segment.
        tick()
        for name, path in plan:
            if path is None:
                target = endpoints[name]
                grip_start = grip
                stage_start = monotonic()
                travel = abs(target - grip_start)
                jaw_deadline = stage_start + travel / GRIP_SPEED + GRIP_SETTLE_S
                contact_samples = 0
                while monotonic() < jaw_deadline:
                    advance = min(travel, GRIP_SPEED * (monotonic() - stage_start))
                    grip = grip_start + float(np.copysign(advance, target - grip_start))
                    jaw = tick()[FINGERS]
                    contact = name == "close" and abs(jaw.torq) >= profile["gripper"]["contact_nm"]
                    end_reached = abs(jaw.pos - target) <= 0.015
                    contact_samples = contact_samples + 1 if contact and abs(jaw.vel) < 0.025 else 0
                    if end_reached or contact_samples >= 3:
                        if name == "close" and contact_samples >= 3 and not end_reached:
                            grasp_confirmed = True
                        # Keep the limited closing command against the object until release.
                        if end_reached:
                            grip = jaw.pos
                        break
                else:
                    raise OSError(f"Gripper did not confirm {name}")
            else:
                for q in path:
                    tick()
                for _ in range(8):
                    end = tick()
                    if max(abs(end[joint].pos - target) for joint, target in zip(ARM, q)) <= 0.015:
                        break
                else:
                    raise OSError(f"Stage {name} did not settle")
            stages.append(name)
        if not grasp_confirmed:
            raise OSError("Returned after the gripper reached its closed endpoint without confirming a grasp")
    finally:
        # A fault or lost bus does not leave a verified path home. Stop refreshing
        # setpoints and disable every drive; the firmware watchdog backs up a lost link.
        for motor in controlled.values():
            try:
                motor.disable()
            except Exception:
                continue
        final = read_feedback(controlled, timeout=0.07)
        disabled_confirmed = len(final) == len(controlled) and all(state.status_code == 0 for state in final.values())
        if disabled_confirmed and gripper_used:
            if original_mode != motion.FORCE_POS:
                motion.Motion.set_volatile_register(motors[FINGERS], motion.MODE_REGISTER, original_mode)
            if watchdog == 0:
                motion.Motion.set_volatile_register(motors[FINGERS], motion.WATCHDOG_REGISTER, watchdog)
        if not disabled_confirmed:
            raise OSError("Disable not confirmed; firmware watchdog is required")
    return {"joints_rad": [final[joint].pos for joint in ARM],
            "gripper_rad": (final[FINGERS] if gripper_used else initial[FINGERS]).pos, "stages": stages}


def main(job):
    from reBotArm_control_py.kinematics import load_robot_model

    profile = job["profile"]
    if (not 0.05 <= profile["speed_rad_s"] <= 0.22 or len(profile["arm_effort_nm"]) != 6
            or not all(0 < effort <= maximum for effort, maximum in zip(profile["arm_effort_nm"], (27, 27, 27, 7, 7, 7)))):
        raise ValueError("Configure bounded speed and effort limits in the local SDK profile")
    sdk = Path.cwd()
    urdf = sdk / "urdf/DM/urdf/ReBot_Arm_DM.urdf"
    planner = Planner(load_robot_model(str(urdf)), urdf)
    home = planner.joints(job["home"])
    if job["mode"] == "probe":
        ready = [motion.MOVE, MOVE_POSE, motion.HOME]
        if profile.get("gripper"):
            gripper_endpoints(profile)
            ready.append(motion.GRIPPER)
            if profile.get("pick"):
                planner.plan(PICK, {"target_id": profile["pick"]["target_id"], "position_m": profile["pick"]["position_m"]},
                             home, home, profile)
                ready.append(PICK)
        return {"capabilities": ready}
    capability = job["capability"]
    if capability not in CONTRACTS:
        raise ValueError("Unknown Seeed SDK operation")
    if job["mode"] == "plan":
        start = planner.joints(job["joints_rad"])
        plan = planner.plan(capability, job["arguments"], start, home, profile)
        return {"stages": [name for name, _ in plan],
                "motion_s": sum(len(path) * TICK for _, path in plan if path is not None),
                "tool_position_m": planner.fk(start).translation.tolist()}

    if job["mode"] != "execute":
        raise ValueError("Unknown Seeed SDK worker mode")
    import yaml
    from reBotArm_control_py.actuator.rebotarm import RebotArm

    started = monotonic()
    with TemporaryDirectory(prefix="physicalos-seeed-") as directory:
        config = yaml.safe_load((sdk / "config/rebotarm_dm.yaml").read_text())
        config["channel"] = "PCAN_USBBUS1@1000000"
        path = Path(directory) / "dm.yaml"
        path.write_text(yaml.safe_dump(config))
        arm = RebotArm(str(path))
        arm.connect()
        try:
            # The pinned SDK exposes groups but only its motor handles expose fresh
            # status, watchdog reads and FORCE_POS. Its get_state() zero-fills missing drives.
            motors = {joint: arm._motor_map[name] for joint, name in enumerate(arm.joint_names, 1)}
            initial = read_feedback(motors)
            if set(initial) != set(range(1, 8)):
                raise OSError("The SDK could not read all seven motors")
            start = planner.joints([initial[joint].pos for joint in ARM])
            plan = planner.plan(capability, job["arguments"], start, home, profile)
            return run(plan, arm, motors, initial, profile, job["budget_s"] - (monotonic() - started),
                       require_object=capability == PICK)
        finally:
            # Keep the SDK's default end()/safe_home() out of the failure path.
            arm.disconnect()


def interrupt(*_):
    raise OSError("Seeed SDK worker interrupted")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt)
    try:
        with redirect_stdout(sys.stderr):
            output = main(json.load(sys.stdin))
        print(json.dumps(output, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"Seeed SDK: {error}") from error
