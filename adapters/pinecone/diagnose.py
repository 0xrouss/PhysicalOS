#!/usr/bin/env python3
"""Inventario USB, diagnóstico MaixPy y copia de un JPEG al Mac."""

import argparse
from io import BytesIO
from os import link
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile

from capture import WIDTH, HEIGHT, check_jpeg
from ssh_target import HERE, add_ssh_options, camera_config, hostname_guard, ssh_command, ssh_target

MIN_MEAN_LUMINANCE = 32


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_ssh_options(parser)
    parser.add_argument("--output", type=Path, default=HERE / "pinecone-diagnostic.jpg")
    parser.add_argument("--replace", action="store_true", help="Sustituye el JPEG previo tras validar la nueva foto")
    args = parser.parse_args()

    try:
        from PIL import Image, ImageStat
    except ImportError:
        parser.exit(1, "Instala Pillow en el Python del Mac antes de ejecutar el diagnóstico.\n")

    try:
        if args.output.exists() and not args.replace:
            raise ValueError("Ya existe el archivo de salida. Usa --replace o indica otro --output.")
        values = camera_config(args)
        argv, python = ssh_target(args, values)
        remote = f"""
set -eu
{hostname_guard(values)}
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
            luminance = ImageStat.Stat(picture.convert("L")).mean[0]
        print(f"Luminancia media: {luminance:.1f}/255 (mínimo {MIN_MEAN_LUMINANCE})", flush=True)
        if luminance < MIN_MEAN_LUMINANCE:
            raise ValueError("Foto demasiado oscura. Apunta la cámara a algo iluminado y repite.")
        with NamedTemporaryFile(dir=args.output.parent, delete=False) as handle:
            staging = Path(handle.name)
            try:
                handle.write(jpeg)
                handle.close()
                if args.replace:
                    staging.replace(args.output)
                else:
                    link(staging, args.output)
            finally:
                staging.unlink(missing_ok=True)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        # CalledProcessError includes the complete command, which is noisy.
        if isinstance(exc, subprocess.CalledProcessError):
            exc = f"SSH/diagnóstico remoto devolvió código {exc.returncode}"
        parser.exit(1, f"{exc}\n")
    print(f"JPEG decodificado con Pillow: {WIDTH}x{HEIGHT}, {len(jpeg)} bytes, {args.output}")


if __name__ == "__main__":
    main()
