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


def record():
    # Same mic configuration and chunk size as the StickOS workshop bridge.
    if Speaker.isEnabled():
        Speaker.end()
    config = Mic.config()
    gain = config.magnification
    config.magnification = 4
    Mic.config(config)
    raw = memoryview(bytearray(CHUNK * MAX_CHUNKS))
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
    audio = record()
    if len(audio) < CHUNK * 7:
        raise ValueError("Hold A while speaking")
    screen("Sending")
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
        if transport.name == "Wi-Fi":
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


def main():
    M5.begin()
    Lcd.setRotation(1)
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
