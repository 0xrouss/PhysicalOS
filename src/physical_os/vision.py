"""Image checks, observers and the image entry point (README 11.2 steps 2, 3, 6 and 11.3).

``verify_capture`` is the one call for image evidence:

    decode_jpeg  ->  OBSERVERS[condition.type].observe  ->  evaluate_view
    (same for all     (plug-in: what the image shows)      (general rules, then
     image checks)                                           VERIFIERS[condition.type])

The fixture's condition type picks the observer here and the verifier in
``physical_os.verification``. A new image check registers one of each under the
same name. The device API calls this off the async loop (CPU work). Nothing here
reads device identity or mission state: the same bytes give the same result
from any camera.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Set
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Protocol

import cv2
import numpy as np

from physical_os.markers import aruco_dictionary, encode_jpeg
from physical_os.verification import Fixture, Observation, Reason, Verdict, evaluate_view

MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_WIDTH, MAX_HEIGHT = 1280, 960
MODEL_COPY_MAX_BYTES = 512 * 1024
JPEG_SOI = b"\xff\xd8"


class ImageRejected(ValueError):
    def __init__(self, reason: Reason, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class DecodedImage:
    image: np.ndarray
    width: int
    height: int
    sha256: str


_SOF_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
_STANDALONE_MARKERS = {0x01, *range(0xD0, 0xD8)}


def jpeg_header_size(data: bytes) -> tuple[int, int]:
    """(width, height) from the JPEG frame header, without decoding pixels."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            break
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker in _STANDALONE_MARKERS:
            i += 2
            continue
        if marker == 0xDA:  # start of scan before any frame header
            break
        length = int.from_bytes(data[i + 2 : i + 4], "big")
        if marker in _SOF_MARKERS and i + 9 <= len(data):
            height = int.from_bytes(data[i + 5 : i + 7], "big")
            width = int.from_bytes(data[i + 7 : i + 9], "big")
            return width, height
        i += 2 + length
    raise ImageRejected(Reason.INVALID_IMAGE, "JPEG has no frame header")


def decode_jpeg(
    data: bytes,
    max_bytes: int = MAX_IMAGE_BYTES,
    max_size: tuple[int, int] = (MAX_WIDTH, MAX_HEIGHT),
) -> DecodedImage:
    """Decode a JPEG and check its real size. Raises ``ImageRejected``.

    The header size is checked before decoding, so a forged header cannot make
    OpenCV allocate a huge buffer. The decoded size is checked again after.
    """
    if len(data) > max_bytes:
        raise ImageRejected(Reason.IMAGE_TOO_LARGE, f"{len(data)} bytes > {max_bytes}")
    if not data.startswith(JPEG_SOI):
        raise ImageRejected(Reason.INVALID_IMAGE, "not a JPEG")
    hw, hh = jpeg_header_size(data)
    if hw > max_size[0] or hh > max_size[1]:
        raise ImageRejected(Reason.IMAGE_TOO_LARGE, f"header {hw}x{hh} > {max_size[0]}x{max_size[1]}")
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ImageRejected(Reason.INVALID_IMAGE, "JPEG does not decode")
    height, width = image.shape[:2]
    if width > max_size[0] or height > max_size[1]:
        raise ImageRejected(
            Reason.IMAGE_TOO_LARGE, f"{width}x{height} > {max_size[0]}x{max_size[1]}"
        )
    return DecodedImage(image, width, height, hashlib.sha256(data).hexdigest())


@lru_cache(maxsize=8)
def marker_detector(dictionary: str) -> cv2.aruco.ArucoDetector:
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    # Include a wider threshold window for soft marker borders on displays.
    params.adaptiveThreshWinSizeMax = 33
    return cv2.aruco.ArucoDetector(aruco_dictionary(dictionary), params)


def detect_markers(image: np.ndarray, dictionary: str = "DICT_4X4_50") -> tuple[int, ...]:
    """Sorted unique marker IDs found in a BGR or grayscale image."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    _, ids, _ = marker_detector(dictionary).detectMarkers(gray)
    return tuple(sorted({int(i) for i in ids.ravel()})) if ids is not None else ()


class Observer(Protocol):
    """Extracts what one image shows for one condition type."""

    def observe(self, image: DecodedImage, condition: Mapping[str, Any]) -> Observation: ...


class ArucoMarkerObserver:
    def observe(self, image: DecodedImage, condition: Mapping[str, Any]) -> Observation:
        dictionary = condition["dictionary"]
        found = detect_markers(image.image, dictionary)
        return Observation(
            "aruco_marker", {"detected_markers": list(found), "dictionary": dictionary}, image.width, image.height
        )


OBSERVERS: dict[str, Observer] = {"aruco_marker": ArucoMarkerObserver()}


@dataclass(frozen=True)
class CaptureResult:
    verdict: Verdict
    observation: Observation | None
    sha256: str | None
    width: int | None
    height: int | None


def verify_capture(
    data: bytes,
    fixture: Fixture,
    target_view: str,
    accepted_views: Mapping[str, str],
    used_hashes: Set[str],
) -> CaptureResult:
    """Steps 2, 3 and 6 of the pipeline plus the 11.3 rule, in one call.

    An invalid image gives a rejected verdict, not an exception, so the caller
    can store the failed capture and its reason.
    """
    try:
        decoded = decode_jpeg(data)
    except ImageRejected as exc:
        return CaptureResult(Verdict(False, exc.reason, details={"error": str(exc)}), None, None, None, None)
    condition = fixture.condition(target_view)
    if condition is None:
        observation = Observation(None, {}, decoded.width, decoded.height)  # evaluate_view: unknown_view
    elif (observer := OBSERVERS.get(condition["type"])) is None:
        verdict = Verdict(False, Reason.UNSUPPORTED_CONDITION, details={"condition_type": condition["type"]})
        return CaptureResult(verdict, None, decoded.sha256, decoded.width, decoded.height)
    else:
        observation = observer.observe(decoded, condition)
    verdict = evaluate_view(fixture, target_view, observation, decoded.sha256, accepted_views, used_hashes)
    return CaptureResult(verdict, observation, decoded.sha256, decoded.width, decoded.height)


def model_copy(data: bytes, max_bytes: int = MODEL_COPY_MAX_BYTES) -> bytes:
    """JPEG copy under ``max_bytes`` for the MCP image block (README 9.3, 11.2)."""
    if len(data) <= max_bytes:
        return data
    image = decode_jpeg(data, max_bytes=len(data), max_size=(10**5, 10**5)).image
    for quality in (85, 70, 55):
        out = encode_jpeg(image, quality)
        if len(out) <= max_bytes:
            return out
    while True:
        image = cv2.resize(image, None, fx=0.75, fy=0.75, interpolation=cv2.INTER_AREA)
        out = encode_jpeg(image, 70)
        if len(out) <= max_bytes or min(image.shape[:2]) < 64:
            return out
