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
        trace = []

        def damiao_get_param_u32(self, register, timeout):
            return self.mode if register == motion.MODE_REGISTER else self.watchdog

        def damiao_write_param_u32(self, register, value):
            assert not self.enabled and register == motion.MODE_REGISTER
            self.mode = value
            self.trace.append(("mode", value))

        def send_force_pos(self, target, speed, current):
            assert self.mode == motion.FORCE_POS and speed <= 0.10 and current <= 0.03
            self.target = target
            self.trace.append(("target", target))

        def enable(self):
            self.enabled = True
            self.trace.append("enable")

        def disable(self):
            self.enabled = False
            self.trace.append("disable")

    motor = Motor()

    @contextmanager
    def open_joints():
        yield {1: motor}

    def feedback(motors, timeout=0):
        if motor.enabled:
            motor.position = motor.target
        return {1: SimpleNamespace(pos=motor.position, vel=0.0, status_code=int(motor.enabled))}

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
