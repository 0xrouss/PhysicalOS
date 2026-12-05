# Set up PhysicalOS with a coding agent

Run these steps in order. Keep any existing PhysicalOS, discovery, OpenClaw, and voice processes running. Use a separate loopback port and report the actual port in your final message. Keep credentials out of chat, command output, and Git.

## 1. Find the checkout and check prerequisites

Use an existing PhysicalOS checkout if one is available. Otherwise clone it and enter the directory.

```sh
git clone https://github.com/0xrouss/PhysicalOS.git
cd PhysicalOS
```

Read any local `AGENTS.md` and confirm that `pyproject.toml` and `uv.lock` exist. Use macOS or Linux with Git, uv, and Python 3.12. Install `curl` for the health check if it is missing. uv can install Python 3.12 as part of dependency setup. For optional OpenClaw integration, check Node.js and npm. OpenClaw `2026.12.2` requires Node.js 24.16 or newer in the 24.x series, or 26.1 or newer. [uv installation instructions](https://docs.astral.sh/uv/getting-started/installation/)

**Verify.** `git --version`, `uv --version`, and `curl --version` succeed. For the OpenClaw path, `node --version` and `npm --version` also succeed and Node meets the version requirement.

## 2. Install dependencies

```sh
uv sync
uv run python --version
```

If the user requested OpenClaw and the pinned version is absent, install it as shown in the [README](../README.md#connect-openclaw). If a different version is already installed, use a separate npm prefix and add its `bin` directory to the new process's `PATH`.

**Verify.** `uv sync` succeeds, Python reports `3.12.x`, and `uv run physical-os --help` lists `demo`. When installing OpenClaw, verify that `openclaw --version` reports `2026.12.2` in the environment that will run it.

## 3. Initialize local configuration

```sh
uv run physical-os init
git check-ignore .env
```

Preserve the existing `.env` and local credentials. For simulation, proceed without a provider key. If the user chooses ModelBest, ask them to enter their own `MODELBEST_API_KEY` directly in `.env` using a local editor. Continue after they confirm they have saved it. Never invent a key, ask for it in chat, or print a value from `.env`. Keep the file private.

**Verify.** Initialization confirms local credentials are ready and `git check-ignore .env` returns `.env`. For ModelBest, use the user's confirmation that the key was saved.

## 4. Start the simulation

Use a persistent interactive terminal so the user can enter simulator commands and stop it later. Check that port 8010 is free on loopback, or choose another free port. Use that port for every verification step. The `--no-console-voice` flag is useful when verifying the simulator in isolation or when a separate demo voice bridge is already running.

```sh
uv run physical-os demo --port 8010 --no-browser --no-console-voice
```

**Verify.** The terminal prints `SIMULATED MCP`, the console URL, and the temporary token directory after `Voice --token-dir:`. Use the demo's temporary `operator-token` for console sign-in and its `mcp-token` for MCP. Keep the terminal running.

## 5. Verify HTTP and MCP

Run these commands from the repo root in a second terminal. Enter the demo's token directory at the prompt. If the port changed, set `PHYSICAL_OS_DEMO_URL` to the corresponding loopback URL before running the checks.

```sh
export PHYSICAL_OS_DEMO_URL=http://127.0.0.1:8010
curl -fsS "$PHYSICAL_OS_DEMO_URL/healthz"
printf 'Demo token directory: '
IFS= read -r PHYSICAL_OS_DEMO_DIR
```

Use the installed Python MCP client to initialize a session and make one authenticated `physical_list` call. It reads the token privately and prints only simulated device IDs.

```sh
uv run python - "$PHYSICAL_OS_DEMO_DIR" "$PHYSICAL_OS_DEMO_URL" <<'PY'
import asyncio
from pathlib import Path
import sys

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def verify():
    token_dir, url = sys.argv[1:]
    token = (Path(token_dir) / "mcp-token").read_text().strip()
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        asyncio.timeout(15),
        httpx2.AsyncClient(headers=headers, trust_env=False) as http,
        streamable_http_client(f"{url}/mcp", http_client=http) as streams,
        ClientSession(*streams) as session,
    ):
        await session.initialize()
        result = await session.call_tool("physical_list", {"online_only": True})
    if result.is_error or not result.structured_content:
        raise SystemExit("physical_list failed")
    devices = result.structured_content["devices"]
    simulated = {device["device_id"] for device in devices if device["simulated"]}
    if not {"pinecone-01", "stick-01"} <= simulated:
        raise SystemExit("Expected simulated camera and StickS3 are not ready")
    print("physical_list OK:", ", ".join(sorted(simulated)))


asyncio.run(verify())
PY
```

**Verify.** The health response contains `"ok":true` and the MCP check reports at least `pinecone-01` and `stick-01`. Give the user the console URL and the path of the local `operator-token` file so they can sign in themselves. In the original terminal, `quit` stops the simulation when they are finished.

## 6. Optional integrations

Do each integration only if the user requests it. Keep the working simulation available while preparing the optional setup.

- **OpenClaw.** Follow [Connect OpenClaw](../README.md#connect-openclaw) with the current demo URL and MCP token. Preserve existing profiles and services. To test MiniCPM5, use the isolated state directory from the README and the key the user supplied. **Verify.** `openclaw mcp doctor physical_os --probe` reports `physical_os: ok`, and asking OpenClaw for the connected devices returns the simulated inventory.
- **Voice.** If the simulator was started without voice, restart only that demo with `--no-browser` and without `--no-console-voice`. Its temporary credentials will change. For hardware, follow [Run the voice bridge](../README.md#run-the-voice-bridge) on macOS. **Verify.** Type `What devices are connected?` in **Talk to the body** and check the reply in **Voice**. For a USB StickS3, check that a spoken request also produces a reply.
- **Real devices.** Follow [Real hardware](../README.md#real-hardware) on macOS. Use the operator's actual inventory and local pairing values. Have the operator handle USB pairing and physical safety approvals. **Verify.** The console shows the paired device online, and `physical_list` shows `simulated: false` with the expected ready capability. Use a camera capture or a read-only state check for initial verification.
