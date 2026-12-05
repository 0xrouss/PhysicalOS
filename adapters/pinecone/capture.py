"""One fresh JPEG from MaixPy, isolated from the adapter's network loop."""

import glob
import os
from pathlib import Path
import re
import sys
from time import sleep

WIDTH, HEIGHT = 640, 480
MAX_JPEG_BYTES = 2 * 1024 * 1024


def check_jpeg(jpeg):
    if not (4 < len(jpeg) <= MAX_JPEG_BYTES
            and jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9")):
        raise ValueError("Missing, malformed or oversized JPEG")


def capture(output):
    from maix import camera, image

    # Open only after the command so a buffered frame from an earlier command
    # cannot be returned. The process exits after closing this one camera.
    cam = camera.Camera(WIDTH, HEIGHT)
    try:
        sleep(1)
        for _ in range(15):
            if cam.read(block_ms=3000) is None:
                raise RuntimeError("MaixPy did not return a warmup frame")
        frame = cam.read(block_ms=3000)
        if frame is None or (frame.width(), frame.height()) != (WIDTH, HEIGHT):
            raise RuntimeError("MaixPy did not return a 640x480 frame")
        jpeg = bytes(frame.to_jpeg(90).to_bytes())
    finally:
        cam.close()

    check_jpeg(jpeg)
    output.write_bytes(jpeg)
    decoded = image.load(str(output))
    if decoded is None or (decoded.width(), decoded.height()) != (WIDTH, HEIGHT):
        raise RuntimeError("MaixPy could not decode the generated 640x480 JPEG")


def stream(fps):
    """Live view: length-prefixed JPEG frames on stdout until the adapter closes the pipe."""
    from maix import camera
    from time import monotonic

    out = sys.stdout.buffer
    cam = camera.Camera(WIDTH, HEIGHT)
    try:
        for _ in range(5):
            cam.read(block_ms=3000)
        period = 1 / fps
        while True:
            started = monotonic()
            frame = cam.read(block_ms=3000)
            if frame is None:
                raise RuntimeError("MaixPy stopped returning frames")
            jpeg = bytes(frame.to_jpeg(80).to_bytes())
            try:
                out.write(len(jpeg).to_bytes(4, "big") + jpeg)
                out.flush()
            except BrokenPipeError:
                return
            sleep(max(0.0, period - (monotonic() - started)))
    finally:
        cam.close()


def diagnose():
    from importlib.metadata import PackageNotFoundError, version

    print("Kernel:", " ".join(os.uname()), flush=True)
    eth_mac = Path("/sys/class/net/eth0/address")
    if eth_mac.is_file():
        print("MAC eth0:", eth_mac.read_text().strip(), flush=True)
    os_release = Path("/etc/os-release")
    if os_release.is_file():
        for line in os_release.read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                print(line, flush=True)
    try:
        print("MaixPy package:", version("MaixPy"), flush=True)
    except PackageNotFoundError:
        pass

    from maix import sys as maix_sys

    for label, name in (("Maix OS", "os_version"), ("MaixPy", "maixpy_version")):
        version_api = getattr(maix_sys, name, None)
        value = version_api() if version_api else None
        print(f"{label}: {value or 'unknown'}", flush=True)
    video = re.compile(r"/dev/(?:video|v4l-subdev|media)[0-9]+")
    # AX device handles are diagnostic hints: audio and display also use them.
    ax = re.compile(r"/dev/ax[^/]*")
    owners = set()
    hints = set()
    restricted = False
    for fd_dir in glob.glob("/proc/[0-9]*/fd"):
        pid = fd_dir.split("/")[2]
        if int(pid) == os.getpid():
            continue
        try:
            entries = os.listdir(fd_dir)
        except PermissionError:
            restricted = True
            continue
        except FileNotFoundError:
            continue
        for fd in entries:
            try:
                target = os.readlink(f"{fd_dir}/{fd}")
            except PermissionError:
                restricted = True
                continue
            except FileNotFoundError:
                continue
            if video.fullmatch(target) or ax.fullmatch(target):
                try:
                    name = (Path("/proc") / pid / "comm").read_text().strip()
                except OSError:
                    name = "?"
                entry = (pid, name, target)
                (owners if video.fullmatch(target) else hints).add(entry)
    for pid, name, target in sorted(owners | hints):
        kind = "Video handle" if (pid, name, target) in owners else "AX handle"
        print(f"{kind}: PID {pid} ({name}) -> {target}", flush=True)
    if restricted:
        print("Some process handles were inaccessible.", flush=True)
    if owners:
        raise RuntimeError("Video device in use. Close the owning camera app normally and retry.")
    print("No open V4L2 video handles detected. Testing MaixPy camera access.", flush=True)


if __name__ == "__main__":
    try:
        if sys.argv[1] == "--stream":
            stream(float(sys.argv[2]))
            sys.exit(0)
        if sys.argv[1] == "--diagnose":
            diagnose()
        capture(Path(sys.argv[-1]))
    except Exception as exc:
        sys.exit(f"Camera probe failed: {exc}")
