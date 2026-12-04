"""Every real capture in fixtures/samples/manifest.json must give its expected result."""

from pathlib import Path

import pytest

from physical_os.capture_check import check_image, read_manifest
from physical_os.verification import load_fixture

SAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "samples"
MANIFEST = read_manifest(SAMPLES)
ITEMS = sorted(MANIFEST.get("samples", {}).items())


@pytest.mark.skipif(not ITEMS, reason="no real captures in fixtures/samples yet")
@pytest.mark.parametrize("rel,expected", ITEMS)
def test_real_sample(rel, expected):
    fixture = load_fixture(MANIFEST.get("fixture_id", "three_faces_v1"))
    r = check_image(SAMPLES / rel, fixture, expected)
    assert r.status == "OK", f"{rel}: markers={r.detected} reason={r.reason}"
