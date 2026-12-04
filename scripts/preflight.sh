#!/bin/sh
# Pre-demo check (about a minute at most): server, console, MCP, devices, discovery,
# OpenClaw, ModelBest, plan B, audio and the StickS3 voice script. Read-only.
# Export the OPENCLAW_* and PHYSICAL_OS_MCP_* variables from DEMO.md first to include OpenClaw.
cd "$(dirname "$0")/.." || exit 1
exec uv run --locked physical-os preflight "$@"
