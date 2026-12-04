"""Every real capture in fixtures/samples/manifest.json must give its expected result."""

from pathlib import Path

import pytest

from physical_os.capture_check import check_image, load_manifest
from physical_os.verification import load_fixture

SAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "samples"
MANIFEST = load_manifest(SAMPLES)


@pytest.mark.skipif(not MANIFEST, reason="no real captures in fixtures/samples yet")
@pytest.mark.parametrize("rel,expected", sorted(MANIFEST.items()))
def test_real_sample(rel, expected):
    r = check_image(SAMPLES / rel, load_fixture("three_faces_v1"), expected)
    assert r.status == "OK", f"{rel}: markers={r.detected} reason={r.reason}"
