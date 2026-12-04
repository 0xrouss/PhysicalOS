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


def screen(title, text=""):
    Lcd.fillScreen(0x112023)
    Lcd.setTextColor(0xEAF4F2, 0x112023)
    Lcd.setFont(Lcd.FONTS.DejaVu12)
    Lcd.drawString(title, 7, 5)
    line = ""
    y = 28
    for word in text.split():
        candidate = (line + " " + word).strip()
        if line and Lcd.textWidth(candidate) > Lcd.width() - 14:
            Lcd.drawString(line, 7, y)
            line = word
            y += 16
            if y > Lcd.height() - 15:
                return
        else:
            line = candidate
    Lcd.drawString(line, 7, y)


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
    screen("PhysicalOS", "Hold A to speak. B cancels.")
    while True:
        M5.update()
        if not A.value() and B.value():
            turn += 1
            try:
                screen("Listening")
                send(turn)
                gc.collect()
                receive(turn, poll)
            except Canceled:
                print("VCANCEL", turn)
                screen("Canceled")
            except (ValueError, OSError, MemoryError) as error:
                screen("Error", str(error))
            while not A.value() or not B.value():
                M5.update()
                sleep_ms(20)
        sleep_ms(20)


main()
