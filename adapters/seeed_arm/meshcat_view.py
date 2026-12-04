"""Stream simulated DM joint samples into Seeed's MeshCat visualizer."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import sys


@contextmanager
def preview(sdk_root, sdk_python):
    source = Path(__file__).resolve().parents[2]
    env = {key: value for key, value in os.environ.items() if not key.startswith("PHYSICAL_OS_")}
    env["PYTHONPATH"] = os.pathsep.join(map(str, (source, sdk_root)))
    with subprocess.Popen([str(sdk_python), "-u", "-m", __name__], cwd=sdk_root, env=env,
                          stdin=subprocess.PIPE, start_new_session=True) as viewer:
        fd = viewer.stdin.fileno()
        os.set_blocking(fd, False)

        def publish(joints, opening):
            frame = json.dumps([*joints, opening]).encode() + b"\n"
            try:
                os.write(fd, frame)
            except (BlockingIOError, BrokenPipeError):
                # Live display frames can be dropped without delaying motion.
                pass

        try:
            yield publish
        finally:
            viewer.stdin.close()
            try:
                viewer.wait(timeout=3)
            except subprocess.TimeoutExpired:
                viewer.send_signal(signal.SIGINT)
                try:
                    viewer.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    viewer.kill()


def main():
    import numpy as np
    from example.sim.visualizer import Visualizer

    model_path = Path.cwd() / "urdf/DM/urdf/ReBot_Arm_DM.urdf"
    viewer = Visualizer(urdf_path=str(model_path), open_browser=False)
    camera = viewer.meshcat["/Cameras/default/rotated/<object>"]
    camera.set_property("position", [1.3, 1.1, 0.9])
    camera.set_property("zoom", 2.6)
    model = viewer.model
    joint_indices = [model.joints[model.getJointId(f"joint{joint}")].idx_q for joint in range(1, 7)]
    left, right = (model.joints[model.getJointId(f"finger_{side}")].idx_q for side in ("left", "right"))
    q = np.zeros(model.nq)
    for line in sys.stdin:
        *joints, opening = json.loads(line)
        q[joint_indices] = joints
        q[left] = model.upperPositionLimit[left] * opening
        q[right] = model.lowerPositionLimit[right] * opening
        viewer.update(q)


if __name__ == "__main__":
    main()
