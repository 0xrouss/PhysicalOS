"""Inventory USB interfaces and collect bounded, read-only probe evidence."""

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import ipaddress
from pathlib import Path
import plistlib
import re
from select import select
import subprocess


SERIAL_LOCK = Path("/tmp/sticks3-usb.lock")


@dataclass(frozen=True)
class Interface:
    connection: str
    transport: str
    name: str
    vid: str = ""
    pid: str = ""
    product: str = ""
    manufacturer: str = ""
    serial: str = ""
    location: str = ""

    def report(self):
        return {"observed_at": datetime.now(timezone.utc).isoformat(), **asdict(self)}


def output(argv, timeout=5):
    return subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL,
                          timeout=timeout, check=True).stdout


def usb_snapshot():
    tree = plistlib.loads(output(
        ["/usr/sbin/ioreg", "-a", "-l", "-w", "0", "-r", "-c", "IOUSBHostDevice", "-d", "12"]
    ))
    found = {}

    def walk(rows, usb=None):
        for row in rows:
            parent = usb
            if row.get("IOObjectClass") == "IOUSBHostDevice":
                parent = row
            if parent:
                name = row.get("BSD Name") or row.get("IOBSDName") or ""
                port = row.get("IOCalloutDevice", "")
                if re.fullmatch(r"en\d+", name):
                    add(parent, "network", name)
                if re.fullmatch(r"/dev/cu\.usbmodem[\w.-]+", port):
                    add(parent, "serial", port)
            walk(row.get("IORegistryEntryChildren", []), parent)

    def add(usb, transport, name):
        connection = f"{usb.get('IORegistryEntryID')}:{name}"
        vid, pid, location = usb.get("idVendor"), usb.get("idProduct"), usb.get("locationID")
        found[name] = Interface(
            connection, transport, name,
            f"{vid:04x}" if isinstance(vid, int) else "",
            f"{pid:04x}" if isinstance(pid, int) else "",
            usb.get("USB Product Name", usb.get("IORegistryEntryName", "")),
            usb.get("USB Vendor Name", ""), usb.get("USB Serial Number", ""),
            f"{location:08x}" if isinstance(location, int) else "",
        )

    walk(tree)
    for port in Path("/dev").glob("cu.usbmodem*"):
        if str(port) not in found:
            found[str(port)] = Interface(str(port), "serial", str(port))
    return {interface.connection: interface for interface in found.values()}


def usb_ipv4(name, *, maixcam):
    try:
        local = ipaddress.IPv4Address(output(["/usr/sbin/ipconfig", "getifaddr", name]).strip().decode())
    except (subprocess.CalledProcessError, ValueError):
        return None, None
    if local.is_link_local or local.is_loopback:
        return None, None
    if maixcam:
        peer = ipaddress.IPv4Address(local.packed[:3] + b"\x01")
    else:
        try:
            peer = ipaddress.IPv4Address(
                output(["/usr/sbin/ipconfig", "getoption", name, "server_identifier"]).strip().decode()
            )
        except (subprocess.CalledProcessError, ValueError):
            return str(local), None
    return str(local), str(peer) if peer != local else None


def ssh_banner(interface, peer):
    """Read the DHCP peer's SSH greeting without authenticating or sending commands."""
    with subprocess.Popen(["/usr/bin/nc", "-4", "-n", "-b", interface,
                           "-G", "2", "-w", "2", peer, "22"], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            ready, _, _ = select([process.stdout], [], [], 3)
            greeting = process.stdout.read1(512) if ready else b""
        finally:
            process.terminate()
    match = re.search(rb"(?m)^SSH-[ -~]{1,200}", greeting)
    return match[0].decode() if match else None


def serial_banner(port):
    try:
        import serial
    except ImportError:
        return {"status": "pyserial no disponible"}
    try:
        with serial.Serial(baudrate=115200, timeout=1, exclusive=True) as link:
            link.dtr = False
            link.rts = False
            link.port = port
            link.open()
            data = link.read(256)
    except (OSError, serial.SerialException):
        return {"status": "puerto no disponible"}
    # Only retain evidence of a protocol. Boot logs may contain app data.
    text = data.decode(errors="replace")
    markers = [marker for marker in ("MicroPython", ">>>", "\r\nOK\r\n", "\r\nERROR\r\n")
               if marker in text]
    return {"status": "escucha pasiva", "markers": [marker.strip() for marker in markers]}
