"""Static catalogue of experimental local vision tools."""

import json
from pathlib import Path

MANIFEST = json.loads(Path(__file__).with_name("manifest.json").read_text())
LOCAL_TOOLS = {entry["name"]: entry for entry in MANIFEST["local_tools"]}
