import asyncio
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace

from jsonschema import Draft202012Validator
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = {"home", "wave", "point_camera", "look_down", "pick_front", "place_box", "nod", "shake", "stretch"}


@pytest.fixture
def gestures(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from adapters.seeed_arm import gestures

    return gestures


def sdk_paths():
    sdk, python = os.environ.get("REBOT_SDK_ROOT"), os.environ.get("REBOT_SDK_PYTHON")
    if not (sdk and python):
        pytest.skip("Set REBOT_SDK_ROOT and REBOT_SDK_PYTHON to run the official DM model")
    return sdk, python


def test_library_declares_the_demo_gestures(gestures):
    library = gestures.load_library()
    assert REQUIRED <= set(library)
    for name, gesture in library.items():
        frames = gesture["keyframes"]
        assert frames[0]["pose"] == frames[-1]["pose"] == "home", name
        assert gesture["description"] and gesture.get("phrases", {}).get("es"), name
        assert gesture.get("check", {}).get("min_table_clearance_mm", 0) >= 10, f"{name} lacks a URDF check"
    for name, schema in gestures.schemas(library).items():
        Draft202012Validator.check_schema(schema)
    gesture_schema = gestures.schemas(library)[gestures.GESTURE]
    assert set(gesture_schema["properties"]["name"]["enum"]) == set(library)
    assert Draft202012Validator(gesture_schema).is_valid({"name": "wave", "speed_scale": 0.3})
    assert not Draft202012Validator(gesture_schema).is_valid({"name": "dance"})


@pytest.mark.parametrize("speed_scale", [1.0, 0.3])
def test_every_gesture_is_smooth_bounded_and_returns_home(gestures, speed_scale):
    library = gestures.load_library()
    home = np.asarray(library.settings["home_rad"])
    limit = gestures.MAX_SPEED_RAD_S * speed_scale
    for name, gesture in library.items():
        path = gestures.trajectory(gesture, home, home, speed_scale=speed_scale, settings=library.settings)
        assert np.all(path.joints >= gestures.ENVELOPE[:, 0] - 1e-6) and np.all(path.joints <= gestures.ENVELOPE[:, 1] + 1e-6)
        assert path.peak_speed <= limit * 1.001, name
        # Consecutive setpoints never jump more than the speed limit allows in one control tick.
        steps = np.abs(np.diff(np.vstack((home, path.joints)), axis=0)).max()
        assert steps <= limit * gestures.TICK * 1.01, name
        assert np.allclose(path.joints[-1], home, atol=1e-9), name
        assert np.allclose(path.velocities[-1], 0, atol=1e-9), name
        if speed_scale == 1.0:
            ceiling = 7.5 if name == "pick_and_place" else 5.0
            assert path.duration <= ceiling, (name, path.duration)
        assert path.gripper == gestures.uses_gripper(gesture)
        if path.gripper:
            assert np.all((0 <= path.opening) & (path.opening <= 1))


def test_parameters_hold_and_entry_from_any_posture(gestures):
    library = gestures.load_library()
    home = np.asarray(library.settings["home_rad"])
    point = library["point_camera"]
    straight = gestures.trajectory(point, home, home, azimuth_deg=0)
    left = gestures.trajectory(point, home, home, azimuth_deg=90)
    default = gestures.trajectory(point, home, home, settings=library.settings)
    assert left.joints[:, 0].max() == pytest.approx(np.radians(90), abs=1e-6)
    assert straight.joints[:, 0].max() == pytest.approx(max(0.0, home[0]), abs=1e-6)
    assert default.joints[:, 0].max() == pytest.approx(np.radians(library.settings["camera_azimuth_deg"]), abs=1e-6)
    with pytest.raises(ValueError, match="azimuth_deg"):
        gestures.trajectory(point, home, home, azimuth_deg=170)
    with pytest.raises(ValueError, match="direction"):
        gestures.trajectory(library["wave"], home, home, azimuth_deg=10)
    held = gestures.trajectory(library["look_down"], home, home, hold_s=2)
    assert held.duration == pytest.approx(gestures.trajectory(library["look_down"], home, home).duration + 2, abs=0.05)
    with pytest.raises(ValueError, match="speed_scale"):
        gestures.trajectory(library["wave"], home, home, speed_scale=1.5)
    raised = np.array([0.4, -1.2, -1.4, 0.3, 0.2, 0.1])
    entry = gestures.trajectory(library["nod"], raised, home)
    assert entry.entry_s >= gestures.ENTRY_MIN_S and entry.stages[0] == ("rest", pytest.approx(entry.entry_s))
    assert np.abs(entry.joints[0] - raised).max() <= gestures.MAX_SPEED_RAD_S * gestures.TICK * 1.01


def test_recording_becomes_a_replayable_gesture(gestures, tmp_path):
    library = gestures.load_library()
    home = np.asarray(library.settings["home_rad"])
    t = np.arange(0, 2, 1 / 50)[:, None]
    samples = home + np.array([0.0, -0.8, -1.0, 0.4, 0.0, 0.0]) * np.sin(np.pi * t / 2) ** 2
    gesture = gestures.from_recording("hello_wave", samples, home, "Hand-taught wave")
    assert gesture["keyframes"][0]["pose"] == gesture["keyframes"][-1]["pose"] == "home"
    path = gestures.save_gesture(tmp_path, gesture, recorded=True)
    assert path.parent.name == "recorded"
    shutil.copy(gestures.DEFAULT_DIR / "library.json", tmp_path)
    reloaded = gestures.load_library(tmp_path)
    replay = gestures.trajectory(reloaded.find("hello_wave", recorded=True), home, home)
    assert replay.peak_speed <= gestures.MAX_SPEED_RAD_S * 1.001
    with pytest.raises(ValueError):
        gestures.from_recording("Bad Name", samples, home, "")


def test_voice_phrases_pick_the_gesture(gestures, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "src"))
    from adapters.voice import agent

    library = gestures.load_library()
    device = {"device_id": "rebot-arm-01", "connection_epoch": 3, "capabilities": [{
        "name": gestures.GESTURE, "health": "ready", "input_schema": gestures.schemas(library)[gestures.GESTURE],
        "properties": {"gestures": gestures.catalog(library)}}]}
    phrases = {"Saluda": "wave", "coge la pieza": "pick_front", "Déjala en la caja": "place_box",
               "señala la cámara": "point_camera", "coge la pieza y déjala en la caja": "pick_and_place",
               "mira la mesa": "look_down", "asiente": "nod", "niega con la cabeza": "shake", "estírate": "stretch"}
    for text, name in phrases.items():
        choice = agent.offline_choice(text, [device])
        assert choice == {"capability": gestures.GESTURE, "device_id": "rebot-arm-01", "arguments": {"name": name}}, text
    prompt = agent.warm_prompt("saluda", "es", [device], "turn-1", "mission-1")
    assert '"arguments":{"name":"wave"}' in prompt and '"capability":"arm.gesture.v1"' in prompt
    assert '"name":"nod"' not in prompt


def test_hardware_gesture_streams_all_axes_and_disables_after(gestures, monkeypatch):
    from adapters.seeed_arm import sdk_worker as worker

    now = [0.0]
    events = []
    monkeypatch.setattr(worker, "monotonic", lambda: now[0])
    monkeypatch.setattr(worker, "sleep", lambda duration: now.__setitem__(0, now[0] + max(duration, 0.0)))

    class Motor:
        def __init__(self, joint):
            self.joint, self.enabled, self.pos = joint, False, 0.0
            self.registers = {9: 0 if joint == 7 else 2000, 10: 2}

        def enable(self):
            events.append(("enable", self.joint))
            self.enabled = True

        def disable(self):
            events.append(("disable", self.joint))
            self.enabled = False

        def damiao_get_param_u32(self, register, timeout):
            return self.registers[register]

        def damiao_get_param_f32(self, register, timeout):
            return 0.8

        def damiao_write_param_u32(self, register, value):
            assert not self.enabled
            self.registers[register] = value

        def send_force_pos(self, target, speed, current):
            assert current == 0.10 and speed > 0
            self.pos = target

    library = gestures.load_library()
    home = np.asarray(library.settings["home_rad"])
    motors = {joint: Motor(joint) for joint in range(1, 8)}
    for joint, value in enumerate(home, 1):
        motors[joint].pos = float(value)
    sends = []

    def feedback(selected, timeout=0.2):
        now[0] += 0.002
        return {joint: SimpleNamespace(pos=motor.pos, vel=0.0, torq=0.0, status_code=int(motor.enabled))
                for joint, motor in selected.items()}

    def send_joints(q, vlim):
        assert len(q) == len(vlim) == 6 and np.all(np.asarray(vlim) > 0)
        # Every tick commands all six axes while they are enabled.
        if any(motors[joint].enabled for joint in range(1, 7)):
            sends.append(np.asarray(q, float).copy())
        for joint, target in enumerate(q, 1):
            motors[joint].pos = float(target)

    monkeypatch.setattr(worker, "read_feedback", feedback)
    arm = SimpleNamespace(groups={"arm": SimpleNamespace(send_pos_vel=send_joints)})
    profile = {"speed_rad_s": 0.15, "arm_effort_nm": [27, 27, 27, 7, 7, 7],
               "gripper": {"open_rad": -0.4, "close_rad": 0.0, "contact_nm": 0.2}}
    motors[7].pos = 0.0
    path = gestures.trajectory(library["pick_front"], home, home, opening_start=0.0)
    result = worker.run_gesture(path, arm, motors, feedback(motors), profile, 15, started=0.0)
    assert result["gripper_used"] and result["stages"][-1] == "rest"
    assert [joint for kind, joint in events if kind == "enable"] == list(range(1, 8))
    assert events[-7:] == [("disable", joint) for joint in range(1, 8)]
    assert len(sends) >= len(path.joints)
    assert np.allclose(sends[-1], home)
    assert motors[7].registers == {9: 0, 10: 2}
    # A posture that cannot be reached in time aborts and still disables every drive.
    events.clear()
    stuck = {joint: Motor(joint) for joint in range(1, 8)}
    for joint, value in enumerate(home, 1):
        stuck[joint].pos = float(value)
    arm_stuck = SimpleNamespace(groups={"arm": SimpleNamespace(send_pos_vel=lambda q, vlim: None)})
    wave = gestures.trajectory(library["wave"], home, home)
    with pytest.raises(OSError, match="tracking"):
        worker.run_gesture(wave, arm_stuck, stuck, feedback(stuck), profile, 15, started=0.0)
    assert events[-6:] == [("disable", joint) for joint in range(1, 7)]


def test_urdf_check_rejects_unsafe_gestures(gestures, tmp_path):
    sdk, python = sdk_paths()
    import subprocess

    def check(directory):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT), sdk))}
        return subprocess.run([python, "-m", "adapters.seeed_arm.gesture_model", "check", "--directory", str(directory)],
                              cwd=sdk, env=env, capture_output=True, text=True, timeout=120)

    passed = check(gestures.DEFAULT_DIR)
    assert passed.returncode == 0, passed.stderr
    reports = json.loads(passed.stdout)
    assert REQUIRED <= set(reports)
    assert min(report["min_table_clearance_mm"] for report in reports.values()) >= 10
    shutil.copy(gestures.DEFAULT_DIR / "library.json", tmp_path)
    low = {"schema_version": 1, "name": "scrape", "description": "Sweeps the jaws through the table.",
           "keyframes": [{"t": 0, "pose": "home"}, {"t": 1.5, "joints_rad": [0, -1.95, -1.0, 0.9, 0, 0]},
                         {"t": 3, "pose": "home"}]}
    gestures.save_gesture(tmp_path, low)
    failed = check(tmp_path)
    assert failed.returncode == 2 and "table margin" in failed.stderr
    folded = {**low, "name": "fold_in", "description": "Drives the jaws into the base.",
              "keyframes": [{"t": 0, "pose": "home"}, {"t": 1.5, "joints_rad": [0, -2.2, -0.6, 1.2, 0, 0]},
                            {"t": 3, "pose": "home"}]}
    (tmp_path / "scrape.json").unlink()
    gestures.save_gesture(tmp_path, folded)
    failed = check(tmp_path)
    assert failed.returncode == 2 and "self-collision" in failed.stderr


def test_gestures_over_mcp_start_within_a_second(monkeypatch):
    sdk, python = sdk_paths()
    monkeypatch.syspath_prepend(str(ROOT))
    from adapters.seeed_arm.rehearsal import simulate

    rows = asyncio.run(simulate(sdk, python, gestures_only=True, names=["wave", "pick_front", "place_box",
                                                                        "point_camera"]))
    assert [row["name"] for row in rows] == ["wave", "pick_front", "place_box", "point_camera"]
    for row in rows:
        assert row["order_to_motion_ms"] is not None and row["order_to_motion_ms"] < 1000, row
        assert 1.0 <= row["duration_s"] <= 5.0, row


def test_venue_calibration_regenerates_pick_and_place(gestures, tmp_path, monkeypatch):
    sdk, python = sdk_paths()
    shutil.copytree(gestures.DEFAULT_DIR, tmp_path / "library")
    monkeypatch.setenv("REBOT_GESTURES_DIR", str(tmp_path / "library"))
    from adapters.seeed_arm.simulation import SimulatedMotion

    arm = SimulatedMotion(sdk, python)
    before = json.loads((tmp_path / "library" / "pick_front.json").read_text())["keyframes"]
    moved = arm.run(gestures.CALIBRATE, {"target": "pick", "mode": "offset", "dx_cm": 2, "dy_cm": -3})
    assert moved["position_m"] == pytest.approx([0.32, -0.03, 0.02], abs=0.002)
    after = json.loads((tmp_path / "library" / "pick_front.json").read_text())["keyframes"]
    assert after != before and after[0]["pose"] == "home"
    arm.run("arm.move_joints.v1", {"joints_rad": [-0.4, -1.75, -1.25, 1.0, 0, 0]})
    here = arm.run(gestures.CALIBRATE, {"target": "box", "mode": "here"})
    assert gestures.load_targets(tmp_path / "library")["box"]["joints_rad"] == [-0.4, -1.75, -1.25, 1.0, 0, 0]
    assert here["position_m"][2] > 0.03
    result = arm.run(gestures.GESTURE, {"name": "pick_and_place"})
    assert result["joints_rad"] == pytest.approx(arm.home)
    recorded = arm.run(gestures.RECORD, {"name": "taught", "duration_s": 1})
    assert recorded["samples"] == 50
    assert arm.run(gestures.REPLAY, {"name": "taught"})["stages"][-1] == "rest"
