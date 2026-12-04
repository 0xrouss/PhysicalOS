"""Bounded reBot follower movements for an operator-supervised demo."""

from math import isfinite, radians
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
EMPTY = {"type": "object", "additionalProperties": False}
STEP = {"type": "object", "additionalProperties": False, "required": ["delta_rad"],
        "properties": {"delta_rad": {"type": "number", "minimum": -MAX_STEP, "maximum": MAX_STEP}}}
BASE_DEMO_STEP_SCHEMA = {**STEP, "properties": {
    "delta_rad": {"type": "number", "minimum": -BASE_DEMO_STEP, "maximum": BASE_DEMO_STEP},
}}
RESULT = {"type": "object", "additionalProperties": False,
          "required": ["joint_id", "position_rad", "target_rad"], "properties": {
              "joint_id": {"enum": [BASE_JOINT, GRIPPER_JOINT]},
              "position_rad": {"type": "number"}, "target_rad": {"type": "number"},
              "output_encoder_before_rad": {"type": "number"}, "output_encoder_after_rad": {"type": "number"},
          }}
CONTRACTS = {MOVE: STEP, HOME: EMPTY, GRIPPER: STEP}


class Motion:
    def __init__(self, open_joints, base_reference, gripper_reference=None, *, temporary_gripper_watchdog=False,
                 factory_base_demo=False):
        self.open_joints = open_joints
        self.temporary_gripper_watchdog = temporary_gripper_watchdog
        self.factory_base_demo = factory_base_demo
        self.reference = {}
        if base_reference is not None:
            self.reference[BASE_JOINT] = base_reference
        if gripper_reference is not None:
            self.reference[GRIPPER_JOINT] = gripper_reference
        if not self.reference or not all(map(isfinite, self.reference.values())):
            raise ValueError("Configure finite local reference positions for movement")

    def contract(self):
        return {**CONTRACTS, MOVE: BASE_DEMO_STEP_SCHEMA} if self.factory_base_demo else dict(CONTRACTS)

    def within_travel(self, joint, position):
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
        if BASE_JOINT in joints:
            available.add(MOVE)
            if self.factory_base_demo or abs(states[BASE_JOINT].pos - self.reference[BASE_JOINT]) <= MAX_STEP:
                available.add(HOME)
        if GRIPPER_JOINT in joints:
            available.add(GRIPPER)
        return available

    def check_stationary(self, joint, motor, state):
        if state is None or state.status_code != 0 or abs(state.vel) > 0.025:
            raise OSError("Motor must be stationary, disabled and free of faults")
        if not self.within_travel(joint, state.pos):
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
        joint = GRIPPER_JOINT if capability == GRIPPER else BASE_JOINT
        if joint not in self.reference:
            raise OSError("A local demo reference has not been configured for this motor")
        factory_base = joint == BASE_JOINT and self.factory_base_demo
        max_step = BASE_DEMO_STEP if factory_base else MAX_STEP
        speed = BASE_DEMO_SPEED if factory_base else SPEED
        with self.open_joints() as motors:
            motor = motors[joint]
            selected = {joint: motor}
            state = read_feedback(selected, timeout=0.045).get(joint)
            original_watchdog = self.check_stationary(joint, motor, state)
            target = self.reference[joint] if capability == HOME else state.pos + arguments["delta_rad"]
            tolerance = BASE_DEMO_TOLERANCE if factory_base and abs(target - state.pos) > 0.10 else POSITION_TOLERANCE
            if (not isfinite(target) or abs(target - state.pos) > max_step + 1e-9
                    or not self.within_travel(joint, target)):
                raise OSError("Target exceeds the demo step or travel limit")
            if abs(target - state.pos) <= POSITION_TOLERANCE:
                return {"joint_id": joint, "position_rad": state.pos, "target_rad": target}
            original_mode = motor.damiao_get_param_u32(MODE_REGISTER, 60)
            if original_mode not in {2, FORCE_POS}:
                raise OSError("Unexpected motor mode for a reBot B601-DM demo")

            if factory_base and original_mode != 2:
                raise OSError("The factory base demo requires the original POS_VEL mode")
            switched = not factory_base and original_mode != FORCE_POS
            watchdog_changed = original_watchdog == 0
            encoder = {}
            if factory_base:
                encoder["output_encoder_before_rad"] = motor.damiao_get_param_f32(81, 60)
                if not isfinite(encoder["output_encoder_before_rad"]):
                    raise OSError("The base output encoder is unavailable")
                if not 0 < motor.damiao_get_param_f32(3, 60) <= 0.81:
                    raise OSError("Unexpected factory current protection on the base")

            def send(target_position):
                if factory_base:
                    motor.send_pos_vel(target_position, speed)
                else:
                    motor.send_force_pos(target_position, speed, CURRENT_RATIO)

            try:
                if watchdog_changed:
                    self.set_volatile_register(motor, WATCHDOG_REGISTER, WATCHDOG_100_MS)
                if switched:
                    # Volatile mode change only. Keep the motor disabled through
                    # the write and verify it before issuing any enable command.
                    self.set_volatile_register(motor, MODE_REGISTER, FORCE_POS)
                send(state.pos)
                motor.enable()
                now = monotonic()
                deadline = now + (abs(target - state.pos) / speed + 1.4 if factory_base else 0.55)
                next_progress_check = now + 0.5
                best_error = abs(target - state.pos)
                while monotonic() < deadline:
                    send(target)
                    current = read_feedback(selected, timeout=0.035).get(joint)
                    if (current is None or current.status_code != 1 or abs(current.vel) > speed + 0.05
                            or not self.within_travel(joint, current.pos)):
                        raise OSError("Unsafe or missing movement feedback")
                    error = abs(current.pos - target)
                    if error <= tolerance:
                        break
                    if factory_base and monotonic() >= next_progress_check:
                        if best_error - error < 0.0015:
                            raise OSError("Base made no progress toward its target")
                        best_error = error
                        next_progress_check = monotonic() + 0.5
                    sleep(0.015)
                else:
                    raise OSError("Motor did not reach the bounded target in time")
            finally:
                motor.disable()
                stopped = read_feedback(selected, timeout=0.06).get(joint)
                if stopped is None or stopped.status_code != 0:
                    raise OSError("Could not confirm motor disable; firmware watchdog is required")
                if switched:
                    self.set_volatile_register(motor, MODE_REGISTER, original_mode)
                if watchdog_changed:
                    self.set_volatile_register(motor, WATCHDOG_REGISTER, original_watchdog)
            if abs(stopped.pos - target) > tolerance:
                raise OSError("Motor did not remain at the target after disable")
            if factory_base:
                encoder["output_encoder_after_rad"] = motor.damiao_get_param_f32(81, 60)
        return {"joint_id": joint, "position_rad": stopped.pos, "target_rad": target, **encoder}
