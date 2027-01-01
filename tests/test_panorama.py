"""The lens correction of the stitching. Runs with the Python environment of the processing scripts."""

import subprocess
import unittest

from soccervideo import steps

CODE = r"""
import json, sys, tempfile, os
sys.path[:0] = [STITCHING, METRICS]
import cv2, numpy as np
import panorama as P, stereo_stitch as S
from fit_field import PanoramaStitch, angles_of, open_stitch, project, to_ground, turn

# The lens model and its opposite
points = np.random.default_rng(1).uniform([100, 100], [1900, 1000], (500, 2))
x, y, _ = P.to_eye(P.from_eye(points, P.LENS, P.CENTERS[0]), P.LENS, P.CENTERS[0])
assert np.abs(np.stack([x, y], 1) - points).max() < 0.05
angles = np.array([-0.6, -0.35, 0.2])
assert np.allclose(angles_of(turn(*angles)), angles)

# A made-up room, filmed by both eyes: spots far away, and posts. Looks 20 degrees down, turned 2 degrees.
rng = np.random.default_rng(2)
small = cv2.resize(rng.integers(40, 215, (300, 900, 3), np.uint8), (3600, 1200), interpolation=cv2.INTER_CUBIC)
room = cv2.GaussianBlur(small, (0, 0), 2)
for post in range(100, 3600, 230):
    room[:, post:post + 26] = (30, 30, 160)
tilt = P.rotation([np.radians(20), 0, 0]) @ P.rotation([0, 0, np.radians(2)])
between = 1.12
turns = [P.rotation([0, s * between / 2, 0]) @ tilt for s in (1, -1)]
for layout in P.COLUMNS:
    frame = np.zeros((1080, 1920, 3), np.uint8)
    for eye in (1, 0):
        first, columns = P.COLUMNS[layout][eye]
        last = min(first + columns, 1920)
        fx, fy = np.meshgrid(np.arange(first, last), np.arange(1080))
        ex = P.EYE[0] - 0.5 - (fx - first + 0.5) * P.EYE[0] / columns
        ray = P.from_eye(np.stack([ex.ravel(), 1079.0 - fy.ravel()], 1), P.LENS, P.CENTERS[eye]) @ turns[eye]
        u = np.arctan2(ray[:, 0], ray[:, 2]) * 1000 + 1800
        v = ray[:, 1] / np.hypot(ray[:, 0], ray[:, 2]) * 700 + 480
        part = cv2.remap(room, u.reshape(fx.shape).astype(np.float32), v.reshape(fx.shape).astype(np.float32), cv2.INTER_LINEAR)
        frame[:, first:last] = part if eye == 0 else (part * 0.9).astype(np.uint8)  # the right eye is darker
    data = json.loads(json.dumps(P.calibrate([frame], layout, lambda text: None)))
    found = np.degrees(np.arccos((np.trace(np.array(data["turns"][1]) @ np.array(data["turns"][0]).T) - 1) / 2))
    assert abs(found - np.degrees(between)) < 0.1, found
    down = np.array(data["turns"][0]) @ [0, 1, 0]
    assert np.degrees(np.arccos(min(1, down @ (turns[0] @ [0, 1, 0])))) < 0.5, "not level"
    assert abs(data["gain"][0] ** 2 - 0.9) < 0.03, data["gain"]
    cfg = S.Config()
    cfg.panorama, cfg.layout = data, layout
    name = os.path.join(tempfile.mkdtemp(), "c.json")
    cfg.save(name)
    cfg = S.Config(name)
    for even in (True, False):
        stitcher = S.make_stitcher(cfg, even)
        out = stitcher.stitch(frame)
        assert out.shape == (stitcher.out_h, stitcher.out_w, 3) and out.shape[0] % 2 == out.shape[1] % 2 == 0
        black = ~stitcher.seen
        if even:  # in the soft edge at the join, the other eye may fill in
            black[:, data["join"] - 9 : data["join"] + 9] = False
        assert not out[black].any()
    # Evening out changes next to nothing where nothing is near
    assert np.abs(S.make_stitcher(cfg, True).stitch(frame).astype(int) - out).mean() < 6

    # The rectangle: no black, the same things at the join, and measuring knows where everything went
    shape = lambda kind: S.cmd_shape(S.build_parser().parse_args(["shape", kind, "-c", name]))
    natural = open(name).read()
    shape("rectangle")
    full = S.make_stitcher(S.Config(name), True)
    before = os.stat(name).st_mtime_ns
    shape("rectangle")
    assert os.stat(name).st_mtime_ns == before, "stitching couldn't go on with it"
    assert full.seen.all() and full.stitch(frame).shape == (full.out_h, full.out_w, 3)
    assert full.out_w <= 3840 and full.out_h % 2 == 0 and full.out_w > 2.5 * full.out_h
    wide, plain = full.panorama, P.Panorama(data)
    x, y = np.meshgrid(np.arange(0, wide.width, 40.0), np.arange(0, wide.height, 40.0))
    u, v = wide.cylinder(x, y)
    assert (np.diff(u, axis=1) > 0).all() and (np.diff(v, axis=0) > 0).all()  # nothing folded over
    for eye in (0, 1):
        assert np.allclose(wide.spots(x, y, eye)[:2], plain.spots(u - plain.left, v - plain.top, eye)[:2], atol=1e-6)
    eye, at = open_stitch(name).to_eyes(np.array([[wide.join - 1.0, 600], [wide.join, 600]]))
    assert eye.tolist() == [0, 1]
    shape("natural")
    assert json.loads(open(name).read()) == json.loads(natural)

# The moment most others agree with, whatever the rest says
def moment(degrees, upright=20):
    return {**data, "upright": upright, "turns": [(np.array(t) @ P.rotation([np.radians(degrees), 0, 0])).tolist() for t in data["turns"]]}
quiet = lambda text: None
assert P.best_of([moment(d) for d in (0, 9, 0.2, 0.1, 30)], quiet)["turns"] == moment(0.1)["turns"]
assert P.best_of([moment(5, 3), moment(5, 3), moment(5, 3), moment(0), moment(0)], quiet)["turns"] == moment(0)["turns"]
for wrong in ([], [moment(0)], [moment(0), moment(5), moment(10)], [moment(0, 2), moment(0, 2)]):
    try:
        P.best_of(wrong, quiet)
    except ValueError:
        continue
    raise AssertionError("not sure enough")

# From the field into the picture and back
stitch = open_stitch(name)
assert isinstance(stitch, PanoramaStitch)
p = stitch.panorama
spots = np.random.default_rng(3).uniform([300, p.height * 0.5], [p.width - 300, p.height * 0.8], (200, 2))
eye, at = stitch.to_eyes(spots)
for e in (0, 1):
    ground = to_ground(at[eye == e], np.array([30.0, -3, 4]), stitch.facing[e], stitch.lens, stitch.centers[e])
    again = project(np.column_stack([ground, np.zeros(len(ground))]), np.array([30.0, -3, 4]), stitch.facing[e], stitch.lens, stitch.centers[e])
    assert np.abs(again - at[eye == e]).max() < 0.1
    level = P.rays_at(spots[eye == e][:, 0] + p.left, spots[eye == e][:, 1] + p.top)
    assert np.allclose((ground - [30, -3]) / 4, np.stack([level[:, 0], level[:, 2]], 1) / level[:, 1:2], atol=0.02)
    assert (ground[:, 1] > -3).all()
try:
    P.calibrate([np.zeros((1080, 1920, 3), np.uint8)], "whole", lambda text: None)
except ValueError as problem:
    assert "Choose a moment" in str(problem)
else:
    raise AssertionError("a black picture can't be calibrated")
print("fine")
"""


@unittest.skipUnless(steps.processing_python().is_file(), "needs the processing scripts' environment")
class PanoramaTest(unittest.TestCase):
    def test_lens_correction(self):
        code = CODE.replace("STITCHING", repr(str(steps.STITCH.parent))).replace("METRICS", repr(str(steps.METRICS)))
        run = subprocess.run([steps.processing_python(), "-c", code], capture_output=True, text=True)
        self.assertEqual(run.stdout.splitlines()[-1:], ["fine"], run.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
