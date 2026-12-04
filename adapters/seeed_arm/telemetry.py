"""Decode standard feedback frames from the reBot B601-DM's Damiao motors."""

CAPABILITY = "robot.arm.telemetry.v1"
JOINTS = tuple(range(1, 8))
FEEDBACK_OFFSET = 0x10
FIELD_LIMITS = {
    "joint_id": (1, 7),
    "status_code": (0, 15),
    "position_raw": (0, 65535),
    "velocity_raw": (0, 4095),
    "torque_raw": (0, 4095),
    "mos_temperature_c": (0, 255),
    "rotor_temperature_c": (0, 255),
}
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "joints": {
            "type": "array", "maxItems": 7,
            "items": {
                "type": "object",
                "properties": {
                    name: {"type": "integer", "minimum": lower, "maximum": upper}
                    for name, (lower, upper) in FIELD_LIMITS.items()
                },
                "required": list(FIELD_LIMITS),
                "additionalProperties": False,
            },
        },
        "missing_joints": {
            "type": "array", "maxItems": 7, "uniqueItems": True,
            "items": {"type": "integer", "enum": list(JOINTS)},
        },
    },
    "required": ["joints", "missing_joints"],
    "additionalProperties": False,
}


def decode_feedback(arbitration_id: int, data: bytes) -> dict | None:
    joint = arbitration_id - FEEDBACK_OFFSET
    if joint not in JOINTS or len(data) != 8 or data[0] & 0x0F != joint:
        return None
    # Parameter replies share the feedback ID. Drop frames with that header.
    if data[0] == joint and data[1] == 0 and data[2] in {0x33, 0x55, 0xAA}:
        return None
    return {
        "joint_id": joint,
        "status_code": data[0] >> 4,
        "position_raw": (data[1] << 8) | data[2],
        "velocity_raw": (data[3] << 4) | (data[4] >> 4),
        "torque_raw": ((data[4] & 0x0F) << 8) | data[5],
        "mos_temperature_c": data[6],
        "rotor_temperature_c": data[7],
    }


def snapshot(samples):
    return {
        "joints": [samples[joint] for joint in JOINTS if joint in samples],
        "missing_joints": [joint for joint in JOINTS if joint not in samples],
    }


def simulated_telemetry():
    sample = decode_feedback(0x11, bytes.fromhex("11 80 00 80 08 00 2d 31"))
    return snapshot({1: sample})
