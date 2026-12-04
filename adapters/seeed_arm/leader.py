"""Read the reBot Arm 102 without calling the LeRobot torque/calibration APIs."""

from math import radians
from struct import unpack
from time import monotonic


JOINTS = range(7)
RESPONSE = b"\x05\x1c\x0a\x03"


def angle_request(joint):
    if joint not in JOINTS:
        raise ValueError("Invalid reBot Arm 102 servo ID")
    packet = b"\x12\x4c\x0a\x01" + bytes([joint])
    return packet + bytes([sum(packet) & 0xff])


def read_angle(link, joint):
    link.reset_input_buffer()
    request = angle_request(joint)
    if link.write(request) != len(request):
        raise OSError("Incomplete Fashion Star query")
    deadline = monotonic() + 0.10
    data = bytearray()
    while monotonic() < deadline:
        incoming = link.read(1)
        if not incoming:
            continue
        data.extend(incoming)
        start = data.find(RESPONSE)
        if start == -1:
            del data[:-3]
        elif len(data) - start >= 8:
            packet = data[start:start + 8]
            if packet[4] == joint and packet[7] == sum(packet[:7]) & 0xff:
                tenths, = unpack("<h", packet[5:7])
                if -1800 <= tenths <= 1800:
                    return radians(tenths / 10)
            del data[:start + 1]
    return None


def read(port):
    import serial

    with serial.Serial(baudrate=1_000_000, timeout=0.02, write_timeout=0.10, exclusive=True) as link:
        link.dtr = False
        link.rts = False
        link.port = port
        link.open()
        return {joint: read_angle(link, joint) for joint in JOINTS}
