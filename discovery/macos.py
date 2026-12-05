"""Inventory macOS USB interfaces and verify configured network peers."""

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import ipaddress
import json
from pathlib import Path
import plistlib
import re
from select import select
import socket
import subprocess
from time import monotonic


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
    simulated: bool = False

    def report(self):
        return {"observed_at": datetime.now(timezone.utc).isoformat(), **asdict(self)}


def output(argv, timeout=5):
    return subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL,
                          timeout=timeout, check=True).stdout


def usb_tree():
    data = output(
        ["/usr/sbin/ioreg", "-a", "-l", "-w", "0", "-r", "-c", "IOUSBHostDevice", "-d", "12"]
    )
    # With no matching USB devices, ioreg succeeds without emitting a plist.
    return plistlib.loads(data) if data else []


def usb_snapshot():
    tree = usb_tree()
    found = {}
    devices = {}
    claimed = set()

    def walk(rows, usb=None):
        for row in rows:
            parent = usb
            if row.get("IOObjectClass") == "IOUSBHostDevice":
                parent = row
                if row.get("bDeviceClass") != 9 and isinstance(row.get("locationID"), int):
                    devices[row.get("IORegistryEntryID")] = row
            if parent:
                name = row.get("BSD Name") or row.get("IOBSDName") or ""
                port = row.get("IOCalloutDevice", "")
                if re.fullmatch(r"en\d+", name):
                    add(parent, "network", name)
                if re.fullmatch(r"/dev/cu\.usb(?:modem|serial)[\w.-]+", port):
                    add(parent, "serial", port)
            walk(row.get("IORegistryEntryChildren", []), parent)

    def add(usb, transport, name):
        entry = usb.get("IORegistryEntryID")
        claimed.add(entry)
        connection = f"{entry}:{name}"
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
    for entry, usb in devices.items():
        if entry not in claimed:
            add(usb, "usb", f"usb-{usb['locationID']:08x}")
    for port in Path("/dev").glob("cu.usbmodem*"):
        if str(port) not in found:
            found[str(port)] = Interface(str(port), "serial", str(port))
    return {interface.connection: interface for interface in found.values()}


VIRTUAL_FIELDS = ("transport", "vid", "pid", "product", "manufacturer", "serial", "location")


def virtual_snapshot(directory):
    """Attachments announced by simulated hardware on a virtual serial bus.

    Each JSON file describes one plugged-in device with the descriptors IOKit would report and
    the path of its pseudo-terminal. Discovery treats them like any USB serial attachment.
    """
    found = {}
    for path in sorted(Path(directory).glob("*.json")):
        try:
            entry = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        name = entry.get("name") if isinstance(entry, dict) else None
        connection = entry.get("connection") if isinstance(entry, dict) else None
        if (not isinstance(name, str) or not isinstance(connection, str) or not name.startswith("/dev/")
                or not Path(name).exists() or entry.get("transport") != "serial"):
            continue
        values = {key: str(entry.get(key, ""))[:200] for key in VIRTUAL_FIELDS}
        found[connection] = Interface(connection[:200], name=name, simulated=entry.get("simulated") is not False,
                                      **values)
    return found


def interface_ipv4(name):
    try:
        local = ipaddress.IPv4Address(output(["/usr/sbin/ipconfig", "getifaddr", name]).strip().decode())
    except (subprocess.CalledProcessError, ValueError):
        return None
    if local.is_link_local or local.is_loopback:
        return None
    return local


def usb_ipv4(name, *, maixcam):
    local = interface_ipv4(name)
    if local is None:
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


def wifi_ipv4(host, wlan0_mac):
    """Match a configured host on the routed link before attempting SSH."""
    try:
        replies = socket.getaddrinfo(host, None, family=socket.AF_INET, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return None, None
    deadline = monotonic() + 4
    for peer in dict.fromkeys(reply[4][0] for reply in replies):
        if monotonic() >= deadline:
            break
        address = ipaddress.IPv4Address(peer)
        if address.is_loopback or address.is_unspecified or address.is_multicast:
            continue
        try:
            route = output(["/sbin/route", "-n", "get", peer], timeout=1).decode()
            interface = re.search(r"(?m)^\s*interface: (en\d+)\s*$", route)
            if not interface:
                continue
            name = interface[1]
            # One ICMP request populates ARP even when the camera drops ICMP replies.
            subprocess.run(["/sbin/ping", "-n", "-c", "1", "-W", "400", "-b", name, peer],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=1, check=False)
            entry = output(["/usr/sbin/arp", "-n", "-i", name, peer], timeout=1).decode()
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        neighbor = re.search(
            rf"\({re.escape(peer)}\) at ((?:[0-9a-f]{{1,2}}:){{5}}[0-9a-f]{{1,2}}) on {name}\b",
            entry, re.IGNORECASE,
        )
        if not neighbor:
            continue
        mac = ":".join(octet.zfill(2) for octet in neighbor[1].lower().split(":"))
        if mac == wlan0_mac and (local := interface_ipv4(name)) and local != address:
            return str(local), peer
    return None, None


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


def serial_in_use(port):
    """Check both macOS serial device names without opening either one."""
    dialin = port.replace("/dev/cu.", "/dev/tty.", 1)
    paths = [port]
    if dialin != port and Path(dialin).exists():
        paths.append(dialin)
    try:
        result = subprocess.run(
            ["/usr/sbin/lsof", "-t", "--", *paths], capture_output=True,
            stdin=subprocess.DEVNULL, timeout=2, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    return bool(result.stdout or result.stderr) or result.returncode != 1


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
