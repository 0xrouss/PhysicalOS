"""Keep one OpenClaw ACP connection to the configured Gateway."""

import asyncio
from contextlib import asynccontextmanager, suppress
import json
from pathlib import Path
import sys
from time import monotonic

from .agent import INTERRUPTION, ToolError


class WarmOpenClaw:
    def __init__(self, process):
        self.process = process
        self.request_id = 0

    async def request(self, method, params, update=None, timeout=10):
        self.request_id += 1
        request_id = self.request_id
        await self.send(method, params, id=request_id)
        async with asyncio.timeout(timeout):
            while line := await self.process.stdout.readline():
                packet = json.loads(line)
                if packet.get("id") == request_id and "method" not in packet:
                    if "error" in packet:
                        raise ToolError(f"OpenClaw ACP rejected {method}")
                    return packet["result"]
                if "id" in packet and "method" in packet:
                    # No interactive tool approvals or client-side actions on this bridge.
                    self.process.stdin.write((json.dumps({
                        "jsonrpc": "2.0", "id": packet["id"],
                        "error": {"code": -32601, "message": "Unsupported client request"},
                    }) + "\n").encode())
                    await self.process.stdin.drain()
                if update and packet.get("method") == "session/update":
                    incoming = packet["params"]
                    if incoming["sessionId"] == params["sessionId"]:
                        update(incoming["update"])
        raise ToolError("OpenClaw ACP disconnected")

    async def send(self, method, params, **fields):
        packet = {"jsonrpc": "2.0", "method": method, "params": params, **fields}
        self.process.stdin.write((json.dumps(packet, ensure_ascii=False) + "\n").encode())
        await self.process.stdin.drain()

    async def turn(self, prompt, metrics, on_text=None):
        started = monotonic()
        session = await self.request("session/new", {"cwd": str(Path.cwd()), "mcpServers": []})
        session_id = session["sessionId"]
        metrics["gateway_session_ms"] = round((monotonic() - started) * 1000)
        started = monotonic()
        tools = {}
        completed = set()
        chunks = []

        def update(event):
            elapsed = round((monotonic() - started) * 1000)
            kind = event["sessionUpdate"]
            if kind == "tool_call":
                tools[event["toolCallId"]] = event["title"].split(":", 1)[0]
                metrics.setdefault("model_to_tool_ms", elapsed)
            elif kind == "tool_call_update" and event.get("status") == "completed":
                completed.add(event["toolCallId"])
            elif kind == "agent_message_chunk":
                content = event.get("content", {})
                if content.get("type") == "text":
                    chunks.append(content["text"])
                    metrics.setdefault("model_to_text_ms", elapsed)
                    if on_text:
                        on_text("".join(chunks))

        try:
            result = await self.request("session/prompt", {
                "sessionId": session_id, "prompt": [{"type": "text", "text": prompt}],
            }, update, timeout=48)
            if result.get("stopReason") != "end_turn":
                raise ToolError("OpenClaw did not complete the turn")
            reply = "".join(chunks).strip()
            if reply.startswith(INTERRUPTION):
                # e.g. the model provider is unreachable or the Gateway lacks MODELBEST_API_KEY
                raise ToolError(reply[:300])
            return reply
        except (asyncio.CancelledError, TimeoutError):
            with suppress(OSError):
                await self.send("session/cancel", {"sessionId": session_id})
            raise
        finally:
            metrics["openclaw_ms"] = round((monotonic() - started) * 1000)
            metrics["tool_calls"] = len(tools)
            metrics["tool_names"] = list(tools.values())
            metrics["successful_tool_names"] = [name for call_id, name in tools.items() if call_id in completed]
            with suppress(OSError, TimeoutError, ToolError):
                await self.request("session/close", {"sessionId": session_id}, timeout=3)


@asynccontextmanager
async def connect(enabled, required=True):
    """Yield a warm client; without `required`, yield None when the Gateway cannot be reached."""
    if not enabled:
        yield None
        return
    started = monotonic()
    process = await asyncio.create_subprocess_exec(
        "openclaw", "acp", "--no-prefix-cwd", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        limit=1024 * 1024,
    )
    client = WarmOpenClaw(process)
    try:
        try:
            await client.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, timeout=20)
        except (ToolError, TimeoutError, OSError, ValueError) as error:
            if required:
                raise
            print(f"OpenClaw Gateway unavailable ({type(error).__name__}: {error}); every turn uses the fallback agent",
                  file=sys.stderr, flush=True)
            client = None
        else:
            print(json.dumps({"openclaw_warmup_ms": round((monotonic() - started) * 1000)}), flush=True)
        yield client
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 3)
            except TimeoutError:
                process.kill()
                await process.wait()
