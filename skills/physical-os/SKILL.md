---
name: physical-os
description: Use the body. Work with real hardware through the PhysicalOS MCP server. Find the devices plugged in, explain or run the capabilities each one declares (camera, screen, arm), ask a person to approve, and keep working when a device is unplugged. Use it for questions about connected devices and their functions and for requests to see, show or move something in the real world.
metadata: { "openclaw": { "requires": { "config": ["mcp.servers.physical_os"] } } }
---

# Use the PhysicalOS body

Use the body. List what the body can do, pick the right capability, run it, check its status and say what it did. Never hard-code devices: read what is plugged in right now and what each device says it can do.

The `physical_os` server exposes `physical_list`, `physical_execute`, `physical_status` and `physical_when`. OpenClaw prefixes them with `physical_os__`. PhysicalOS validates and executes calls and stores the results. Confirm which devices are available and read the result of each action.

For “when X, do Y”, use `physical_when` with `action: create`, a `when` containing the observation device, capability, arguments and predicate, and a `then` list of speech or device actions. For “tell me if they pick up the bottle”, use the camera's local `vision.detect.v1` with `{"type":"object_disappears","label":"bottle"}` and `[{"say":"They picked up the bottle."}]`. Use local detection for clear YOLO classes such as people, bottles and cups. For phones, objects outside YOLO's vocabulary, or a free-form condition about the scene, use `vision.describe.v1` with `{"type":"yes_no","question":"Is there a phone on the table?","transition":"yes_to_no"}`. Use `no_to_yes` for appearance. This calls MiniCPM-V about every three seconds with a fresh image and confirms a change with two agreeing answers. Use `action: list` to review active rules, and `action: cancel` with a rule ID to cancel one or with no ID to cancel all.

## 1. Discover the body

For every inventory or capability question such as “qué funciones tiene la cámara”, “what can you do?” or “有哪些设备？”, call `physical_list` with `{"online_only": true}` before answering. Describe the current devices and their ready capabilities, including newly connected devices. Focus on the requested device when one is named. For voice, use the operator's language and at most two short sentences with everyday device names and functions. Omit IDs and technical capability names. An inventory question only needs this read, so do not create a mission or invoke a device capability.

Call `physical_list` with `{}` (online devices only) or `{"capability": "<name>"}` to filter by an exact capability name. For each device note `device_id`, `connection_epoch`, `status`, `simulated`, `virtual` and the capabilities with their `health`. Use only capabilities whose health is `ready`. Capabilities marked `declared_by_device: true` carry their own `input_schema` and `output_schema`; build `arguments` from that schema and read `properties.description` when present. `operator-ui` is the browser console, a virtual display for humans, not hardware. Keep simulated devices and their results clearly labelled as SIMULATED when you report them.

Known core capabilities: `vision.capture.v1` (`{}` for a plain photo; for the three-view documentation only, `{"target_view": "front"|"side"|"back", "verify_view": true}` asks the server to check that view's marker), `vision.preview.v1` (opens the camera's live feed in the console for a live view request such as «enséñame la cámara en directo»), `vision.describe.v1` (`{"question": "<the speaker's words>"}`: takes a photo and answers with MiniCPM-V in the question's language; use it for any open question about what the camera sees, such as what do you see, what am I holding, colours, how many people, what a card says; add `"compare_evidence_id"` of the previous photo for "what changed?"), `vision.detect.v1` (only to count or detect objects) and `vision.ocr.v1` (only to read text aloud) (`{"source": "frame"}` or `{"source": "evidence", "evidence_id": "..."}`), `ui.display.v1` (`{"text": "..."}`), `ui.prompt.v1` (`{"prompt": "...", "choices": [{"id": "ok", "label": "OK"}]}`). Arm devices declare `arm.*` capabilities such as `arm.state.v1`, `arm.nudge.v1`, `arm.gripper.v1`, `arm.pose.v1`, `arm.home.v1` and `arm.stop.v1`. Named arm gestures use `arm.gesture.v1` with `{"name": ...}` from its enum (for example `wave`, `point_camera`, `pick_front`, `place_box`); each gesture's description is in the schema and in `properties.gestures`.

## 2. Open or resume a mission

Every action runs inside one mission. Every `physical_execute` call takes flat fields: `action`, a fresh `idempotency_key`, and the fields of that action.

- Choose the mode before creating: `simulation` if the providers you will use report `simulated: true`, otherwise `physical`. A physical mission rejects simulated cameras and arms with `NO_VALID_EVIDENCE`, and a simulation mission rejects a physical arm.
- Create: `{"action": "mission.create", "idempotency_key": "...", "template_id": "document_three_views", "fixture_id": "three_faces_v1", "goal_text": "<the user's goal>", "mode": "<simulation|physical>"}`.
- `mission.create` takes only `action`, `idempotency_key`, `template_id`, `fixture_id`, `goal_text` and `mode`; never add device or capability fields to it.
- If it returns `MISSION_BUSY`, another mission is open and the error carries its `mission_id`. Call `physical_status` with `{"mission_id": "..."}` and continue it. If the mission is `paused`, send `mission.resume`. If its mode does not match the providers and it has no accepted views, tell the user and, with their agreement, close it with `mission.cancel` before creating a new one.
- Record any change of plan with `mission.note` (`mission_id`, `text`), one short sentence.
- For a one-off request (a photo, a scene description, an arm movement) skip `mission.create`: send `capability.invoke` without `mission_id`. It joins the open mission or opens a quick-actions mission that any later `mission.create` replaces. Create a mission yourself for multi-step work such as the three-view documentation.

## 3. Run a capability

1. Send `{"action": "capability.invoke", "idempotency_key": "...", "mission_id": "...", "device_id": "...", "connection_epoch": <from physical_list>, "capability": "...", "arguments": {...}}`.
2. The reply is only `accepted` with an `operation_id`. Poll `physical_status` with `{"operation_id": "...", "wait_ms": 10000}` until the state is `succeeded`, `failed`, `cancelled` or `unknown`.
3. Read the device result in `snapshot.result.result` and its origin in `snapshot.result.simulated`. To see a photo, call `physical_status` with `{"operation_id": "...", "include_images": true}`; it returns a native image block.
4. Report what happened in one or two sentences, quoting the server's result. `unknown` means the outcome is uncertain: say so, observe the state, and never claim it succeeded or did not happen. Do not repeat an uncertain or failed action automatically.

Use a new idempotency key for each deliberate new action; reuse a key only to retry the same request after a transport error. A key reused with other arguments returns `IDEMPOTENCY_CONFLICT`.

## 4. Ask a human

- Guidance (for example, "turn the object"): invoke `ui.prompt.v1` on an online display (`stick-01`, `operator-ui` or another device that lists it) with explicit choices. Then wait with `physical_status` on the mission, using `after_event_id` = the last `next_event_id` and `wait_ms` up to 10000, until an `interaction.responded` event for that interaction arrives. If the prompt becomes obsolete, send `interaction.cancel` with `mission_id`, `interaction_id` and `reason`.
- Approval of the mission result: send `{"action": "mission.request_approval", "idempotency_key": "...", "mission_id": "...", "device_id": "<display>"}`. The server creates the approve/reject choices. Wait for the human's answer. Never approve on the human's behalf and never treat a `ui.prompt.v1` answer as approval.
- Before an action that moves an arm, closes a gripper or writes to a device, describe the exact device, action and expected effect, and ask the human with `ui.prompt.v1` (allow/deny) unless the user has just asked for that exact action. If the answer is deny, expired or missing, do not act.

## 5. React to hardware changes

The body can change while you work. A mission `physical_status` returns global availability events (`device.joined`, `device.offline`, `capability.health_changed`) next to the mission's own events.

- After any of those events, or an error `DEVICE_OFFLINE`, `STALE_SESSION`, `CAPABILITY_UNAVAILABLE` or `DEVICE_BUSY`, call `physical_list` again before acting. A reconnected device keeps its `device_id` but has a new `connection_epoch`; always send the current one.
- If the device you needed disappears, keep the mission and its evidence. Choose another ready device with the same capability, ask the human to reconnect or reposition hardware, or pause with `mission.pause` and a reason that says what is missing and how to continue.
- A new device is new capability: say what it adds and use it if it helps the goal.
- Stop the arm with `arm.stop.v1` (`{}`) as soon as the user says stop, or when something looks unsafe. It works even while the arm is busy.

## Errors

Errors come back with a stable `code`, a message and whether a retry makes sense. On `INVALID_ARGUMENT`, fix the reported field path before retrying. On `MISSION_NOT_ACTIVE`, read the mission state first. On `UNAUTHORIZED`, tell the user the MCP token is missing or wrong; do not guess credentials.
