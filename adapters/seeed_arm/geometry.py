"""Estimate nominal table clearance from the official B601-DM CAD model."""

import argparse
from functools import lru_cache
import json
from math import cos, isfinite, radians, sin
from pathlib import Path
from struct import iter_unpack, unpack_from
import xml.etree.ElementTree as ET

import numpy as np


def rotation(axis, angle):
    # Rodrigues rotation for the unit axes in the Seeed URDF.
    x, y, z = axis
    cross = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + sin(angle) * cross + (1 - cos(angle)) * (cross @ cross)


def origin(node):
    element = node.find("origin")
    xyz = np.array(tuple(map(float, element.attrib["xyz"].split())))
    roll, pitch, yaw = map(float, element.attrib["rpy"].split())
    orientation = rotation((0, 0, 1), yaw) @ rotation((0, 1, 0), pitch) @ rotation((1, 0, 0), roll)
    return orientation, xyz


def stl_vertices(path):
    data = path.read_bytes()
    if len(data) < 84:
        raise ValueError(f"Invalid binary STL: {path.name}")
    count = unpack_from("<I", data, 80)[0]
    if count == 0 or len(data) != 84 + 50 * count:
        raise ValueError(f"Invalid binary STL: {path.name}")
    points = np.array([triangle[offset:offset + 3] for triangle in iter_unpack("<12fH", data[84:])
                       for offset in (3, 6, 9)])
    if not np.isfinite(points).all():
        raise ValueError(f"Invalid mesh coordinates: {path.name}")
    return points


@lru_cache(maxsize=4)
def finger_vertices(urdf):
    root = ET.parse(urdf).getroot()
    joints = {node.attrib["name"]: node for node in root.findall("joint")}
    links = {node.attrib["name"]: node for node in root.findall("link")}
    vertices = {}
    for side in ("left", "right"):
        finger = joints[f"finger_{side}"]
        if finger.find("parent").attrib["link"] != "end_link" or finger.attrib["type"] != "prismatic":
            raise ValueError("Unexpected B601-DM finger joint")
        collision = links[finger.find("child").attrib["link"]].find("collision")
        mesh = collision.find("geometry/mesh")
        mesh_rotation, mesh_offset = origin(collision)
        points = stl_vertices(urdf.parent / mesh.attrib["filename"]) @ mesh_rotation.T + mesh_offset
        finger_rotation, finger_offset = origin(finger)
        axis = np.array(tuple(map(float, finger.find("axis").attrib["xyz"].split())))
        limits = finger.find("limit").attrib
        base_points = points @ finger_rotation.T + finger_offset
        vertices[side] = [base_points + axis * float(limits[end]) for end in ("lower", "upper")]
    return vertices


def table_clearance(urdf, angles):
    """Return model coordinates in metres above the assumed base plane z=0."""
    angles = np.asarray(angles, dtype=float)
    if angles.shape != (6,) or not np.isfinite(angles).all():
        raise ValueError("Expected six finite joint angles in radians")
    root = ET.parse(urdf).getroot()
    joints = {node.attrib["name"]: node for node in root.findall("joint")}
    current = "base_link"
    orientation = np.eye(3)
    point = np.zeros(3)
    for name, angle in zip([*(f"joint{i}" for i in range(1, 7)), "end_joint"], [*angles, 0.0]):
        joint = joints[name]
        if joint.find("parent").attrib["link"] != current:
            raise ValueError("Unexpected B601-DM joint chain")
        current = joint.find("child").attrib["link"]
        local, offset = origin(joint)
        point = point + orientation @ offset
        orientation = orientation @ local
        if name != "end_joint":
            axis = tuple(map(float, joint.find("axis").attrib["xyz"].split()))
            orientation = orientation @ rotation(axis, angle)

    fingers = finger_heights(urdf, orientation[2], point[2])
    return {"tool_height_m": float(point[2]), "closing_axis_vertical_component": float(orientation[2, 1]),
            "finger_lowest_height_ranges_m": fingers,
            "nominal_minimum_clearance_m": min(values[0] for values in fingers.values())}


def finger_heights(urdf, vertical, height):
    # Height is affine in finger travel, so the endpoints bound all openings.
    return {side: sorted(float((points @ vertical).min() + height) for points in endpoints)
            for side, endpoints in finger_vertices(urdf).items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--urdf", type=Path, required=True, help="Official DM URDF next to its original mesh tree")
    parser.add_argument("--pose", type=Path, required=True, help="Encoder snapshot recorded by the pose command")
    parser.add_argument("--roll-offset-deg", type=float, default=0.0, help="Evaluate a hypothetical joint 6 offset")
    args = parser.parse_args()
    try:
        if not isfinite(args.roll_offset_deg):
            raise ValueError("The hypothetical roll offset must be finite")
        readings = json.loads(args.pose.read_text())["joints"]
        result = {}
        for encoder in ("motor_rad", "output_rad"):
            angles = [readings[str(i)][encoder] for i in range(1, 7)]
            angles[5] += radians(args.roll_offset_deg)
            result[encoder] = table_clearance(args.urdf, angles)
    except (OSError, ValueError, KeyError, AttributeError, TypeError, ET.ParseError) as error:
        parser.exit(1, f"reBot geometry unavailable: {error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
