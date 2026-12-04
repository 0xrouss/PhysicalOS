"""Host-side ModelBest API client. The deploy bundle excludes it and its key."""

from base64 import b64encode
import json
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from adapter import NoRedirects
from capture import check_jpeg
from config import read_config

BASE_URL = "https://api.modelbest.cn/v1"
VISION_MODEL = "MiniCPM-V-4.7-1B"
OCR_MODEL = "MiniCPM-OCR-1.0"
SPEECH_MODEL = "VoxCPM2"


class ModelBestError(Exception):
    pass


class ModelBest:
    def __init__(self, api_key):
        if not api_key or not api_key.isascii() or any(not 33 <= ord(c) <= 126 for c in api_key):
            raise ValueError("Set MODELBEST_API_KEY in the Mac environment or local .env")
        self._key = api_key
        self._http = build_opener(NoRedirects())

    @classmethod
    def from_config(cls, path=Path(__file__).with_name(".env")):
        key = read_config(path).get("MODELBEST_API_KEY")
        return cls(key) if key else None

    def _post(self, path, payload, limit):
        request = Request(BASE_URL + path, data=json.dumps(payload).encode(), headers={
            "Authorization": f"Bearer {self._key}", "Content-Type": "application/json",
        }, method="POST")
        try:
            with self._http.open(request, timeout=25) as response:
                data = response.read(limit + 1)
        except HTTPError as exc:
            exc.close()
            raise ModelBestError(f"ModelBest returned HTTP {exc.code}") from None
        except (OSError, URLError) as exc:
            raise ModelBestError(f"ModelBest request failed ({type(exc).__name__})") from None
        if not data or len(data) > limit:
            raise ModelBestError("ModelBest response is empty or exceeds the size limit")
        return data

    def _image(self, model, jpeg, prompt):
        check_jpeg(jpeg)
        if not prompt.strip() or len(prompt) > 1000:
            raise ValueError("Prompt must contain 1–1000 characters")
        encoded = b64encode(jpeg).decode("ascii")
        response = self._post("/chat/completions", {
            "model": model, "stream": False, "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}},
            ]}],
        }, limit=1024 * 1024)
        try:
            text = json.loads(response)["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise ModelBestError("ModelBest returned an invalid text response") from None
        if not isinstance(text, str) or not text.strip():
            raise ModelBestError("ModelBest did not return text")
        return {"model": model, "execution": "cloud", "text": text}

    def describe(self, jpeg, prompt="Describe the image concisely."):
        return self._image(VISION_MODEL, jpeg, prompt)

    def ocr(self, jpeg):
        return self._image(OCR_MODEL, jpeg, "Transcribe the text in the document as Markdown.")

    def synthesize(self, text):
        if not text.strip() or len(text) > 500:
            raise ValueError("Speech input must contain 1–500 characters")
        wav = self._post("/audio/speech", {
            "model": SPEECH_MODEL, "input": text, "response_format": "wav",
        }, limit=8 * 1024 * 1024)
        if not wav.startswith(b"RIFF") or wav[8:12] != b"WAVE":
            raise ModelBestError("ModelBest did not return WAV audio")
        return wav
