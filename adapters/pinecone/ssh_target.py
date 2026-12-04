"""Locate the Mac-side USB interface and build an OpenSSH command."""

import ipaddress
from pathlib import Path
import plistlib
import re
import shlex
import subprocess
import sys

from config import read_config

HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = HERE / ".env"


def output(*command):
    try:
        return subprocess.run(command, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return b""


def usb_interfaces():
    def walk(entries):
        for entry in entries:
            name = entry.get("BSD Name") or entry.get("IOBSDName")
            if isinstance(name, str) and re.fullmatch(r"en\d+", name):
                yield name
            yield from walk(entry.get("IORegistryEntryChildren", []))

    registry = output("ioreg", "-a", "-l", "-w", "0", "-r", "-c", "IOUSBHostDevice")
    try:
        interfaces = set(walk(plistlib.loads(registry))) if registry else set()
    except (plistlib.InvalidFileException, ValueError):
        interfaces = set()
    ports = output("networksetup", "-listallhardwareports").decode(errors="replace")
    for port, interface in re.findall(r"Hardware Port: (.+)\nDevice: (en\d+)", ports):
        if (re.search(r"USB|NCM|RNDIS|PineaCam|MaixCAM", port, re.IGNORECASE)
                and not re.search(r"iPhone|iPad", port, re.IGNORECASE)):
            interfaces.add(interface)
    return sorted(interfaces)


def find_host():
    candidates = {}
    for interface in usb_interfaces():
        address = output("ipconfig", "getifaddr", interface).decode().strip()
        if not address:
            print(f"{interface}: USB, sin IPv4", file=sys.stderr)
            continue
        local = ipaddress.IPv4Address(address)
        if local.is_link_local or local.packed[-1] in (0, 1, 255):
            print(f"{interface}: USB {local}, sin par IPv4 inferible", file=sys.stderr)
            continue
        # Sipeed documents the USB gadget as the host address with last octet 1.
        peer = str(ipaddress.IPv4Address(local.packed[:3] + b"\x01"))
        print(f"{interface}: USB Mac={local} cámara candidata={peer}", file=sys.stderr)
        candidates[peer] = interface
    if len(candidates) == 1:
        return next(iter(candidates))
    names = ", ".join(str(path) for path in sorted(Path("/dev").glob("cu.*")))
    print(f"Puertos serie del Mac: {names or 'ninguno'}", file=sys.stderr)
    if candidates:
        raise ValueError("Hay varias redes USB. Selecciona la cámara con --host.")
    raise ValueError("Sin red USB candidata. Revisa el cable de datos y la interfaz USB en Ajustes > Red, o indica --host.")


def add_ssh_options(parser):
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--host", help="Dirección o nombre local de la cámara")


def ssh_target(args):
    values = read_config(args.config)
    host = args.host or values.get("PINECONE_SSH_HOST") or find_host()
    user = values.get("PINECONE_SSH_USER", "root")
    port = values.get("PINECONE_SSH_PORT", "22")
    remote_python = values.get("PINECONE_REMOTE_PYTHON", "python3")
    if (not user or not re.fullmatch(r"[0-9A-Za-z_.-]+", user)
            or not re.fullmatch(r"[0-9A-Za-z_.:-]+", host) or host.startswith("-")
            or not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535):
        raise ValueError("Configuración SSH inválida.")
    argv = ["ssh", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5",
            "-o", "ServerAliveCountMax=2", "-l", user, "-p", port, "--", host]
    return argv, shlex.quote(remote_python)


def ssh_command(argv, remote, tty=False):
    return [*argv[:1], "-t" if tty else "-T", *argv[1:], remote]
