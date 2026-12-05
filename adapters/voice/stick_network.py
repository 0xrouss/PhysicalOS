"""Authenticated TCP transport for a single StickS3 voice client."""

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
import hmac
from ipaddress import IPv4Address
import json
from pathlib import Path


CONFIG_PATH = Path(__file__).resolve().parents[2] / ".physicalos-stick-wifi.json"
DEFAULT_PORT = 18794
AUTH_TIMEOUT = 5
IDLE_TIMEOUT = 35  # The Stick records up to 20 seconds before sending any PCM.


@dataclass(frozen=True)
class WifiConfig:
    host: str
    port: int
    token: str = field(repr=False)

    @classmethod
    def load(cls, path=CONFIG_PATH):
        try:
            config = json.loads(path.read_text())
            host, port, token = config["host"], config["port"], config["token"]
            address = IPv4Address(host)
            if (not isinstance(host, str) or address.is_unspecified or address.is_multicast
                    or type(port) is not int or not 1 <= port <= 65535
                    or not isinstance(token, str) or not 32 <= len(token) <= 128
                    or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
                           for char in token)):
                raise ValueError
            return cls(str(address), port, token)
        except (KeyError, OSError, TypeError, ValueError):
            raise ValueError("Missing or invalid Stick Wi-Fi config. Run stick_wifi setup.") from None


@asynccontextmanager
async def wifi_listener(host, port, token, handle):
    """Only hand authenticated connections to the voice protocol or network check."""
    if not token:
        raise ValueError("A Stick Wi-Fi token is required.")
    expected = b"VAUTH " + token.encode("ascii") + b"\n"
    clients = set()
    active = None

    async def connected(reader, writer):
        nonlocal active
        task = asyncio.current_task()
        clients.add(task)
        try:
            line = await asyncio.wait_for(reader.readline(), AUTH_TIMEOUT)
            if not hmac.compare_digest(line, expected) or active is not None:
                return
            active = task
            writer.write(b"VAUTH OK\n")
            await asyncio.wait_for(writer.drain(), AUTH_TIMEOUT)
            await handle(reader, writer)
        except (OSError, TimeoutError, ValueError):
            # EOF, a stalled network, or an oversized line must only affect this client.
            pass
        finally:
            if active is task:
                active = None
            writer.close()
            try:
                with suppress(OSError, TimeoutError):
                    await asyncio.wait_for(writer.wait_closed(), AUTH_TIMEOUT)
            finally:
                clients.discard(task)

    async with await asyncio.start_server(connected, host, port, limit=4096) as server:
        try:
            yield server
        finally:
            server.close()
            for task in clients:
                task.cancel()
            await asyncio.gather(*clients, return_exceptions=True)
