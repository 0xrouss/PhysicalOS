"""Check real camera captures against a fixture, before and during the demo.

Usage:
  python -m physical_os.capture_check photo.jpg --view side
  python -m physical_os.capture_check fixtures/samples --annotate data/annotated

For each image it prints the size of the smallest marker, the markers found
and the verdict. ``--annotate`` writes a copy with the detected markers
outlined, which shows whether a miss comes from light, angle or marker size.
A directory with ``manifest.json`` takes the expected result from it.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import cv2

from physical_os.verification import Fixture, Reason, load_fixture
from physical_os.vision import ImageRejected, decode_jpeg, marker_detector, verify_capture

NO_MARKER = "none"  # manifest value: the image must show no fixture marker


@dataclass(frozen=True)
class SampleResult:
    path: Path
    expected: str | None  # a view, NO_MARKER, or None when unknown
    detected: tuple[int, ...]
    reason: Reason | None
    smallest_marker_px: float | None

    @property
    def status(self) -> str:
        if self.reason in (Reason.INVALID_IMAGE, Reason.IMAGE_TOO_LARGE):
            return "BAD"
        if self.expected is None:
            return "INFO"
        if self.expected == NO_MARKER:
            return "OK" if not self.detected else "BAD"
        return "OK" if self.reason is Reason.ACCEPTED else "BAD"


def read_manifest(directory: Path) -> dict:
    """``manifest.json``: {"fixture_id": "...", "samples": {"<rel path>": "<view>" | "none"}}."""
    path = directory / "manifest.json"
    return json.loads(path.read_text()) if path.exists() else {}


def load_manifest(directory: Path) -> dict[str, str]:
    return read_manifest(directory).get("samples", {})


def check_image(
    path: Path,
    fixture: Fixture,
    expected: str | None,
    annotate_dir: Path | None = None,
    annotate_name: str | Path | None = None,
) -> SampleResult:
    """``annotate_name`` keeps the sample's relative path, so per-device copies do not collide."""
    data = path.read_bytes()
    try:
        decoded = decode_jpeg(data)
    except ImageRejected as exc:
        return SampleResult(path, expected, (), exc.reason, None)
    (dictionary,) = fixture.marker_dictionaries()
    gray = cv2.cvtColor(decoded.image, cv2.COLOR_BGR2GRAY)
    corners, ids, _ = marker_detector(dictionary).detectMarkers(gray)
    detected = tuple(sorted({int(i) for i in ids.ravel()})) if ids is not None else ()
    sides = [float(cv2.arcLength(c, True) / 4) for c in corners]
    reason = None
    if expected not in (None, NO_MARKER):
        reason = verify_capture(data, fixture, expected, {}, set()).verdict.reason
    if annotate_dir is not None:
        out_path = annotate_dir / (annotate_name or path.name)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out = decoded.image.copy()
        if ids is not None:
            cv2.aruco.drawDetectedMarkers(out, corners, ids)
        cv2.imwrite(str(out_path), out)
    return SampleResult(path, expected, detected, reason, min(sides) if sides else None)


def collect(target: Path, view: str | None = None) -> list[tuple[Path, str | None, Path]]:
    """(path, expected, path relative to target) for every image to check."""
    if target.is_file():
        return [(target, view, Path(target.name))]
    manifest = load_manifest(target)
    if manifest:
        return [(target / rel, expected, Path(rel)) for rel, expected in manifest.items()]
    return [(p, None, p.relative_to(target)) for p in sorted(target.rglob("*.jp*g"))]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check real captures against a fixture.")
    parser.add_argument("target", type=Path, help="a JPEG or a directory of JPEGs")
    parser.add_argument("--view", help="expected view for a single image (front, side, back)")
    parser.add_argument("--fixture", help="default: the manifest's fixture_id, else three_faces_v1")
    parser.add_argument("--annotate", type=Path, help="write outlined copies here")
    args = parser.parse_args(argv)
    manifest_fixture = read_manifest(args.target).get("fixture_id") if args.target.is_dir() else None
    fixture = load_fixture(args.fixture or manifest_fixture or "three_faces_v1")
    bad = 0
    for path, expected, rel in collect(args.target, args.view):
        r = check_image(path, fixture, expected, args.annotate, rel)
        size = f"{r.smallest_marker_px:.0f}px" if r.smallest_marker_px else "-"
        bad += r.status == "BAD"
        print(
            f"{r.status:4} {path}  expected={expected or '-'}  markers={list(r.detected)}"
            f"  smallest={size}  reason={r.reason or '-'}"
        )
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
