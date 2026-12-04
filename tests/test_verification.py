import pytest

from physical_os.verification import (
    Observation,
    Reason,
    evaluate_view,
    load_fixture,
    parse_fixture,
    progress,
)

D = "DICT_4X4_50"


@pytest.fixture
def fixture():
    return load_fixture("three_faces_v1")


def obs(*ids):
    return Observation("aruco_marker", {"detected_markers": list(ids), "dictionary": D})


def test_fixture_maps_views_to_markers(fixture):
    assert fixture.object_id == "demo-object-01"
    assert {v: c["marker_id"] for v, c in fixture.views.items()} == {
        "front": 10,
        "side": 11,
        "back": 12,
    }


def test_front_marker_accepts_front(fixture):
    v = evaluate_view(fixture, "front", obs(10), "h1", {}, set())
    assert v.accepted and v.reason is Reason.ACCEPTED
    assert v.to_validation()["reason"] is None


def test_repeated_front_does_not_add_progress(fixture):
    v = evaluate_view(fixture, "front", obs(10), "h2", {"front": "ev1"}, {"h1"})
    assert not v.accepted and v.reason is Reason.VIEW_ALREADY_ACCEPTED


def test_same_evidence_cannot_fill_two_views(fixture):
    v = evaluate_view(fixture, "side", obs(10, 11), "h1", {"front": "ev1"}, {"h1"})
    assert not v.accepted and v.reason is Reason.EVIDENCE_ALREADY_USED


def test_other_markers_do_not_complete_other_views(fixture):
    v = evaluate_view(fixture, "side", obs(10, 11), "h3", {}, set())
    assert v.accepted
    assert v.to_validation()["detected_markers"] == [10, 11]
    accepted, missing = progress(fixture, {"side": "ev3"})
    assert accepted == ["side"] and missing == ["front", "back"]


def test_wrong_marker_is_rejected(fixture):
    v = evaluate_view(fixture, "side", obs(12), "h4", {}, set())
    assert not v.accepted and v.reason is Reason.WRONG_MARKER
    assert v.to_validation() == {
        "accepted": False,
        "reason": "wrong_marker",
        "detected_markers": [12],
        "expected_marker": 11,
    }


def test_no_marker_is_rejected(fixture):
    v = evaluate_view(fixture, "back", obs(), "h5", {}, set())
    assert not v.accepted and v.reason is Reason.MARKER_NOT_FOUND


def test_unknown_view_is_rejected(fixture):
    assert evaluate_view(fixture, "top", obs(10), "h6", {}, set()).reason is Reason.UNKNOWN_VIEW


def test_marker_from_other_dictionary_is_rejected(fixture):
    o = Observation("aruco_marker", {"detected_markers": [10], "dictionary": "DICT_6X6_250"})
    assert evaluate_view(fixture, "front", o, "h7", {}, set()).reason is Reason.UNSUPPORTED_CONDITION


def test_unknown_condition_type_is_rejected():
    f = parse_fixture(
        {"fixture_id": "x", "object_id": "o", "views": {"top": {"type": "weight_grams"}}}
    )
    assert evaluate_view(f, "top", obs(1), "h", {}, set()).reason is Reason.UNSUPPORTED_CONDITION


def test_full_mission_reaches_three_of_three(fixture):
    accepted, used = {}, set()
    for i, (view, marker) in enumerate([("front", 10), ("side", 11), ("back", 12)]):
        v = evaluate_view(fixture, view, obs(marker), f"h{i}", accepted, used)
        assert v.accepted
        accepted[view] = f"ev{i}"
        used.add(f"h{i}")
    assert progress(fixture, accepted) == (["front", "side", "back"], [])


def test_fixture_without_condition_type_fails():
    with pytest.raises(ValueError):
        parse_fixture({"fixture_id": "x", "object_id": "o", "views": {"a": {}}})


def test_fixture_with_shared_marker_fails():
    views = {
        "front": {"type": "aruco_marker", "dictionary": D, "marker_id": 10},
        "back": {"type": "aruco_marker", "dictionary": D, "marker_id": 10},
    }
    with pytest.raises(ValueError, match="share marker 10"):
        parse_fixture({"fixture_id": "x", "object_id": "o", "views": views})


def test_aruco_view_without_marker_id_fails():
    views = {"front": {"type": "aruco_marker", "dictionary": D}}
    with pytest.raises(ValueError, match="marker_id"):
        parse_fixture({"fixture_id": "x", "object_id": "o", "views": views})


def test_observation_from_other_condition_type_is_rejected(fixture):
    o = Observation("qr_code", {"qr_text": "front"})
    assert evaluate_view(fixture, "front", o, "h8", {}, set()).reason is Reason.UNSUPPORTED_CONDITION


def test_new_check_type_plugs_in_without_touching_rules(monkeypatch):
    """A second condition type only needs a verifier registered under its name."""
    from physical_os import verification

    class QrVerifier:
        def verify(self, observation, condition):
            ok = observation.data.get("qr_text") == condition["text"]
            return verification.Verdict(ok, Reason.ACCEPTED if ok else Reason.WRONG_MARKER, dict(observation.data))

    monkeypatch.setitem(verification.VERIFIERS, "qr_code", QrVerifier())
    f = parse_fixture({"fixture_id": "x", "object_id": "o", "views": {"lid": {"type": "qr_code", "text": "LID-7"}}})
    assert evaluate_view(f, "lid", Observation("qr_code", {"qr_text": "LID-7"}), "h", {}, set()).accepted
    assert not evaluate_view(f, "lid", Observation("qr_code", {"qr_text": "BOX"}), "h", {}, set()).accepted
