"""Run the voice bridge next to `physical-os demo`, so the console's Talk box works without a StickS3."""

import asyncio
from pathlib import Path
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


def bridge_command(settings):
    """The same bridge the StickS3 uses, reading the console instead of USB, and how it will decide."""
    command = [sys.executable, "-m", "adapters.voice", "--console", "--token-dir", str(settings.data_dir),
               "--url", f"http://{settings.host}:{settings.port}", "--profile", "simulation"]
    try:
        env = voice_environment(settings)
    except Exception as error:  # noqa: BLE001 - the demo still runs, on the local plan B
        return [*command, "--agent", "offline"], None, f"local plan B only ({error})"
    if not env.get("MODELBEST_API_KEY"):
        return [*command, "--agent", "offline"], env, "local plan B only (MODELBEST_API_KEY missing)"
    # One OpenClaw run per turn: no Gateway to start; without Internet the bridge falls back on its own.
    return [*command, "--openclaw-local", "--fallback", "auto"], env, "OpenClaw · MiniCPM5, local plan B without Internet"


async def run_bridge(settings):
    command, env, mode = bridge_command(settings)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("ab") as log:
        process = await asyncio.create_subprocess_exec(*command, cwd=ROOT, env=env, stdout=log, stderr=log)
        print(f"Console voice: {mode} · log {LOG}", flush=True)
        try:
            code = await process.wait()
            print(f"Console voice bridge stopped (exit {code}); see {LOG}. The rest of the demo keeps running.",
                  flush=True)
            await asyncio.Event().wait()  # returning would end the demo
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    process.kill()
                    await process.wait()
