"""Receive CAN feedback over PCBUSB with hardware listen-only mode required."""

from functools import partial
from time import monotonic, sleep

from .telemetry import JOINTS, decode_feedback, snapshot


USB_CHANNELS = tuple(f"PCAN_USBBUS{number}" for number in range(1, 9))


def check(status, use):
    if status != 0:
        raise OSError(f"{use} failed (PCAN {status:#x})")


def collect(pcan, api, channel):
    check(api.SetValue(channel, pcan.PCAN_LISTEN_ONLY, pcan.PCAN_PARAMETER_ON), "Set CAN listen-only mode")
    check(api.Initialize(channel, pcan.PCAN_BAUD_1M), "Open CAN channel")
    try:
        status, mode = api.GetValue(channel, pcan.PCAN_LISTEN_ONLY)
        check(status, "Read CAN listen-only mode")
        if mode != pcan.PCAN_PARAMETER_ON:
            raise OSError("The CAN interface did not confirm listen-only mode")

        samples = {}
        deadline = monotonic() + 0.6
        while len(samples) < len(JOINTS) and monotonic() < deadline:
            status, frame, _ = api.Read(channel)
            if status == pcan.PCAN_ERROR_QRCVEMPTY:
                sleep(0.01)
                continue
            check(status, "Read CAN feedback")
            if frame.MSGTYPE == pcan.PCAN_MESSAGE_STANDARD.value:
                sample = decode_feedback(frame.ID, bytes(frame.DATA[:frame.LEN]))
                if sample is not None:
                    samples[sample["joint_id"]] = sample
        return snapshot(samples)
    finally:
        api.Uninitialize(channel)


def reader(channel):
    try:
        from can.interfaces.pcan import basic
    except ImportError as error:
        raise ValueError("Install python-can to enable PCBUSB telemetry") from error
    api = basic.PCANBasic()
    return partial(collect, basic, api, getattr(basic, channel))
