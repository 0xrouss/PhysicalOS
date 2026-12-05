"""Configure, check and connect the StickS3 voice link over Bluetooth LE."""

import argparse
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import struct
import tempfile

from .stick_wifi import SCRIPT, STICK_SCRIPT, launch, mpremote, usb_access


CONFIG_PATH = SCRIPT.parents[3] / ".physicalos-stick-ble.json"
STICK_CONFIG = "/flash/physicalos_ble.json"
SERVICE = "aad423e1-1015-48bd-b2d5-1c74620fc401"
CHARACTERISTIC = "aad423e1-1015-48bd-b2d5-1c74620fc402"
AUTH_TIMEOUT = 5
SCAN_SECONDS = 3


class BleLinkError(OSError):
    pass


@dataclass(frozen=True)
class BleConfig:
    name: str
    token: str = field(repr=False)

    def __post_init__(self):
        if not isinstance(self.name, str) or not re.fullmatch(r"[A-Za-z0-9 _-]{1,29}", self.name):
            raise ValueError("El nombre BLE debe tener entre 1 y 29 caracteres ASCII (letras, números, espacios, _ o -).")
        if not isinstance(self.token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,64}", self.token):
            raise ValueError("Token BLE no válido.")

    @classmethod
    def load(cls):
        try:
            data = json.loads(CONFIG_PATH.read_text())
            return cls(data["name"], data["token"])
        except (KeyError, OSError, TypeError, ValueError):
            raise ValueError("Falta la configuración BLE o no es válida. Ejecuta stick_ble setup.") from None


def decode_pcmu(data):
    """Expand 8 kHz G.711 μ-law to the bridge's 16 kHz signed little-endian PCM."""
    return b"".join(PCM16_PAIRS[code] for code in data)


def linear_sample(code):
    inverted = code ^ 0xff
    magnitude = (((inverted & 15) * 8 + 132) << ((inverted >> 4) & 7)) - 132
    return -magnitude if inverted & 128 else magnitude


PCM16_PAIRS = tuple(struct.pack("<h", linear_sample(code)) * 2 for code in range(256))


def load_bleak():
    try:
        from bleak import BleakClient, BleakScanner
        from bleak.exc import BleakError
    except ImportError:
        raise RuntimeError("Instala Bleak para esta sesión con uv run --with bleak.") from None
    return BleakClient, BleakScanner, BleakError


async def authenticate(readline, write, token):
    # Both sides prove possession with fresh nonces. The token never travels over BLE.
    try:
        async with asyncio.timeout(AUTH_TIMEOUT):
            challenge = secrets.token_hex(16).encode()
            await write(b"VAUTH " + challenge + b"\n")
            parts = (await readline()).split()
            if (len(parts) != 3 or parts[0] != b"VAUTH"
                    or not re.fullmatch(rb"[0-9a-f]{32}", parts[1])):
                raise BleLinkError("El periférico no presentó una prueba BLE válida.")
            pair = challenge + b" " + parts[1]
            key = token.encode("ascii")
            stick_proof = hmac.digest(key, b"stick " + pair, "sha256").hex().encode()
            if not hmac.compare_digest(parts[2], stick_proof):
                raise BleLinkError("El token del periférico BLE no coincide.")
            mac_proof = hmac.digest(key, b"mac " + pair, "sha256").hex().encode()
            await write(b"VAUTH " + mac_proof + b"\n")
            if await readline() != b"VREADY\n":
                raise BleLinkError("El StickS3 no confirmó la sesión BLE.")
    except (TimeoutError, ValueError):
        raise BleLinkError("El StickS3 no completó la autenticación BLE.") from None


@asynccontextmanager
async def connect_device(client_factory, device, token):
    reader = asyncio.StreamReader(limit=4096)
    buffered = 0
    closed = False

    def disconnected(_client):
        nonlocal closed
        closed = True
        reader.feed_eof()

    def incoming(_characteristic, data):
        nonlocal buffered, closed
        if closed:
            return
        buffered += len(data)
        if buffered > 8192:
            closed = True
            reader.set_exception(BleLinkError("Entrada BLE demasiado grande."))
        else:
            reader.feed_data(data)

    async def readline():
        nonlocal buffered
        try:
            frame = await reader.readline()
        except ValueError:
            raise BleLinkError("Trama BLE demasiado grande.") from None
        buffered -= len(frame)
        return frame

    async with client_factory(device, disconnected_callback=disconnected, timeout=AUTH_TIMEOUT) as client:
        channel = client.services.get_characteristic(CHARACTERISTIC)
        if channel is None:
            raise BleLinkError("El periférico no ofrece el canal de voz BLE.")

        async def write(frame):
            # Response writes keep text/status and upload acknowledgements ordered.
            size = min(244, channel.max_write_without_response_size)
            async with asyncio.timeout(AUTH_TIMEOUT):
                for offset in range(0, len(frame), size):
                    await client.write_gatt_char(channel, frame[offset:offset + size], response=True)

        await client.start_notify(channel, incoming)
        await authenticate(readline, write, token)
        yield readline, write


@asynccontextmanager
async def connect_ble(config, bleak):
    client_factory, scanner, ble_error = bleak
    candidates = await scanner.discover(timeout=SCAN_SECONDS, service_uuids=[SERVICE], return_adv=True)
    last_error = None
    for device, advertisement in candidates.values():
        if advertisement.local_name != config.name or SERVICE not in advertisement.service_uuids:
            continue
        # Try other candidates only if opening/authenticating failed. Errors in the voice loop
        # must exit the current session instead of reopening a context manager that already yielded.
        async with AsyncExitStack() as session:
            try:
                async with asyncio.timeout(2 * AUTH_TIMEOUT):
                    link = await session.enter_async_context(connect_device(client_factory, device, config.token))
            except (ble_error, OSError) as error:
                last_error = error
                continue
            yield link
            return
    if last_error is not None:
        raise BleLinkError(f"Se encontró {config.name}, pero no se pudo autenticar y conectar: {last_error}")
    raise BleLinkError(f"No se encontró {config.name} anunciando el servicio de voz BLE.")


def setup(args):
    config = BleConfig(args.name, secrets.token_urlsafe(32))
    with usb_access(), tempfile.TemporaryDirectory() as directory:
        device_file = Path(directory) / "physicalos_ble.json"
        payload = json.dumps({"name": config.name, "token": config.token}) + "\n"
        device_file.write_text(payload)
        pending_config = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=CONFIG_PATH.parent, prefix=CONFIG_PATH.name + ".",
                                             delete=False) as source:
                pending_config = Path(source.name)
                source.write(payload)
            mpremote(args.port, "cp", str(SCRIPT), ":" + STICK_SCRIPT, "+",
                     "cp", str(device_file), ":" + STICK_CONFIG)
            os.replace(pending_config, CONFIG_PATH)
        finally:
            if pending_config:
                pending_config.unlink(missing_ok=True)
        launch(args.port)
    print(f"StickS3 configurado como {config.name}. Ejecuta stick_ble check y desconecta el cable.")


async def check(config, seconds, bleak):
    print(f"Buscando {config.name} por BLE…", flush=True)
    async with asyncio.timeout(seconds), connect_ble(config, bleak):
        print("StickS3 encontrado, autenticado y conectado por BLE.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    configure = commands.add_parser("setup", help="copia la app y su configuración por USB, y arranca la app")
    configure.add_argument("--port", required=True)
    configure.add_argument("--name", default="PhysicalOS StickS3")
    start = commands.add_parser("start", help="arranca la app por USB después de apagar el Stick")
    start.add_argument("--port", required=True)
    probe = commands.add_parser("check", help="comprueba que el Mac encuentra y autentica el Stick")
    probe.add_argument("--timeout", type=float, default=20, metavar="SECONDS")
    args = parser.parse_args()
    try:
        if args.command == "setup":
            setup(args)
        elif args.command == "start":
            with usb_access():
                launch(args.port)
        else:
            if args.timeout <= 0:
                parser.error("--timeout debe ser positivo")
            bleak = load_bleak()
            try:
                asyncio.run(check(BleConfig.load(), args.timeout, bleak))
            except bleak[2] as error:
                raise RuntimeError(f"Bluetooth LE no disponible: {error}") from None
    except TimeoutError:
        parser.exit(1, "Se agotó el tiempo para encontrar y autenticar el StickS3 por BLE.\n")
    except (ValueError, OSError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        parser.exit(130)


if __name__ == "__main__":
    main()
