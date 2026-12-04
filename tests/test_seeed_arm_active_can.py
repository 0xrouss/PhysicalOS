from pathlib import Path
import sys
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]


def test_active_telemetry_reports_fresh_feedback_and_releases_the_can_bus(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from adapters.seeed_arm.active_can import MotorBridge

    class Motor:
        def __init__(self, joint_id):
            self.state = SimpleNamespace(
                can_id=joint_id, arbitration_id=0x13 if joint_id == 4 else 0x10 + joint_id,
                status_code=1, pos=-0.25, vel=0.025, torq=0.6, t_mos=31.0, t_rotor=34.0,
            )
            self.sequence = 1 if joint_id == 2 else 0

        def request_feedback(self):
            if self.state.can_id in {1, 4}:
                self.sequence += 1

        def get_state_snapshot(self):
            if self.sequence:
                return SimpleNamespace(state=self.state, feedback_sequence=self.sequence)

        def close(self):
            pass

    class Controller:
        bus_closed = False
        closed = False

        def add_damiao_motor(self, joint_id, feedback_id, model):
            return Motor(joint_id)

        def close_bus(self):
            self.bus_closed = True

        def close(self):
            self.closed = True

    controller = Controller()
    monkeypatch.setitem(sys.modules, "motorbridge", SimpleNamespace(
        Controller=lambda _: controller, MotorBridgeError=RuntimeError,
    ))

    assert MotorBridge("PCAN_USBBUS1").read() == {
        "joints": [{
            "joint_id": 1, "status_code": 1, "position_rad": -0.25, "velocity_rad_s": 0.025,
            "torque_nm": 0.6, "mos_temperature_c": 31.0, "rotor_temperature_c": 34.0,
        }],
        "missing_joints": [2, 3, 4, 5, 6, 7],
    }
    assert controller.bus_closed and controller.closed
