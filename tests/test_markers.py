import struct

import cv2
import numpy as np
import pytest

from physical_os.markers import (
    aruco_dictionary,
    generate_markers,
    printable_marker,
    render_scene,
    render_view_image,
)
from physical_os.verification import load_fixture

D = "DICT_4X4_50"


@pytest.fixture
def fixture():
    return load_fixture("three_faces_v1")


def detect(img):
    det = cv2.aruco.ArucoDetector(aruco_dictionary(D), cv2.aruco.DetectorParameters())
    _, ids, _ = det.detectMarkers(img)
    return sorted(ids.ravel().tolist()) if ids is not None else []


def test_printable_marker_has_true_size_and_detects():
    tile = printable_marker(D, 11, 80, "side id=11", dpi=300)
    side = round(80 / 25.4 * 300)  # 945 px
    assert tile.shape[1] == side + 2 * round(side * 0.25)
    assert detect(tile) == [11]


def test_generate_markers_writes_views_and_sheet(fixture, tmp_path):
    paths = generate_markers(fixture, tmp_path)
    names = sorted(p.name for p in paths)
    assert names == [
        "three_faces_v1_back_12.png",
        "three_faces_v1_front_10.png",
        "three_faces_v1_sheet_A4_1.png",
        "three_faces_v1_sheet_A4_2.png",
        "three_faces_v1_side_11.png",
    ]
    found = []
    for name in ("three_faces_v1_sheet_A4_1.png", "three_faces_v1_sheet_A4_2.png"):
        sheet = cv2.imread(str(tmp_path / name), cv2.IMREAD_GRAYSCALE)
        assert sheet.shape == (round(297 / 25.4 * 300), round(210 / 25.4 * 300))
        found += detect(sheet)
    assert sorted(found) == [10, 11, 12]


def test_pngs_carry_300_dpi_for_true_size_printing(fixture, tmp_path):
    png = generate_markers(fixture, tmp_path)[0].read_bytes()
    i = png.index(b"pHYs")
    x, y, unit = struct.unpack(">IIB", png[i + 4 : i + 13])
    assert unit == 1 and round(x * 0.0254) == 300 and x == y
    assert cv2.imread(str(tmp_path / "three_faces_v1_front_10.png")) is not None


def test_render_view_image_is_jpeg_with_one_face(fixture):
    jpeg = render_view_image(fixture, "front")
    assert jpeg[:2] == b"\xff\xd8"
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert img.shape == (480, 640, 3)
    assert detect(img) == [10]


def test_render_view_image_with_extra_faces(fixture):
    jpeg = render_view_image(fixture, "side", extra_views=["front"], marker_px=120)
    assert detect(cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)) == [10, 11]


def test_render_scene_rejects_marker_outside_image():
    with pytest.raises(ValueError):
        render_scene([(D, 10, (10, 10), 100)])


def test_unknown_dictionary_fails():
    with pytest.raises(ValueError):
        aruco_dictionary("DICT_NOPE")


def test_overlapping_markers_are_rejected(fixture):
    with pytest.raises(ValueError, match="overlap"):
        render_view_image(fixture, "front", extra_views=["side", "back"])


def test_label_leaves_quiet_zone_white():
    tile = printable_marker(D, 10, 80, "front id=10 80mm", dpi=300)
    side = round(80 / 25.4 * 300)
    margin = round(side * 0.25)
    assert (tile[: side + 2 * margin, :][:, :margin] == 255).all()
    assert (tile[side + margin : side + 2 * margin] == 255).all()
    assert (tile[side + 2 * margin :] < 255).any()
