"""Verification layer: decides from stored evidence whether a capture satisfies a view.

This module is pure Python. It has no OpenCV and no database dependency, so the
rules can run (and re-run) on stored observations. Image decoding and marker
detection live in ``physical_os.vision``; mission state (active, mode, session,
``eligible_for_progress``) is checked by the mission service before it calls
``evaluate_view``.

App templates declare one *condition* per view. A condition has a ``type`` that
selects a verifier from ``VERIFIERS``. The demo app uses ``aruco_marker``; new
apps add verifiers without changing the mission rules (README section 1).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Set
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


class Reason(StrEnum):
    """Stable reason codes exposed as ``validation.reason`` (README 9.4, 11.3)."""

    ACCEPTED = "accepted"
    MARKER_NOT_FOUND = "marker_not_found"
    WRONG_MARKER = "wrong_marker"
    VIEW_ALREADY_ACCEPTED = "view_already_accepted"
    EVIDENCE_ALREADY_USED = "evidence_already_used"
    UNKNOWN_VIEW = "unknown_view"
    UNSUPPORTED_CONDITION = "unsupported_condition"
    INVALID_IMAGE = "invalid_image"
    IMAGE_TOO_LARGE = "image_too_large"
    SIMULATED_NOT_ALLOWED = "simulated_not_allowed"


@dataclass(frozen=True)
class Observation:
    """What the server observed in one image. Produced once, stored with the evidence."""

    detected_markers: tuple[int, ...] = ()
    marker_dictionary: str | None = None
    width: int | None = None
    height: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "detected_markers": list(self.detected_markers),
            "marker_dictionary": self.marker_dictionary,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True)
class Verdict:
    accepted: bool
    reason: Reason
    detected_markers: tuple[int, ...] = ()
    details: Mapping[str, Any] = field(default_factory=dict)

    def to_validation(self) -> dict[str, Any]:
        """Shape stored in ``Evidence.validation`` and returned to devices and MCP."""
        return {
            "accepted": self.accepted,
            "reason": None if self.accepted else self.reason.value,
            "detected_markers": list(self.detected_markers),
            **dict(self.details),
        }


@dataclass(frozen=True)
class Fixture:
    fixture_id: str
    object_id: str
    views: Mapping[str, Mapping[str, Any]]
    marker_size_mm: int | None = None

    def condition(self, view: str) -> Mapping[str, Any] | None:
        return self.views.get(view)

    def marker_dictionaries(self) -> set[str]:
        return {
            c["dictionary"] for c in self.views.values() if c.get("type") == "aruco_marker"
        }


def load_fixture(fixture_id: str, fixtures_dir: Path = FIXTURES_DIR) -> Fixture:
    data = json.loads((fixtures_dir / f"{fixture_id}.json").read_text())
    return parse_fixture(data)


def parse_fixture(data: Mapping[str, Any]) -> Fixture:
    views = data["views"]
    if not views:
        raise ValueError("fixture has no views")
    markers: dict[tuple[str, int], str] = {}
    for view, condition in views.items():
        if "type" not in condition:
            raise ValueError(f"view {view!r} has no condition type")
        if condition["type"] == "aruco_marker":
            if "dictionary" not in condition or "marker_id" not in condition:
                raise ValueError(f"view {view!r}: aruco_marker needs dictionary and marker_id")
            key = (condition["dictionary"], int(condition["marker_id"]))
            if key in markers:
                # One marker for two views would let two photos of one face fill both (7.3).
                raise ValueError(f"views {markers[key]!r} and {view!r} share marker {key[1]}")
            markers[key] = view
    return Fixture(
        fixture_id=data["fixture_id"],
        object_id=data["object_id"],
        views=views,
        marker_size_mm=data.get("marker_size_mm"),
    )


class Verifier(Protocol):
    def verify(self, observation: Observation, condition: Mapping[str, Any]) -> Verdict: ...


class ArucoMarkerVerifier:
    """Accepts when the condition's marker ID is among the detected markers.

    Other detected markers are kept as observations only; they never satisfy
    another view (README 11.3).
    """

    def verify(self, observation: Observation, condition: Mapping[str, Any]) -> Verdict:
        expected = int(condition["marker_id"])
        found = observation.detected_markers
        if (
            observation.marker_dictionary is not None
            and observation.marker_dictionary != condition["dictionary"]
        ):
            return Verdict(False, Reason.UNSUPPORTED_CONDITION, found)
        if expected in found:
            return Verdict(True, Reason.ACCEPTED, found, {"matched_marker": expected})
        reason = Reason.WRONG_MARKER if found else Reason.MARKER_NOT_FOUND
        return Verdict(False, reason, found, {"expected_marker": expected})


VERIFIERS: dict[str, Verifier] = {"aruco_marker": ArucoMarkerVerifier()}


def evaluate_view(
    fixture: Fixture,
    target_view: str,
    observation: Observation,
    sha256: str,
    accepted_views: Mapping[str, str],
    used_hashes: Set[str],
) -> Verdict:
    """Decide if one capture satisfies ``target_view``.

    ``accepted_views`` maps view -> evidence_id already accepted in this mission.
    ``used_hashes`` holds the sha256 of every evidence already assigned to a view.
    The caller checks mission state first (active, mode, eligible_for_progress,
    session) and writes the result in one transaction.
    """
    found = observation.detected_markers
    condition = fixture.condition(target_view)
    if condition is None:
        return Verdict(False, Reason.UNKNOWN_VIEW, found)
    if target_view in accepted_views:
        return Verdict(False, Reason.VIEW_ALREADY_ACCEPTED, found)
    if sha256 in used_hashes:
        return Verdict(False, Reason.EVIDENCE_ALREADY_USED, found)
    verifier = VERIFIERS.get(condition["type"])
    if verifier is None:
        return Verdict(False, Reason.UNSUPPORTED_CONDITION, found)
    return verifier.verify(observation, condition)


def progress(fixture: Fixture, accepted_views: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """Return (accepted, missing) view names in fixture order."""
    accepted = [v for v in fixture.views if v in accepted_views]
    missing = [v for v in fixture.views if v not in accepted_views]
    return accepted, missing
