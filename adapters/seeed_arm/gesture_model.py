"""Generate and check reBot gestures against the official DM URDF (runs in the Seeed SDK Python).

Run from the SDK checkout, as the worker does:
    cd "$REBOT_SDK_ROOT" && PYTHONPATH=/path/to/PhysicalOS "$REBOT_SDK_PYTHON" -m adapters.seeed_arm.gesture_model check
"""

import argparse
from functools import cached_property
import json
from pathlib import Path
import sys

import numpy as np

from . import geometry, gestures


URDF = Path("urdf/DM/urdf/ReBot_Arm_DM.urdf")
TABLE_MARGIN_M = 0.010
# Links that sit on the base and cannot reach the table plane.
GROUNDED = {"base_link", "link1"}
# Fixed collision references: the folded rest and the URDF zero touch only adjacent links.
REFERENCE_POSES = ([0.0] * 6,)
DOWN = np.array([0.0, 0.0, -1.0])


class Model:
    def __init__(self, urdf=URDF):
        import pinocchio as pin

        self.pin = pin
        self.urdf = Path(urdf).resolve()
        self.model = pin.buildModelFromUrdf(str(self.urdf))
        self.data = self.model.createData()
        self.frame = self.model.getFrameId("end_link")
        self.geom = pin.buildGeomFromUrdf(self.model, str(self.urdf), pin.GeometryType.COLLISION,
                                          package_dirs=[str(self.urdf.parent)])
        self.geom.addAllCollisionPairs()
        self.geom_data = pin.GeometryData(self.geom)
        # Drop pairs that already touch in the reference poses (adjacent links and the jaw stack),
        # like an SRDF "disable_collisions" list.
        touching = set()
        for pose in REFERENCE_POSES:
            touching |= set(self.colliding_pairs(pose, opening=0.0)) | set(self.colliding_pairs(pose, opening=1.0))
        names = [item.name for item in self.geom.geometryObjects]
        for first, second in sorted(touching):
            self.geom.removeCollisionPair(pin.CollisionPair(names.index(first), names.index(second)))
        self.geom_data = pin.GeometryData(self.geom)
        self.ignored_pairs = sorted(touching)
        self.vertices = {}
        for index, item in enumerate(self.geom.geometryObjects):
            link = self.model.frames[item.parentFrame].name
            if link in GROUNDED:
                continue
            path = Path(item.meshPath)
            points = geometry.stl_vertices(path) * np.asarray(item.meshScale)
            # Hull extremes along any vertical direction come from this subset.
            self.vertices[index] = points[::max(1, len(points) // 4000)]
        limits = np.radians([[-145, 145], [-170, 0], [-200, 0], [-80, 90], [-90, 90], [-130, 130]])
        limits[:, 0] = np.maximum(limits[:, 0], self.model.lowerPositionLimit[:6])
        limits[:, 1] = np.minimum(limits[:, 1], self.model.upperPositionLimit[:6])
        self.limits = limits

    def configuration(self, q6, opening=0.0):
        q = np.zeros(self.model.nq)
        q[:6] = q6
        left, right = (self.model.joints[self.model.getJointId(f"finger_{side}")].idx_q for side in ("left", "right"))
        q[left] = self.model.upperPositionLimit[left] * opening
        q[right] = self.model.lowerPositionLimit[right] * opening
        return q

    def colliding_pairs(self, q6, opening=0.0):
        pin = self.pin
        pin.computeCollisions(self.model, self.data, self.geom, self.geom_data, self.configuration(q6, opening), False)
        names = [item.name for item in self.geom.geometryObjects]
        return [tuple(sorted((names[pair.first], names[pair.second])))
                for index, pair in enumerate(self.geom.collisionPairs)
                if self.geom_data.collisionResults[index].isCollision()]

    def fk(self, q6):
        pin = self.pin
        pin.framesForwardKinematics(self.model, self.data, self.configuration(q6))
        return self.data.oMf[self.frame]

    def lowest_point(self, q6, opening=0.0):
        pin = self.pin
        pin.updateGeometryPlacements(self.model, self.data, self.geom, self.geom_data, self.configuration(q6, opening))
        lowest = np.inf
        for index, points in self.vertices.items():
            placement = self.geom_data.oMg[index]
            lowest = min(lowest, float((points @ placement.rotation[2]).min() + placement.translation[2]))
        return lowest

    def ik(self, position, seed, *, tool_axis=None, roll=None, rotation=None):
        """IK for end_link at `position`; optionally pin the tool axis (end_link X) or a full rotation."""
        pin = self.pin
        from reBotArm_control_py.kinematics.inverse_kinematics import IKParams, solve_ik

        if rotation is None and tool_axis is not None:
            rotation = frame_from_axis(np.asarray(tool_axis, float), roll or 0.0)
        target = pin.SE3(np.eye(3) if rotation is None else rotation, np.asarray(position, float))
        best = None
        seeds = [np.asarray(seed, float), *(np.clip(np.asarray(seed, float) + offset, *self.limits.T)
                                            for offset in np.random.default_rng(7).normal(0, 0.4, (24, 6)))]
        for start in seeds:
            result = solve_ik(self.model, self.data, self.frame, target, start, IKParams(max_iter=400),
                              controlled_joints=6, position_only=rotation is None)
            q = np.asarray(result.q[:6])
            if not result.success or np.any(q < self.limits[:, 0]) or np.any(q > self.limits[:, 1]):
                continue
            cost = float(np.abs(q - seed).sum())
            if best is None or cost < best[0]:
                best = (cost, q)
        if best is None:
            raise ValueError(f"No IK solution within the joint envelope for {np.round(position, 3).tolist()}")
        return best[1]

    def check(self, gesture, home, *, table_z=0.0, speed_scale=1.0, start=None, settings=None, **parameters):
        """Sample a gesture at the control tick and check limits, self-collision and the table plane."""
        trajectory = gestures.trajectory(gesture, start if start is not None else home, home,
                                         speed_scale=speed_scale, settings=settings, **parameters)
        lowest, hits = np.inf, set()
        # Without a jaw command the opening is unknown: check the widest jaws.
        for q, opening in zip(trajectory.joints, np.nan_to_num(trajectory.opening, nan=1.0)):
            if np.any(q < self.limits[:, 0] - 1e-6) or np.any(q > self.limits[:, 1] + 1e-6):
                raise ValueError(f"{gesture['name']}: sample outside the joint envelope")
            hits.update(self.colliding_pairs(q, opening))
            lowest = min(lowest, self.lowest_point(q, opening))
        if hits:
            raise ValueError(f"{gesture['name']}: self-collision between {sorted(hits)}")
        if lowest < table_z + TABLE_MARGIN_M:
            raise ValueError(f"{gesture['name']}: geometry reaches {lowest * 1000:.0f} mm, under the "
                             f"{TABLE_MARGIN_M * 1000:.0f} mm table margin")
        return {"duration_s": round(trajectory.duration, 2), "motion_s": round(trajectory.motion_s, 2),
                "peak_speed_rad_s": round(float(trajectory.peak_speed), 2),
                "min_table_clearance_mm": round((lowest - table_z) * 1000, 1),
                "samples": len(trajectory.joints)}


TEMPLATES = {
    "pick_front": {"schema_version": 1, "name": "pick_front", "title": "Coger la pieza",
                   "description": "Pick the small object on the calibrated mark in front of the arm: open, approach, "
                                  "lower, close, lift and park holding it.",
                   "phrases": {"es": ["coge la pieza", "coge el objeto", "recoge la pieza"],
                               "en": ["pick up the part", "grab the object"]}},
    "place_box": {"schema_version": 1, "name": "place_box", "title": "Dejar en la caja",
                  "description": "Carry the held object to the calibrated box beside the arm, release it and park.",
                  "phrases": {"es": ["déjala en la caja", "suéltala en la caja", "guarda la pieza"],
                              "en": ["put it in the box", "drop it in the box"]}},
    "pick_and_place": {"schema_version": 1, "name": "pick_and_place", "title": "Coger y guardar",
                       "description": "Pick the object on the mark and drop it in the box in one continuous motion.",
                       "phrases": {"es": ["coge la pieza y déjala en la caja", "guarda la pieza en la caja"],
                                   "en": ["pick it and put it in the box"]}},
    "look_down": {"schema_version": 1, "name": "look_down", "title": "Mirar la mesa",
                  "description": "Tilt the wrist camera 60° down at the table in front of the arm and hold "
                                 "(hold_s adds time for a wrist photo), then park.",
                  "phrases": {"es": ["mira la mesa", "mira abajo", "mira hacia abajo"],
                              "en": ["look down", "look at the table"]}},
}


def frame_from_axis(axis, roll):
    """Rotation whose X column is the tool axis; Y (jaw closing direction) follows `roll` about it."""
    x = axis / np.linalg.norm(axis)
    helper = np.array([0.0, 0.0, 1.0]) if abs(x[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    y = np.cross(helper, x)
    y /= np.linalg.norm(y)
    z = np.cross(x, y)
    c, s = np.cos(roll), np.sin(roll)
    return np.column_stack((x, c * y + s * z, -s * y + c * z))


def rounded(q):
    return [round(float(value), 4) for value in q]


def keyframe(t, q=None, grip=None, label=None):
    frame = {"t": round(t, 3)}
    if label:
        frame["label"] = label
    if q is None:
        frame["pose"] = "home"
    else:
        frame["joints_rad"] = rounded(q)
    if grip is not None:
        frame["gripper_percent"] = grip
    return frame


def target_gestures(model, targets, library):
    """Rewrite the target-dependent gestures (pick_front, place_box, pick_and_place) from IK."""
    pick, box = targets["pick"], targets["box"]
    approach = float(targets.get("approach_height_m", 0.06))
    ready = np.asarray(library["ready_pose_rad"], float)

    def grasp_pair(spot, seed):
        position = np.asarray(spot["position_m"], float)
        if spot.get("joints_rad") is not None:
            # Taught by hand over the mark: keep that exact posture and its tool orientation.
            low = np.asarray(spot["joints_rad"], float)
            rotation = model.fk(low).rotation
            position = model.fk(low).translation
        else:
            low = model.ik(position, seed, tool_axis=DOWN, roll=float(spot.get("roll_rad", 0.0)))
            rotation = model.fk(low).rotation
        high = model.ik(position + [0, 0, approach], low, rotation=rotation)
        return high, low

    pick_high, pick_low = grasp_pair(pick, ready)
    box_high, box_low = grasp_pair(box, pick_high)
    open_pct, closed_pct = 100, 0
    # A short dwell above each target stops the joints there, so the descent starts from rest.
    pick_frames = [
        keyframe(0.0, label="rest"),
        keyframe(0.9, pick_high, open_pct, "approach"),
        keyframe(1.0, pick_high, open_pct, "above"),
        keyframe(1.6, pick_low, open_pct, "lower"),
        keyframe(2.2, pick_low, closed_pct, "close"),
        keyframe(2.7, pick_high, closed_pct, "lift"),
        keyframe(3.6, None, closed_pct, "rest"),
    ]
    place_frames = [
        keyframe(0.0, label="rest"),
        keyframe(1.0, box_high, closed_pct, "over_box"),
        keyframe(1.1, box_high, closed_pct, "above"),
        keyframe(1.6, box_low, closed_pct, "lower"),
        keyframe(2.1, box_low, open_pct, "release"),
        keyframe(2.6, box_high, open_pct, "retract"),
        keyframe(3.6, None, closed_pct, "rest"),
    ]
    both = [
        *pick_frames[:-1],
        keyframe(3.6, box_high, closed_pct, "over_box"),
        keyframe(3.7, box_high, closed_pct, "above_box"),
        keyframe(4.2, box_low, closed_pct, "lower_box"),
        keyframe(4.7, box_low, open_pct, "release"),
        keyframe(5.2, box_high, open_pct, "retract"),
        keyframe(6.2, None, closed_pct, "rest"),
    ]
    look = targets["look"]
    # Straight down is outside the wrist range at camera height; the view tilts below the horizon instead.
    tilt = np.radians(float(look.get("tilt_deg", 60)))
    look_q = model.ik(np.asarray(look["position_m"], float), ready,
                      tool_axis=[np.cos(tilt), 0.0, -np.sin(tilt)], roll=0.0)
    look_frames = [keyframe(0.0, label="rest"), {**keyframe(1.2, look_q, label="look"), "hold": True},
                   keyframe(2.4, look_q, label="hold"), keyframe(3.6, None, label="rest")]
    calibrated = {"pick_position_m": rounded(model.fk(pick_low).translation),
                  "box_position_m": rounded(model.fk(box_low).translation)}
    frames = {"pick_front": pick_frames, "place_box": place_frames, "pick_and_place": both, "look_down": look_frames}
    return frames, calibrated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="Check every gesture (or the named ones) against the URDF")
    check.add_argument("names", nargs="*")
    check.add_argument("--home", type=json.loads, default=None, help="Home joints as a JSON list")
    check.add_argument("--directory", type=Path, default=None)
    check.add_argument("--write", action="store_true", help="Store each report in its gesture file")
    generate = sub.add_parser("generate", help="Regenerate pick/place keyframes from the targets file")
    generate.add_argument("--directory", type=Path, default=None)
    generate.add_argument("--home", type=json.loads, default=None)
    sub.add_parser("fk", help="Print end_link pose for joints read on stdin").add_argument("--joints", type=json.loads)
    args = parser.parse_args()
    try:
        model = Model()
        if args.command == "fk":
            tool = model.fk(np.asarray(args.joints, float))
            print(json.dumps({"position_m": rounded(tool.translation), "rotation": tool.rotation.round(4).tolist()}))
            return
        directory = args.directory or gestures.library_dir()
        library = gestures.load_library(directory)
        home = np.asarray(args.home if args.home is not None else library.settings["home_rad"], float)
        table_z = float(library.settings.get("table_z_m", 0.0))
        if args.command == "generate":
            targets = gestures.load_targets(directory)
            frames, calibrated = target_gestures(model, targets, library.settings)
            for name, keyframes in frames.items():
                gesture = {**library.get(name, TEMPLATES[name]), "keyframes": keyframes}
                report = model.check(gesture, home, table_z=table_z, settings=library.settings)
                gestures.save_gesture(directory, {**gesture, "check": report})
            print(json.dumps({"generated": sorted(frames), **calibrated}))
            return
        reports = {}
        for name in args.names or sorted(library):
            gesture = library[name]
            report = model.check(gesture, home, table_z=table_z, settings=library.settings)
            for azimuth in gesture.get("parameters", {}).get("azimuth_deg", {}).get("check", []):
                model.check(gesture, home, table_z=table_z, settings=library.settings, azimuth_deg=azimuth)
            if args.write and gesture.get("check") != report:
                gestures.save_gesture(directory, {**gesture, "check": report},
                                      recorded=gesture.get("source") == "recorded")
            reports[name] = report
        print(json.dumps(reports, indent=2))
    except (OSError, ValueError, KeyError) as error:
        print(f"reBot gestures: {error}", file=sys.stderr)
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
