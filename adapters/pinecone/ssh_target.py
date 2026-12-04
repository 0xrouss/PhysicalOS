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


def usb_peers(interfaces):
    candidates = {}
    for interface in interfaces:
        if not re.fullmatch(r"en\d+", interface):
            raise ValueError("Usa una interfaz de macOS con formato enX.")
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
        candidates[interface] = peer
    return candidates


def find_usb_target(interface):
    candidates = usb_peers([interface] if interface else usb_interfaces())
    if len(candidates) == 1:
        return next(iter(candidates.items()))
    names = ", ".join(str(path) for path in sorted(Path("/dev").glob("cu.*")))
    print(f"Puertos serie del Mac: {names or 'ninguno'}", file=sys.stderr)
    if candidates:
        raise ValueError("Hay varias interfaces USB. Selecciona una con --interface enX y su perfil.")
    if interface:
        raise ValueError(f"{interface} no tiene una dirección IPv4 USB utilizable.")
    raise ValueError("Sin red USB candidata. Revisa el cable de datos y la interfaz USB en Ajustes > Red, o indica --host.")


def add_ssh_options(parser):
    parser.add_argument("--config", type=Path, help="Perfil local de la cámara")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--host", help="Dirección o hostname de la cámara")
    selection.add_argument("--interface", help="Interfaz USB de macOS (enX)")


def camera_config(args):
    if args.config is not None and not args.config.is_file():
        raise ValueError(f"No existe el perfil {args.config}.")
    return read_config(args.config or DEFAULT_CONFIG, prefer_file=args.config is not None)


def valid_hostname(value):
    return re.fullmatch(r"[0-9A-Za-z_][0-9A-Za-z_.-]*", value)


def ssh_target(args, values, *, start_host=None):
    interface = None
    if start_host or args.host:
        host = start_host or args.host
    else:
        interface = args.interface or values.get("PINECONE_SSH_INTERFACE")
        host = None if interface else values.get("PINECONE_SSH_HOST")
        if not host:
            interface, host = find_usb_target(interface)

    user = values.get("PINECONE_SSH_USER", "root")
    port = values.get("PINECONE_SSH_PORT", "22")
    remote_python = values.get("PINECONE_REMOTE_PYTHON", "python3")
    if (not user or not re.fullmatch(r"[0-9A-Za-z_.-]+", user)
            or not re.fullmatch(r"[0-9A-Za-z_.:-]+", host) or host.startswith("-")
            or not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535):
        raise ValueError("Configuración SSH inválida.")
    argv = ["ssh", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5",
            "-o", "ServerAliveCountMax=2", "-o", "ControlPath=none"]
    device_id = values.get("PHYSICAL_OS_DEVICE_ID")
    if device_id:
        if not valid_hostname(device_id):
            raise ValueError("PHYSICAL_OS_DEVICE_ID debe ser un identificador local válido.")
        argv.extend(["-o", f"HostKeyAlias=physical-os-{device_id}"])
    if interface:
        # macOS nc applies IP_BOUND_IF, unlike binding only the source address.
        # This keeps overlapping gadget addresses on the chosen USB link.
        argv.extend(["-o", f"ProxyCommand=/usr/bin/nc -4 -n -b {interface} -G 5 %h %p"])
    argv.extend(["-l", user, "-p", port, "--", host])
    return argv, shlex.quote(remote_python)


def camera_guard(values):
    expected = values.get("PINECONE_EXPECTED_HOSTNAME") or ""
    expected_mac = (values.get("PINECONE_EXPECTED_ETH_MAC") or "").lower()
    if expected and not valid_hostname(expected):
        raise ValueError("PINECONE_EXPECTED_HOSTNAME debe ser el hostname de Linux de la cámara.")
    if expected_mac and not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", expected_mac):
        raise ValueError("PINECONE_EXPECTED_ETH_MAC debe ser una dirección MAC de eth0.")
    guard = ""
    if expected:
        guard = f"""actual=$(hostname)
if [ "$actual" != {shlex.quote(expected)} ]; then
    printf 'PineaCam inesperada: hostname %s, se esperaba %s.\n' "$actual" {shlex.quote(expected)} >&2
    exit 64
fi
"""
    if expected_mac:
        guard += f"""actual=$(cat /sys/class/net/eth0/address 2>/dev/null || true)
if [ "$actual" != {shlex.quote(expected_mac)} ]; then
    printf 'PineaCam inesperada: MAC eth0 %s, se esperaba %s.\n' "${{actual:-desconocida}}" {shlex.quote(expected_mac)} >&2
    exit 64
fi
"""
    return guard


def ssh_command(argv, remote, tty=False):
    return [*argv[:1], "-t" if tty else "-T", *argv[1:], remote]
