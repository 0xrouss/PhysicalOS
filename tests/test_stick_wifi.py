import asyncio
import base64
from functools import partial
import io
import json
from pathlib import Path
import runpy
import sys
import time
from types import ModuleType, SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def adapter_imports(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))


def test_wifi_reuses_stick_frames_and_cancels_a_disconnected_turn():
    from adapters.voice.__main__ import wifi_session
    from adapters.voice.stick_network import wifi_listener

    token = "a" * 43
    pcm = b"\x11\x22" * 9000
    frames = b"".join(b"VA " + base64.b64encode(pcm[i:i + 768]) + b"\n"
                      for i in range(0, len(pcm), 768))
    frame_set = b"VBEGIN 1 %d\n" % len(pcm) + frames + b"VEND\n"

    async def exercise():
        calls = []
        started, canceled = asyncio.Event(), asyncio.Event()

        async def turn(*, pcm, send):
            calls.append(pcm)
            await send("reply", text="Sí")
            if len(calls) == 1:
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    canceled.set()
            await send("done")

        bridge = SimpleNamespace(turn=turn)
        async with wifi_listener("127.0.0.1", 0, token, partial(wifi_session, bridge)) as server:
            host, port = server.sockets[0].getsockname()

            async def stick():
                reader, writer = await asyncio.open_connection(host, port)
                writer.write(b"VAU")
                await writer.drain()
                await asyncio.sleep(0)
                writer.write(b"TH " + token.encode() + b"\n")
                await writer.drain()
                assert await reader.readline() == b"VAUTH OK\n"
                writer.write(b"VREADY\nVPING\n")
                await writer.drain()
                assert await reader.readline() == b"VPONG\n"
                for offset in range(0, len(frame_set), 173):
                    writer.write(frame_set[offset:offset + 173])
                    await writer.drain()
                    await asyncio.sleep(0)
                prefix, turn_id, packet = (await reader.readline()).split()
                assert (prefix, turn_id) == (b"VOICE", b"1")
                assert json.loads(base64.b64decode(packet)) == {"phase": "reply", "text": "Sí"}
                return reader, writer

            _, first = await stick()
            await started.wait()
            first.close()
            await first.wait_closed()
            await canceled.wait()
            reader, second = await stick()
            assert json.loads(base64.b64decode((await reader.readline()).split()[-1])) == {"phase": "done"}
            second.close()
            await second.wait_closed()
        assert calls == [pcm, pcm]

    asyncio.run(asyncio.wait_for(exercise(), 5))


def test_wifi_rejects_wrong_missing_and_oversized_credentials(monkeypatch):
    from adapters.voice import stick_network

    monkeypatch.setattr(stick_network, "AUTH_TIMEOUT", 0.1)
    token = "a" * 43

    async def exercise():
        admitted = []

        async def handle(reader, writer):
            admitted.append(await reader.readline())

        async with stick_network.wifi_listener("127.0.0.1", 0, token, handle) as server:
            host, port = server.sockets[0].getsockname()
            for attempt in (b"VAUTH wrong\n", b"VREADY\n", b"VAUTH " + b"a" * 5000 + b"\n", b""):
                reader, writer = await asyncio.open_connection(host, port)
                writer.write(attempt)
                await writer.drain()
                assert await reader.read() == b""
                writer.close()
                await writer.wait_closed()

            reader, writer = await asyncio.open_connection(host, port)
            writer.write(b"VAUTH " + token.encode() + b"\nVREADY\n")
            await writer.drain()
            assert await reader.read() == b"VAUTH OK\n"
            writer.close()
            await writer.wait_closed()
        assert admitted == [b"VREADY\n"]

    asyncio.run(asyncio.wait_for(exercise(), 5))


def test_firmware_uses_wifi_with_a_config_and_usb_without_one(monkeypatch):
    m5 = ModuleType("M5")
    m5.Lcd = SimpleNamespace(setRotation=lambda _: None)
    m5.begin = m5.Mic = m5.Speaker = lambda: None
    monkeypatch.setitem(sys.modules, "M5", m5)
    monkeypatch.setitem(sys.modules, "machine", SimpleNamespace(Pin=lambda _: None))
    monkeypatch.setattr(time, "ticks_ms", lambda: int(time.monotonic() * 1000), raising=False)
    monkeypatch.setattr(time, "ticks_add", lambda ticks, delta: ticks + delta, raising=False)
    monkeypatch.setattr(time, "ticks_diff", lambda left, right: left - right, raising=False)
    monkeypatch.setattr(time, "sleep_ms", lambda ms: time.sleep(ms / 1000), raising=False)

    from adapters.voice.stick_network import wifi_listener
    from adapters.voice.stick_wifi import SCRIPT

    firmware = runpy.run_path(str(SCRIPT))["main"].__globals__
    choices = []

    def missing(path):
        assert path in {"/flash/physicalos_ble.json", "/flash/physicalos_wifi.json"}
        raise FileNotFoundError(2, "config missing")

    monkeypatch.setitem(firmware, "open", missing)
    monkeypatch.setitem(firmware, "UsbTransport", lambda: "USB")
    monkeypatch.setitem(firmware, "turns", choices.append)
    firmware["main"]()
    assert choices == ["USB"]

    token = "a" * 43
    frame = "VOICE 17 eyJwaGFzZSI6ImRvbmUifQ=="

    def stick(config):
        transport = firmware["WifiTransport"](config)
        try:
            transport.write("VBEGIN", 17, 0)
            transport.write("VEND")
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if frame in list(transport.lines(20)):
                    return
            pytest.fail("The Stick did not receive the reply")
        finally:
            transport.close()

    async def exercise():
        async def handle(reader, writer):
            assert await reader.readline() == b"VREADY\n"
            assert await reader.readline() == b"VBEGIN 17 0\n"
            assert await reader.readline() == b"VEND\n"
            writer.write(frame.encode() + b"\n")
            await writer.drain()

        async with wifi_listener("127.0.0.1", 0, token, handle) as server:
            host, port = server.sockets[0].getsockname()
            config = {"host": host, "port": port, "token": token, "ssid": "test", "password": ""}
            monkeypatch.setitem(firmware, "open", lambda path: io.StringIO(json.dumps(config))
                                if path == "/flash/physicalos_wifi.json" else missing(path))
            monkeypatch.setitem(firmware, "wifi", stick)
            await asyncio.to_thread(firmware["main"])

    asyncio.run(asyncio.wait_for(exercise(), 5))


def test_setup_writes_private_pairing_files_and_launches_without_flashing(tmp_path, monkeypatch, capsys):
    from adapters.voice import stick_wifi

    mac_file = tmp_path / ".physicalos-stick-wifi.json"
    monkeypatch.setattr(stick_wifi, "CONFIG_PATH", mac_file)
    monkeypatch.setattr(stick_wifi, "USB_LOCK", tmp_path / "usb.lock")
    monkeypatch.setattr(stick_wifi, "local_wifi_address", lambda: "192.0.2.12")
    credentials = iter(("private-ssid", "private-password"))
    monkeypatch.setattr(stick_wifi.getpass, "getpass", lambda _: next(credentials))
    operations = []

    def mpremote(port, *args):
        assert port == "/dev/fake-stick"
        operations.append(args)
        if args[0] == "cp":
            copied = json.loads(Path(args[-2]).read_text())
            assert copied.pop("ssid") == "private-ssid"
            assert copied.pop("password") == "private-password"
            assert copied["host"] == "192.0.2.12"
            assert copied["port"] == 18794
            assert len(copied["token"]) >= 32
        else:
            assert args == ("exec", "--no-follow", "exec(open('/flash/physicalos_voice.py').read())")
            assert mac_file.exists()

    monkeypatch.setattr(stick_wifi, "mpremote", mpremote)
    stick_wifi.setup(SimpleNamespace(host=None, listen_port=18794, port="/dev/fake-stick"))

    assert [args[0] for args in operations] == ["cp", "exec"]
    assert not Path(operations[0][-2]).exists()
    mac_config = json.loads(mac_file.read_text())
    assert set(mac_config) == {"host", "port", "token"}
    assert mac_file.stat().st_mode & 0o777 == 0o600
    stdout, stderr = capsys.readouterr()
    for value in ("private-ssid", "private-password", mac_config["token"]):
        assert value not in stdout + stderr
