"""Work out where every spot of the picture is on the field, from its painted lines.

    .venv\\Scripts\\python fit_field.py clip1 --stitch ..\\..\\calibrations\\NAME.json

Needs clip1/empty_field.png (the picture without players) and clip1/lines.json (rough outlines of
the painted lines, and what's known about them). Positions are in yards: x along the field from
the left goal line, y across it from the near touchline. Writes clip1/map.npz (the position of
every pixel), clip1/field.json (the outline) and clip1/map.png (a 5-yard grid, for checking).

The stitching settings tell which spot of which lens each pixel came from. Both lenses are the
same model, so they share their strength and bend. For another field filmed with the same camera,
--camera clip1 starts from the lenses found there, which needs fewer lines.
"""

import argparse
import json
import os
import sys

import cv2
import numpy as np
from scipy.optimize import least_squares

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "stitching"))
from panorama import Panorama, from_eye  # noqa: E402

# Middle of each eye in its half of the picture, for recordings made before 2026-12-22 (the eyes
# are 1014 columns wide, cut off at 1920, stretched to twice the width and turned upside down).
EYE_CENTERS = ((905.0, 539.5), (797.0, 539.5))
SCORE = {"blue": lambda b, g, r: b - g, "yellow": lambda b, g, r: r - b, "white": lambda b, g, r: np.minimum(r, b)}


def open_stitch(path):
    """What a calibration says about the stitched picture: PanoramaStitch, or Stitch for games stitched before 2027."""
    with open(path, encoding="utf-8") as f:
        c = json.load(f)
    return PanoramaStitch(c["panorama"]) if c.get("panorama") else Stitch(path)


class PanoramaStitch:
    """Calibrations with the lens correction. They know the lens and how the eyes are turned to each other,
    so these don't come from an earlier game, and it doesn't matter which kind of recording that was."""

    layout = "panorama"

    def __init__(self, data):
        self.panorama = p = Panorama(data)
        self.centers, self.lens = np.array(p.centers), np.array(p.lens)
        self.between = p.turns[1] @ p.turns[0].T
        # directions on the field (x to the right, y away from the camera, z up) -> each eye's, if it looks along y
        self.facing = [t @ np.array([[1.0, 0, 0], [0, 0, -1], [0, 1, 0]]) for t in p.turns]
        self.joint = np.array([[p.join, y] for y in np.arange(330, p.height, 45)], float)

    def to_eyes(self, points, force=None):
        """(which eye, position in its picture) of points in the stitched picture."""
        eye = points[:, 0] >= self.panorama.join
        if force is not None:
            eye = np.full(len(points), bool(force))
        spots = [np.stack(self.panorama.spots(points[:, 0], points[:, 1], e)[:2], 1) for e in (0, 1)]
        return eye.astype(int), np.where(eye[:, None], spots[1], spots[0])


class Stitch:
    layout, lens, between = "cut", None, None  # not in these calibrations
    centers = np.array(EYE_CENTERS)

    def __init__(self, path):
        c = json.load(open(path, encoding="utf-8"))
        assert not c["fisheye_enabled"] and not any((c.get("lens") or {}).get(k) for k in ("k1", "k2"))
        self.w, self.h = c["half_size"]
        self.offset, self.crop = c["canvas_offset"], c["crop"]
        self.seam, self.residual = np.array(c["seam"]), c["residual"]
        self.back = np.linalg.inv(np.array(c["transform"]))

    def to_eyes(self, points, force=None):
        """(which eye, position in that half) of points in the stitched picture."""
        x = points[:, 0] + self.crop[0]
        y = points[:, 1] + self.crop[1]
        eye = x >= self.seam[np.clip(y.round().astype(int), 0, len(self.seam) - 1)]
        if force is not None:
            eye = np.full(len(x), bool(force))
        qx, qy = x - self.offset[0], y - self.offset[1]
        # Same as build_right_map() in stereo_stitch.py.
        x0, y0, x1, y1 = self.residual["bbox"]
        u, v = np.clip(qx, x0, x1) / self.w, np.clip(qy, y0, y1) / self.h
        terms = np.stack([np.ones_like(u), u, v, u * u, u * v, v * v], -1)
        fade = np.clip(1 - (qx - self.w) / (0.45 * self.w), 0, 1)
        right = np.stack([qx + terms @ self.residual["cx"] * fade, qy + terms @ self.residual["cy"] * fade, np.ones_like(qx)])
        a, b, c = self.back @ right
        return eye.astype(int), np.where(eye[:, None], np.stack([a / c, b / c], 1), np.stack([qx, qy], 1))


def trace(image, points, color, reach=9, spacing=25):
    """Exact points on a painted line, from a rough outline of it."""
    b, g, r = cv2.split(cv2.GaussianBlur(image, (3, 3), 0).astype(np.float32))
    score = SCORE[color](b, g, r)
    out, offsets = [], np.arange(-reach, reach + 0.1, 0.5)
    for p, q in zip(points, points[1:]):
        p, q = np.array(p, float), np.array(q, float)
        length = np.hypot(*(q - p))
        across = np.array([-(q - p)[1], (q - p)[0]]) / length
        for s in np.linspace(0.08, 0.92, max(3, int(length / spacing))):
            spots = (p + s * (q - p) + offsets[:, None] * across).astype(np.float32)
            values = cv2.remap(score, spots[:, 0][None], spots[:, 1][None], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)[0]
            strong = values > (values.min() + values.max()) / 2
            if np.ptp(values) > 14 and not strong[0] and not strong[-1]:
                out.append(p + s * (q - p) + across * offsets[strong].mean())
    return np.array(out)


def turn(yaw, pitch, roll):
    cy, sy, cp, sp, cr, sr = np.cos(yaw), np.sin(yaw), np.cos(pitch), np.sin(pitch), np.cos(roll), np.sin(roll)
    right, ahead, up = np.array([cy, -sy, 0]), np.array([sy * cp, cy * cp, sp]), np.array([-sy * sp, -cy * sp, cp])
    return np.stack([cr * right + sr * up, sr * right - cr * up, ahead])


def angles_of(facing):
    """yaw, pitch and roll of a 3x3 rotation: the opposite of turn()."""
    ahead = facing[2]
    yaw, pitch = np.arctan2(ahead[0], ahead[1]), np.arcsin(ahead[2])
    straight = turn(yaw, pitch, 0)
    return np.array([yaw, pitch, np.arctan2(-facing[0] @ straight[1], facing[0] @ straight[0])])


def facing(angles):
    """angles: yaw, pitch and roll, or already a 3x3 rotation."""
    return angles if np.ndim(angles) == 2 else turn(*angles)


def project(world, place, angles, lens, center):
    x, y, z = facing(angles) @ (world - place).T
    flat = np.hypot(x, y) + 1e-9
    angle = np.arctan2(flat, z)
    bent = angle * (1 + lens[2] * angle**2 + lens[3] * angle**4) * 1000 * lens[0]
    return np.stack([center[0] + lens[1] * bent * x / flat, center[1] + bent * y / flat], 1)


def to_ground(points, place, angles, lens, center, height=0.0):
    """Where the line of sight through each point meets the ground (nan: it doesn't)."""
    px, py = (points[:, 0] - center[0]) / lens[1], points[:, 1] - center[1]
    r = np.hypot(px, py) + 1e-9
    table = np.linspace(0, 1.5, 3000)
    bent = np.maximum.accumulate(table * (1 + lens[2] * table**2 + lens[3] * table**4) * 1000 * lens[0])
    angle = np.interp(r, bent, table)
    rays = np.stack([np.sin(angle) * px / r, np.sin(angle) * py / r, np.cos(angle)], 1) @ facing(angles)
    reach = np.where(rays[:, 2] < -1e-4, (height - place[2]) / np.minimum(rays[:, 2], -1e-4), np.nan)
    return place[:2] + reach[:, None] * rays[:, :2]


def distance(points, curve):
    a, d = curve[:-1], np.diff(curve, axis=0)
    s = np.clip(((points[:, None] - a) * d).sum(2) / ((d**2).sum(1) + 1e-9), 0, 1)
    gap = points[:, None] - a - s[..., None] * d
    return np.sqrt((gap**2).sum(2).min(1) + 1e-6)


def draw(folder, image, ground, value):
    """field.json: the outline of the field. map.png: that outline and a 5-yard grid, for checking."""
    middle = np.array([value["length"], value["width"]]) / 2
    field = (np.abs(np.nan_to_num(ground, nan=1e3) - middle) < middle).all(2).astype(np.uint8)
    field = cv2.morphologyEx(field, cv2.MORPH_CLOSE, np.ones((9, 9)))
    shapes, _ = cv2.findContours(field, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    outline = cv2.approxPolyDP(max(shapes, key=cv2.contourArea), 1.5, True)[:, 0]
    with open(folder + "/field.json", "w", encoding="utf-8") as f:
        json.dump({"outline": outline.tolist()}, f)
    for axis in (0, 1):
        cell = np.floor(np.nan_to_num(ground[..., axis], nan=-99) / 5 + 1e-6)
        edge = (cell != np.roll(cell, 1, 1)) | (cell != np.roll(cell, 1, 0))
        image[cv2.dilate((edge & (field > 0)).astype(np.uint8), np.ones((2, 2))) > 0] = (255, 0, 255)
    cv2.polylines(image, [outline], True, (0, 255, 255), 2)
    cv2.imwrite(folder + "/map.png", image)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder")
    ap.add_argument("--stitch", required=True)
    ap.add_argument("--shape", type=float, help="fix the width/height ratio of a pixel")
    ap.add_argument("--known", default="box=10", help="what's measured, e.g. box=10,width=30")
    ap.add_argument("--camera", help="folder with the map.npz of a field that was filmed with the same camera")
    args = ap.parse_args()
    old = np.load(args.camera + "/map.npz") if args.camera else None
    folder, stitch = args.folder, open_stitch(args.stitch)
    if stitch.lens is not None:  # the calibration knows the camera
        old = {"lens": stitch.lens, "centers": stitch.centers, "angles": [angles_of(m) for m in stitch.facing]}
    image = cv2.imread(folder + "/empty_field.png")
    setup = json.load(open(folder + "/lines.json"))
    known = {k: float(v) for k, v in (item.split("=") for item in args.known.split(","))}
    free = {k: v for k, v in setup["guess"].items() if k not in known}
    traced = []
    for ln in setup["lines"]:
        points = trace(image, ln["points"], ln["color"], ln.get("reach", 9))
        traced.append((ln, points, *stitch.to_eyes(points)))
    corners = [(c, *stitch.to_eyes(np.array([c["pixel"]], float))) for c in setup["corners"]]

    # Where the two pictures meet, both eyes see the same grass.
    if stitch.lens is not None:
        joint = stitch.joint
    else:
        rows = np.arange(330, image.shape[0], 45)
        joint = np.stack([stitch.seam[rows + stitch.crop[1]] - stitch.crop[0], rows], 1).astype(float)
    joint = [stitch.to_eyes(joint, e)[1] for e in (0, 1)]

    def level(rule, value):
        return eval(rule, {"__builtins__": {}}, value) if isinstance(rule, str) else rule

    def unpack(p):
        centers = stitch.centers + p[13:17].reshape(2, 2) * 100
        return p[:3], (p[3:6], p[6:9]), p[9:13], centers, dict(known, **dict(zip(free, p[17:])))

    def errors(p, detail=False):
        place, angles, lens, centers, value = unpack(p)
        out, parts = [], []
        for ln, _, eye, spots in traced:
            world = np.zeros((90, 3))
            if ln["axis"] == "circle":
                around = np.linspace(*np.radians(ln["degrees"]), 90)
                world[:, 0] = level(ln["x"], value) + level(ln["radius"], value) * np.cos(around)
                world[:, 1] = level(ln["y"], value) + level(ln["radius"], value) * np.sin(around)
            else:
                a, b = (0, 1) if ln["axis"] == "x" else (1, 0)
                world[:, a] = level(ln["at"], value)
                world[:, b] = np.linspace(level(ln["from"], value), level(ln["to"], value), 90)
            every = [distance(spots[eye == e], project(world, place, angles[e], lens, centers[e])) for e in (0, 1) if (eye == e).any()]
            out += every
            parts.append((ln["name"], np.concatenate(every)))
        for corner, eye, spot in corners:
            world = np.array([[level(corner["x"], value), level(corner["y"], value), 0.0]])
            out.append((project(world, place, angles[eye[0]], lens, centers[eye[0]]) - spot)[0])
            parts.append((f"corner {corner['pixel']}", np.abs(out[-1])))
        meet = np.nan_to_num(to_ground(joint[0], place, angles[0], lens, centers[0]), nan=1e3)
        meet = project(np.column_stack([meet, np.zeros(len(meet))]), place, angles[1], lens, centers[1])
        out.append(np.hypot(*(meet - joint[1]).T) * 0.7)
        parts.append(("where the eyes meet", out[-1] / 0.7))
        if detail:
            return parts
        soft = np.concatenate([p[13:17] * 100 / 25, lens[2:] * 2])  # weak preferences
        if args.shape:
            soft = np.append(soft, (lens[1] - args.shape) * 1000)
        if old is not None:  # the lenses are the same, and so is how the eyes are fixed to each other
            twist = facing(angles[1]) @ facing(angles[0]).T @ between.T
            twist = np.degrees([twist[2, 1] - twist[1, 2], twist[0, 2] - twist[2, 0], twist[1, 0] - twist[0, 1]]) / 2
            soft = np.concatenate([(lens / old["lens"] - 1) / 0.005 * 3, (centers - old["centers"]).ravel() / 4 * 3, twist * 3])
        return np.concatenate([np.minimum(np.concatenate(out), 400), soft])

    best, starts = None, ((5.0, 0.4), (7.0, 0.55))
    if old is not None:
        between = facing(old["angles"][1]) @ facing(old["angles"][0]).T
        moved = (old["centers"] - stitch.centers).ravel() / 100
        starts = ((4.0, 0),)
    for up, wide in starts:
        start = np.array([setup["guess"]["length"] / 2, -3, up, -wide, -0.3, 0, wide, -0.3, 0, 1.2, 0.9, 0, 0, 0, 0, 0, 0, *free.values()])
        if old is not None:
            start[3:9], start[9:13], start[13:17] = np.ravel(old["angles"]), old["lens"], moved
        fit = least_squares(errors, start, loss="soft_l1", f_scale=3, x_scale="jac", max_nfev=300 if old is None else 60)
        print(f"cost {fit.cost:.0f}", {k: round(float(v), 2) for k, v in zip(free, fit.x[17:])}, flush=True)
        if best is None or fit.cost < best.cost:
            best = fit
    place, angles, lens, centers, value = unpack(best.x)
    print("camera at", place.round(2), "| lens", lens.round(3), "| centers", centers.round(0).tolist())
    for name, off in errors(best.x, True):
        print(f"  {name:24s} off by median {np.median(off):4.1f} px, worst {off.max():5.1f} ({len(off)} points)")

    height, width = image.shape[:2]
    v, u = np.mgrid[0:height, 0:width]
    eye, spots = stitch.to_eyes(np.stack([u.ravel(), v.ravel()], 1).astype(float))
    ground = np.full((height * width, 2), np.nan)
    for e in (0, 1):
        ground[eye == e] = to_ground(spots[eye == e], place, angles[e], lens, centers[e])
    print({k: round(float(v), 2) for k, v in value.items()})
    value.setdefault("width", 60.0)  # no line at the far side: say it with --known
    ground = ground.reshape(height, width, 2).astype(np.float32)
    np.savez_compressed(folder + "/map.npz", ground=ground, place=place, angles=np.array(angles), lens=lens,
                        centers=centers, sizes=json.dumps(value), stitch=args.stitch, layout=stitch.layout)
    draw(folder, image, ground, value)


if __name__ == "__main__":
    main()
