from math import pi
from pathlib import Path
from struct import pack
import xml.etree.ElementTree as ET

import pytest


def test_nominal_clearance_uses_finger_mesh_and_full_prismatic_travel(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from adapters.seeed_arm.geometry import table_clearance

    filename = "finger.stl"
    triangle = [0, 0, 1, 0, 0, -0.01, 0.1, 0, 0.1, 0, 0, 0.1]
    (tmp_path / filename).write_bytes(bytes(80) + pack("<I12fH", 1, *triangle, 0))
    root = ET.Element("robot")

    def joint(name, parent, child, kind, xyz="0 0 0", axis="0 0 1"):
        node = ET.SubElement(root, "joint", name=name, type=kind)
        ET.SubElement(node, "parent", link=parent)
        ET.SubElement(node, "child", link=child)
        ET.SubElement(node, "origin", xyz=xyz, rpy="0 0 0")
        ET.SubElement(node, "axis", xyz=axis)
        return node

    parent = "base_link"
    for number in range(1, 7):
        child = f"link{number}"
        joint(f"joint{number}", parent, child, "revolute", "0 0 0.2" if number == 1 else "0 0 0",
              "1 0 0" if number == 1 else "0 0 1")
        parent = child
    joint("end_joint", parent, "end_link", "fixed")
    for side, low, high in (("left", "0", "0.05"), ("right", "-0.05", "0")):
        link = ET.SubElement(root, "link", name=f"finger_{side}_link")
        collision = ET.SubElement(link, "collision")
        ET.SubElement(collision, "origin", xyz="0 0 0", rpy="0 0 0")
        ET.SubElement(ET.SubElement(collision, "geometry"), "mesh", filename=filename)
        node = joint(f"finger_{side}", "end_link", link.attrib["name"], "prismatic", axis="0 1 0")
        ET.SubElement(node, "limit", lower=low, upper=high)

    urdf = tmp_path / "arm.urdf"
    ET.ElementTree(root).write(urdf)
    flat = table_clearance(urdf, [0] * 6)
    assert flat["nominal_minimum_clearance_m"] == pytest.approx(0.19)
    turned = table_clearance(urdf, [pi / 2, 0, 0, 0, 0, 0])
    assert turned["closing_axis_vertical_component"] == pytest.approx(1.0)
    assert turned["finger_lowest_height_ranges_m"]["left"] == pytest.approx([0.20, 0.25])
    assert turned["finger_lowest_height_ranges_m"]["right"] == pytest.approx([0.15, 0.20])
