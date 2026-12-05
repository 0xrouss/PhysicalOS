"""Run the voice bridge next to `physical-os demo`, so the console's Talk box works without a StickS3."""

import asyncio
import atexit
from contextlib import suppress
import os
from pathlib import Path
import signal
import shutil
import socket
import sys


ROOT = Path(__file__).resolve().parents[2]
VOICE_CONFIG = ROOT / "adapters" / "voice" / "openclaw.modelbest.json"
LOG = ROOT / "discovery" / ".state" / "console-voice.log"


def voice_environment(settings):
    """OpenClaw with MiniCPM5 on ModelBest, pointed at this server's MCP. Raises when OpenClaw is missing."""
    from discovery.learn import environment, openclaw_binary

    env = environment()
    binary = Path(openclaw_binary(env))
    state = Path.home() / ".cache" / "physicalos-openclaw-voice-demo"
    state.mkdir(parents=True, exist_ok=True)
    return {**env, "PATH": f"{binary.parent}:{env.get('PATH', '')}", "OPENCLAW_CONFIG_PATH": str(VOICE_CONFIG),
            "OPENCLAW_STATE_DIR": str(state),
            "PHYSICAL_OS_OPENCLAW_PROMPT_PLUGIN": str(ROOT / "adapters" / "voice" / "openclaw-voice-prompt"),
            "PHYSICAL_OS_MCP_URL": f"http://{settings.host}:{settings.port}/mcp",
            "PHYSICAL_OS_MCP_TOKEN": settings.mcp_token, "PYTHONUNBUFFERED": "1"}


CHILDREN = set()


@atexit.register
def _stop_children():
    """SIGTERM can interrupt the async cleanup (uvicorn re-raises it); never leave a Gateway or bridge behind."""
    for pid in CHILDREN:
        try:
            os.killpg(pid, signal.SIGTERM)  # each child leads its own group: OpenClaw spawns node workers
        except (ProcessLookupError, PermissionError):
            pass


GATEWAY_STATE = Path.home() / ".cache" / "physicalos-openclaw-console-gateway"
GATEWAY_LOG = ROOT / "discovery" / ".state" / "console-gateway.log"


def bridge_command(settings, gateway_env=None):
    """The same bridge the StickS3 uses, reading the console instead of USB, and how it will decide."""
    command = [sys.executable, "-m", "adapters.voice", "--console", "--token-dir", str(settings.data_dir),
               "--url", f"http://{settings.host}:{settings.port}", "--profile", "simulation"]
    if gateway_env is not None:
        # Warm Gateway, as with the StickS3: one ACP connection, no OpenClaw start-up per turn.
        return ([*command, "--openclaw-warm", "--fallback", "auto"], gateway_env,
                "OpenClaw Gateway · MiniCPM5, local plan B without Internet")
    try:
        env = voice_environment(settings)
    except Exception as error:  # noqa: BLE001 - the demo still runs, on the local plan B
        return [*command, "--agent", "offline"], None, f"local plan B only ({error})"
    if not env.get("MODELBEST_API_KEY"):
        return [*command, "--agent", "offline"], env, "local plan B only (MODELBEST_API_KEY missing)"
    # No Gateway: one OpenClaw run per turn (slower); without Internet the bridge falls back on its own.
    return [*command, "--openclaw-local", "--fallback", "auto"], env, "OpenClaw per turn · MiniCPM5, local plan B without Internet"


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def listening(port):
    try:
        _, writer = await asyncio.open_connection("127.0.0.1", port)
    except OSError:
        return False
    writer.close()
    return True


async def start_gateway(settings, log, timeout=40):
    """Start an OpenClaw Gateway for this demo's MCP token, or return (None, None) to use OpenClaw per turn.

    A Gateway started before the demo knows an older MCP token (it changes on every `physical-os demo`), so the
    demo runs its own, on a free port and with its own state directory.
    """
    try:
        env = voice_environment(settings)
    except Exception:  # noqa: BLE001 - bridge_command reports why
        return None, None
    if not env.get("MODELBEST_API_KEY"):
        return None, None
    GATEWAY_STATE.mkdir(parents=True, exist_ok=True)
    config = GATEWAY_STATE / "openclaw.json"
    shutil.copyfile(VOICE_CONFIG, config)  # a copy, so OpenClaw keeps its maintenance files in the state dir
    port = free_port()
    env = {**env, "OPENCLAW_STATE_DIR": str(GATEWAY_STATE), "OPENCLAW_CONFIG_PATH": str(config),
           "OPENCLAW_GATEWAY_PORT": str(port)}
    process = await asyncio.create_subprocess_exec(
        shutil.which("openclaw", path=env["PATH"]) or "openclaw", "gateway", "run", "--allow-unconfigured", "--bind", "loopback", "--port", str(port),
        cwd=ROOT, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    CHILDREN.add(process.pid)
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline and process.returncode is None:
        if await listening(port):
            return process, env
        await asyncio.sleep(0.25)
    await stop(process)
    return None, None


async def stop(process):
    if process is None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)  # the whole group: the bridge's `openclaw acp`, the Gateway's workers
    except (ProcessLookupError, PermissionError):
        pass
    if process.returncode is None:
        try:
            await asyncio.wait_for(process.wait(), 5)
        except TimeoutError:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
    CHILDREN.discard(process.pid)


async def run_bridge(settings, gateway=True):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("ab") as log, GATEWAY_LOG.open("ab") as gateway_log:
        server, gateway_env = (None, None)
        process = None
        try:
            if gateway:
                print("Console voice: starting the OpenClaw Gateway…", flush=True)
                server, gateway_env = await start_gateway(settings, gateway_log)
                if server is None:
                    print(f"Console voice: no Gateway (see {GATEWAY_LOG}); using OpenClaw per turn", flush=True)
            command, env, mode = bridge_command(settings, gateway_env)
            process = await asyncio.create_subprocess_exec(*command, cwd=ROOT, env=env, stdout=log, stderr=log,
                                                           start_new_session=True)
            CHILDREN.add(process.pid)
            print(f"Console voice: {mode} · log {LOG}", flush=True)
            code = await process.wait()
            print(f"Console voice bridge stopped (exit {code}); see {LOG}. The rest of the demo keeps running.",
                  flush=True)
            await asyncio.Event().wait()  # returning would end the demo
        finally:
            await stop(process)
            await stop(server)
