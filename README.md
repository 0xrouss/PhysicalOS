<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/svg/physicalos-logo-dark.svg">
    <img src="docs/brand/svg/physicalos-logo-light.svg" alt="PhysicalOS" height="56">
  </picture>
</h1>

PhysicalOS gives OpenClaw a modular physical body over MCP. Plug in a device and it becomes part of the body. Talk to it and it acts.

## What it does

- **Plug and play.** On macOS, discovery identifies paired PineaCam cameras, Seeed reBot Arm B601 hardware, and M5Stack StickS3 units. It deploys their adapters and publishes their available capabilities as they come online.
- **Four MCP tools.** `physical_list` shows devices and capabilities, `physical_execute` starts actions and missions, `physical_status` reports progress, results, and evidence, and `physical_when` runs actions when a device observation meets a condition.
- **Operator console.** See devices arrive and leave, capture photos, watch live preview, inspect actions, and respond to approvals. The arm panel includes a **STOP** control when the arm exposes it.
- **Voice and vision.** Speak through a USB StickS3 or type or record in the console's **Talk to the body** box. The bridge supports English, Spanish, and Chinese and remembers recent turns. PineaCam captures photos, streams a preview, detects objects, and reads text with OCR. MiniCPM-V answers questions about what the camera sees.
- **Missions and new devices.** The three-view mission validates distinct views, stores evidence, and asks for human approval. The `learn-unknown-device` skill uses a discovery report and the device's documentation to prepare and test an adapter, with approval before tests that change the device.

## Set it up with your AI agent

Paste this into Claude Code, Codex, Cursor, or OpenClaw.

```text
Set up PhysicalOS from https://github.com/0xrouss/PhysicalOS. Use the existing checkout if I have one. Read docs/AGENT_SETUP.md and follow it in order. Start with simulation on a free loopback port, verify /healthz and one authenticated physical_list call, and leave the demo running. Give me the console URL and tell me how to sign in locally. If I choose ModelBest, ask me to enter my own key in the gitignored .env and never print it or any token. Connect OpenClaw, voice, or real devices only if I ask. Leave any existing services running.
```

<a id="desarrollo-sin-hardware"></a>

## Quickstart in simulation

Use macOS or Linux with Git and [uv](https://docs.astral.sh/uv/getting-started/installation/). PhysicalOS uses Python 3.12, which `uv sync` can download. The simulator and direct console controls work without hardware, OpenClaw, or an API key.

```sh
git clone https://github.com/0xrouss/PhysicalOS.git
cd PhysicalOS
uv sync
uv run physical-os demo --port 8010
```

The demo opens the console already signed in. If it doesn't open, go to [http://127.0.0.1:8010/](http://127.0.0.1:8010/) and paste the contents of the `operator-token` file whose path the demo prints. The separate `mcp-token` file is for MCP clients. These files and the demo data are temporary. Keep the demo terminal open. `uv run physical-os demo` uses port 8000 by default. Choose another free port if needed and use it in the console and MCP URLs below.

1. Under **Body**, choose **Capture photo** on **PineaCam 01** and click **Run**. The simulated photo appears in **Result**, and the capture appears in **Actions**.
2. In the demo terminal, type `plug pinecone-02`. Watch the second camera appear, then type `unplug pinecone-01` and watch the first go offline. Type `status` for the simulator's inventory.
3. In **Voice**, type `What devices are connected?` or `Take a photo` in **Talk to the body**. The demo starts the bridge automatically and can handle these commands with its built-in offline mode. Use `quit` in the demo terminal or Ctrl+C to stop.

For an optional simulated arm, run `uv run python -m adapters.seeed_arm.sdk_setup` before starting the demo. The pinned Seeed SDK uses a separate Python 3.11 environment. The demo reports whether `rebot-arm-01` started. [Simulator guide](adapters/sim/README.md)

## How it fits together

```mermaid
flowchart LR
    OpenClaw <-->|MCP| Server[PhysicalOS server]
    Server <--> Adapters <--> Devices
    Discovery[macOS discovery] -->|Starts| Adapters
    Console[Operator console] <--> Server
    Bridge[Voice bridge] <--> OpenClaw
    Bridge <-->|Console voice queue| Server
    Stick[StickS3 microphone and speaker] <-->|USB serial| Bridge
```

<a id="163-configuración-openclaw"></a>

## Connect OpenClaw

Use Node.js 24.16 or newer in the 24.x series, or Node.js 26.1 or newer. The version used here is OpenClaw `2026.12.2`.

```sh
npm i -g openclaw@2026.12.2
openclaw --version
```

### Set the MCP credentials

In a second terminal at the repo root, paste the directory printed after `Voice --token-dir:` when prompted. Keep these variables in the environment that starts OpenClaw and its Gateway. Export the new token after each simulator restart.

```sh
printf 'Demo token directory: '
IFS= read -r PHYSICAL_OS_DEMO_DIR
export PHYSICAL_OS_MCP_URL=http://127.0.0.1:8010/mcp
export PHYSICAL_OS_MCP_TOKEN="$(cat "$PHYSICAL_OS_DEMO_DIR/mcp-token")"
```

### Use an existing OpenClaw profile

Merge this entry into your active `openclaw.json`. Use a model with tool calling. An OpenAI-compatible provider or an existing OpenClaw fallback model works with the same MCP entry.

```json
{
  "mcp": {
    "servers": {
      "physical_os": {
        "url": "${PHYSICAL_OS_MCP_URL}",
        "transport": "streamable-http",
        "headers": { "Authorization": "Bearer ${PHYSICAL_OS_MCP_TOKEN}" },
        "toolFilter": {
          "include": ["physical_list", "physical_execute", "physical_status", "physical_when"]
        }
      }
    }
  }
}
```

Check the connection with the MCP probe.

```sh
openclaw mcp doctor physical_os --probe
```

Expect `physical_os: ok`. Restart a running Gateway with these variables, then ask OpenClaw `What physical devices are connected?` or `Take a photo with pinecone-01.` If OpenClaw filters allowed tools, allow `physical_os__*`. [OpenClaw MCP setup](https://docs.openclaw.ai/tools/mcp)

### Use MiniCPM5 via ModelBest

Run `uv run physical-os init` from the repo root if you haven't initialized it yet. Add `MODELBEST_API_KEY` with your own key in the gitignored `.env` in a local editor. The bundled skills profile sets MiniCPM5 as the text model and includes MiniCPM-V as an image-capable option. Use a fresh state directory to try it with the simulation credentials exported above.

```sh
export OPENCLAW_STATE_DIR="$(mktemp -d)"
export OPENCLAW_WORKSPACE_DIR="$OPENCLAW_STATE_DIR/workspace"
export OPENCLAW_CONFIG_PATH="$OPENCLAW_STATE_DIR/openclaw.json"
export PHYSICAL_OS_OPENCLAW_COMPAT_PLUGIN="$PWD/skills/openclaw-modelbest-compat"
cp skills/openclaw.modelbest.json "$OPENCLAW_CONFIG_PATH"
uv run --env-file .env openclaw skills install ./skills/physical-os
uv run --env-file .env openclaw skills install ./skills/learn-unknown-device
uv run --env-file .env openclaw mcp doctor physical_os --probe
uv run --env-file .env openclaw agent --local --agent main -m '/physical-os What devices are connected?'
```

The PhysicalOS server also reads the key from `.env` for `vision.describe.v1` via MiniCPM-V. Restart the demo after adding it. Without a reachable vision model, the description falls back to local detection when available.

### Run the voice bridge

In simulation, `physical-os demo` starts the console bridge. With OpenClaw and the ModelBest key configured, it starts a separate Gateway on a free port. For spoken input on macOS, install `ffmpeg` and `whisper.cpp` and put the multilingual `ggml-small.bin` model in `~/.cache/whisper/`. The bridge uses the Mac's `say` voices for playback. Typed console input works without Whisper. [Voice setup and audio troubleshooting](adapters/voice/README.md)

For a physical server on port 8000, use a fresh OpenClaw profile. In two new terminals at the repo root, set the same state directory and use a free Gateway port. If the directory below already holds a profile you want to keep, choose a new directory in both terminals. `PHYSICAL_OS_MCP_TOKEN` and the operator token come from the physical server's `.env` via `uv run --env-file`.

```sh
export OPENCLAW_STATE_DIR="$HOME/.cache/physicalos-voice"
export OPENCLAW_CONFIG_PATH="$OPENCLAW_STATE_DIR/openclaw.json"
export OPENCLAW_GATEWAY_PORT=18893
export PHYSICAL_OS_OPENCLAW_PROMPT_PLUGIN="$PWD/adapters/voice/openclaw-voice-prompt"
export PHYSICAL_OS_MCP_URL=http://127.0.0.1:8000/mcp
mkdir -p "$OPENCLAW_STATE_DIR"
```

In the first terminal, copy the voice-specific ModelBest profile. Generate a private Gateway credential and load it from the file before starting the Gateway.

```sh
cp adapters/voice/openclaw.modelbest.json "$OPENCLAW_CONFIG_PATH"
(umask 077; uv run python -c 'import secrets; print(secrets.token_urlsafe(32))' > "$OPENCLAW_STATE_DIR/gateway-token")
export OPENCLAW_GATEWAY_TOKEN="$(cat "$OPENCLAW_STATE_DIR/gateway-token")"
uv run --env-file .env openclaw gateway run --allow-unconfigured --bind loopback --port "$OPENCLAW_GATEWAY_PORT"
```

In the second terminal, export the same Gateway credential and start the bridge in one of the two modes below.

```sh
export OPENCLAW_GATEWAY_TOKEN="$(cat "$OPENCLAW_STATE_DIR/gateway-token")"
```

For the browser Talk box, use console mode.

```sh
uv run --env-file .env python -m adapters.voice --profile physical --openclaw-warm --console
```

For a StickS3, follow the [USB voice setup](#sticks3) first, then select its USB serial port at the prompt. USB mode also serves the Talk box.

```sh
printf 'StickS3 USB serial path: '
IFS= read -r STICK_PORT
uv run --env-file .env --with pyserial python -m adapters.voice --profile physical --openclaw-warm --usb "$STICK_PORT"
```

Verify by typing `What devices are connected?` in the Talk box. The reply appears in the Voice feed. Ctrl+C stops each process you started. See the [voice adapter guide](adapters/voice/README.md#plan-b-sin-modelo) for the bridge's local fallback and OpenAI-compatible fallback settings.

## Real hardware

USB discovery and the managed service run on macOS. Start with one device. Pair it once, then discovery handles detection, adapter startup, registration, and capability checks on subsequent connections. The console shows each stage. Devices go offline when their heartbeats stop.

### Start the physical server and discovery

1. Run `uv run physical-os init`. In the generated `data/devices.json`, use one identity per device with its own private token, `simulated: false`, `virtual: false`, and the capabilities from its manifest. The default file includes `pinecone-01` and `stick-01`. For extra IDs, add entries with tokens generated by a cryptographically secure random generator. Keep this file local.
2. If `discovery/.env` does not exist, run `install -m 600 discovery/.env.example discovery/.env`. To get an unknown USB serial or port location before starting the service, plug in the device and run `uv run --with mpremote==1.27.0 python -m discovery --observe`. Read its report in `discovery/.state/unknown/` and stop the observer with Ctrl+C. In `discovery/.env`, list only your paired IDs in `DISCOVERY_DEVICE_IDS` and set the per-device pairing values below. Copy each device token from `data/devices.json` into that ID's `DISCOVERY_DEVICE_*_TOKEN` setting using a local editor. [Discovery configuration](discovery/README.md)
3. From your macOS user session, with port 8000 free, install the LaunchAgent, verify its status, and check HTTP health. Open [http://127.0.0.1:8000/](http://127.0.0.1:8000/) and sign in with the operator token from `uv run physical-os token` in your private terminal.

```sh
uv run python -m discovery.service install
uv run python -m discovery.service status
curl -fsS http://127.0.0.1:8000/healthz
```

The service label is `org.physicalos.discovery`. Logs are in `~/Library/Logs/PhysicalOS/stdout.log` and `~/Library/Logs/PhysicalOS/stderr.log`. `uv run python -m discovery.service uninstall` stops the service you installed and preserves its data and logs. To connect an existing OpenClaw profile, use `http://127.0.0.1:8000/mcp` and load `PHYSICAL_OS_MCP_TOKEN` from the physical server's `.env` into the Gateway environment.

### PineaCam

Connect a data-capable USB-C cable. macOS should show a USB network interface in **System Settings → Network**. Pair the camera by its Linux `eth0` MAC in `DISCOVERY_DEVICE_PINECONE_01_ETH0_MAC` for the default ID. Set up SSH access and verify the camera's host key for the probe address or alias and for `physical-os-pinecone-01`. Discovery deploys the adapter over SSH, registers it over the USB network, and checks a JPEG. Verify **Capture photo** in the console. If the network interface fails to return after reconnecting, power cycle the camera with the data cable attached. [PineaCam guide](adapters/pinecone/README.md) · [Discovery pairing and Wi-Fi](discovery/README.md#pineacam)

### Seeed reBot Arm B601-DM

Secure the arm on its passive support, clear its travel area, and keep the 24 V power cutoff within reach. Connect the XCAN-USB bridge to the Mac. Pair the follower by its USB location from the discovery report. On Apple Silicon, install the PCBUSB driver and follow the adapter guide to approve read-only bus access. Start with `arm.state.v1` and verify the joint readings in the console. Enable motion only after following the guide's local calibration and approval steps. The optional leader and wrist camera have separate pairings. [reBot setup, pairing, and supervised motion](adapters/seeed_arm/README.md#integración-por-discovery)

### StickS3

Use a StickS3 with UIFlow2/MicroPython and a USB data cable. Choose one mode for that unit.

- **Display and approval buttons.** Pair the USB serial number in `DISCOVERY_DEVICE_STICK_01_USB_SERIAL`. Set the 2.4 GHz Wi-Fi details and the Mac's reachable LAN IPv4 address in `discovery/.env`. Discovery deploys over USB serial and the Stick registers over Wi-Fi. Verify the device is online and try a display or approval action. If registration fails, check that the network allows the Stick to reach the Mac. [StickS3 discovery](discovery/README.md#sticks3)
- **USB voice.** Leave this Stick out of `DISCOVERY_DEVICE_IDS` so discovery and the bridge don't compete for the serial port. Find the unit under `/dev/cu.usbmodem*` and copy `physicalos_voice.py` to `/flash/physicalos_voice.py` on the Stick as described in the voice guide. Start the USB bridge above, hold button A, and say `What devices are connected?` Check for the reply on the Stick and in the console. Approve actions in the console in this mode. [StickS3 voice setup](adapters/voice/README.md#prueba-con-el-sticks3)

## Skills

| Skill | Use it for |
| --- | --- |
| [`physical-os`](skills/physical-os/SKILL.md) | Inventory, capability selection, mission actions, result verification, and recovery when hardware disconnects. Invoke it with `/physical-os` and a request. |
| [`learn-unknown-device`](skills/learn-unknown-device/SKILL.md) | Give it a JSON report from `discovery/.state/unknown/` to identify hardware, prepare a manifest and adapter, and test it. Invoke it explicitly with `/learn-unknown-device` followed by the report path. |

The [skills guide](skills/README.md) covers installation, tool permissions, and the ModelBest profiles. The [unknown-device guide](skills/learn-unknown-device/README.md) includes a simulated serial device.

## Repository layout and tests

| Path | Contents |
| --- | --- |
| [`src/physical_os/`](src/physical_os/) | MCP and HTTP server, registry, operations, missions, and console |
| [`discovery/`](discovery/) | macOS service, hardware manifests, and adapter deployment |
| [`adapters/`](adapters/) | Device adapters, simulator, and voice bridge |
| [`firmware/m5_stick_s3/`](firmware/m5_stick_s3/) | StickS3 display, buttons, and voice scripts |
| [`skills/`](skills/) | OpenClaw skills and model profiles |
| [`fixtures/`](fixtures/) and [`tests/`](tests/) | Demo inputs and automated tests |

```sh
uv run pytest
```

<details>
<summary>MCP and device API examples</summary>

<!-- tests/test_wire_contracts.py uses the original section markers below to find these examples. -->
<!-- ## 9. Contrato MCP -->

These `physical_list` arguments return online cameras.

```json
{"capability": "vision.capture.v1", "online_only": true}
```

<a id="92-physical_execute"></a>

Call `physical_execute` with this payload to start the three-view mission. Use a fresh idempotency key for a new request.

```json
{
  "action": "mission.create",
  "idempotency_key": "three-view-mission-example",
  "template_id": "document_three_views",
  "fixture_id": "three_faces_v1",
  "goal_text": "Document all three views for review.",
  "mode": "simulation"
}
```

Call `physical_execute` again to capture the front view. Use the mission ID from the previous result and the connection epoch from `physical_list` in place of the example values.

```json
{
  "action": "capability.invoke",
  "idempotency_key": "front-photo-example",
  "mission_id": "<mission ID from mission.create>",
  "device_id": "pinecone-01",
  "connection_epoch": 1,
  "capability": "vision.capture.v1",
  "arguments": {"target_view": "front", "verify_view": true}
}
```

Call `physical_status` with the returned operation ID and a wait of up to 10 seconds.

```json
{"operation_id": "<operation ID from capability.invoke>", "wait_ms": 10000, "include_images": true}
```

The adapter registers with `POST /v1/devices/register`. Its boot ID is unique to the running adapter. The server returns a connection epoch and timing intervals. The device uses that epoch for subsequent requests.

```json
{
  "schema_version": 1,
  "device_id": "pinecone-01",
  "boot_id": "00000000-0000-4000-8000-000000000000",
  "label": "PineaCam",
  "adapter_kind": "pinecone",
  "capabilities": [{"name": "vision.capture.v1", "health": "ready"}]
}
```

```json
{
  "schema_version": 1,
  "device_id": "pinecone-01",
  "boot_id": "00000000-0000-4000-8000-000000000000",
  "connection_epoch": 1,
  "heartbeat_interval_ms": 2000,
  "poll_interval_ms": 500,
  "offline_after_ms": 8000,
  "registry_revision": 1,
  "simulated": false,
  "virtual": false
}
```

A poll response carrying a capture command includes both the operation identity and the connection epoch.

```json
{
  "command": {
    "schema_version": 1,
    "operation_id": "<operation ID>",
    "mission_id": "<mission ID>",
    "device_id": "pinecone-01",
    "boot_id": "00000000-0000-4000-8000-000000000000",
    "connection_epoch": 1,
    "capability": "vision.capture.v1",
    "arguments": {"target_view": "front", "verify_view": true},
    "execution_timeout_ms": 20000
  }
}
```

A capture upload carries image metadata alongside the JPEG.

```json
{
  "schema_version": 1,
  "boot_id": "00000000-0000-4000-8000-000000000000",
  "connection_epoch": 1,
  "frame_seq": 1,
  "captured_at_device": null,
  "width": 640,
  "height": 480,
  "mime_type": "image/jpeg"
}
```

<!-- ### 11.2 -->

</details>

## Credits

Built at **Claw Hack Shenzhen 2026** by [@isromerooo](https://x.com/isromerooo), [@0xRouss](https://x.com/0xRouss), [@marcjaner_](https://x.com/marcjaner_), and [@marcosrincon_](https://x.com/marcosrincon_).

Thanks to OpenClaw, ModelBest and OpenBMB MiniCPM, PineaCam, Seeed reBot Arm, and M5Stack for the tools, models, and hardware used in the project.
