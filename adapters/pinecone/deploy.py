#!/usr/bin/env python3
"""Copy the adapter and private configuration to PineaCam, then start it over SSH."""

import argparse
from io import BytesIO
import shlex
import subprocess
import sys
import tarfile
from uuid import uuid4

from ssh_target import HERE, add_ssh_options, camera_config, camera_guard, ssh_command, ssh_target

BUSY = 73
# Stops a previous adapter (and the flock/shell wrapping it) that a crashed Mac-side session left running.
STOP_PREVIOUS = """stop_previous() {
    for proc in /proc/[0-9]*; do
        pid=${proc#/proc/}
        [ "$pid" != "$$" ] || continue
        cwd=$(readlink "$proc/cwd" 2>/dev/null) || continue
        case "$cwd" in "$base"/*) ;; *) continue ;; esac
        if tr '\\000' ' ' < "$proc/cmdline" 2>/dev/null | grep -q 'adapter[.]py'; then
            kill "-$1" "$pid" 2>/dev/null || true
        fi
    done
}
if ! flock -n "$base/run.lock" true; then
    printf 'Stopping the previous PineaCam adapter without heartbeat.\\n' >&2
    stop_previous TERM
    flock -w 5 "$base/run.lock" true || stop_previous KILL
fi
"""

DEVICE_VARIABLES = ("PHYSICAL_OS_DEVICE_URL", "PHYSICAL_OS_DEVICE_ID",
                    "PHYSICAL_OS_DEVICE_TOKEN", "PHYSICAL_OS_DEVICE_LABEL", "PINECONE_INFERENCE")


def bundle(values):
    contents = BytesIO()
    with tarfile.open(fileobj=contents, mode="w") as tar:
        for name in ("adapter.py", "capture.py", "config.py", "local_vision.py", "manifest.py", "manifest.json"):
            info = tarfile.TarInfo(name)
            data = (HERE / name).read_bytes()
            info.mode, info.size = 0o600, len(data)
            tar.addfile(info, BytesIO(data))
        config = ""
        for key in DEVICE_VARIABLES:
            if (value := values.get(key)) is not None:
                if "\r" in value or "\n" in value:
                    raise ValueError(f"{key} must fit on one line")
                config += f"{key}={value}\n"
        data = config.encode()
        info = tarfile.TarInfo(".env")
        info.mode, info.size = 0o600, len(data)
        tar.addfile(info, BytesIO(data))
    return contents.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_ssh_options(parser)
    parser.add_argument("--start-host", help="Hostname o IP Wi-Fi para arrancar tras copiar por USB")
    parser.add_argument("--replace", action="store_true",
                        help="Detiene un adaptador previo colgado antes de arrancar el nuevo.")
    args = parser.parse_args()

    try:
        values = camera_config(args)
        if any(not values.get(name) for name in DEVICE_VARIABLES[:3]):
            raise ValueError("Set PHYSICAL_OS_DEVICE_URL, PHYSICAL_OS_DEVICE_ID and PHYSICAL_OS_DEVICE_TOKEN")
        archive = bundle(values)
        argv, python = ssh_target(args, values)
        start_host = args.start_host or values.get("PINECONE_START_HOST")
        start_argv = ssh_target(args, values, start_host=start_host)[0] if start_host else argv
        release = shlex.quote(uuid4().hex)
        base = """set -eu
umask 077
base="$HOME/.local/share/physical-os-pinecone"
"""
        base += camera_guard(values)
        upload = base + f"""
mkdir -p "$base"
staging=$(mktemp -d "$base/.incoming.XXXXXXXX")
trap 'rm -rf "$staging"' 0
tar -xf - -C "$staging"
mv "$staging" "$base"/{release}
"""
        subprocess.run(ssh_command(argv, upload), input=archive, check=True)

        start = base + (STOP_PREVIOUS if args.replace else "") + f"""
cd "$base"/{release}
trap 'rm -rf "$base"/{release}' 0
flock {"-w 5" if args.replace else "-n"} -E {BUSY} "$base/run.lock" {python} -u adapter.py --config .env
"""
        result = subprocess.run(ssh_command(start_argv, start, tty=sys.stdin.isatty()))
        if result.returncode == BUSY:
            # Discovery reads this status to adopt a live adapter instead of retrying forever.
            parser.exit(BUSY, "PineaCam already has a running adapter. Stop that deployment and retry.\n")
        if result.returncode:
            parser.exit(result.returncode, f"Remote adapter exited with status {result.returncode}.\n")
    except KeyboardInterrupt:
        parser.exit(130)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        message = f"SSH upload exited with status {exc.returncode}" if isinstance(
            exc, subprocess.CalledProcessError) else str(exc)
        parser.exit(1, f"{message}\n")


if __name__ == "__main__":
    main()
