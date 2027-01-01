"""A new camera position on a field that was measured before: a few corners are enough.

    .venv\\Scripts\\python locate_field.py game2 --known clip1 --stitch ..\\..\\calibrations\\NAME.json

Needs game2/empty_field.png (empty_field.py) and game2/corners.json, where some corners of the
field are in that picture: [{"x": 0, "y": "edge", "pixel": [497, 475]}, ...]. The known folder has
lines.json and map.npz from fit_field.py: the painted lines, the sizes of the field and the lens.
From the corners the script finds the painted lines by itself and uses them to be exact.
Writes map.npz, map.png (a 5-yard grid, for checking) and field.json (the outline).
"""

import argparse
import json

import cv2
import numpy as np
from scipy.optimize import least_squares
from scipy.spatial import cKDTree

from fit_field import open_stitch, distance, draw, project, to_ground, trace, turn


def level(rule, value):
    return eval(rule, {"__builtins__": {}}, value) if isinstance(rule, str) else rule


def curve(line, value, n=120):
    """A painted line as positions on the field."""
    world = np.zeros((n, 3))
    if line["axis"] == "circle":
        around = np.linspace(*np.radians(line["degrees"]), n)
        world[:, 0] = level(line["x"], value) + level(line["radius"], value) * np.cos(around)
        world[:, 1] = level(line["y"], value) + level(line["radius"], value) * np.sin(around)
    else:
        a, b = (0, 1) if line["axis"] == "x" else (1, 0)
        world[:, a] = level(line["at"], value)
        world[:, b] = np.linspace(level(line["from"], value), level(line["to"], value), n)
    return world


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder")
    ap.add_argument("--known", required=True)
    ap.add_argument("--stitch", required=True)
    args = ap.parse_args()
    folder, stitch = args.folder, open_stitch(args.stitch)
    image = cv2.imread(folder + "/empty_field.png")
    clean = image.copy()
    height, width = image.shape[:2]
    old = np.load(args.known + "/map.npz")
    value = json.loads(str(old["sizes"]))
    lines = json.load(open(args.known + "/lines.json"))["lines"]
    corners = json.load(open(folder + "/corners.json"))
    spots = [stitch.to_eyes(np.array([c["pixel"]], float)) for c in corners]
    places = np.array([[level(c["x"], value), level(c["y"], value), 0.0] for c in corners])
    if stitch.lens is not None:  # the calibration knows the camera. Otherwise it's the one the known field was measured with
        lens_then, centers_then, between = stitch.lens, stitch.centers, stitch.between
    else:
        lens_then, centers_then = old["lens"], old["centers"]
        between = turn(*old["angles"][1]) @ turn(*old["angles"][0]).T  # the eyes are fixed to each other
    v, u = np.mgrid[0:height:4, 0:width:4]
    coarse = np.stack([u.ravel(), v.ravel()], 1).astype(float)
    coarse_eye, coarse_spot = stitch.to_eyes(coarse)

    def camera(p):
        """place, facing of both eyes, lens, centers. p: place, angles, then small changes."""
        left = turn(*p[3:6])
        right = turn(*p[6:9] * 0.01) @ turn(0, 0, 0).T @ between @ left
        return p[:3], (left, right), lens_then * (1 + 0.01 * p[9:13]), centers_then + p[13:17].reshape(2, 2)

    def corner_errors(cam):
        place, eyes, lens, centers = cam
        out = [project(w[None], place, eyes[e[0]], lens, centers[e[0]])[0] - s[0] for w, (e, s) in zip(places, spots)]
        return np.concatenate(out)

    def positions(cam, eye, spot):
        place, eyes, lens, centers = cam
        ground = np.full((len(spot), 2), np.nan)
        for e in (0, 1):
            ground[eye == e] = to_ground(spot[eye == e], place, eyes[e], lens, centers[e])
        return ground

    # 1. Only the corners: where does the camera stand, and which way does it look?
    full = np.zeros(17)
    best = None
    for yaw in (-0.9, -0.55, -0.2):
        for x in (0.35, 0.5, 0.65):
            start = np.array([value["length"] * x, -2, 4, yaw, -0.32, -0.2])
            fit = least_squares(lambda q: corner_errors(camera(np.concatenate([q, full[6:]]))), start, x_scale="jac", loss="soft_l1", f_scale=10, max_nfev=200)
            if best is None or fit.cost < best.cost:
                best = fit
    full[:6] = best.x
    off = np.hypot(*corner_errors(camera(full)).reshape(-1, 2).T)
    print("corners alone: camera at", full[:3].round(2), "corners off by", off.round(1), "px")

    # 2. Look for the painted lines near where they should be, and fit those; closer each time.
    for reach in (26, 14, 9):
        ground = positions(camera(full), coarse_eye, coarse_spot)
        fine = np.isfinite(ground).all(1) & (np.abs(ground) < 90).all(1)
        tree = cKDTree(ground[fine])
        traced = []
        for line in lines:
            world = curve(line, value)
            gap, k = tree.query(world[:, :2])
            pixel = coarse[fine][k]
            seen = (gap < 0.6) & (pixel > 12).all(1) & (pixel < [width - 12, height - 12]).all(1)
            pixel = pixel[seen]
            if len(pixel) < 8:
                continue
            step = np.r_[True, np.hypot(*np.diff(pixel, axis=0).T) > 0]
            pixel = pixel[step]
            far = np.r_[0, np.cumsum(np.hypot(*np.diff(pixel, axis=0).T))]
            if far[-1] < 60:
                continue
            even = np.linspace(0, far[-1], max(2, int(far[-1] / 60)) + 1)
            rough = np.stack([np.interp(even, far, pixel[:, i]) for i in (0, 1)], 1)
            points = trace(clean, rough.tolist(), line["color"], max(reach, line.get("reach", 9)))
            if len(points) >= 4:
                traced.append((line["name"], world, points, *stitch.to_eyes(points)))

        def errors(p, detail=False):
            cam = camera(p)
            place, eyes, lens, centers = cam
            out = []
            for name, world, _, eye, spot in traced:
                for e in (0, 1):
                    if (eye == e).any():
                        gaps = distance(spot[eye == e], project(world, place, eyes[e], lens, centers[e]))
                        out.append((name, gaps))
            if detail:
                return out
            soft = np.concatenate([p[6:9] / 1.0, p[9:13] / 0.5, p[13:17] / 4.0]) * 3  # the camera itself is the same
            return np.concatenate([np.minimum(g, 3 * reach) for _, g in out] + [corner_errors(cam) * 0.5, soft])

        fit = least_squares(errors, full, loss="soft_l1", f_scale=2, x_scale="jac", max_nfev=200)
        full = fit.x
    place, eyes, lens, centers = cam = camera(full)
    print("with the lines: camera at", place.round(2), "| eyes changed by", (full[6:9] * 0.57).round(2), "degrees | lens", full[9:13].round(2), "%")
    for name, gaps in errors(full, True):
        print(f"  {name:22s} off by median {np.median(gaps):4.1f} px, 9 of 10 within {np.percentile(gaps, 90):5.1f} ({len(gaps)} points)")
    print("  corners off by", np.hypot(*corner_errors(cam).reshape(-1, 2).T).round(1), "px")

    v, u = np.mgrid[0:height, 0:width]
    ground = positions(cam, *stitch.to_eyes(np.stack([u.ravel(), v.ravel()], 1).astype(float)))
    ground = ground.reshape(height, width, 2).astype(np.float32)
    np.savez_compressed(folder + "/map.npz", ground=ground, place=place, angles=np.array(eyes), lens=lens,
                        centers=centers, sizes=json.dumps(value), stitch=args.stitch, layout=stitch.layout)
    draw(folder, image, ground, value)


if __name__ == "__main__":
    main()
