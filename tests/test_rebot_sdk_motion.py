from types import SimpleNamespace

import numpy as np
import pytest

from adapters.seeed_arm import sdk_worker as worker


@pytest.mark.parametrize("failure", [None, "lost_feedback", "empty_gripper"])
def test_one_sdk_session_holds_all_axes_and_restores_the_gripper(monkeypatch, failure):
    events = []
    now = [0.0]
    monkeypatch.setattr(worker, "monotonic", lambda: now[0])
    monkeypatch.setattr(worker, "sleep", lambda duration: now.__setitem__(0, now[0] + duration))

    class Motor:
        def __init__(self, joint):
            self.joint = joint
            self.enabled = False
            self.pos = 0.0
            self.torque = 0.0
            self.registers = {9: 0 if joint == 7 else 2000, 10: 2}

        def enable(self):
            events.append(("enable", self.joint))
            self.enabled = True

        def disable(self):
            events.append(("disable", self.joint))
            self.enabled = False

        def damiao_get_param_u32(self, register, timeout):
            return self.registers[register]

        def damiao_get_param_f32(self, register, timeout):
            return 0.8

        def damiao_write_param_u32(self, register, value):
            assert not self.enabled
            self.registers[register] = value

        def send_force_pos(self, target, speed, current):
            assert current == 0.10
            self.pos = min(target, 0.035) if failure != "empty_gripper" else target
            self.torque = 0.3 if self.pos < target else 0.0

    motors = {joint: Motor(joint) for joint in range(1, 8)}

    def feedback(selected, timeout=0.2):
        return {joint: SimpleNamespace(pos=motor.pos, vel=0.0, torq=motor.torque, status_code=int(motor.enabled))
                for joint, motor in selected.items()
                if not (failure == "lost_feedback" and joint == 4 and now[0] >= 0.04 and motor.enabled)}

    def send_joints(q, vlim):
        assert len(q) == len(vlim) == 6
        events.append(("send", tuple(q)))
        for joint, target in enumerate(q, 1):
            motors[joint].pos = target

    monkeypatch.setattr(worker, "read_feedback", feedback)
    arm = SimpleNamespace(groups={"arm": SimpleNamespace(send_pos_vel=send_joints)})
    profile = {"speed_rad_s": 0.15, "arm_effort_nm": [1] * 6,
               "gripper": {"open_rad": 0.0, "close_rad": 0.1, "contact_nm": 0.2}}
    plan = [("approach", np.full((3, 6), 0.01)), ("open", None), ("close", None),
            ("lift", np.full((3, 6), 0.02)), ("open", None), ("home", np.zeros((3, 6)))]
    if failure:
        with pytest.raises(OSError, match="stale feedback" if failure == "lost_feedback" else "without confirming a grasp"):
            worker.run(plan, arm, motors, feedback(motors), profile, 15, require_object=True)
    else:
        result = worker.run(plan, arm, motors, feedback(motors), profile, 15, require_object=True)
        assert result["stages"] == [name for name, _ in plan]
        assert result["joints_rad"] == [0] * 6
        assert result["gripper_rad"] == pytest.approx(0, abs=0.015)
    assert [joint for event, joint in events if event == "enable"] == list(range(1, 8))
    assert events[-7:] == [("disable", joint) for joint in range(1, 8)]
    assert motors[7].registers == {9: 0, 10: 2}
