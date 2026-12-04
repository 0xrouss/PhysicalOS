"""Capability metadata shared by the PineaCam adapter and inference worker."""

import json
from pathlib import Path

MANIFEST = json.loads(Path(__file__).with_name("manifest.json").read_text())
LOCAL_TOOLS = {entry["name"]: entry for entry in MANIFEST["capabilities"] if "model_path" in entry}
