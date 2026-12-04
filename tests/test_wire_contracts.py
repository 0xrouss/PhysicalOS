"""Exercise published wire examples independently of the service implementation."""

import json
from pathlib import Path
import re

import pytest
from pydantic import ValidationError

from physical_os.models import Command, ImageMetadata, ListInput, Register, Registration, StatusInput, execute_input


def test_readme_wire_examples_parse():
    text = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    examples = re.findall(r"```json\n(.*?)\n```", text.split("## 9. Contrato MCP", 1)[1].split("### 11.2", 1)[0], re.S)
    for source in examples:
        item = json.loads(source)
        if "action" in item:
            execute_input.validate_python(item)
        elif "command" in item:
            Command.model_validate(item["command"])
        elif "capabilities" in item:
            Register.model_validate(item)
        elif "heartbeat_interval_ms" in item:
            # The paragraph following the abbreviated example also requires these flags.
            Registration.model_validate({**item, "simulated": False, "virtual": False})
        elif "frame_seq" in item:
            ImageMetadata.model_validate(item)
        elif "wait_ms" in item:
            StatusInput.model_validate(item)
        elif "online_only" in item:
            ListInput.model_validate(item)


def test_agent_cannot_inject_human_responses_or_internal_clear():
    base = dict(action="capability.invoke", idempotency_key="k", mission_id="m", device_id="d", connection_epoch=1)
    for capability, arguments in [
        ("vision.capture.v1", {"target_view": "front", "verified": True}),
        ("ui.prompt.v1", {"prompt": "Approve?", "choices": [{"id": "ok", "label": "OK"}], "kind": "approval"}),
        ("ui.clear.v1", {"interaction_id": "i"}),
    ]:
        with pytest.raises(ValidationError):
            execute_input.validate_python({**base, "capability": capability, "arguments": arguments})


@pytest.mark.parametrize("payload", [
    {"mission_id": "m", "operation_id": "op"},
    {"mission_id": "m", "include_images": True},
    {"operation_id": "op", "wait_ms": 10_001},
])
def test_status_rejects_ambiguous_or_unbounded_requests(payload):
    with pytest.raises(ValidationError):
        StatusInput.model_validate(payload)
