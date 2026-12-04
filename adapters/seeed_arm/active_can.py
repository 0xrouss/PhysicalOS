"""Query the B601-DM through Seeed Studio's MotorBridge SDK."""

from contextlib import ExitStack, contextmanager
from math import isfinite
from time import monotonic, sleep

from .telemetry import FEEDBACK_OFFSET, JOINTS, snapshot


CAPABILITY = "robot.arm.telemetry.v2"
STATE_FIELDS = {
    "joint_id": {"type": "integer", "enum": list(JOINTS)},
    "status_code": {"type": "integer", "minimum": 0, "maximum": 15},
    "position_rad": {"type": "number"},
    "velocity_rad_s": {"type": "number"},
    "torque_nm": {"type": "number"},
    "mos_temperature_c": {"type": "number"},
    "rotor_temperature_c": {"type": "number"},
}
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "joints": {
            "type": "array", "maxItems": len(JOINTS),
            "items": {
                "type": "object", "properties": STATE_FIELDS, "required": list(STATE_FIELDS),
                "additionalProperties": False,
            },
        },
        "missing_joints": {
            "type": "array", "maxItems": len(JOINTS), "uniqueItems": True,
            "items": STATE_FIELDS["joint_id"],
        },
    },
    "required": ["joints", "missing_joints"],
    "additionalProperties": False,
}


class MotorBridge:
    def __init__(self, channel: str):
        try:
            from motorbridge import Controller, MotorBridgeError
        except ImportError as error:
            raise ValueError("Install MotorBridge with uv sync --locked --extra seeed-arm") from error
        self.channel = f"{channel}@1000000"
        self.controller = Controller
        self.error = MotorBridgeError

    @contextmanager
    def open_joints(self):
        try:
            with ExitStack() as cleanup:
                controller = self.controller(self.channel)
                cleanup.callback(controller.close)
                motors = {}
                try:
                    for joint in JOINTS:
                        model = "4340P" if joint <= 3 else "4310"
                        motor = controller.add_damiao_motor(joint, FEEDBACK_OFFSET + joint, model)
                        cleanup.callback(motor.close)
                        motors[joint] = motor
                    yield motors
                finally:
                    # Controller.__exit__ calls shutdown(), which disables every registered motor.
                    if motors:
                        controller.close_bus()
        except self.error as error:
            raise OSError(f"MotorBridge CAN: {error}") from error

    def read(self):
        with self.open_joints() as motors:
            states = read_feedback(motors)
        return snapshot({
            joint: {
                "joint_id": joint,
                "status_code": state.status_code,
                "position_rad": state.pos,
                "velocity_rad_s": state.vel,
                "torque_nm": state.torq,
                "mos_temperature_c": state.t_mos,
                "rotor_temperature_c": state.t_rotor,
            }
            for joint, state in states.items()
        })


def read_feedback(motors, timeout=0.20):
    previous = {joint: motor.get_state_snapshot() for joint, motor in motors.items()}
    for motor in motors.values():
        motor.request_feedback()

    states = {}
    pending = dict(motors)
    deadline = monotonic() + timeout
    while pending and monotonic() < deadline:
        for joint, motor in list(pending.items()):
            sample = motor.get_state_snapshot()
            before = previous[joint]
            if sample is None or (before is not None and sample.feedback_sequence <= before.feedback_sequence):
                continue
            state = sample.state
            if (state.can_id != joint or state.arbitration_id != FEEDBACK_OFFSET + joint
                    or not all(map(isfinite, (state.pos, state.vel, state.torq, state.t_mos, state.t_rotor)))):
                continue
            states[joint] = state
            del pending[joint]
        if pending:
            sleep(0.005)
    return states
