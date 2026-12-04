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

        start = base + f"""
cd "$base"/{release}
trap 'rm -rf "$base"/{release}' 0
flock -n -E 73 "$base/run.lock" {python} -u adapter.py --config .env
"""
        result = subprocess.run(ssh_command(start_argv, start, tty=sys.stdin.isatty()))
        if result.returncode == 73:
            parser.exit(1, "PineaCam already has a running adapter. Stop that deployment and retry.\n")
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
