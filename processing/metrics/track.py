"""Step 2: follow each person on the field, and draw the result for checking.

    .venv\\Scripts\\python track.py clip1

Needs clip1/detections.npz from detect.py and clip1/field.json: the outline of the field in the
stitched picture, {"outline": [[x, y], ...]}. Writes clip1/tracks.npz and clip1/check.mp4.
"""

import argparse
import json
import os
import subprocess

import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment

LOST_S = 2.0  # how long someone may be hidden and still keep their number right away
JOIN_S = 6.0  # longer gaps, joined afterwards if color, place and speed fit
OTHER_TEAM = 20.0  # shirt colors further apart than this are never the same person
MAX_SPEED = 6.0  # body heights per second, roughly 30 km/h


def torso_color(frame, box):
    """Average shirt color (LAB) without the background at the sides."""
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    part = frame[int(y1 + 0.2 * h) : int(y1 + 0.5 * h) + 1, int(x1 + 0.3 * w) : int(x2 - 0.3 * w) + 1]
    if not part.size:
        return np.zeros(3, np.float32)
    lab = cv2.cvtColor(part, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    lab[:, 0] *= 100 / 255
    lab[:, 1:] -= 128
    return np.median(lab, axis=0)


def even_out(colors):
    """The same shirt looks pale far away and strong up close: limit how much strength counts."""
    strength = np.hypot(colors[:, 1], colors[:, 2])
    out = colors.copy()
    out[:, 0] *= 0.4
    out[:, 1:] *= (np.minimum(strength, 25) / np.maximum(strength, 1))[:, None]
    return out


def on_field(rows, outline, height):
    """Who stands on the field, with their feet in the picture (else the position is unknown)."""
    feet = np.stack([(rows[:, 1] + rows[:, 3]) / 2, rows[:, 4]], 1)
    inside = np.array([cv2.pointPolygonTest(outline, (float(x), float(y)), True) for x, y in feet])
    return (inside.reshape(-1) > -6) & (rows[:, 4] < height - 4) & (rows[:, 5] > 0.15)


def load(folder):
    info = json.load(open(os.path.join(folder, "clip.json"), encoding="utf-8"))
    outline = np.array(json.load(open(os.path.join(folder, "field.json")))["outline"], np.float32)
    rows = np.load(os.path.join(folder, "detections.npz"))["rows"]
    return info, outline, rows[on_field(rows, outline, info["height"])]


def add_colors(info, rows):
    cap = cv2.VideoCapture(info["video"])
    cap.set(cv2.CAP_PROP_POS_FRAMES, round(info["start"] * info["fps"]))
    colors, k = np.zeros((len(rows), 3), np.float32), 0
    for i in range(info["frames"]):
        if not cap.grab() or k == len(rows):
            break
        if k < len(rows) and rows[k, 0] == i:
            _, frame = cap.retrieve()
            while k < len(rows) and rows[k, 0] == i:
                colors[k] = torso_color(frame, rows[k, 1:5])
                k += 1
    return colors


class Track:
    def __init__(self, number, t, feet, height, color, row):
        self.number, self.color, self.height = number, color.copy(), height
        self.t, self.feet, self.speed = t, feet, np.zeros(2)
        self.rows = [row]

    def predict(self, t):
        return self.feet + self.speed * min(t - self.t, 0.7)

    def add(self, t, feet, height, color, row):
        dt = t - self.t
        self.speed = 0.75 * self.speed + 0.25 * (feet - self.feet) / dt
        self.t, self.feet = t, feet
        self.height = 0.8 * self.height + 0.2 * height
        self.color = 0.95 * self.color + 0.05 * color
        self.rows.append(row)


def follow(rows, colors, fps):
    live, done = [], []
    for i in np.unique(rows[:, 0]):
        t = i / fps
        idx = np.flatnonzero(rows[:, 0] == i)
        for old in [tr for tr in live if t - tr.t > LOST_S]:
            live.remove(old)
            done.append(old)
        free = list(live)
        for sure in (True, False):  # clear sightings first, then the doubtful ones
            some = [k for k in idx if (rows[k, 5] >= 0.45) == sure]
            if not some:
                continue
            feet = np.stack([(rows[some, 1] + rows[some, 3]) / 2, rows[some, 4]], 1)
            height = rows[some, 4] - rows[some, 2]
            used = set()
            if free:
                cost = np.full((len(free), len(some)), 1e3)
                for a, tr in enumerate(free):
                    gap = t - tr.t
                    size = tr.height
                    move = (feet - tr.predict(t)) / size * [1, 1.5]  # depth is foreshortened
                    dist = np.hypot(*move.T)
                    tint = np.linalg.norm(colors[some] - tr.color, axis=1) / 40
                    ok = (dist < 0.35 + 2.0 * gap) & (tint < OTHER_TEAM / 40) & (np.abs(np.log(height / size)) < 0.6)
                    cost[a, ok] = (dist + 0.5 * tint)[ok]
                for a, b in zip(*linear_sum_assignment(cost)):
                    if cost[a, b] < 1e3:
                        free[a].add(t, feet[b], height[b], colors[some[b]], some[b])
                        used.add(b)
                        free[a] = None
                free = [tr for tr in free if tr is not None]
            if sure:
                for b, k in enumerate(some):
                    if b not in used:
                        live.append(Track(0, t, feet[b], height[b], colors[k], k))
    return [tr for tr in done + live if len(tr.rows) >= 5]


def join(tracks, rows, colors, fps):
    """Connect the end of one track to the start of another across a longer gap."""
    tracks = sorted(tracks, key=lambda tr: tr.rows[0])
    shade = {id(tr): np.median(colors[tr.rows], axis=0) for tr in tracks}

    def spot(k):
        return np.array([(rows[k, 1] + rows[k, 3]) / 2, rows[k, 4]]), rows[k, 4] - rows[k, 2]

    while True:
        best = None
        for a in tracks:
            for b in tracks:
                gap = (rows[b.rows[0], 0] - rows[a.rows[-1], 0]) / fps
                if a is b or not 0 < gap <= JOIN_S:
                    continue
                (pa, ha), (pb, hb) = spot(a.rows[-1]), spot(b.rows[0])
                dist = np.hypot(*((pb - pa) * [1, 1.5])) / ((ha + hb) / 2)
                tint = np.linalg.norm(shade[id(a)] - shade[id(b)])
                if dist < 0.7 + 0.5 * MAX_SPEED * gap and tint < 12:
                    score = dist / (1 + gap) + tint / 20 + gap / 4
                    if best is None or score < best[0]:
                        best = score, a, b
        if best is None:
            return tracks
        _, a, b = best
        a.rows += b.rows
        shade[id(a)] = np.median(colors[a.rows], axis=0)
        tracks = [tr for tr in tracks if tr is not b]


def group(lab):
    """Shirt color as a word."""
    light, a, b = lab
    if a > 30 and b > 0:
        return "red"
    if light > 62:
        return "white"
    return "blue" if b < -20 or (b < -8.5 and light > 28) else "dark"


PAINT = {"blue": (255, 120, 30), "white": (255, 255, 255), "red": (60, 60, 255), "dark": (60, 200, 255)}


def draw(folder, info, outline, rows, tracks, names, seconds):
    at = {}
    for tr in tracks:
        for k in tr.rows:
            at.setdefault(int(rows[k, 0]), []).append((tr, k))
    cap = cv2.VideoCapture(info["video"])
    cap.set(cv2.CAP_PROP_POS_FRAMES, round(info["start"] * info["fps"]))
    size = (info["width"] // 4 * 2, info["height"] // 4 * 2)
    out = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", "%dx%d" % size]
        + ["-r", str(info["fps"] / info["every"]), "-i", "-", "-c:v", "libx264", "-crf", "20"]
        + ["-preset", "veryfast", "-pix_fmt", "yuv420p", os.path.join(folder, "check.mp4")],
        stdin=subprocess.PIPE,
    )
    trail = {}
    for i in range(min(info["frames"], round(seconds * info["fps"]))):
        if not cap.grab():
            break
        if i % info["every"]:
            continue
        _, frame = cap.retrieve()
        frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
        cv2.polylines(frame, [(outline / 2).astype(int)], True, (0, 220, 220), 1, cv2.LINE_AA)
        for tr, k in at.get(i, []):
            x1, y1, x2, y2 = (rows[k, 1:5] / 2).astype(int)
            paint = PAINT[names[tr.number]]
            points = trail.setdefault(tr.number, [])
            points.append((i, (x1 + x2) // 2, y2))
            recent = np.array([p[1:] for p in points if i - p[0] <= 2 * info["fps"]])
            cv2.polylines(frame, [recent], False, paint, 1, cv2.LINE_AA)
            cv2.rectangle(frame, (x1, y1), (x2, y2), paint, 1)
            for ink, thick in (((0, 0, 0), 4), (paint, 1)):
                cv2.putText(frame, str(tr.number), (x1, y1 - 4), 0, 0.55, ink, thick, cv2.LINE_AA)
        out.stdin.write(frame.tobytes())
    out.stdin.close()
    out.wait()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder")
    ap.add_argument("--no-video", action="store_true")
    args = ap.parse_args()
    info, outline, rows = load(args.folder)
    cache = os.path.join(args.folder, "colors.npz")
    colors = np.load(cache)["colors"] if os.path.exists(cache) else np.zeros((0, 3))
    if len(colors) != len(rows):
        colors = add_colors(info, rows)
        np.savez_compressed(cache, colors=colors)

    even = even_out(colors)
    pieces = follow(rows, even, info["fps"])
    before = len(pieces)
    tracks = [tr for tr in join(pieces, rows, even, info["fps"]) if len(tr.rows) >= 15]
    tracks.sort(key=lambda tr: -len(tr.rows))
    names = {}
    for number, tr in enumerate(tracks, 1):
        tr.number = number
        names[number] = group(np.median(colors[tr.rows], axis=0))
    steps = info["frames"] / info["every"]
    counts = np.bincount(np.searchsorted(np.unique(rows[:, 0]), rows[np.concatenate([tr.rows for tr in tracks]), 0]))
    print(f"{before} pieces joined into {len(tracks)} tracks; on the field at once: median {np.median(counts):.0f}")
    for tr in tracks:
        first, last = rows[tr.rows[0], 0] / info["fps"], rows[tr.rows[-1], 0] / info["fps"]
        lab = np.median(colors[tr.rows], axis=0).round()
        print(f"  {tr.number:3d} {names[tr.number]:6s} {first:5.1f}-{last:5.1f} s, seen {len(tr.rows) / steps:4.0%}  LAB {lab}")
    np.savez_compressed(
        os.path.join(args.folder, "tracks.npz"),
        rows=np.concatenate([np.column_stack([np.full(len(tr.rows), tr.number), rows[tr.rows]]) for tr in tracks]),
        names=np.array([names[n] for n in sorted(names)]),
    )
    if not args.no_video:
        draw(args.folder, info, outline, rows, tracks, names, 1e9)


if __name__ == "__main__":
    main()
