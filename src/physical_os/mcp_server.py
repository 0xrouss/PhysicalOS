"""PhysicalOS tools over the official Streamable HTTP transport."""

import asyncio
import base64
from functools import cache

from mcp.server import Server
from mcp_types import CallToolResult, ImageContent, ListToolsResult, TextContent, Tool, ToolAnnotations
from pydantic import ValidationError

from .models import CLEAR, ListInput, StatusInput, execute_input
from .rules import WhenRequest, rule_schema
from .storage import Problem, packed, utc_now


INSTRUCTIONS = """Use physical_list, physical_execute, physical_status and physical_when to fulfil the mission.
Choose an available provider and use its current connection_epoch. Observe each capture and trust
accepted_views and missing_views from the server. Record changes of plan with mission.note.
While waiting for a response or new capacity, use physical_status with your last next_event_id
as after_event_id and wait_ms up to 10000. Relist devices when availability changes. Cancel an
obsolete human instruction after a new observation has verified the needed view. If it is still
needed, request an appropriate change in setup. Preserve the mission ID if hardware disappears.
Once the views are verified, request approval and wait for the human decision. If you cannot
continue, pause with a reason. Do not repeat an uncertain action automatically. Distinguish
SIMULATED observations from physical evidence.

Every physical_execute call takes flat fields action and idempotency_key.
For mission.create also send template_id="document_three_views", fixture_id="three_faces_v1", goal_text, and mode.
To guide the operator, invoke ui.prompt.v1 with arguments={"prompt":"Turn the object","choices":[{"id":"ok","label":"OK"}]}.
To request approval, send action="mission.request_approval", mission_id and device_id with the key.
If input validation fails, use the reported field path before retrying."""


def execute_schema():
    schema = execute_input.json_schema()
    # MCP hosts require an object at the root. The action union still enforces each
    # branch's required and incompatible fields at the server and in JSON Schema.
    definitions = schema["$defs"]
    fields = {}
    actions = []
    for action, branch in schema.pop("discriminator")["mapping"].items():
        actions.append(action)
        variant = definitions[branch.rsplit("/", 1)[1]]
        for name, field in variant["properties"].items():
            choices = fields.setdefault(name, [])
            if field not in choices:
                choices.append(field)
    properties = {name: choices[0] if len(choices) == 1 else {"anyOf": choices} for name, choices in fields.items()}
    properties["action"] = {"type": "string", "enum": actions}
    # Provider-constrained JSON function schemas need a top-level type even
    # when the precise object type is expressed by a union of action schemas.
    for name in ("arguments", "capability"):
        properties[name]["type"] = "object" if name == "arguments" else "string"
    return {**schema, "type": "object", "properties": properties, "additionalProperties": False,
            "required": ["action", "idempotency_key"]}


def _read_evidence(path):
    from .vision import model_copy
    if not path.is_file():
        raise Problem("NO_VALID_EVIDENCE", "The image file is missing", status=404)
    return model_copy(path.read_bytes())


def _events(store, request, cursor):
    if request.mission_id is not None:
        condition = "(mission_id=? OR (mission_id IS NULL AND (type LIKE 'device.%' OR type LIKE 'capability.%')))"
        identifier = request.mission_id
    else:
        condition, identifier = "operation_id=?", request.operation_id
    events = store.rows(f"SELECT * FROM events WHERE event_id>? AND {condition} ORDER BY event_id LIMIT 101",
                        (cursor, identifier))
    more = len(events) > 100
    return events[:100], events[99]["event_id"] if more else max(cursor, store.cursor()), more


async def status(runtime, request: StatusInput):
    store = runtime.store
    after = request.after_event_id or 0
    deadline = asyncio.get_running_loop().time() + request.wait_ms / 1000
    while True:
        wake = store.changed
        if request.mission_id is not None:
            snapshot = runtime.missions.snapshot(request.mission_id)
            snapshot["rules"] = [rule for rule in runtime.rules.active() if rule["mission_id"] == request.mission_id]
        else:
            operation = runtime.operations.get(request.operation_id)
            evidence = store.rows("SELECT * FROM evidences WHERE operation_id=?", (request.operation_id,))
            described = ((operation.get("result") or {}).get("result") or {}).get("evidence_id")
            if not evidence and operation["capability"] == "vision.describe.v1" and described:
                # vision.describe.v1 looked at the photo of its own capture (or a stored one).
                evidence = store.rows("SELECT * FROM evidences WHERE evidence_id=?", (described,))
            snapshot = {key: value for key, value in operation.items() if key != "completion_hash"}
            snapshot["evidences"] = [{key: value for key, value in row.items() if key != "storage_path"} for row in evidence]
        events, cursor, more = _events(store, request, after)
        remaining = deadline - asyncio.get_running_loop().time()
        if events or remaining <= 0:
            break
        try:
            await asyncio.wait_for(wake.wait(), remaining)
        except TimeoutError:
            pass

    revision = store.revision()
    media = []
    if request.include_images:
        if not evidence:
            raise Problem("NO_VALID_EVIDENCE", "The operation has no image", snapshot["state"] in {"accepted", "running", "unknown"})
        photo = await asyncio.to_thread(_read_evidence, store.files / evidence[0]["storage_path"])
        media.append(ImageContent(type="image", mime_type="image/jpeg", data=base64.b64encode(photo).decode("ascii")))
    return {
        "schema_version": 1, "ok": True, "snapshot": snapshot, "events": events, "next_event_id": cursor, "has_more": more,
        "registry_revision": revision, "server_time": utc_now(),
    }, media


def allowed_fields(action):
    """Fields of one physical_execute action, for models that copy fields from other actions."""
    if not isinstance(action, str):
        return None
    for variant in execute_input.json_schema()["$defs"].values():
        properties = variant.get("properties")
        if isinstance(properties, dict) and properties.get("action", {}).get("const") == action:
            return list(properties)
    return None


def validation_message(error, action=None):
    """Turn a pydantic error into one actionable line; never raises on unusual error shapes."""
    messages = []
    top_level = False
    details = error.errors(include_url=False, include_input=False, include_context=False)
    for detail in details[:4]:
        loc = [str(part) for part in detail.get("loc", ())]
        # A discriminated union prefixes every location with the action tag; it is noise to the caller.
        if loc and isinstance(action, str) and loc[0] == action:
            loc = loc[1:]
        path = ".".join(loc)
        kind = detail.get("type", "")
        if kind in {"missing", "extra_forbidden"} and len(loc) == 1:
            top_level = True
        if kind == "missing":
            messages.append(f"{path} is required" if path else "a required field is missing")
        elif kind == "extra_forbidden":
            messages.append(f"{path} is not allowed" + ("" if "arguments." in path else " for this action"))
        else:
            text = str(detail.get("msg", "invalid value"))
            messages.append(f"{path} has an invalid value. {text}" if path else text)
    text = ". ".join(messages) or "Invalid arguments"
    fields = allowed_fields(action) if top_level else None
    if fields:
        text = f"{action} accepts exactly these fields: {', '.join(fields)}. {text}"
    return text[:500]


@cache
def tool_catalog() -> dict[str, Tool]:
    """The fixed MCP surface. Plugging in devices adds inventory rows, never tools."""
    reads = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    return {
        "physical_list": Tool(
            name="physical_list",
            description="List devices, capability health and busy resources. Use detail=summary to omit schemas "
                        "and device metadata. Filter by device_id or capability. Use detail=full (default) to read "
                        "a selected device's capability schemas.",
            input_schema=ListInput.model_json_schema(),
            annotations=reads,
        ),
        "physical_execute": Tool(
            name="physical_execute",
            description="Use flat fields action and idempotency_key for every request. "
                        "mission.create requires template_id=document_three_views, fixture_id=three_faces_v1, goal_text and mode. "
                        "capability.invoke requires device_id, connection_epoch, capability and arguments; without mission_id "
                        "it joins the open mission or opens a quick-actions mission that mission.create later replaces. "
                        "For open questions about what the camera sees (what do you see, what am I holding, colours, "
                        "how many people, what changed) invoke vision.describe.v1 on the camera with "
                        "{question: the speaker's words}; it takes the photo itself and returns result.answer in the "
                        "question's language. Wait for it with physical_status operation_id and wait_ms. "
                        "Use vision.detect.v1 only to count or box objects and vision.ocr.v1 only to read text aloud. "
                        "For a live camera feed ('en directo', 'live', 'enséñame lo que ve'), invoke vision.preview.v1 "
                        "with {} to open the Live tab in the operator console. "
                        "vision.capture.v1 takes {} for a plain photo; only the three-view challenge adds "
                        "{target_view: front, side or back, verify_view: true} to check the view marker. "
                        "ui.display.v1 arguments are {text}. ui.prompt.v1 arguments are {prompt, choices: [{id, label}]}. "
                        "For other capabilities, read the selected provider's input_schema from physical_list. "
                        "mission.note requires mission_id and text. mission.resume requires mission_id. "
                        "mission.pause and mission.cancel require mission_id and reason. "
                        "mission.request_approval requires mission_id and device_id. "
                        "interaction.cancel requires mission_id, interaction_id and reason. "
                        "Use a fresh key for a new request.",
            input_schema=execute_schema(),
            annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True),
        ),
        "physical_status": Tool(name="physical_status", description="Read a mission or operation and events after a cursor. "
                                "Request include_images on an operation to see the JPEG.",
                                input_schema=StatusInput.model_json_schema(), annotations=reads),
        "physical_when": Tool(
            name="physical_when",
            description=(
                "Run actions when an observation changes. Use action=create for 'when', 'watch', 'vigila', "
                "'cuando' or 'avísame si'; action=list to see active rules; action=cancel to stop watching "
                "(omit rule_id to stop all). Choose device IDs from physical_list. Use English labels such as bottle "
                "or person. Use live vision.detect.v1 for clear COCO classes like person, bottle or cup. "
                "For an open-vocabulary condition, a phone, or an explicit request to use natural-language vision, "
                'use vision.describe.v1 with predicate {"type":"yes_no","question":"¿Hay un móvil sobre la mesa?",'
                '"transition":"yes_to_no"}. Use "no_to_yes" for appearance. This asks MiniCPM-V about fresh camera '
                "images about every 3 s and confirms changes on two consecutive answers. "
                "Use a device-declared read-only "
                "capability for numeric or list results. The first object reading sets a baseline. Example: "
                '{"action":"create","when":{"device_id":"pinecone-01","capability":"vision.detect.v1",'
                '"predicate":{"type":"object_disappears","label":"bottle"}},'
                '"then":[{"say":"Han cogido la botella."}],"language":"es"}. '
                'A device action in then looks like {"device_id":"pinecone-01","capability":"vision.capture.v1"}. '
                "Default: run once, watch up to ten minutes. For repeated triggers set once=false. "
                "The text of say is spoken on the host, in the selected language (es, en, zh)."
            ),
            input_schema=rule_schema(),
            annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True),
        ),
    }


def build_mcp(runtime):
    tools = tool_catalog()

    async def list_tools(context, params):
        return ListToolsResult(tools=list(tools.values()))

    async def call_tool(context, params):
        media = []
        try:
            args = params.arguments or {}
            if params.name == "physical_list":
                result = runtime().registry.inventory(ListInput.model_validate(args))
            elif params.name == "physical_execute":
                if args.get("action") == "capability.invoke" and args.get("capability") == CLEAR:
                    raise Problem("UNSUPPORTED_CAPABILITY", "Choose an agent-invocable capability", status=422)
                if (args.get("action") == "capability.invoke" and not args.get("mission_id")
                        and isinstance(args.get("device_id"), str) and isinstance(args.get("idempotency_key"), str)):
                    # Small models invoke first and open a mission later; join the open one or a quick-actions one.
                    args = {**args, "mission_id": runtime().missions.quick_mission(args["device_id"], args["idempotency_key"])}
                result = runtime().missions.execute(execute_input.validate_python(args))
            elif params.name == "physical_status":
                result, media = await status(runtime(), StatusInput.model_validate(args))
            elif params.name == "physical_when":
                result = runtime().rules.execute(WhenRequest.model_validate(args))
            else:
                raise Problem("INVALID_ARGUMENT", "Unknown tool", status=422)
        except ValidationError as error:
            action = args.get("action") if params.name == "physical_execute" and isinstance(args, dict) else None
            result = Problem("INVALID_ARGUMENT", validation_message(error, action), status=422).response()
        except Problem as error:
            result = error.response()
        return CallToolResult(content=[TextContent(type="text", text=packed(result)), *media],
                              structured_content=result, is_error=not result["ok"])

    return Server("PhysicalOS", version="0.1.0", instructions=INSTRUCTIONS,
                  on_list_tools=list_tools, on_call_tool=call_tool)
