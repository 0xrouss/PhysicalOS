"""ModelBest contract checks and opt-in network smoke test from the Mac."""

from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from modelbest import ModelBest, OCR_MODEL, SPEECH_MODEL, VISION_MODEL


def synthetic_jpeg():
    image = Image.new("RGB", (320, 180), "white")
    ImageDraw.Draw(image).text((30, 50), "PhysicalOS 2026", fill="black")
    output = BytesIO()
    image.save(output, "JPEG")
    return output.getvalue()


class TestModelBest(unittest.TestCase):
    def test_request_shapes(self):
        client = ModelBest("test-token")
        text = json.dumps({"choices": [{"message": {"content": "PhysicalOS 2026"}}]}).encode()
        wav = b"RIFF\x00\x00\x00\x00WAVE"
        with patch.object(client, "_post", side_effect=[text, text, wav]) as post:
            self.assertEqual(client.describe(synthetic_jpeg())["model"], VISION_MODEL)
            self.assertEqual(client.ocr(synthetic_jpeg())["model"], OCR_MODEL)
            self.assertEqual(client.synthesize("Synthetic test sentence"), wav)
        for call in post.call_args_list[:2]:
            path, body = call.args
            self.assertEqual(path, "/chat/completions")
            content = body["messages"][0]["content"]
            self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(post.call_args.args, ("/audio/speech", {
            "model": SPEECH_MODEL, "input": "Synthetic test sentence", "response_format": "wav",
        }))

    def test_live(self):
        client = ModelBest.from_config()
        if client is None:
            self.skipTest("MODELBEST_API_KEY not configured")
        jpeg = synthetic_jpeg()
        self.assertTrue(client.describe(jpeg)["text"])
        self.assertTrue(client.ocr(jpeg)["text"])
        self.assertGreater(len(client.synthesize("Physical OS audio test.")), 44)


if __name__ == "__main__":
    unittest.main()
