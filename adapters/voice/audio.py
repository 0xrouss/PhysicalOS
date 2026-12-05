"""Audio processing from the StickOS workshop Whisper bridge (81c9c5a)."""

from io import BytesIO
import re
import subprocess
import tempfile
import wave
from pathlib import Path

RATE = 16_000
MIN_BYTES = RATE // 2
MAX_BYTES = RATE * 2 * 10


def transcribe(audio, model, language):
    with tempfile.TemporaryDirectory(prefix="physicalos-whisper-") as temporary:
        return whisper(audio, Path(temporary), model, language)


def whisper(audio, directory, model, language):
    raw_wav = directory / "raw.wav"
    tuned_wav = directory / "voice.wav"
    transcript = directory / "voice"
    with wave.open(str(raw_wav), "wb") as file:
        file.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        file.writeframes(audio)
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", raw_wav,
         "-af", "highpass=f=130,dynaudnorm=f=150:g=9:p=0.85:m=24",
         "-ar", str(RATE), "-ac", "1", "-c:a", "pcm_s16le", tuned_wav],
        check=True, capture_output=True, timeout=10,
    )
    result = subprocess.run(
        ["whisper-cli", "-m", model, "-f", tuned_wav, "-l", language,
         "-ac", "640", "-bs", "1", "-bo", "1",
         "-otxt", "-of", transcript, "-sns"],
        check=True, capture_output=True, text=True, timeout=40,
    )
    detected = re.search(r"auto-detected language:\s*(\w+)", result.stderr)
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", transcript.with_suffix(".txt").read_text())
    return " ".join(text.split())[:700], detected[1] if detected else language


def wav_input(path):
    return subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", path, "-t", "10",
         "-ar", str(RATE), "-ac", "1", "-f", "s16le", "-"],
        check=True, capture_output=True, timeout=15,
    ).stdout


def decode_recording(data, mime=""):
    """Browser MediaRecorder output (WebM/Opus, MP4/AAC, Ogg) to the PCM the Stick sends."""
    suffix = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".m4a", "audio/aac": ".aac",
              "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/mpeg": ".mp3"}.get(mime.split(";")[0], ".bin")
    with tempfile.TemporaryDirectory(prefix="physicalos-console-") as temporary:
        # A file, not a pipe: MP4 from Safari keeps its index at the end.
        path = Path(temporary) / ("recording" + suffix)
        path.write_bytes(data)
        return wav_input(path)


def speak(text, language):
    with tempfile.TemporaryDirectory(prefix="physicalos-tts-") as temporary:
        return synthesize(text, language, Path(temporary)).read_bytes()


def join_wavs(chunks):
    output = BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        for chunk in chunks:
            with wave.open(BytesIO(chunk), "rb") as reader:
                writer.writeframes(reader.readframes(reader.getnframes()))
    return output.getvalue()


def duration(wav):
    with wave.open(BytesIO(wav), "rb") as reader:
        return reader.getnframes() / reader.getframerate()


VOICES = {"es": "Paulina", "en": "Samantha", "zh": "Tingting"}


def synthesize(text, language, directory):
    voice = VOICES.get(language, "Samantha")
    aiff, wav = directory / "reply.aiff", directory / "reply.wav"
    subprocess.run(["say", "-v", voice, "-r", "195", "-o", aiff, "--", text],
                   check=True, capture_output=True, timeout=10)
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", aiff, "-t", "15",
         "-ar", str(RATE), "-ac", "1", "-c:a", "pcm_s16le", wav],
        check=True, capture_output=True, timeout=10,
    )
    return wav
