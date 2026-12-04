#!/usr/bin/env python3
"""Inventario USB, diagnóstico MaixPy y copia de un JPEG al Mac."""

import argparse
from io import BytesIO
from pathlib import Path
import subprocess
import sys

from capture import WIDTH, HEIGHT, check_jpeg
from ssh_target import HERE, add_ssh_options, ssh_command, ssh_target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_ssh_options(parser)
    parser.add_argument("--output", type=Path, default=HERE / "pinecone-diagnostic.jpg")
    args = parser.parse_args()

    try:
        from PIL import Image
    except ImportError:
        parser.exit(1, "Instala Pillow en el Python del Mac antes de ejecutar el diagnóstico.\n")

    try:
        argv, python = ssh_target(args)
        remote = f"""
set -eu
umask 077
staging=$(mktemp -d)
trap 'rm -rf "$staging"' 0
cat > "$staging/capture.py"
timeout 20s {python} "$staging/capture.py" --diagnose "$staging/frame.jpg" >&2
cat "$staging/frame.jpg"
"""
        completed = subprocess.run(ssh_command(argv, remote),
                                   input=(HERE / "capture.py").read_bytes(),
                                   stdout=subprocess.PIPE, check=True)
        jpeg = completed.stdout
        check_jpeg(jpeg)
        with Image.open(BytesIO(jpeg)) as picture:
            if picture.format != "JPEG" or picture.size != (WIDTH, HEIGHT):
                raise ValueError("El JPEG recibido tiene formato o dimensiones incorrectas.")
            picture.load()
        with args.output.open("xb") as handle:
            handle.write(jpeg)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        # CalledProcessError includes the complete command, which is noisy.
        if isinstance(exc, subprocess.CalledProcessError):
            exc = f"SSH/diagnóstico remoto devolvió código {exc.returncode}"
        parser.exit(1, f"{exc}\n")
    print(f"JPEG decodificado con Pillow: {WIDTH}x{HEIGHT}, {len(jpeg)} bytes, {args.output}")


if __name__ == "__main__":
    main()
