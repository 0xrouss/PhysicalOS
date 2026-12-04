"""Named reBot B601-DM gestures: declarative joint keyframes played back as one smooth trajectory.

Each gesture is a JSON file in `gestures/` with timed keyframes in the joint space of the official
DM URDF. Every gesture starts and ends at the supported home, so the arm is parked when the drives
are disabled after the operation. Playback interpolates every joint through the keyframes with
quintic segments (continuous velocity and acceleration) and is time-stretched so no joint exceeds
the factory reference speed scaled by `speed_scale`.
"""

from dataclasses import dataclass, field
import json
from math import radians
import os
from pathlib import Path
import re

import numpy as np


TICK = 0.02
# Seeed's reference joint speed for the B601-DM is about 150 deg/s.
MAX_SPEED_RAD_S = 2.6
MIN_SPEED_SCALE = 0.1
ENTRY_MIN_S = 0.4
NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
DEFAULT_DIR = Path(__file__).with_name("gestures")
RECORDED = "recorded"
# Seeed limits intersected with the official URDF limits, in radians.
ENVELOPE = np.array([[-2.5307, 2.5307], [-2.9671, 0.0], [-3.14, 0.0],
                     [-1.3963, 1.5708], [-1.5708, 1.5708], [-2.2689, 2.2689]])
GESTURE = "arm.gesture.v1"
RECORD = "arm.record.v1"
REPLAY = "arm.replay.v1"
CALIBRATE = "arm.gesture_calibrate.v1"


def library_dir():
    return Path(os.environ.get("REBOT_GESTURES_DIR") or DEFAULT_DIR)


class Library(dict):
    def __init__(self, gestures, settings, recorded):
        super().__init__(gestures)
        self.settings = settings
        self.recorded = recorded

    def find(self, name, *, recorded=False):
        source = self.recorded if recorded else self
        if name not in source:
            kind = "recorded gesture" if recorded else "gesture"
            raise ValueError(f"Unknown {kind}: {name}")
        return source[name]


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except json.JSONDecodeError as error:
        raise ValueError(f"{Path(path).name}: invalid JSON ({error})") from error


def load_library(directory=None):
    directory = Path(directory or library_dir())
    settings = read_json(directory / "library.json")
    home = np.asarray(settings["home_rad"], float)
    check_joints(home, "library home")
    gestures = {}
    for path in sorted(directory.glob("*.json")):
        if path.name in {"library.json", "targets.json"}:
            continue
        gesture = validate(read_json(path))
        if gesture["name"] != path.stem:
            raise ValueError(f"{path.name}: name must match the file name")
        gestures[gesture["name"]] = gesture
    recorded = {}
    for path in sorted((directory / RECORDED).glob("*.json")):
        gesture = validate(read_json(path))
        recorded[gesture["name"]] = gesture
    return Library(gestures, settings, recorded)


def check_joints(q, where):
    q = np.asarray(q, float)
    if q.shape != (6,) or not np.isfinite(q).all():
        raise ValueError(f"{where}: expected six finite joint angles")
    if np.any(q < ENVELOPE[:, 0] - 1e-6) or np.any(q > ENVELOPE[:, 1] + 1e-6):
        raise ValueError(f"{where}: joint angles outside the B601-DM envelope")
    return q


def validate(gesture):
    name = gesture.get("name", "")
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError(f"Invalid gesture name: {name!r}")
    if not isinstance(gesture.get("description"), str) or not gesture["description"].strip():
        raise ValueError(f"{name}: a description is required")
    frames = gesture.get("keyframes")
    if not isinstance(frames, list) or len(frames) < 2:
        raise ValueError(f"{name}: at least two keyframes are required")
    previous = None
    for index, frame in enumerate(frames):
        t = frame.get("t")
        if not isinstance(t, (int, float)) or not np.isfinite(t):
            raise ValueError(f"{name}: keyframe {index} needs a finite time")
        if index == 0 and t != 0 or previous is not None and t <= previous:
            raise ValueError(f"{name}: keyframe times must start at 0 and increase")
        previous = t
        if ("pose" in frame) == ("joints_rad" in frame):
            raise ValueError(f"{name}: keyframe {index} needs either pose or joints_rad")
        if "pose" in frame and frame["pose"] != "home":
            raise ValueError(f"{name}: only the home pose can be referenced")
        if "joints_rad" in frame:
            check_joints(frame["joints_rad"], f"{name} keyframe {index}")
        if "gripper_percent" in frame and not 0 <= frame["gripper_percent"] <= 100:
            raise ValueError(f"{name}: gripper_percent must be within 0–100")
    if frames[0].get("pose") != "home" or frames[-1].get("pose") != "home":
        raise ValueError(f"{name}: gestures start and end at the supported home")
    if frames[-1]["t"] > 12:
        raise ValueError(f"{name}: a gesture lasts at most 12 s")
    aim = gesture.get("parameters", {}).get("azimuth_deg")
    if aim is not None and not -150 <= aim.get("minimum", 0) <= aim.get("maximum", 0) <= 150:
        raise ValueError(f"{name}: invalid azimuth range")
    return gesture


def uses_gripper(gesture):
    return any("gripper_percent" in frame for frame in gesture["keyframes"])


@dataclass
class Trajectory:
    times: np.ndarray
    joints: np.ndarray
    opening: np.ndarray
    velocities: np.ndarray
    stages: list = field(default_factory=list)
    gripper: bool = False
    entry_s: float = 0.0

    @property
    def duration(self):
        return float(self.times[-1]) if len(self.times) else 0.0

    @property
    def motion_s(self):
        return self.duration - self.entry_s

    @property
    def peak_speed(self):
        return float(np.abs(self.velocities).max()) if len(self.velocities) else 0.0


def resolve(gesture, home, azimuth_deg=None, settings=None, hold_s=0.0):
    aim = gesture.get("parameters", {}).get("azimuth_deg")
    if azimuth_deg is not None and aim is None:
        raise ValueError(f"{gesture['name']} does not take a direction")
    if aim is not None:
        if azimuth_deg is None:
            azimuth_deg = (settings or {}).get(aim.get("default_setting", ""), aim.get("default", 0))
        if not aim["minimum"] <= azimuth_deg <= aim["maximum"]:
            raise ValueError(f"azimuth_deg must be within {aim['minimum']}–{aim['maximum']}")
    frames = []
    for frame in gesture["keyframes"]:
        q = np.array(home if frame.get("pose") == "home" else frame["joints_rad"], float)
        if frame.get("aim"):
            q[0] += radians(azimuth_deg)
        check_joints(q, f"{gesture['name']} at {frame['t']} s")
        frames.append((float(frame["t"]), q, frame.get("gripper_percent"), frame.get("label")))
    if hold_s:
        if not 0 < hold_s <= 10:
            raise ValueError("hold_s must be within 0–10 s")
        index = next((i for i, frame in enumerate(gesture["keyframes"]) if frame.get("hold")), None)
        if index is None:
            raise ValueError(f"{gesture['name']} has no pose to hold")
        t, q, grip, label = frames[index]
        frames = [*frames[:index + 1], (t + hold_s, q, grip, "hold"),
                  *((later + hold_s, *rest) for later, *rest in frames[index + 1:])]
    return frames


def via_velocities(times, points):
    """Velocity at each keyframe: zero at the ends and at reversals, harmonic mean of the slopes otherwise."""
    velocities = np.zeros_like(points)
    for k in range(1, len(points) - 1):
        before = (points[k] - points[k - 1]) / (times[k] - times[k - 1])
        after = (points[k + 1] - points[k]) / (times[k + 1] - times[k])
        same = (before * after) > 0
        velocities[k] = np.where(same, 2 * before * after / np.where(same, before + after, 1), 0.0)
    return velocities


def quintic(p0, p1, v0, v1, duration, s):
    """Quintic Hermite segment with zero end accelerations; returns position and velocity."""
    t = s[:, None]
    h00 = 1 - 10 * t**3 + 15 * t**4 - 6 * t**5
    h10 = t - 6 * t**3 + 8 * t**4 - 3 * t**5
    h01 = 10 * t**3 - 15 * t**4 + 6 * t**5
    h11 = -4 * t**3 + 7 * t**4 - 3 * t**5
    d00 = (-30 * t**2 + 60 * t**3 - 30 * t**4) / duration
    d10 = 1 - 18 * t**2 + 32 * t**3 - 15 * t**4
    d01 = -d00
    d11 = -12 * t**2 + 28 * t**3 - 15 * t**4
    position = h00 * p0 + h10 * duration * v0 + h01 * p1 + h11 * duration * v1
    velocity = d00 * p0 + d10 * v0 + d01 * p1 + d11 * v1
    return position, velocity


def segment_peaks(times, points):
    velocities = via_velocities(times, points)
    s = np.linspace(0, 1, 41)
    peaks = []
    for k in range(len(times) - 1):
        _, speed = quintic(points[k], points[k + 1], velocities[k], velocities[k + 1], times[k + 1] - times[k], s)
        peaks.append(float(np.abs(speed).max()))
    return np.array(peaks)


def retime(times, points, limit):
    """Lengthen only the keyframe segments whose joints would exceed the speed limit."""
    times = np.asarray(times, float)
    for _ in range(12):
        peaks = segment_peaks(times, points)
        if peaks.max() <= limit:
            break
        durations = np.diff(times) * np.maximum(1.0, peaks / limit * 1.002)
        times = np.concatenate(([0.0], np.cumsum(durations)))
    return times


def sample(times, points, tick=TICK):
    velocities = via_velocities(times, points)
    grid = np.arange(tick, times[-1] + tick / 2, tick)
    if len(grid) == 0 or grid[-1] < times[-1] - 1e-9:
        grid = np.append(grid, times[-1])
    grid[-1] = times[-1]
    positions = np.empty((len(grid), points.shape[1]))
    speeds = np.empty_like(positions)
    segment = np.clip(np.searchsorted(times, grid, side="left") - 1, 0, len(times) - 2)
    for k in range(len(times) - 1):
        mask = segment == k
        if not mask.any():
            continue
        duration = times[k + 1] - times[k]
        s = (grid[mask] - times[k]) / duration
        positions[mask], speeds[mask] = quintic(points[k], points[k + 1], velocities[k], velocities[k + 1], duration, s)
    return grid, positions, speeds


def trajectory(gesture, start, home, *, speed_scale=1.0, azimuth_deg=None, hold_s=0.0, settings=None,
               max_speed=MAX_SPEED_RAD_S, opening_start=None, tick=TICK):
    """Sample a gesture from the measured start posture; speeds never exceed max_speed * speed_scale."""
    if not MIN_SPEED_SCALE <= speed_scale <= 1.0:
        raise ValueError(f"speed_scale must be within {MIN_SPEED_SCALE}–1.0")
    start = check_joints(start, "start posture")
    home = check_joints(home, "home")
    frames = resolve(gesture, home, azimuth_deg, settings, hold_s)
    limit = max_speed * speed_scale
    times = np.array([t for t, *_ in frames]) / speed_scale
    points = np.array([q for _, q, *_ in frames])
    labels = [label for *_, label in frames]
    grips = [grip for _, _, grip, _ in frames]
    entry = 0.0
    distance = float(np.abs(points[0] - start).max())
    if distance > 0.005:
        # Minimum-jerk peak speed is 1.875 × the mean speed.
        entry = max(ENTRY_MIN_S, 1.875 * distance / limit)
        times = np.concatenate(([0.0], times + entry))
        points = np.vstack((start, points))
        labels = ["entry", *labels]
        grips = [None, *grips]
    times = retime(times, points, limit)
    if entry:
        entry = float(times[1])
    grid, positions, speeds = sample(times, points, tick)
    peak = float(np.abs(speeds).max())
    if peak > limit:
        # Tick sampling can still graze the limit: finish with a uniform stretch.
        stretch = peak / limit * 1.001
        times, entry = times * stretch, entry * stretch
        grid, positions, speeds = sample(times, points, tick)
    gripper = any(grip is not None for grip in grips)
    opening = np.full(len(grid), np.nan if opening_start is None else float(opening_start))
    if gripper:
        current = (grips[0] if grips[0] is not None else
                   (100.0 * opening_start if opening_start is not None else next(g for g in grips if g is not None)))
        known_t, known = [times[0]], [current]
        for t, grip in zip(times[1:], grips[1:]):
            current = grip if grip is not None else current
            known_t.append(t)
            known.append(current)
        opening = np.empty(len(grid))
        for k in range(len(known_t) - 1):
            mask = (grid > known_t[k] - 1e-9) & (grid <= known_t[k + 1] + 1e-9)
            s = (grid[mask] - known_t[k]) / (known_t[k + 1] - known_t[k])
            smooth = s * s * (3 - 2 * s)
            opening[mask] = (known[k] + (known[k + 1] - known[k]) * smooth) / 100
    stages = [(label or f"keyframe{index}", float(t)) for index, (label, t) in enumerate(zip(labels, times))][1:]
    return Trajectory(grid, positions, opening, speeds, stages, gripper, entry)


def from_recording(name, samples, home, description, *, rate_hz=50):
    """Turn hand-guided encoder samples into a gesture: smoothed keyframes framed by the home pose."""
    if not NAME.fullmatch(name):
        raise ValueError("Use a lower-case name with letters, digits and underscores")
    joints = np.asarray(samples, float)
    if joints.ndim != 2 or joints.shape[1] != 6 or len(joints) < rate_hz // 2:
        raise ValueError("The recording needs at least half a second of six-joint samples")
    kernel = np.ones(5) / 5
    padded = np.pad(joints, ((2, 2), (0, 0)), mode="edge")
    smooth = np.column_stack([np.convolve(padded[:, j], kernel, mode="valid") for j in range(6)])
    smooth = np.clip(smooth, ENVELOPE[:, 0], ENVELOPE[:, 1])
    step = max(1, int(round(0.2 * rate_hz)))
    picks = list(range(0, len(smooth), step))
    if picks[-1] != len(smooth) - 1:
        picks.append(len(smooth) - 1)
    home = check_joints(home, "home")
    lead_in = max(0.6, 1.875 * float(np.abs(smooth[0] - home).max()) / (0.5 * MAX_SPEED_RAD_S))
    lead_out = max(0.6, 1.875 * float(np.abs(smooth[-1] - home).max()) / (0.5 * MAX_SPEED_RAD_S))
    frames = [{"t": 0.0, "pose": "home", "label": "rest"}]
    for index in picks:
        frames.append({"t": round(lead_in + index / rate_hz, 3),
                       "joints_rad": [round(float(v), 4) for v in smooth[index]]})
    frames.append({"t": round(frames[-1]["t"] + lead_out, 3), "pose": "home", "label": "rest"})
    return validate({"schema_version": 1, "name": name, "title": name.replace("_", " "),
                     "description": description or f"Gesture recorded by hand guidance: {name}.",
                     "source": "recorded", "keyframes": frames})


def dumps(gesture):
    """Stable JSON with one keyframe per line, so calibration diffs stay readable."""
    lines = [f"  {json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}"
             for key, value in gesture.items() if key != "keyframes"]
    frames = ",\n".join("    " + json.dumps(frame, ensure_ascii=False) for frame in gesture["keyframes"])
    lines.append(f'  "keyframes": [\n{frames}\n  ]')
    return "{\n" + ",\n".join(lines) + "\n}\n"


def save_gesture(directory, gesture, *, recorded=False):
    gesture = validate(gesture)
    folder = Path(directory) / (RECORDED if recorded else "")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{gesture['name']}.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(dumps(gesture))
    temporary.replace(path)
    return path


def load_targets(directory=None):
    return read_json(Path(directory or library_dir()) / "targets.json")


def save_targets(directory, targets):
    path = Path(directory or library_dir()) / "targets.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(targets, indent=2) + "\n")
    temporary.replace(path)


def catalog(library):
    """Short entries for capability properties, MCP clients and the voice bridge."""
    entries = []
    for name, gesture in library.items():
        frames = gesture["keyframes"]
        title = gesture.get("title", name.replace("_", " "))
        entry = {"name": name, "label": title, "title": title, "description": gesture["description"],
                 "duration_s": gesture.get("check", {}).get("duration_s", frames[-1]["t"]),
                 "uses_gripper": uses_gripper(gesture)}
        if gesture.get("phrases"):
            entry["phrases"] = gesture["phrases"]
        if "azimuth_deg" in gesture.get("parameters", {}):
            entry["parameters"] = ["azimuth_deg"]
        entries.append(entry)
    return entries


def schemas(library):
    names = sorted(library)
    summary = "; ".join(f"{name}: {library[name]['description']}" for name in names)
    speed = {"type": "number", "minimum": MIN_SPEED_SCALE, "maximum": 1.0,
             "description": "Fraction of the factory reference speed (1.0 ≈ 150°/s peak joint speed)."}
    gesture = {
        "type": "object", "required": ["name"], "additionalProperties": False,
        "description": "Play a named gesture from the arm's library in one smooth, continuous motion. "
                       "It starts and ends at the supported rest posture.",
        "properties": {
            "name": {"enum": names, "description": summary},
            "speed_scale": speed,
            "hold_s": {"type": "number", "minimum": 0, "maximum": 10,
                       "description": "Extra seconds to hold the main pose (point_camera, look_down), "
                                      "for example to take a wrist photo."},
            "azimuth_deg": {"type": "number", "minimum": -120, "maximum": 120,
                            "description": "Only for point_camera: base direction to point at, degrees, "
                                           "+ left / − right of straight ahead. Defaults to the calibrated "
                                           "PineaCam direction."},
        },
    }
    record = {
        "type": "object", "required": ["name"], "additionalProperties": False,
        "description": "Record a new gesture by moving the unpowered arm by hand; encoders are sampled at 50 Hz.",
        "properties": {
            "name": {"type": "string", "pattern": NAME.pattern},
            "duration_s": {"type": "number", "minimum": 1, "maximum": 15, "default": 5},
            "description": {"type": "string", "maxLength": 200},
        },
    }
    replay = {
        "type": "object", "required": ["name"], "additionalProperties": False,
        "description": "Replay a gesture recorded with arm.record.v1.",
        "properties": {"name": {"type": "string", "pattern": NAME.pattern}, "speed_scale": speed},
    }
    calibrate = {
        "type": "object", "required": ["target"], "additionalProperties": False,
        "description": "Venue calibration of pick_front/place_box. mode=here stores the current gripper "
                       "posture over the mark; mode=offset shifts the target by centimetres in the base frame; "
                       "target=camera with azimuth_deg sets where point_camera aims.",
        "properties": {
            "target": {"enum": ["pick", "box", "camera"]},
            "mode": {"enum": ["here", "offset", "reset"], "default": "offset"},
            "dx_cm": {"type": "number", "minimum": -10, "maximum": 10},
            "dy_cm": {"type": "number", "minimum": -10, "maximum": 10},
            "dz_cm": {"type": "number", "minimum": -5, "maximum": 5},
            "azimuth_deg": {"type": "number", "minimum": -120, "maximum": 120},
        },
    }
    return {GESTURE: gesture, RECORD: record, REPLAY: replay, CALIBRATE: calibrate}


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=None)
    parser.add_argument("--speed-scale", type=float, default=1.0)
    args = parser.parse_args()
    library = load_library(args.directory)
    home = library.settings["home_rad"]
    for name, gesture in library.items():
        path = trajectory(gesture, home, home, speed_scale=args.speed_scale, settings=library.settings)
        print(f"{name:16} {path.duration:5.2f} s  peak {path.peak_speed:4.2f} rad/s  "
              f"gripper={'yes' if path.gripper else 'no '}  {gesture['description']}")


if __name__ == "__main__":
    main()
