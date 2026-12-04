#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ ! -f config.json ]; then
    printf '%s\n' 'Copy config.example.json to config.json and fill in local values.' >&2
    exit 1
fi
mock_port=$(python3 -c 'import json, sys; from urllib.parse import urlsplit; u=urlsplit(json.load(open("config.json"))["device_url"]); sys.exit("Set the HTTP device_url") if u.scheme != "http" or not u.hostname else print(u.port or 80)')
python3 -u dev/mock_server.py --host 0.0.0.0 --port "$mock_port" &
mock_pid=$!
trap 'kill "$mock_pid" 2>/dev/null || true' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
sleep 1
kill -0 "$mock_pid" 2>/dev/null || exit 1
dev/deploy.sh "$@"
