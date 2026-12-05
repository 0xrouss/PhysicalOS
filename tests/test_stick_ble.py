import asyncio
import base64
from contextlib import suppress
import json
from pathlib import Path
import runpy
import struct
import sys
import threading
import time
from types import SimpleNamespace
from uuid import UUID

import pytest


@pytest.fixture
def firmware(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.voice.stick_wifi import SCRIPT

    pin = SimpleNamespace(value=lambda: True)
    monkeypatch.setitem(sys.modules, "machine", SimpleNamespace(Pin=lambda _: pin))
    display = SimpleNamespace(setRotation=lambda _: None)
    monkeypatch.setitem(sys.modules, "M5", SimpleNamespace(Lcd=display, Mic=None, Speaker=None, begin=lambda: None,
                                                        update=lambda: None))
    monkeypatch.setattr(time, "ticks_ms", lambda: int(time.monotonic() * 1000), raising=False)
    monkeypatch.setattr(time, "ticks_add", lambda ticks, delta: ticks + delta, raising=False)
    monkeypatch.setattr(time, "ticks_diff", lambda left, right: left - right, raising=False)
    monkeypatch.setattr(time, "sleep_ms", lambda ms: time.sleep(ms / 1000), raising=False)
    return runpy.run_path(str(SCRIPT))["main"].__globals__


def test_pcmu_codec_resamples_and_matches_g711_vectors(firmware):
    from adapters.voice.stick_ble import decode_pcmu

    pcm = struct.pack("<10h", -64, 64, 2000, 0, -2000, 0, 32767, 32767, -32768, -32768)
    encoded = firmware["encode_pcmu"](memoryview(pcm))
    assert encoded == bytes.fromhex("ffce4e8000")
    assert struct.unpack("<10h", decode_pcmu(encoded)) == (0, 0, 988, 988, -988, -988, 32124, 32124, -32124, -32124)
    assert len(decode_pcmu(bytes(24_000))) == 3 * 16_000 * 2


@pytest.mark.parametrize("mtu, same_token", [(23, True), (247, True), (247, False)])
def test_ble_transport_with_simulated_radio(firmware, monkeypatch, mtu, same_token):
    from adapters.voice import stick_ble
    from adapters.voice.__main__ import stick_turns

    config = stick_ble.BleConfig("Demo Stick", "a" * 43)
    peripheral_token = config.token if same_token else "b" * 43
    raw = struct.pack("<h", 1000) * 48_000
    monkeypatch.setitem(firmware, "screen", lambda *args: None)
    monkeypatch.setitem(firmware, "record", lambda chunks: memoryview(raw))

    async def exercise():
        loop = asyncio.get_running_loop()
        advertising, got_reply = asyncio.Event(), asyncio.Event()
        writes, calls = [], []

        class Radio:
            def __init__(self):
                self.written = bytearray()
                self.lock = threading.Lock()

            def active(self, active):
                assert active

            def config(self, **options):
                assert options == {"mtu": 247, "gap_name": config.name}

            def gatts_register_services(self, services):
                assert services == ((UUID(stick_ble.SERVICE).bytes_le, ((UUID(stick_ble.CHARACTERISTIC).bytes_le, 24),)),)
                return ((10,),)

            def gatts_set_buffer(self, channel, size, append):
                assert (channel, size, append) == (10, 4096, True)

            def irq(self, callback):
                self.event = callback

            def gap_advertise(self, interval, adv_data=None, resp_data=None):
                if interval is None:
                    return
                assert adv_data == b"\x02\x01\x06\x11\x07" + UUID(stick_ble.SERVICE).bytes_le
                assert resp_data == b"\x0b\x09Demo Stick"
                loop.call_soon_threadsafe(advertising.set)

            def gatts_read(self, channel):
                with self.lock:
                    data = bytes(self.written)
                    self.written.clear()
                    return data

            def gatts_notify(self, connection, channel, chunk):
                assert (connection, channel) == (0, 10)
                assert 0 < len(chunk) <= mtu - 3
                loop.call_soon_threadsafe(self.notify, channel, bytearray(chunk))

        radio = Radio()
        monkeypatch.setitem(sys.modules, "bluetooth", SimpleNamespace(
            BLE=lambda: radio, UUID=lambda ident: UUID(ident).bytes_le, FLAG_WRITE=8, FLAG_NOTIFY=16))
        channel = SimpleNamespace(max_write_without_response_size=mtu - 3)
        device = object()

        class Client:
            def __init__(self, found, disconnected_callback, timeout):
                assert found is device
                self.disconnected = disconnected_callback
                self.services = SimpleNamespace(get_characteristic=lambda uuid: channel
                                                if uuid == stick_ble.CHARACTERISTIC else None)

            async def __aenter__(self):
                radio.event(1, (0, None, None))
                if mtu != 23:
                    radio.event(21, (0, mtu))
                return self

            async def __aexit__(self, *exc):
                radio.event(2, (0, None, None))
                self.disconnected(self)

            async def start_notify(self, target, callback):
                assert target is channel
                radio.notify = callback

            async def write_gatt_char(self, target, data, *, response):
                assert target is channel and response and 0 < len(data) <= mtu - 3
                writes.append(data)
                with radio.lock:
                    radio.written.extend(data)

        class Scanner:
            @staticmethod
            async def discover(*, timeout, service_uuids, return_adv):
                assert service_uuids == [stick_ble.SERVICE] and return_adv
                await advertising.wait()
                other = SimpleNamespace(local_name="Other Stick", service_uuids=[stick_ble.SERVICE])
                found = SimpleNamespace(local_name=config.name, service_uuids=[stick_ble.SERVICE])
                return {"other": (object(), other), "stick": (device, found)}

        def stick():
            transport = firmware["BleTransport"]({"name": config.name, "token": peripheral_token})
            transport.wait_for_central()
            transport.authenticate()
            firmware["send"](4, transport)
            line = transport.wait_for_frame(2000)
            prefix, turn, data = line.split()
            assert (prefix, turn) == ("VOICE", "4")
            assert json.loads(base64.b64decode(data)) == {"phase": "reply", "text": "Sí"}
            loop.call_soon_threadsafe(got_reply.set)

        async def turn(*, pcm, send, mac_speaker):
            assert mac_speaker
            calls.append(pcm)
            await send("reply", text="Sí")

        bridge = SimpleNamespace(turn=turn)
        stick_task = asyncio.create_task(asyncio.to_thread(stick))
        link = stick_ble.connect_ble(config, (Client, Scanner, RuntimeError))
        if same_token:
            async with link as (read, write):
                voice_task = asyncio.create_task(stick_turns(bridge, read, write, "BLE", ble=True))
                try:
                    await got_reply.wait()
                finally:
                    voice_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await voice_task
            await stick_task
            assert calls == [struct.pack("<h", 988) * 48_000]
            assert b"VACK 4 24000\n" in b"".join(writes)
        else:
            with pytest.raises(stick_ble.BleLinkError, match="el token|El token"):
                async with link:
                    pytest.fail("Wrong token was accepted")
            with pytest.raises(firmware["Disconnected"]):
                await stick_task
            assert not calls
            assert len(b"".join(writes).splitlines()) == 1  # The Mac never sent its own proof.
        assert config.token.encode() not in b"".join(writes)

    asyncio.run(asyncio.wait_for(exercise(), 15))


def test_ble_setup_copies_config_and_selects_ble(firmware, tmp_path, monkeypatch, capsys):
    from adapters.voice import stick_ble, stick_wifi

    monkeypatch.setattr(stick_ble, "CONFIG_PATH", tmp_path / ".physicalos-stick-ble.json")
    monkeypatch.setattr(stick_wifi, "USB_LOCK", tmp_path / "usb.lock")
    setup_calls, selected = [], []
    copied_file = tmp_path / "stick.json"

    def mpremote(port, *args):
        assert port == "/dev/fake-stick"
        setup_calls.append(args)
        if args[0] == "cp":
            assert args[:5] == ("cp", str(stick_ble.SCRIPT), ":/flash/physicalos_voice.py", "+", "cp")
            assert args[-1] == ":/flash/physicalos_ble.json"
            copied_file.write_bytes(Path(args[-2]).read_bytes())
        else:
            assert args == ("exec", "--no-follow", "exec(open('/flash/physicalos_voice.py').read())")

    monkeypatch.setattr(stick_ble, "mpremote", mpremote)
    monkeypatch.setattr(stick_wifi, "mpremote", mpremote)
    stick_ble.setup(SimpleNamespace(port="/dev/fake-stick", name="Demo Stick"))
    assert [args[0] for args in setup_calls] == ["cp", "exec"]
    config = stick_ble.BleConfig.load()
    assert config.name == "Demo Stick"
    assert stick_ble.CONFIG_PATH.stat().st_mode & 0o777 == 0o600
    assert len(config.token) >= 32
    assert config.token not in capsys.readouterr().out

    def open_config(path):
        assert path == "/flash/physicalos_ble.json"
        return copied_file.open()

    monkeypatch.setitem(firmware, "open", open_config)
    monkeypatch.setitem(firmware, "ble", selected.append)
    firmware["main"]()
    assert selected == [{"name": config.name, "token": config.token}]
