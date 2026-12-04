"""Bounded reBot follower movements for an operator-supervised demo."""

from math import copysign, isfinite, radians
from time import monotonic, sleep

from .active_can import read_feedback


MOVE = "arm.move_joints.v1"
HOME = "arm.home.v1"
GRIPPER = "arm.gripper.v1"
BASE_JOINT = 1
GRIPPER_JOINT = 7
MAX_STEP = 0.02
ENVELOPE = 0.05
SPEED = 0.10
CURRENT_RATIO = 0.03
POSITION_TOLERANCE = 0.003
FORCE_POS = 4
MODE_REGISTER = 10
WATCHDOG_REGISTER = 9
WATCHDOG_100_MS = 2000
BASE_LIMIT = radians(145)
BASE_DEMO_STEP = radians(30.1)
BASE_DEMO_SPEED = 0.22
BASE_DEMO_TOLERANCE = 0.012
AXIS_LIMITS = {1: (-145, 145), 2: (-170, 0), 3: (-200, 0), 4: (-80, 90), 5: (-90, 90), 6: (-130, 130)}
SUPPORTED_STEP = radians(20.1)
SUPPORTED_SPEED = 0.10
SUPPORTED_VELOCITY_LIMIT = 0.22
SUPPORTED_CURRENT_RATIO = 0.10
ELBOW_HOLD_CURRENT_RATIO = 0.15
EMPTY = {"type": "object", "additionalProperties": False}
STEP = {"type": "object", "additionalProperties": False, "required": ["delta_rad"],
        "properties": {"delta_rad": {"type": "number", "minimum": -MAX_STEP, "maximum": MAX_STEP}}}
BASE_DEMO_STEP_SCHEMA = {**STEP, "properties": {
    "delta_rad": {"type": "number", "minimum": -BASE_DEMO_STEP, "maximum": BASE_DEMO_STEP},
}}
RESULT = {"type": "object", "additionalProperties": False,
          "required": ["joint_id", "position_rad", "target_rad"], "properties": {
              "joint_id": {"enum": [*AXIS_LIMITS, GRIPPER_JOINT]},
              "position_rad": {"type": "number"}, "target_rad": {"type": "number"},
              "output_encoder_before_rad": {"type": "number"}, "output_encoder_after_rad": {"type": "number"},
          }}
CONTRACTS = {MOVE: STEP, HOME: EMPTY, GRIPPER: STEP}
SUPPORTED_JOINT = {"type": "integer", "enum": list(AXIS_LIMITS)}
SUPPORTED_MOVE = {**BASE_DEMO_STEP_SCHEMA, "properties": {
    **BASE_DEMO_STEP_SCHEMA["properties"], "joint_id": SUPPORTED_JOINT,
}}
SUPPORTED_HOME = {**EMPTY, "properties": {"joint_id": SUPPORTED_JOINT}}
OBSERVED_GRIP_STEP = 0.075
OBSERVED_GRIP_SCHEMA = {**STEP, "properties": {
    "delta_rad": {"type": "number", "minimum": -OBSERVED_GRIP_STEP, "maximum": OBSERVED_GRIP_STEP},
}}


class Motion:
    def __init__(self, open_joints, base_reference, gripper_reference=None, *, temporary_gripper_watchdog=False,
                 factory_base_demo=False, supported_home=None, factory_loaded_axes=False,
                 factory_loaded_speed=BASE_DEMO_SPEED):
        self.open_joints = open_joints
        self.temporary_gripper_watchdog = temporary_gripper_watchdog
        self.factory_base_demo = factory_base_demo
        self.factory_loaded_axes = factory_loaded_axes
        self.factory_loaded_speed = factory_loaded_speed
        self.reference = {}
        self.supported_home = supported_home is not None
        if factory_loaded_axes and not self.supported_home:
            raise ValueError("The loaded-axis factory profile requires a supported local home")
        if not 0.08 <= factory_loaded_speed <= BASE_DEMO_SPEED:
            raise ValueError("The loaded-axis speed must be between 0.08 and 0.22 rad/s")
        if supported_home:
            self.reference.update({joint: supported_home[joint]["motor_rad"] for joint in AXIS_LIMITS})
        if base_reference is not None:
            self.reference[BASE_JOINT] = base_reference
        if gripper_reference is not None:
            self.reference[GRIPPER_JOINT] = gripper_reference
        if not self.reference or not all(map(isfinite, self.reference.values())):
            raise ValueError("Configure finite local reference positions for movement")

    @staticmethod
    def within_manufacturer_limits(joint, position):
        minimum, maximum = map(radians, AXIS_LIMITS[joint])
        return minimum <= position <= maximum

    def contract(self):
        if self.supported_home:
            return {**CONTRACTS, MOVE: SUPPORTED_MOVE, HOME: SUPPORTED_HOME,
                    GRIPPER: OBSERVED_GRIP_SCHEMA if self.factory_loaded_axes else STEP}
        return {**CONTRACTS, MOVE: BASE_DEMO_STEP_SCHEMA} if self.factory_base_demo else dict(CONTRACTS)

    def within_travel(self, joint, position):
        if joint in AXIS_LIMITS and self.supported_home:
            envelope = BASE_DEMO_STEP if joint == BASE_JOINT else SUPPORTED_STEP
            return self.within_manufacturer_limits(joint, position) and abs(position - self.reference[joint]) <= envelope
        if joint == GRIPPER_JOINT and self.supported_home and self.factory_loaded_axes:
            return abs(position - self.reference[joint]) <= 2 * OBSERVED_GRIP_STEP
        envelope = BASE_DEMO_STEP if joint == BASE_JOINT and self.factory_base_demo else ENVELOPE
        return abs(position - self.reference[joint]) <= envelope and (joint != BASE_JOINT or abs(position) <= BASE_LIMIT)

    def available(self):
        with self.open_joints() as motors:
            states = read_feedback(motors)
            joints = set()
            for joint in self.reference:
                try:
                    self.check_stationary(joint, motors[joint], states.get(joint))
                except OSError:
                    continue
                joints.add(joint)
        available = set()
        if self.supported_home and joints.intersection(AXIS_LIMITS):
            available.update((MOVE, HOME))
        elif BASE_JOINT in joints:
            available.add(MOVE)
            if self.factory_base_demo or abs(states[BASE_JOINT].pos - self.reference[BASE_JOINT]) <= MAX_STEP:
                available.add(HOME)
        if GRIPPER_JOINT in joints:
            available.add(GRIPPER)
        return available

    def check_stationary(self, joint, motor, state, *, holding=False):
        if state is None or state.status_code != 0 or abs(state.vel) > 0.025:
            raise OSError("Motor must be stationary, disabled and free of faults")
        if holding:
            if not self.within_manufacturer_limits(joint, state.pos):
                raise OSError(f"Holding axis {joint} is outside its manufacturer limits")
        elif not self.within_travel(joint, state.pos):
            raise OSError("Motor position is outside the supervised demo envelope")
        # Damiao TIMEOUT uses 50 microsecond units. Software cannot send a disable
        # after the link disappears, so require a verified firmware watchdog before enable.
        watchdog = motor.damiao_get_param_u32(WATCHDOG_REGISTER, 60)
        if not (1000 <= watchdog <= WATCHDOG_100_MS or
                (joint == GRIPPER_JOINT and watchdog == 0 and self.temporary_gripper_watchdog)):
            raise OSError("A 50–100 ms firmware CAN watchdog is required")
        return watchdog

    @staticmethod
    def set_volatile_register(motor, register, value):
        motor.damiao_write_param_u32(register, value)
        if motor.damiao_get_param_u32(register, 60) != value:
            raise OSError(f"Could not verify Damiao register {register} value {value}")

    def run(self, capability, arguments):
        if capability not in CONTRACTS:
            raise ValueError("Unknown reBot movement capability")
        joint = GRIPPER_JOINT if capability == GRIPPER else arguments.get("joint_id", BASE_JOINT)
        if joint not in {BASE_JOINT, GRIPPER_JOINT} and not self.supported_home:
            raise OSError("This axis requires a physically supported home profile")
        if joint not in self.reference:
            raise OSError("A local demo reference has not been configured for this motor")
        factory_base = joint == BASE_JOINT and self.factory_base_demo
        supported_axis = self.supported_home and joint in AXIS_LIMITS
        factory_mode = factory_base or supported_axis
        factory_load = supported_axis and self.factory_loaded_axes
        observed_grip = joint == GRIPPER_JOINT and self.supported_home and self.factory_loaded_axes
        coordinated = factory_load or observed_grip
        max_step = BASE_DEMO_STEP if factory_base else SUPPORTED_STEP if supported_axis else OBSERVED_GRIP_STEP if observed_grip else MAX_STEP
        speed = (self.factory_loaded_speed if factory_load else BASE_DEMO_SPEED if factory_base else
                 0.16 if observed_grip else SUPPORTED_SPEED if supported_axis else SPEED)
        with self.open_joints() as motors:
            motor = motors[joint]
            selected = {joint: motor}
            monitored = {axis: motors[axis] for axis in AXIS_LIMITS} if supported_axis or coordinated else dict(selected)
            monitored.update(selected)
            initial = read_feedback(monitored, timeout=0.045)
            state = initial.get(joint)
            if len(initial) != len(monitored) or any(
                item.status_code != 0 or abs(item.vel) > 0.025 for item in initial.values()
            ):
                raise OSError("All monitored axes must be stationary and disabled")
            original_watchdog = self.check_stationary(joint, motor, state)
            holding = {}
            support_axes = [axis for axis in AXIS_LIMITS if axis != joint] if coordinated else (2, 4) if supported_axis and joint == 3 else ()
            if support_axes:
                for axis in support_axes:
                    hold = motors[axis]
                    self.check_stationary(axis, hold, initial[axis], holding=True)
                    mode = hold.damiao_get_param_u32(MODE_REGISTER, 60)
                    if mode not in {2, FORCE_POS}:
                        raise OSError(f"Unexpected starting mode on supporting axis {axis}")
                    if coordinated and (mode != 2 or not 0 < hold.damiao_get_param_f32(3, 60) <= 0.81):
                        raise OSError(f"Supporting axis {axis} must use the original POS_VEL protection")
                    holding[axis] = (hold, mode)
            target = self.reference[joint] if capability == HOME else state.pos + arguments["delta_rad"]
            tolerance = BASE_DEMO_TOLERANCE if factory_mode and abs(target - state.pos) > 0.10 else POSITION_TOLERANCE
            if (not isfinite(target) or abs(target - state.pos) > max_step + 1e-9
                    or not self.within_travel(joint, target)):
                raise OSError("Target exceeds the demo step or travel limit")
            if abs(target - state.pos) <= POSITION_TOLERANCE:
                return {"joint_id": joint, "position_rad": state.pos, "target_rad": target}
            original_mode = motor.damiao_get_param_u32(MODE_REGISTER, 60)
            if original_mode not in {2, FORCE_POS}:
                raise OSError("Unexpected motor mode for a reBot B601-DM demo")

            position_velocity = factory_mode and (not supported_axis or joint == BASE_JOINT or factory_load)
            if position_velocity and original_mode != 2:
                raise OSError("The factory axis demo requires the original POS_VEL mode")
            switched = not position_velocity and original_mode != FORCE_POS
            watchdog_changed = original_watchdog == 0
            encoder = {}
            if factory_mode or joint == GRIPPER_JOINT:
                encoder["output_encoder_before_rad"] = motor.damiao_get_param_f32(81, 60)
                if not isfinite(encoder["output_encoder_before_rad"]):
                    raise OSError("The axis output encoder is unavailable")
            if factory_mode:
                if not 0 < motor.damiao_get_param_f32(3, 60) <= 0.81:
                    raise OSError("Unexpected factory current protection on the axis")

            def send(target_position):
                if position_velocity:
                    motor.send_pos_vel(target_position, speed)
                elif supported_axis and joint != BASE_JOINT:
                    motor.send_force_pos(target_position, speed, SUPPORTED_CURRENT_RATIO)
                elif observed_grip:
                    motor.send_force_pos(target_position, speed, 0.10)
                else:
                    motor.send_force_pos(target_position, speed, CURRENT_RATIO)

            def refresh_holds():
                for axis, (hold, _) in holding.items():
                    if coordinated:
                        hold.send_pos_vel(initial[axis].pos, speed)
                    else:
                        hold.send_force_pos(initial[axis].pos, speed, ELBOW_HOLD_CURRENT_RATIO)

            try:
                if watchdog_changed:
                    self.set_volatile_register(motor, WATCHDOG_REGISTER, WATCHDOG_100_MS)
                if switched:
                    # Volatile mode change only. Keep the motor disabled through
                    # the write and verify it before issuing any enable command.
                    self.set_volatile_register(motor, MODE_REGISTER, FORCE_POS)
                for hold, mode in holding.values():
                    if not coordinated and mode != FORCE_POS:
                        self.set_volatile_register(hold, MODE_REGISTER, FORCE_POS)
                send(state.pos)
                refresh_holds()
                for hold, _ in holding.values():
                    hold.enable()
                motor.enable()
                if supported_axis or coordinated:
                    sleep(0.02)
                now = monotonic()
                deadline = now + (abs(target - state.pos) / speed + 2.2 if factory_mode or observed_grip else 0.55)
                next_progress_check = now + 0.5
                best_error = abs(target - state.pos)
                while monotonic() < deadline:
                    setpoint = target
                    if supported_axis or observed_grip:
                        travel = min(abs(target - state.pos), speed * (monotonic() - now))
                        setpoint = state.pos + copysign(travel, target - state.pos)
                    refresh_holds()
                    send(setpoint)
                    feedback = read_feedback(monitored, timeout=0.035)
                    current = feedback.get(joint)
                    hold_tolerance = 0.045 if coordinated else 0.025
                    if (supported_axis or coordinated) and (len(feedback) != len(monitored) or any(
                        axis != joint and (other.status_code != int(axis in holding)
                                           or abs(other.pos - initial[axis].pos) > hold_tolerance
                                           or (axis in holding and not self.within_manufacturer_limits(axis, other.pos)))
                        for axis, other in feedback.items()
                    )):
                        raise OSError("An inactive axis moved or stopped reporting")
                    if current is None:
                        raise OSError("Unsafe or missing movement feedback")
                    velocity_limit = 0.32 if factory_load else 0.40 if observed_grip else SUPPORTED_VELOCITY_LIMIT if supported_axis else speed + 0.05
                    if (current.status_code != 1 or abs(current.vel) > velocity_limit
                            or not self.within_travel(joint, current.pos)):
                        raise OSError(f"Unsafe axis {joint} feedback: state {current.status_code}, "
                                      f"velocity {current.vel:.3f} rad/s, position {current.pos:.4f} rad")
                    error = abs(current.pos - target)
                    if error <= tolerance:
                        break
                    if (factory_mode or observed_grip) and monotonic() >= next_progress_check:
                        if best_error - error < 0.0015:
                            raise OSError("Axis made no progress toward its target")
                        best_error = error
                        next_progress_check = monotonic() + 0.5
                    sleep(0.015)
                else:
                    raise OSError("Motor did not reach the bounded target in time")
            finally:
                controlled = {joint: motor, **{axis: hold for axis, (hold, _) in holding.items()}}
                for drive in controlled.values():
                    try:
                        drive.disable()
                    except Exception:
                        # One lost drive must not prevent disabling the other controlled axes.
                        continue
                feedback = read_feedback(controlled, timeout=0.06)
                stopped = feedback.get(joint)
                if len(feedback) != len(controlled) or any(item.status_code != 0 for item in feedback.values()):
                    raise OSError("Could not confirm every motor disable; firmware watchdog is required")
                if switched:
                    self.set_volatile_register(motor, MODE_REGISTER, original_mode)
                for hold, mode in holding.values():
                    if not coordinated and mode != FORCE_POS:
                        self.set_volatile_register(hold, MODE_REGISTER, mode)
                if watchdog_changed:
                    self.set_volatile_register(motor, WATCHDOG_REGISTER, original_watchdog)
            if abs(stopped.pos - target) > tolerance:
                raise OSError("Motor did not remain at the target after disable")
            if encoder:
                encoder["output_encoder_after_rad"] = motor.damiao_get_param_f32(81, 60)
        return {"joint_id": joint, "position_rad": stopped.pos, "target_rad": target, **encoder}
