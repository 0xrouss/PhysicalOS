"""Marker images for a fixture: printable PNGs and synthetic camera scenes.

``generate_markers`` writes one PNG per view at true print size plus one A4
sheet with all of them. ``render_view_image`` draws a JPEG that looks like a
camera capture of one face; tests and the simulation profile use it, so there
is one source of fixture images (README 16.2).

Usage: ``python -m physical_os.markers --fixture three_faces_v1 --out data/markers``
"""

from __future__ import annotations

import argparse
import struct
import zlib
from collections.abc import Iterable, Sequence
from pathlib import Path

import cv2
import numpy as np

from physical_os.verification import Fixture, load_fixture

MM_PER_INCH = 25.4
A4_MM = (210, 297)
QUIET_ZONE = 0.25  # white margin on each side, as a fraction of the marker size
LABEL_MM = 10


def aruco_dictionary(name: str) -> cv2.aruco.Dictionary:
    try:
        return cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, name))
    except AttributeError as exc:
        raise ValueError(f"unknown ArUco dictionary {name!r}") from exc


def marker_image(dictionary: str, marker_id: int, px: int) -> np.ndarray:
    """Black-and-white marker of ``px`` × ``px`` pixels, no margin."""
    return cv2.aruco.generateImageMarker(aruco_dictionary(dictionary), marker_id, px)


def _mm_to_px(mm: float, dpi: int) -> int:
    return round(mm / MM_PER_INCH * dpi)


def printable_marker(
    dictionary: str, marker_id: int, size_mm: float, label: str, dpi: int = 300
) -> np.ndarray:
    """Marker at true size with a white quiet zone and a text label below."""
    side = _mm_to_px(size_mm, dpi)
    margin = round(side * QUIET_ZONE)
    label_h = _mm_to_px(LABEL_MM, dpi)
    canvas = np.full((side + 2 * margin + label_h, side + 2 * margin), 255, np.uint8)
    canvas[margin : margin + side, margin : margin + side] = marker_image(dictionary, marker_id, side)
    # The label sits in its own band below the quiet zone, so the margin stays white.
    scale = label_h / 60
    (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, scale, 2)
    if tw > canvas.shape[1] - 2 * margin:
        scale *= (canvas.shape[1] - 2 * margin) / tw
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, scale, 2)
    org = ((canvas.shape[1] - tw) // 2, side + 2 * margin + (label_h + th) // 2)
    cv2.putText(canvas, label, org, cv2.FONT_HERSHEY_SIMPLEX, scale, 0, max(1, round(scale * 2)), cv2.LINE_AA)
    return canvas


def generate_markers(fixture: Fixture, out_dir: Path, dpi: int = 300) -> list[Path]:
    """Write one PNG per aruco view and an A4 sheet. Returns the written paths."""
    size_mm = fixture.marker_size_mm or 80
    out_dir.mkdir(parents=True, exist_ok=True)
    tiles: list[np.ndarray] = []
    paths: list[Path] = []
    for view, cond in fixture.views.items():
        if cond["type"] != "aruco_marker":
            continue
        label = f"{fixture.fixture_id} {view} id={cond['marker_id']} {size_mm}mm"
        tile = printable_marker(cond["dictionary"], int(cond["marker_id"]), size_mm, label, dpi)
        path = out_dir / f"{fixture.fixture_id}_{view}_{cond['marker_id']}.png"
        _write_png(path, tile, dpi)
        tiles.append(tile)
        paths.append(path)
    for i, page in enumerate(_a4_pages(tiles, dpi), start=1):
        sheet = out_dir / f"{fixture.fixture_id}_sheet_A4_{i}.png"
        _write_png(sheet, page, dpi)
        paths.append(sheet)
    return paths


def _a4_pages(tiles: Sequence[np.ndarray], dpi: int) -> list[np.ndarray]:
    """Lay tiles out row by row on as many A4 pages as needed."""
    w, h = (_mm_to_px(mm, dpi) for mm in A4_MM)
    gap = _mm_to_px(8, dpi)
    pages: list[np.ndarray] = []
    page, x, y, row_h = None, gap, gap, 0
    for tile in tiles:
        th, tw = tile.shape
        if tw > w - 2 * gap or th > h - 2 * gap:
            raise ValueError("marker does not fit on an A4 page; reduce marker_size_mm")
        if x + tw > w - gap:
            x, y, row_h = gap, y + row_h + gap, 0
        if page is None or y + th > h - gap:
            page = np.full((h, w), 255, np.uint8)
            pages.append(page)
            x, y, row_h = gap, gap, 0
        page[y : y + th, x : x + tw] = tile
        x, row_h = x + tw + gap, max(row_h, th)
    return pages


def _write_png(path: Path, img: np.ndarray, dpi: int) -> None:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError(f"PNG encode failed for {path}")
    path.write_bytes(_with_dpi(buf.tobytes(), dpi))


def _with_dpi(png: bytes, dpi: int) -> bytes:
    """Insert a pHYs chunk after IHDR so 'actual size' printing keeps true millimetres."""
    ppm = round(dpi / 0.0254)
    data = b"pHYs" + struct.pack(">IIB", ppm, ppm, 1)
    chunk = struct.pack(">I", 9) + data + struct.pack(">I", zlib.crc32(data))
    ihdr_end = 8 + 4 + 4 + 13 + 4  # signature + IHDR length, type, data, crc
    return png[:ihdr_end] + chunk + png[ihdr_end:]


def render_scene(
    markers: Iterable[tuple[str, int, tuple[int, int], int]],
    size: tuple[int, int] = (640, 480),
    background: int = 150,
) -> np.ndarray:
    """BGR image with markers drawn as (dictionary, id, (cx, cy), px) on white cards."""
    w, h = size
    img = np.full((h, w, 3), background, np.uint8)
    placed: list[tuple[int, int, int, int]] = []
    for dictionary, marker_id, (cx, cy), px in markers:
        margin = max(2, round(px * QUIET_ZONE))
        card = np.full((px + 2 * margin, px + 2 * margin), 255, np.uint8)
        card[margin : margin + px, margin : margin + px] = marker_image(dictionary, marker_id, px)
        x0, y0 = cx - card.shape[1] // 2, cy - card.shape[0] // 2
        x1, y1 = x0 + card.shape[1], y0 + card.shape[0]
        if x0 < 0 or y0 < 0 or x1 > w or y1 > h:
            raise ValueError("marker does not fit in the image")
        if any(x0 < bx1 and bx0 < x1 and y0 < by1 and by0 < y1 for bx0, by0, bx1, by1 in placed):
            raise ValueError("markers overlap; use a smaller marker_px or fewer views")
        placed.append((x0, y0, x1, y1))
        img[y0:y1, x0:x1] = card[:, :, None]
    return img


def render_view_image(
    fixture: Fixture,
    view: str,
    size: tuple[int, int] = (640, 480),
    marker_px: int | None = None,
    extra_views: Sequence[str] = (),
    quality: int = 90,
) -> bytes:
    """JPEG of the face for ``view``, optionally with other faces visible at the sides."""
    w, h = size
    px = marker_px or min(w, h) // 3
    views = [view, *extra_views]
    step = w // (len(views) + 1)
    scene = []
    for i, v in enumerate(views):
        cond = fixture.views[v]
        scene.append((cond["dictionary"], int(cond["marker_id"]), (step * (i + 1), h // 2), px))
    return encode_jpeg(render_scene(scene, size), quality)


def encode_jpeg(img: np.ndarray, quality: int = 90) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError("JPEG encode failed")
    return buf.tobytes()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate printable ArUco markers for a fixture.")
    parser.add_argument("--fixture", default="three_faces_v1")
    parser.add_argument("--out", type=Path, default=Path("data/markers"))
    parser.add_argument("--dpi", type=int, default=300)
    args = parser.parse_args(argv)
    for path in generate_markers(load_fixture(args.fixture), args.out, args.dpi):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
