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


def send(turn):
    audio = record()
    if len(audio) < CHUNK * 7:
        raise ValueError("Hold A while speaking")
    screen("Sending")
    print("VBEGIN", turn, len(audio))
    for pos in range(0, len(audio), 768):
        update()
        print("VA", binascii.b2a_base64(audio[pos:pos + 768]).strip().decode())
    print("VEND")


def receive(turn, poll):
    prefix = "VOICE " + str(turn) + " "
    deadline = ticks_add(ticks_ms(), 150000)
    pending = []
    wav = None
    length = 0
    position = 0
    reply = ""
    while ticks_diff(deadline, ticks_ms()) > 0:
        update()
        if not poll.poll(20):
            continue
        for _ in range(256):
            if not poll.poll(0):
                break
            char = sys.stdin.read(1)
            if char not in ("\r", "\n"):
                if char and len(pending) < 4096:
                    pending.append(char)
                continue
            line = "".join(pending)
            pending.clear()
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
    raise OSError("No reply over USB")


def main():
    M5.begin()
    Lcd.setRotation(1)
    poll = select.poll()
    poll.register(sys.stdin, select.POLLIN)
    turn = 0
    print("VREADY")
    screen("PhysicalOS", "Hold A and speak to OpenClaw.")
    while True:
        M5.update()
        if not A.value() and B.value():
            turn += 1
            try:
                screen("Listening", "", "Release A to send / B cancels")
                send(turn)
                gc.collect()
                receive(turn, poll)
            except Canceled:
                print("VCANCEL", turn)
                screen("Canceled", "", "Hold A to try again")
            except (ValueError, OSError, MemoryError) as error:
                screen("Error", str(error), "Hold A to try again")
            while not A.value() or not B.value():
                M5.update()
                sleep_ms(20)
        sleep_ms(20)


main()
