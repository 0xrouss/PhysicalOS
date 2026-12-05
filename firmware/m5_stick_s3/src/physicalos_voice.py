"""PhysicalOS push-to-talk for the StickS3 UIFlow2 runtime."""

import binascii
import gc
import json
import select
import sys
from time import sleep_ms, ticks_add, ticks_diff, ticks_ms

import M5
from M5 import Lcd, Mic, Speaker
from machine import Pin


RATE = 16000
CHUNK = RATE * 2 // 25
MAX_CHUNKS = 250
BLE_MAX_CHUNKS = 10 * RATE * 2 // CHUNK  # Matches the bridge's Whisper input limit.
BLE_PCM_BLOCK = 3072
BLE_CONFIG = "/flash/physicalos_ble.json"
BLE_SERVICE = "aad423e1-1015-48bd-b2d5-1c74620fc401"
BLE_CHARACTERISTIC = "aad423e1-1015-48bd-b2d5-1c74620fc402"
MAX_WAV = 15 * RATE * 2 + 1024
A = Pin(11)
B = Pin(12)


class Canceled(Exception):
    pass


class Disconnected(OSError):
    pass


class UsbTransport:
    name = "USB"

    def __init__(self):
        self.poll = select.poll()
        self.poll.register(sys.stdin, select.POLLIN)
        self.pending = []

    def write(self, *parts):
        print(*parts)

    def lines(self, wait):
        if not self.poll.poll(wait):
            return
        for _ in range(256):
            if not self.poll.poll(0):
                break
            char = sys.stdin.read(1)
            if char not in ("\r", "\n"):
                if char and len(self.pending) < 4096:
                    self.pending.append(char)
                continue
            line = "".join(self.pending)
            self.pending.clear()
            yield line


class WifiTransport:
    name = "Wi-Fi"

    def __init__(self, config):
        import socket

        self.pending = b""
        self.ping_at = None
        self.pong_due = None
        self.sock = socket.socket()
        try:
            self.sock.settimeout(2)
            self.sock.connect((config["host"], config["port"]))
            self.poll = select.poll()
            self.poll.register(self.sock, select.POLLIN)
            self.write("VAUTH", config["token"])
            deadline = ticks_add(ticks_ms(), 4000)
            while ticks_diff(deadline, ticks_ms()) > 0:
                if any(line == "VAUTH OK" for line in self.lines(50)):
                    self.write("VREADY")
                    self.ping_at = ticks_ms()
                    return
            raise Disconnected()
        except (OSError, ValueError):
            self.close()
            raise Disconnected()

    def close(self):
        self.sock.close()

    def write(self, *parts):
        frame = memoryview((" ".join(str(part) for part in parts) + "\n").encode())
        try:
            while frame:
                sent = self.sock.send(frame)
                if not sent:
                    raise Disconnected()
                frame = frame[sent:]
        except OSError:
            raise Disconnected()

    def lines(self, wait):
        try:
            if self.poll.poll(wait if b"\n" not in self.pending else 0):
                chunk = self.sock.recv(1024)
                if not chunk:
                    raise Disconnected()
                self.pending += chunk
        except OSError:
            raise Disconnected()
        while b"\n" in self.pending:
            line, self.pending = self.pending.split(b"\n", 1)
            if line == b"VPONG":
                self.pong_due = None
            else:
                yield line.decode()
        if len(self.pending) > 4096:
            raise Disconnected()
        now = ticks_ms()
        if self.pong_due is not None:
            if ticks_diff(now, self.pong_due) >= 0:
                raise Disconnected()
        elif self.ping_at is not None and ticks_diff(now, self.ping_at) >= 0:
            self.write("VPING")
            self.ping_at = ticks_add(now, 3000)
            self.pong_due = ticks_add(now, 10000)


def ble_proof(token, message):
    import hashlib

    key = token.encode() + b"\0" * (64 - len(token))
    inner = bytes(byte ^ 0x36 for byte in key)
    outer = bytes(byte ^ 0x5c for byte in key)
    return binascii.hexlify(hashlib.sha256(outer + hashlib.sha256(inner + message).digest()).digest())


class BleTransport:
    name = "BLE"

    def __init__(self, config):
        import bluetooth

        self.connection = None
        self.payload_size = 20  # ATT MTU 23 until the central negotiates a larger one.
        self.pending = b""
        self.token = config["token"]
        address = bluetooth.UUID(BLE_SERVICE)
        characteristic = (bluetooth.UUID(BLE_CHARACTERISTIC), bluetooth.FLAG_WRITE | bluetooth.FLAG_NOTIFY)
        name = config["name"].encode()
        self.advertisement = b"\x02\x01\x06\x11\x07" + bytes(address)
        self.scan_response = bytes((len(name) + 1, 0x09)) + name
        self.radio = bluetooth.BLE()
        self.radio.active(True)
        try:
            self.radio.gap_advertise(None)
            self.radio.config(mtu=247, gap_name=config["name"])
            ((self.channel,),) = self.radio.gatts_register_services(((address, (characteristic,)),))
            self.radio.gatts_set_buffer(self.channel, 4096, True)
            self.radio.irq(self.irq)
        except (OSError, ValueError):
            self.radio.active(False)
            raise

    def irq(self, event, data):
        if event == 1:  # _IRQ_CENTRAL_CONNECT
            self.connection = data[0]
        elif event == 2 and data[0] == self.connection:  # _IRQ_CENTRAL_DISCONNECT
            self.connection = None
            self.payload_size = 20
        elif event == 21 and data[0] == self.connection:  # _IRQ_MTU_EXCHANGED
            self.payload_size = min(data[1] - 3, 244)

    def wait_for_central(self):
        self.radio.gatts_read(self.channel)  # Clear any bytes left by the previous central.
        self.pending = b""
        self.radio.gap_advertise(100_000, adv_data=self.advertisement, resp_data=self.scan_response)
        while self.connection is None:
            M5.update()
            sleep_ms(20)

    def disconnect(self):
        connection = self.connection
        if connection is not None:
            if self.radio.gap_disconnect(connection):
                while self.connection is not None:
                    M5.update()
                    sleep_ms(20)
            self.connection = None
            self.payload_size = 20

    def write(self, *parts):
        import errno

        frame = (" ".join(str(part) for part in parts) + "\n").encode()
        offset = 0
        deadline = ticks_add(ticks_ms(), 1500)
        while offset < len(frame):
            connection = self.connection
            if connection is None:
                raise Disconnected()
            chunk = frame[offset:offset + self.payload_size]
            try:
                self.radio.gatts_notify(connection, self.channel, chunk)
                offset += len(chunk)
            except OSError as error:
                if (error.args[0] not in (errno.EAGAIN, errno.ENOMEM, getattr(errno, "ENOBUFS", 105))
                        or ticks_diff(deadline, ticks_ms()) <= 0):
                    raise Disconnected()
            if offset < len(frame):
                sleep_ms(3)

    def lines(self, wait):
        deadline = ticks_add(ticks_ms(), wait)
        while True:
            if self.connection is None:
                raise Disconnected()
            self.pending += self.radio.gatts_read(self.channel)
            while b"\n" in self.pending:
                line, self.pending = self.pending.split(b"\n", 1)
                try:
                    decoded = line.decode()
                except UnicodeError:
                    raise Disconnected()
                yield decoded
            if len(self.pending) >= 4096:
                raise Disconnected()
            if ticks_diff(deadline, ticks_ms()) <= 0:
                return
            sleep_ms(2)

    def wait_for_frame(self, timeout, cancel=False):
        deadline = ticks_add(ticks_ms(), timeout)
        while ticks_diff(deadline, ticks_ms()) > 0:
            if cancel:
                update()
            else:
                M5.update()
            for line in self.lines(10):
                return line
        raise Disconnected()

    def authenticate(self):
        import os

        request = self.wait_for_frame(5000).split()
        if len(request) != 2 or request[0] != "VAUTH" or not is_hex(request[1], 32):
            raise Disconnected()
        challenge = binascii.hexlify(os.urandom(16))
        pair = request[1].encode() + b" " + challenge
        self.write("VAUTH", challenge.decode(), ble_proof(self.token, b"stick " + pair).decode())
        response = self.wait_for_frame(5000).split()
        if len(response) != 2 or response[0] != "VAUTH" or not is_hex(response[1], 64):
            raise Disconnected()
        difference = 0
        for actual, expected in zip(response[1].encode(), ble_proof(self.token, b"mac " + pair)):
            difference |= actual ^ expected
        if difference:
            raise Disconnected()
        self.write("VREADY")


def is_hex(text, length):
    return len(text) == length and all(char in "0123456789abcdef" for char in text)


def encode_pcmu(pcm):
    """Average adjacent 16 kHz samples, then encode the 8 kHz signal with G.711 μ-law."""
    result = bytearray(len(pcm) // 4)
    for index in range(len(result)):
        pos = index * 4
        first = pcm[pos] | (pcm[pos + 1] << 8)
        second = pcm[pos + 2] | (pcm[pos + 3] << 8)
        if first >= 32768:
            first -= 65536
        if second >= 32768:
            second -= 65536
        sample = (first + second) // 2
        magnitude = min(32767, 132 + (sample if sample >= 0 else -sample - 1))
        segment, mask = 7, 16384
        while segment and not magnitude & mask:
            segment -= 1
            mask >>= 1
        packed = (segment << 4) | ((magnitude >> (segment + 3)) & 15)
        result[index] = packed ^ (255 if sample >= 0 else 127)
    return result


def update():
    M5.update()
    if not B.value():
        raise Canceled()


BG = 0x07090B
INK = 0xEDF2F4
# One colour per turn state, matching the console: the room reads the state from across the table.
TONES = {
    "Listening": 0xFF6F61, "Sending": 0xFFC24A, "Transcribing": 0xFFC24A, "Thinking": 0x5AD8FF,
    "PhysicalOS": 0x6CF0A8, "Canceled": 0x75858D, "Error": 0xFF6F61, "Audio unavailable": 0xFFC24A,
}


def wrap(text, width):
    lines = []
    line = ""
    for word in text.split():
        candidate = (line + " " + word).strip()
        if line and Lcd.textWidth(candidate) > width:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    return lines


def screen(title, text="", hint=""):
    width = Lcd.width()
    height = Lcd.height()
    tone = TONES.get(title, 0x6CF0A8)
    Lcd.fillScreen(BG)
    Lcd.fillRect(0, 0, width, 4, tone)
    Lcd.fillCircle(13, 22, 5, tone)
    Lcd.setFont(Lcd.FONTS.DejaVu18)
    Lcd.setTextColor(tone, BG)
    Lcd.drawString(title, 26, 12)
    bottom = height
    if hint:
        Lcd.setFont(Lcd.FONTS.DejaVu12)
        Lcd.setTextColor(0x75858D, BG)
        Lcd.drawString(hint, 8, height - 17)
        bottom = height - 20
    if not text:
        return
    # Large type when the reply fits, smaller type rather than a cut-off sentence when it does not.
    for font, step in ((Lcd.FONTS.DejaVu18, 21), (Lcd.FONTS.DejaVu12, 15)):
        Lcd.setFont(font)
        lines = wrap(text, width - 16)
        if 40 + len(lines) * step <= bottom:
            break
    Lcd.setTextColor(INK, BG)
    y = 40
    for index, line in enumerate(lines):
        if y + step > bottom:
            break
        if y + 2 * step > bottom and index + 1 < len(lines):
            while line and Lcd.textWidth(line + "...") > width - 16:
                line = line[:-1]
            line += "..."
        Lcd.drawString(line, 8, y)
        y += step


def record(max_chunks=MAX_CHUNKS):
    # Same mic configuration and chunk size as the StickOS workshop bridge.
    if Speaker.isEnabled():
        Speaker.end()
    config = Mic.config()
    gain = config.magnification
    config.magnification = 4
    Mic.config(config)
    raw = memoryview(bytearray(CHUNK * max_chunks))
    used = 0
    try:
        if not Mic.begin():
            raise OSError("Microphone unavailable")
        while not A.value() and used < len(raw):
            update()
            if not Mic.record(raw[used:used + CHUNK], RATE, False):
                raise OSError("Recording failed")
            deadline = ticks_add(ticks_ms(), 400)
            while Mic.isRecording():
                update()
                if ticks_diff(deadline, ticks_ms()) <= 0:
                    raise OSError("Microphone timeout")
                sleep_ms(2)
            used += CHUNK
    finally:
        Mic.end()
        config.magnification = gain
        Mic.config(config)
    return raw[:used]


def send(turn, transport):
    compressed = transport.name == "BLE"
    audio = record(BLE_MAX_CHUNKS) if compressed else record()
    if len(audio) < CHUNK * 7:
        raise ValueError("Hold A while speaking")
    screen("Sending")
    if compressed:
        transport.write("VBEGIN", turn, len(audio) // 4)
        for pos in range(0, len(audio), BLE_PCM_BLOCK):
            update()
            block = encode_pcmu(audio[pos:pos + BLE_PCM_BLOCK])
            transport.write("VA", binascii.b2a_base64(block).strip().decode())
            acknowledged = pos // 4 + len(block)
            if transport.wait_for_frame(2000, cancel=True) != "VACK {} {}".format(turn, acknowledged):
                raise Disconnected()
        transport.write("VEND")
        return
    transport.write("VBEGIN", turn, len(audio))
    for pos in range(0, len(audio), 768):
        update()
        transport.write("VA", binascii.b2a_base64(audio[pos:pos + 768]).strip().decode())
    transport.write("VEND")


def receive(turn, transport):
    prefix = "VOICE " + str(turn) + " "
    deadline = ticks_add(ticks_ms(), 150000)
    if transport.name == "USB":
        transport.pending.clear()
    wav = None
    length = 0
    position = 0
    reply = ""
    while ticks_diff(deadline, ticks_ms()) > 0:
        update()
        for line in transport.lines(20):
            if not line.startswith(prefix):
                continue
            packet = json.loads(binascii.a2b_base64(line[len(prefix):]))
            phase = packet["phase"]
            if phase == "transcribing":
                screen("Transcribing")
            elif phase == "thinking":
                screen("Thinking")
            elif phase == "reply":
                reply = packet["text"]
                screen("PhysicalOS", reply)
            elif phase == "audio_begin":
                length = packet["length"]
                if not 44 < length <= MAX_WAV:
                    raise ValueError("Invalid WAV length")
                gc.collect()
                wav = bytearray(length)
                position = 0
            elif phase == "audio" and wav is not None:
                chunk = binascii.a2b_base64(packet["data"])
                if position + len(chunk) > length:
                    raise ValueError("Invalid WAV chunk")
                wav[position:position + len(chunk)] = chunk
                position += len(chunk)
            elif phase == "audio_end":
                if wav is None or position != length:
                    raise OSError("Incomplete audio")
                if not Speaker.isEnabled():
                    Speaker.begin()
                Speaker.setVolume(100)
                Speaker.playWav(wav)
                try:
                    while Speaker.isPlaying():
                        update()
                        sleep_ms(10)
                except Canceled:
                    Speaker.stop()
                    raise
            elif phase == "audio_error":
                screen("Audio unavailable", reply)
                return
            elif phase == "done":
                return
    raise OSError("No reply over " + transport.name)


def turns(transport):
    turn = 0
    if transport.name == "USB":
        transport.write("VREADY")
        screen("PhysicalOS", "Hold A and speak to OpenClaw.")
    while True:
        M5.update()
        if transport.name in ("Wi-Fi", "BLE"):
            # Drain canceled or late replies and keep the connection live between turns.
            for _ in transport.lines(0):
                pass
        if not A.value() and B.value():
            turn += 1
            try:
                screen("Listening", "", "Release A to send / B cancels")
                send(turn, transport)
                gc.collect()
                receive(turn, transport)
            except Canceled:
                transport.write("VCANCEL", turn)
                screen("Canceled", "", "Hold A to try again")
            except Disconnected:
                raise
            except (ValueError, OSError, MemoryError) as error:
                screen("Error", str(error), "Hold A to try again")
            while not A.value() or not B.value():
                M5.update()
                sleep_ms(20)
        sleep_ms(20)


def wifi(config):
    import network

    station = network.WLAN(network.STA_IF)
    station.active(True)
    if station.isconnected():
        station.disconnect()
    while True:
        M5.update()
        transport = None
        try:
            if not station.isconnected():
                screen("Wi-Fi", "Connecting to the network")
                try:
                    station.disconnect()
                except OSError:
                    pass
                if config["password"]:
                    station.connect(config["ssid"], config["password"])
                else:
                    station.connect(config["ssid"])
                deadline = ticks_add(ticks_ms(), 12000)
                while not station.isconnected() and ticks_diff(deadline, ticks_ms()) > 0:
                    M5.update()
                    sleep_ms(100)
                if not station.isconnected():
                    raise Disconnected()
            screen("Wi-Fi", "Connecting to " + config["host"])
            transport = WifiTransport(config)
            screen("Wi-Fi", "Connected to " + config["host"], "Hold A to speak")
            turns(transport)
        except OSError:
            status = "Bridge unavailable" if station.isconnected() else "No network"
            screen("Wi-Fi", status, "Retrying...")
        finally:
            if transport:
                transport.close()
        sleep_ms(2000)


def ble(config):
    try:
        transport = BleTransport(config)
    except (ImportError, OSError, ValueError):
        screen("BLE", "Bluetooth LE unavailable")
        return
    try:
        while True:
            screen("BLE", "Waiting for " + config["name"])
            transport.wait_for_central()
            try:
                transport.authenticate()
                screen("BLE", "Connected to PhysicalOS", "Hold A to speak")
                turns(transport)
            except Disconnected:
                pass
            finally:
                transport.disconnect()
    finally:
        transport.radio.active(False)


def main():
    M5.begin()
    Lcd.setRotation(1)
    try:
        source = open(BLE_CONFIG)
    except OSError as error:
        if error.args[0] != 2:  # ENOENT
            screen("BLE", "Cannot open BLE settings")
            return
    else:
        try:
            with source:
                config = json.load(source)
            name, token = config["name"], config["token"]
            alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
            if (not isinstance(name, str) or not 1 <= len(name) <= 29
                    or not all(char in alphabet + " " for char in name)
                    or not isinstance(token, str) or not 32 <= len(token) <= 64
                    or not all(char in alphabet for char in token)):
                raise ValueError()
        except (OSError, ValueError, KeyError, TypeError):
            screen("BLE", "Invalid BLE settings")
            return
        ble(config)
        return
    try:
        source = open("/flash/physicalos_wifi.json")
    except OSError as error:
        if error.args[0] == 2:  # ENOENT
            turns(UsbTransport())
            return
        screen("Wi-Fi", "Cannot open Wi-Fi settings")
        return
    try:
        with source:
            config = json.load(source)
        if (not all(isinstance(config[key], str) for key in ("host", "ssid", "password", "token"))
                or not config["host"] or not config["ssid"] or not config["token"]
                or type(config["port"]) is not int or not 1 <= config["port"] <= 65535):
            raise ValueError()
    except (OSError, ValueError, KeyError, TypeError):
        screen("Wi-Fi", "Invalid Wi-Fi settings")
        return
    wifi(config)


if __name__ == "__main__":
    main()
