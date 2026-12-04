"""Verify the documented Damiao frame format and the passive CAN guard."""

from ctypes import c_ubyte
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
PCAN = SimpleNamespace(PCAN_LISTEN_ONLY=8, PCAN_PARAMETER_ON=1, PCAN_BAUD_1M=20,
                       PCAN_ERROR_QRCVEMPTY=32, PCAN_MESSAGE_STANDARD=c_ubyte(0))


@pytest.mark.parametrize("refusal", ["set", "readback"])
def test_pcan_does_not_read_when_listen_only_mode_is_refused(monkeypatch, refusal):
    monkeypatch.syspath_prepend(str(ROOT))
    from adapters.seeed_arm.pcan import collect

    class Channel:
        initialized = False
        closed = False

        def SetValue(self, channel, parameter, value):
            assert parameter == PCAN.PCAN_LISTEN_ONLY and value == PCAN.PCAN_PARAMETER_ON
            return 0x4000 if refusal == "set" else 0

        def Initialize(self, channel, bitrate):
            self.initialized = True
            return 0

        def GetValue(self, channel, parameter):
            return 0, 0

        def Read(self, channel):
            pytest.fail("The receiver read from an unverified CAN channel")

        def Uninitialize(self, channel):
            self.closed = True
            return 0

    channel = Channel()
    with pytest.raises(OSError, match="listen-only"):
        collect(PCAN, channel, 0x51)
    assert channel.initialized == channel.closed == (refusal == "readback")


def test_pcan_reports_only_standard_damiao_motor_feedback(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from adapters.seeed_arm import pcan

    events = []
    feedback = [
        (0x11, 0, bytes.fromhex("01 00 33 02 00 00 00 00")),  # Parameter response.
        (0x11, 2, bytes.fromhex("11 80 00 80 08 00 2d 31")),  # Extended ID.
        (0x11, 0, bytes.fromhex("12 80 00 80 08 00 2d 31")),  # Different motor ID.
        (0x11, 0, bytes.fromhex("B1 12 34 AB CD EF 32 41")),
        (0x17, 0, bytes.fromhex("17 20 00 08 00 90 2d 31")),
    ]
    frames = iter(feedback)
    clock = iter([0.0, *[0.05 * (index + 1) for index in range(len(feedback))], 0.7])
    monkeypatch.setattr(pcan, "monotonic", lambda: next(clock))

    class Channel:
        def SetValue(self, channel, parameter, value):
            events.append("passive")
            return 0

        def Initialize(self, channel, bitrate):
            events.append("open")
            assert bitrate == PCAN.PCAN_BAUD_1M
            return 0

        def GetValue(self, channel, parameter):
            events.append("verify")
            return 0, PCAN.PCAN_PARAMETER_ON

        def Read(self, channel):
            arbitration_id, flags, payload = next(frames)
            return 0, SimpleNamespace(ID=arbitration_id, MSGTYPE=flags, DATA=payload, LEN=len(payload)), None

        def Uninitialize(self, channel):
            events.append("close")
            return 0

    result = pcan.collect(PCAN, Channel(), 0x51)
    assert events == ["passive", "open", "verify", "close"]
    assert result["missing_joints"] == [2, 3, 4, 5, 6]
    assert [sample["joint_id"] for sample in result["joints"]] == [1, 7]
    assert result["joints"][0] == {
        "joint_id": 1, "status_code": 11, "position_raw": 4660, "velocity_raw": 2748,
        "torque_raw": 3567, "mos_temperature_c": 50, "rotor_temperature_c": 65,
    }
