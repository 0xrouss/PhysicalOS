from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_home_capture_rejects_a_moving_axis_and_pairs_the_saved_pose(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.seeed_arm import pose

    axes = {axis: 0.02 * axis for axis in range(1, 8)}
    motors = {axis: SimpleNamespace(damiao_get_param_f32=lambda *_, value=value: value + 0.005)
              for axis, value in axes.items()}

    @contextmanager
    def open_joints():
        yield motors

    def feedback(motors):
        return {axis: SimpleNamespace(pos=value, status_code=0, vel=0.0) for axis, value in axes.items()}

    monkeypatch.setattr(pose, "read_feedback", feedback)
    monkeypatch.setattr(pose, "sleep", lambda _: None)
    readings = pose.capture(open_joints)
    destination = tmp_path / "home.json"
    pose.write_home(destination, "rebot-01", "02110000", readings)
    assert pose.load_home(destination, "rebot-01", "02110000") == readings
    assert destination.stat().st_mode & 0o077 == 0
    with pytest.raises(ValueError, match="paired reBot follower"):
        pose.load_home(destination, "rebot-01", "02120000")

    def move_during_capture(_):
        axes[3] += 0.02

    monkeypatch.setattr(pose, "sleep", move_during_capture)
    with pytest.raises(OSError, match="moved between encoder readings"):
        pose.capture(open_joints)
