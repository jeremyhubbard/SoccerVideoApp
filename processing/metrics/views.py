"""Did somebody bump the camera? Finds the moments and measures the field again for every position.

    .venv\\Scripts\\python views.py VIDEO game2 --known clip1 --stitch ..\\VideoEditingScripts\\config_video3_homography.json --from 13:00 --to 58:00
    .venv\\Scripts\\python views.py VIDEO game2 --check

Needs game2/empty_field.png and game2/corners.json (see locate_field.py). For every position of the
camera it makes game2/view1, game2/view2, ... with the field outline and measurements, and
game2/views.json with the times. With --check it only tells whether the camera moved.
"""

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

from detect_game import clock

STEP = 30  # seconds between two looks at the camera
MOVED = 2.0  # px, for at least half of the spots
HALF, REACH = (32, 22), (32, 26)  # size of a spot, and how far it can move, px


def spots(gray):
    """Sharp marks spread over the picture: line corners, posts, windows."""
    strength = cv2.cornerMinEigenVal(cv2.GaussianBlur(gray, (0, 0), 1.5), 9)
    height, width = gray.shape
    out = []
    for x in np.linspace(80, width - 80, 13).astype(int):
        for y in np.linspace(60, height * 0.75, 4).astype(int):
            x2, y2 = min(x + 290, width - 80), min(y + 230, height - 60)
            part = strength[y:y2, x:x2]
            if part.size and part.max() > 0:
                b, a = np.unravel_index(part.argmax(), part.shape)
                out.append((x + a, y + b))
    return out


def shift(before, now, x, y):
    """How far the surroundings of (x, y) moved; nan if they can't be found."""
    (w, h), (i, j) = HALF, REACH
    if x < w or y < h or x + w > before.shape[1] or y + h > before.shape[0]:
        return np.nan, np.nan
    left, top = max(0, x - w - i), max(0, y - h - j)
    found = cv2.matchTemplate(now[top : y + h + j, left : x + w + i], before[y - h : y + h, x - w : x + w], cv2.TM_CCOEFF_NORMED)
    _, best, _, (a, b) = cv2.minMaxLoc(found)
    return (left + a - (x - w), top + b - (y - h)) if best > 0.75 else (np.nan, np.nan)


def picture(video, second):
    cap = cv2.VideoCapture(video)
    cap.set(cv2.CAP_PROP_POS_FRAMES, round(second * cap.get(cv2.CAP_PROP_FPS)))
    ok, frame = cap.read()
    cap.release()
    return frame if ok else None


def differ(a, b):
    gap = np.hypot(*(a - b).T)
    gap = gap[np.isfinite(gap)]
    return len(gap) >= 5 and np.median(gap) > MOVED


def positions(video, reference, begin, end):
    """[(from, to), ...]: stretches in which the camera stood still."""
    marks = spots(reference)

    def look(second):
        frame = picture(video, second)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame is not None else reference * 0
        return np.array([shift(reference, gray, x, y) for x, y in marks], float)

    with ThreadPoolExecutor(6) as pool:
        times = np.arange(begin, end - 1, STEP, dtype=float)
        seen = list(pool.map(look, times))
        groups = [[0]]
        for k in range(1, len(times)):
            if differ(seen[groups[-1][0]], seen[k]):
                groups.append([k])
            else:
                groups[-1].append(k)
        groups = [g for g in groups if len(g) > 1] or [list(range(len(times)))]  # a single one: just moving
        edges, moves = [float(begin)], []
        for old, new in zip(groups, groups[1:]):
            finer = np.arange(times[old[-1]], times[new[0]] + 0.1, 2.0)
            near = list(pool.map(look, finer))
            other = [differ(one, seen[new[len(new) // 2]]) for one in near]
            last = max((i for i, o in enumerate(other) if o), default=-1)  # from the next look on, it stood still
            edges.append(float(finer[min(last + 1, len(finer) - 1)]))
            moves.append(np.nanmedian(np.abs(seen[new[len(new) // 2]] - seen[old[len(old) // 2]]), axis=0))
    return list(zip(edges, [*edges[1:], float(end)])), moves


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("video")
    ap.add_argument("folder")
    ap.add_argument("--known")
    ap.add_argument("--stitch")
    ap.add_argument("--from", dest="begin", type=clock, default=0)
    ap.add_argument("--to", dest="end", type=clock)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    cap = cv2.VideoCapture(args.video)
    length = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) / max(1, cap.get(cv2.CAP_PROP_FPS)))
    end = min(args.end or length, length)
    if not args.check and not (args.known and args.stitch):
        ap.error("--known and --stitch are needed to measure the field")
    reference = cv2.cvtColor(cv2.imread(args.folder + "/empty_field.png"), cv2.COLOR_BGR2GRAY)
    found, moves = positions(args.video, reference, args.begin, end)
    for (a, b), move in zip(found, [None, *moves]):
        print(f"{a // 60:.0f}:{a % 60:02.0f} to {b // 60:.0f}:{b % 60:02.0f}", "" if move is None else f"after moving by {move.round(1)} px", flush=True)
    if args.check:
        return
    corners, views = json.load(open(args.folder + "/corners.json")), []
    for n, (a, b) in enumerate(found, 1):
        folder = f"{args.folder}/view{n}"
        os.makedirs(folder, exist_ok=True)
        with ThreadPoolExecutor(6) as pool:
            shots = [p for p in pool.map(lambda s: picture(args.video, s), np.linspace(a + 2, b - 2, 24)) if p is not None]
        empty = np.empty_like(shots[0])
        for y in range(0, len(empty), 64):  # in strips, to save memory
            empty[y : y + 64] = np.median([p[y : y + 64] for p in shots], axis=0)
        cv2.imwrite(folder + "/empty_field.png", empty)
        gray, here = cv2.cvtColor(empty, cv2.COLOR_BGR2GRAY), []
        for c in corners:
            x, y = c["pixel"]
            dx, dy = shift(reference, gray, round(x), round(y))
            if np.isfinite(dx):
                here.append({**c, "pixel": [x + int(dx), y + int(dy)]})
        if len(here) < 4:
            sys.exit(f"only {len(here)} corners found again in {folder}/empty_field.png")
        json.dump(here, open(folder + "/corners.json", "w"))
        print(f"\nview{n}:", flush=True)
        subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "locate_field.py"), folder,
                        "--known", args.known, "--stitch", args.stitch], check=True)
        views.append({"from": a, "to": b, "folder": f"view{n}"})
    json.dump(views, open(args.folder + "/views.json", "w"), indent=1)


if __name__ == "__main__":
    main()
