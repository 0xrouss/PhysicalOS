from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_rebot_motion_requires_watchdog_and_restores_mode(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.seeed_arm import motion

    class Motor:
        position = 0.17
        target = position
        mode = 2
        watchdog = 2000
        enabled = False
        def __init__(self):
            self.trace = []

        def damiao_get_param_u32(self, register, timeout):
            return self.mode if register == motion.MODE_REGISTER else self.watchdog

        def damiao_get_param_f32(self, register, timeout):
            return self.position if register == 81 else 0.8

        def damiao_write_param_u32(self, register, value):
            assert not self.enabled
            if register == motion.MODE_REGISTER:
                self.mode = value
                self.trace.append(("mode", value))
            elif register == motion.WATCHDOG_REGISTER:
                self.watchdog = value
                self.trace.append(("watchdog", value))

        def send_force_pos(self, target, speed, current):
            assert self.mode == motion.FORCE_POS and speed <= 0.10 and current <= 0.03
            self.target = target
            self.trace.append(("target", target))

        def send_pos_vel(self, target, speed):
            assert self.mode == 2 and speed <= 0.22
            self.target = target
            self.trace.append(("pos_vel", target))

        def enable(self):
            self.enabled = True
            self.trace.append("enable")

        def disable(self):
            self.enabled = False
            self.trace.append("disable")

    motor = Motor()

    @contextmanager
    def open_joints():
        yield {1: motor, 7: motor}

    def feedback(motors, timeout=0):
        if motor.enabled:
            motor.position = motor.target
        return {joint: SimpleNamespace(pos=motor.position, vel=0.0, status_code=int(motor.enabled)) for joint in motors}

    monkeypatch.setattr(motion, "read_feedback", feedback)
    actuator = motion.Motion(open_joints, 0.17)
    assert actuator.available() == {motion.MOVE, motion.HOME}
    first = actuator.run(motion.MOVE, {"delta_rad": 0.017})
    assert first["position_rad"] == pytest.approx(0.187)
    assert motor.trace == [("mode", 4), ("target", 0.17), "enable", ("target", 0.187), "disable", ("mode", 2)]
    assert actuator.run(motion.HOME, {})["position_rad"] == pytest.approx(0.17)

    def feedback_lost(motors, timeout=0):
        return {} if motor.enabled else feedback(motors, timeout)

    monkeypatch.setattr(motion, "read_feedback", feedback_lost)
    with pytest.raises(OSError, match="missing movement feedback"):
        actuator.run(motion.MOVE, {"delta_rad": -0.017})
    assert motor.trace[-2:] == ["disable", ("mode", 2)]

    motor.trace.clear()
    motor.watchdog = 0
    assert actuator.available() == set()
    with pytest.raises(OSError, match="firmware CAN watchdog"):
        actuator.run(motion.MOVE, {"delta_rad": 0.017})
    assert motor.trace == []

    gripper = motion.Motion(open_joints, 0.17, 0.17, temporary_gripper_watchdog=True)
    assert gripper.available() == {motion.GRIPPER}
    monkeypatch.setattr(motion, "read_feedback", feedback)
    assert gripper.run(motion.GRIPPER, {"delta_rad": 0.008})["position_rad"] == pytest.approx(0.178)
    assert motor.trace[0] == ("watchdog", 2000)
    assert motor.trace[-3:] == ["disable", ("mode", 2), ("watchdog", 0)]

    def disable_unconfirmed(motors, timeout=0):
        return {} if "disable" in motor.trace else feedback(motors, timeout)

    motor.trace.clear()
    monkeypatch.setattr(motion, "read_feedback", disable_unconfirmed)
    with pytest.raises(OSError, match="Could not confirm every motor disable"):
        gripper.run(motion.GRIPPER, {"delta_rad": -0.008})
    assert motor.watchdog == 2000

    motor.mode = 2
    motor.position = 0.17
    motor.trace.clear()
    monkeypatch.setattr(motion, "read_feedback", feedback)
    base_demo = motion.Motion(open_joints, 0.17, factory_base_demo=True)
    assert base_demo.available() == {motion.MOVE, motion.HOME}
    assert base_demo.run(motion.MOVE, {"delta_rad": 0.5236})["output_encoder_after_rad"] == pytest.approx(0.6936)
    assert base_demo.run(motion.HOME, {})["output_encoder_after_rad"] == pytest.approx(0.17)
    assert not any(isinstance(entry, tuple) and entry[0] == "mode" for entry in motor.trace)
    with pytest.raises(OSError, match="travel limit"):
        base_demo.run(motion.MOVE, {"delta_rad": 0.55})


def test_supported_axis_stops_when_an_inactive_axis_drifts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.seeed_arm import motion

    class Drive:
        mode = 2
        enabled = False

        def damiao_get_param_u32(self, register, timeout):
            return self.mode if register == motion.MODE_REGISTER else 2000

        def damiao_get_param_f32(self, register, timeout):
            return 0.0 if register == 81 else 0.8

        def damiao_write_param_u32(self, register, value):
            assert register == motion.MODE_REGISTER and not self.enabled
            self.mode = value

        def send_force_pos(self, target, speed, current):
            assert self.mode == motion.FORCE_POS and speed == 0.10 and current in {0.10, 0.15}

        def enable(self):
            self.enabled = True

        def disable(self):
            self.enabled = False

    motors = {joint: Drive() for joint in range(1, 7)}

    @contextmanager
    def open_joints():
        yield motors

    def feedback(selected, timeout=0):
        return {joint: SimpleNamespace(pos=0.04 if joint == 2 and motors[6].enabled else 0.0,
                                       vel=0.0, status_code=int(motor.enabled)) for joint, motor in selected.items()}

    monkeypatch.setattr(motion, "read_feedback", feedback)
    monkeypatch.setattr(motion, "sleep", lambda _: None)
    references = {joint: {"motor_rad": 0.0} for joint in motors}
    actuator = motion.Motion(open_joints, None, supported_home=references)
    with pytest.raises(OSError, match="inactive axis moved"):
        actuator.run(motion.MOVE, {"joint_id": 6, "delta_rad": 0.25})
    assert all(not motor.enabled and motor.mode == 2 for motor in motors.values())

    active_axes = []

    def elbow_feedback(selected, timeout=0):
        active_axes.append({axis for axis, drive in motors.items() if drive.enabled})
        return {joint: SimpleNamespace(pos=0.04 if joint == 4 and motors[3].enabled else 0.0,
                                       vel=0.0, status_code=int(motor.enabled)) for joint, motor in selected.items()}

    monkeypatch.setattr(motion, "read_feedback", elbow_feedback)
    with pytest.raises(OSError, match="inactive axis moved"):
        actuator.run(motion.MOVE, {"joint_id": 3, "delta_rad": -0.12})
    assert {2, 3, 4} in active_axes
    assert all(not motor.enabled and motor.mode == 2 for motor in motors.values())


def test_factory_gripper_step_holds_all_arm_axes_and_restores_watchdog(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.seeed_arm import motion

    class Drive:
        mode = 2
        position = 0.0
        enabled = False

        def __init__(self, axis):
            self.axis = axis
            self.watchdog = 0 if axis == 7 else 2000

        def damiao_get_param_u32(self, register, timeout):
            return self.mode if register == motion.MODE_REGISTER else self.watchdog

        def damiao_get_param_f32(self, register, timeout):
            return self.position if register == 81 else 0.8

        def damiao_write_param_u32(self, register, value):
            assert not self.enabled and self.axis == 7
            if register == motion.MODE_REGISTER:
                self.mode = value
            else:
                assert register == motion.WATCHDOG_REGISTER
                self.watchdog = value

        def send_pos_vel(self, target, speed):
            assert self.axis != 7 and self.mode == 2 and target == 0.0

        def send_force_pos(self, target, speed, current):
            assert self.axis == 7 and self.mode == 4 and current == 0.10
            if self.enabled:
                self.position = target

        def enable(self):
            assert self.watchdog == 2000
            self.enabled = True

        def disable(self):
            self.enabled = False

    motors = {joint: Drive(joint) for joint in range(1, 8)}

    @contextmanager
    def open_joints():
        yield motors

    energized = []

    def feedback(selected, timeout=0):
        energized.append({joint for joint, motor in motors.items() if motor.enabled})
        return {joint: SimpleNamespace(pos=motor.position, vel=0.0, status_code=int(motor.enabled))
                for joint, motor in selected.items()}

    clock = iter(index / 40 for index in range(1000))
    monkeypatch.setattr(motion, "read_feedback", feedback)
    monkeypatch.setattr(motion, "monotonic", lambda: next(clock))
    monkeypatch.setattr(motion, "sleep", lambda _: None)
    references = {joint: {"motor_rad": 0.0} for joint in range(1, 7)}
    actuator = motion.Motion(open_joints, None, 0.0, supported_home=references,
                             factory_loaded_axes=True, temporary_gripper_watchdog=True)
    result = actuator.run(motion.GRIPPER, {"delta_rad": 0.06})
    assert result["output_encoder_before_rad"] == 0.0
    assert result["output_encoder_after_rad"] == pytest.approx(0.06, abs=0.003)
    assert set(motors) in energized
    assert all(not motor.enabled and motor.mode == 2 for motor in motors.values())
    assert motors[7].watchdog == 0


@pytest.mark.parametrize("speed", [0.0, 0.3, float("nan")])
def test_factory_motion_rejects_invalid_local_speed(monkeypatch, speed):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.seeed_arm.motion import Motion

    with pytest.raises(ValueError, match="loaded-axis speed"):
        Motion(None, 0.0, factory_loaded_speed=speed)
