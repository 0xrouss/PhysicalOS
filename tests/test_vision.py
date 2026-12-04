import cv2
import numpy as np
import pytest
from vision_helpers import blurred, dim, jpeg, noise_jpeg, scene, tilted

from physical_os.markers import marker_image, render_view_image
from physical_os.verification import Reason, load_fixture
from physical_os.vision import (
    MODEL_COPY_MAX_BYTES,
    ImageRejected,
    decode_jpeg,
    detect_markers,
    model_copy,
    verify_capture,
)


@pytest.fixture
def fixture():
    return load_fixture("three_faces_v1")


# --- image checks (README 11.2, 18.1) ---


def test_decode_reports_real_size_and_hash():
    d = decode_jpeg(jpeg(scene(10)))
    assert (d.width, d.height) == (640, 480)
    assert len(d.sha256) == 64


def test_corrupt_jpeg_is_rejected():
    data = jpeg(scene(10))
    with pytest.raises(ImageRejected) as exc:
        decode_jpeg(data[:2] + b"\x00" * 200)
    assert exc.value.reason is Reason.INVALID_IMAGE


def test_non_jpeg_is_rejected():
    with pytest.raises(ImageRejected) as exc:
        decode_jpeg(b"\x89PNG\r\n\x1a\n" + b"\x00" * 100)
    assert exc.value.reason is Reason.INVALID_IMAGE


def test_too_many_bytes_is_rejected_before_decode():
    with pytest.raises(ImageRejected) as exc:
        decode_jpeg(b"\xff\xd8" + b"\x00" * (2 * 1024 * 1024))
    assert exc.value.reason is Reason.IMAGE_TOO_LARGE


def test_too_many_pixels_is_rejected():
    with pytest.raises(ImageRejected) as exc:
        decode_jpeg(jpeg(scene(10, size=(1600, 1200))))
    assert exc.value.reason is Reason.IMAGE_TOO_LARGE


# --- detection on realistic captures ---


@pytest.mark.parametrize(
    "make",
    [
        lambda: scene(11),
        lambda: scene(11, size=(320, 240), px=70),
        lambda: scene(11, px=40),
        lambda: tilted(scene(11)),
        lambda: blurred(scene(11)),
        lambda: dim(scene(11)),
    ],
    ids=["clean", "320x240", "40px", "tilted", "blurred", "dim"],
)
def test_marker_detects_in_hard_captures(make):
    assert detect_markers(decode_jpeg(jpeg(make(), quality=70)).image) == (11,)


def test_noise_has_no_markers():
    assert detect_markers(decode_jpeg(noise_jpeg(quality=60)).image) == ()


def test_side_marker_with_soft_low_contrast_borders(fixture):
    marker = marker_image("DICT_4X4_50", 11, 144)
    image = np.full((480, 640), 190, np.uint8)
    image[60:204, 280:424] = np.where(marker > 0, 190, 142)
    image = cv2.GaussianBlur(image, (0, 0), 7)

    capture = verify_capture(jpeg(image, quality=70), fixture, "side", {}, set())
    assert capture.verdict.accepted
    assert capture.observation.data["detected_markers"] == [11]


# --- end to end: bytes -> verdict ---


def test_front_capture_is_accepted(fixture):
    r = verify_capture(render_view_image(fixture, "front"), fixture, "front", {}, set())
    assert r.verdict.accepted
    assert r.observation.data["detected_markers"] == [10]
    assert (r.width, r.height) == (640, 480)


def test_same_bytes_twice_cannot_fill_a_second_view(fixture):
    data = render_view_image(fixture, "side", extra_views=["front"], marker_px=120)
    first = verify_capture(data, fixture, "side", {}, set())
    assert first.verdict.accepted
    again = verify_capture(data, fixture, "front", {"side": "ev1"}, {first.sha256})
    assert again.verdict.reason is Reason.EVIDENCE_ALREADY_USED


def test_side_capture_showing_front_is_wrong_marker(fixture):
    r = verify_capture(render_view_image(fixture, "front"), fixture, "side", {}, set())
    assert r.verdict.reason is Reason.WRONG_MARKER
    assert r.verdict.to_validation()["detected_markers"] == [10]


def test_corrupt_capture_gives_rejected_verdict_not_exception(fixture):
    r = verify_capture(b"\xff\xd8garbage", fixture, "front", {}, set())
    assert not r.verdict.accepted and r.verdict.reason is Reason.INVALID_IMAGE
    assert r.sha256 is None


def test_same_image_from_two_cameras_gives_same_result(fixture):
    data = render_view_image(fixture, "back")
    a = verify_capture(data, fixture, "back", {}, set())
    b = verify_capture(data, fixture, "back", {}, set())
    assert a == b


# --- model copy (README 9.3) ---


def test_small_image_is_returned_unchanged():
    data = jpeg(scene(10))
    assert model_copy(data) is data


def test_big_image_is_shrunk_under_limit():
    data = noise_jpeg(size=(1280, 960), quality=100)
    assert len(data) > MODEL_COPY_MAX_BYTES
    out = model_copy(data)
    assert len(out) <= MODEL_COPY_MAX_BYTES
    assert decode_jpeg(out).width <= 1280


# --- header check before decode (forged sizes must not allocate) ---


def _forge_size(data, width, height):
    from physical_os.vision import _SOF_MARKERS

    b = bytearray(data)
    i = 2
    while b[i + 1] not in _SOF_MARKERS:
        i += 2 + int.from_bytes(b[i + 2 : i + 4], "big")
    b[i + 5 : i + 7] = height.to_bytes(2, "big")
    b[i + 7 : i + 9] = width.to_bytes(2, "big")
    return bytes(b)


def test_header_size_matches_real_size():
    from physical_os.vision import jpeg_header_size

    assert jpeg_header_size(jpeg(scene(10))) == (640, 480)
    assert jpeg_header_size(jpeg(scene(10, size=(320, 240), px=70))) == (320, 240)


def test_forged_huge_header_is_rejected_without_decoding():
    import time

    data = _forge_size(jpeg(scene(10)), 30000, 30000)
    start = time.perf_counter()
    with pytest.raises(ImageRejected) as exc:
        decode_jpeg(data)
    assert exc.value.reason is Reason.IMAGE_TOO_LARGE
    assert time.perf_counter() - start < 0.1


# --- the condition type picks the observer (README 1: pluggable checks) ---


def test_condition_type_selects_observer_and_verifier(monkeypatch):
    """A new image check = one observer + one verifier under the same type name."""
    from physical_os import verification, vision
    from physical_os.verification import Observation, Verdict, parse_fixture

    class BrightnessObserver:
        def observe(self, image, condition):
            return Observation("brightness", {"mean": float(image.image.mean())}, image.width, image.height)

    class BrightnessVerifier:
        def verify(self, observation, condition):
            ok = observation.data["mean"] >= condition["min_mean"]
            return Verdict(ok, Reason.ACCEPTED if ok else Reason.WRONG_MARKER, dict(observation.data))

    monkeypatch.setitem(vision.OBSERVERS, "brightness", BrightnessObserver())
    monkeypatch.setitem(verification.VERIFIERS, "brightness", BrightnessVerifier())
    f = parse_fixture({"fixture_id": "x", "object_id": "o", "views": {"lit": {"type": "brightness", "min_mean": 100}}})
    assert verify_capture(jpeg(scene(10)), f, "lit", {}, set()).verdict.accepted
    assert not verify_capture(jpeg(dim(scene(10), 0.2)), f, "lit", {}, set()).verdict.accepted


def test_condition_type_without_observer_is_unsupported(monkeypatch):
    from physical_os import verification
    from physical_os.verification import parse_fixture

    monkeypatch.setitem(verification.VERIFIERS, "qr_code", object())
    f = parse_fixture({"fixture_id": "x", "object_id": "o", "views": {"lid": {"type": "qr_code"}}})
    r = verify_capture(jpeg(scene(10)), f, "lid", {}, set())
    assert r.verdict.reason is Reason.UNSUPPORTED_CONDITION
