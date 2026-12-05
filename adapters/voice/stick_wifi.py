"""Configure and check the StickS3 voice link over a local Wi-Fi network."""

import argparse
import asyncio
from contextlib import contextmanager
import getpass
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import warnings

from .stick_network import AUTH_TIMEOUT, CONFIG_PATH, DEFAULT_PORT, WifiConfig, wifi_listener


USB_LOCK = Path("/tmp/sticks3-usb.lock")
SCRIPT = CONFIG_PATH.parent / "firmware/m5_stick_s3/src/physicalos_voice.py"
STICK_SCRIPT = "/flash/physicalos_voice.py"
STICK_CONFIG = "/flash/physicalos_wifi.json"


def local_wifi_address():
    try:
        ports = subprocess.check_output(["/usr/sbin/networksetup", "-listallhardwareports"], text=True)
        interface = re.search(r"^Hardware Port: (?:Wi-Fi|AirPort)\nDevice: (\S+)", ports, re.MULTILINE)[1]
        address = subprocess.check_output(["/usr/sbin/ipconfig", "getifaddr", interface], text=True)
        return str(IPv4Address(address.strip()))
    except (OSError, subprocess.SubprocessError, TypeError, ValueError):
        raise RuntimeError("No se encontró la IP de la interfaz Wi-Fi del Mac. Conéctalo o usa --host.") from None


@contextmanager
def usb_access():
    try:
        USB_LOCK.mkdir()
    except FileExistsError:
        raise RuntimeError("El puerto USB está en uso por el puente. Detén el puente antes de acceder al Stick.") from None
    try:
        yield
    finally:
        USB_LOCK.rmdir()


def mpremote(port, *args):
    executable = shutil.which("mpremote")
    program = [executable] if executable else ["uvx", "mpremote"]
    try:
        subprocess.run(
            [*program, "connect", port, "resume", *args],
            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=90,
        )
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("mpremote no pudo completar la operación. Comprueba el puerto USB y que esté libre.") from None


def launch(port):
    mpremote(port, "exec", "--no-follow", f"exec(open({STICK_SCRIPT!r}).read())")


def setup(args):
    host = args.host or local_wifi_address()
    address = IPv4Address(host)
    if address.is_unspecified or address.is_multicast or address.is_loopback:
        raise ValueError("Usa la IP local del Mac que sea accesible desde el Stick.")
    with warnings.catch_warnings():
        # Prevent getpass from falling back to an echoed input on a non-interactive terminal.
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            ssid = getpass.getpass("SSID Wi-Fi: ")
            password = getpass.getpass("Contraseña Wi-Fi (vacía si la red es abierta): ")
        except (getpass.GetPassWarning, EOFError):
            raise RuntimeError("Ejecuta setup en una terminal interactiva.") from None
    if not ssid:
        raise ValueError("Introduce el SSID de la red Wi-Fi.")
    local = {"host": str(address), "port": args.listen_port, "token": secrets.token_urlsafe(32)}
    with usb_access(), tempfile.TemporaryDirectory() as directory:
        wifi_file = Path(directory) / "physicalos_wifi.json"
        wifi_file.write_text(json.dumps({**local, "ssid": ssid, "password": password}))
        pending_config = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=CONFIG_PATH.parent, prefix=CONFIG_PATH.name + ".",
                                             delete=False) as source:
                pending_config = Path(source.name)
                source.write(json.dumps(local) + "\n")
            mpremote(args.port, "cp", str(SCRIPT), ":" + STICK_SCRIPT, "+",
                     "cp", str(wifi_file), ":" + STICK_CONFIG)
            os.replace(pending_config, CONFIG_PATH)
        finally:
            if pending_config:
                pending_config.unlink(missing_ok=True)
        launch(args.port)
    print(f"StickS3 configurado para {address}:{args.listen_port}. Ejecuta stick_wifi check.")


async def check(config, seconds):
    ready = asyncio.Event()

    async def handle(reader, writer):
        if await asyncio.wait_for(reader.readline(), AUTH_TIMEOUT) == b"VREADY\n":
            ready.set()

    try:
        async with wifi_listener(config.host, config.port, config.token, handle):
            print(f"Esperando al StickS3 en {config.host}:{config.port}…", flush=True)
            try:
                await asyncio.wait_for(ready.wait(), seconds)
            except TimeoutError:
                print("El StickS3 y el Mac no completaron la conexión. Comprueba que el Stick esté encendido y "
                      "en la misma red. Si la red aísla clientes, prueba el hotspot del móvil o del Mac.")
                return 1
    except OSError:
        print("No se pudo escuchar en la IP y el puerto configurados. Si el puente Wi-Fi está activo, "
              "ciérralo antes de ejecutar check. Si cambió la IP del Mac, repite setup.")
        return 1
    print("Conexión confirmada en ambos sentidos entre el Mac y el StickS3.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    configure = commands.add_parser("setup", help="copia la app y su configuración por USB, y arranca la app")
    configure.add_argument("--port", required=True, help="puerto USB del StickS3")
    configure.add_argument("--host", type=IPv4Address, help="IP del Mac (por defecto, la IP de su interfaz Wi-Fi)")
    configure.add_argument("--listen-port", type=int, default=DEFAULT_PORT, metavar="1-65535")
    start = commands.add_parser("start", help="arranca la app por USB después de apagar el Stick")
    start.add_argument("--port", required=True, help="puerto USB del StickS3")
    probe = commands.add_parser("check", help="prueba la conexión antes de arrancar el puente")
    probe.add_argument("--timeout", type=int, default=45, metavar="SECONDS")
    args = parser.parse_args()
    try:
        if args.command == "setup":
            if not 1 <= args.listen_port <= 65535:
                parser.error("--listen-port debe estar entre 1 y 65535")
            setup(args)
        elif args.command == "start":
            with usb_access():
                launch(args.port)
        else:
            if args.timeout <= 0:
                parser.error("--timeout debe ser positivo")
            raise SystemExit(asyncio.run(check(WifiConfig.load(), args.timeout)))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
