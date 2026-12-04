"""SIMULATED Tindra Labs AN-2 ambient node on a virtual serial port.

The node answers the line protocol in DATASHEET.md on a pseudo-terminal. While plugged in, it
publishes a USB descriptor on discovery's virtual bus so the daemon sees it like a USB serial
attachment. PhysicalOS has no code for this device: it must be learned from the datasheet.
"""

import argparse
import json
import math
import os
from pathlib import Path
import random
import re
import select
import signal
import termios
import threading
import tty
from time import monotonic, sleep


ROOT = Path(__file__).resolve().parents[2]
VIRTUAL_BUS = ROOT / "discovery" / ".state" / "virtual"
DESCRIPTOR = {"transport": "serial", "vid": "1209", "pid": "0010", "product": "AN-2 Ambient Node",
              "manufacturer": "Tindra Labs", "serial": "AN2-00417", "location": "00a20000"}
LED = re.compile(r"LED (\d{1,3}) (\d{1,3}) (\d{1,3})")


class Node:
    """The AN-2 firmware: one reply line per command line."""

    def __init__(self, on_light=None):
        self.started = monotonic()
        self.light = (0, 0, 0)
        self.on_light = on_light or (lambda rgb: None)

    def temperature(self):
        drift = 0.6 * math.sin((monotonic() - self.started) / 40)
        return round(23.4 + drift + random.uniform(-0.1, 0.1), 1)

    def lux(self):
        return max(0, round(312 + random.uniform(-6, 6) + (40 if any(self.light) else 0)))

    def reply(self, line):
        command = line.strip()
        if command == "?ID":
            return f"AN-2 TINDRA fw2.1 sn{DESCRIPTOR['serial']}"
        if command == "?T":
            return f"T:{self.temperature():.1f}"
        if command == "?L":
            return f"L:{self.lux()}"
        if command == "LED OFF":
            self.set_light((0, 0, 0))
            return "OK"
        if command.startswith("LED"):
            match = LED.fullmatch(command)
            if not match or any(int(value) > 255 for value in match.groups()):
                return "E:ARG"
            self.set_light(tuple(int(value) for value in match.groups()))
            return "OK"
        return "E:CMD"

    def set_light(self, rgb):
        self.light = rgb
        self.on_light(rgb)


def swatch(rgb):
    if not any(rgb):
        return "light ring off"
    return f"\x1b[48;2;{rgb[0]};{rgb[1]};{rgb[2]}m      \x1b[0m light ring RGB {rgb[0]} {rgb[1]} {rgb[2]}"


class VirtualPort:
    """A pseudo-terminal that serves a Node and announces itself on discovery's virtual bus."""

    def __init__(self, bus=VIRTUAL_BUS, log=print):
        self.bus = Path(bus)
        self.log = log
        self.node = Node(lambda rgb: self.log(f"SIMULATED AN-2: {swatch(rgb)}"))
        self.master = self.slave = None
        self.path = ""
        self.entry = None
        self.thread = None
        self.stopping = threading.Event()

    @property
    def plugged(self):
        return self.master is not None

    def plug(self):
        if self.plugged:
            return self.path
        self.master, self.slave = os.openpty()
        tty.setraw(self.slave)
        attributes = termios.tcgetattr(self.slave)
        attributes[3] &= ~termios.ECHO
        termios.tcsetattr(self.slave, termios.TCSANOW, attributes)
        self.path = os.ttyname(self.slave)
        self.stopping.clear()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        self.bus.mkdir(parents=True, exist_ok=True)
        connection = f"virtual:{DESCRIPTOR['serial']}:{Path(self.path).name}"
        self.entry = self.bus / f"{DESCRIPTOR['serial']}.json"
        temporary = self.entry.with_suffix(".tmp")
        temporary.write_text(json.dumps({"connection": connection, "name": self.path, **DESCRIPTOR,
                                         "simulated": True}, indent=2) + "\n")
        temporary.replace(self.entry)
        self.log(f"SIMULATED AN-2: plugged in at {self.path} (USB {DESCRIPTOR['vid']}:{DESCRIPTOR['pid']})")
        return self.path

    def unplug(self):
        if not self.plugged:
            return
        if self.entry:
            self.entry.unlink(missing_ok=True)
        self.stopping.set()
        self.thread.join(timeout=2)
        for fd in (self.master, self.slave):
            try:
                os.close(fd)
            except OSError:
                pass
        self.master = self.slave = self.entry = None
        self.log("SIMULATED AN-2: unplugged")

    def serve(self):
        buffer = b""
        while not self.stopping.is_set():
            ready, _, _ = select.select([self.master], [], [], 0.1)
            if not ready:
                continue
            try:
                data = os.read(self.master, 1024)
            except OSError:
                sleep(0.05)
                continue
            buffer += data
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                reply = self.node.reply(line.decode(errors="replace"))
                os.write(self.master, (reply + "\n").encode())
            buffer = buffer[-256:]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bus", type=Path, default=VIRTUAL_BUS, help="discovery virtual bus directory")
    args = parser.parse_args(argv)
    port = VirtualPort(args.bus, log=lambda text: print(text, flush=True))
    stop = threading.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: stop.set())
    port.plug()
    try:
        stop.wait()
    finally:
        port.unplug()


if __name__ == "__main__":
    main()
