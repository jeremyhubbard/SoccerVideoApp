"""Position map: where on the field each player spent their time.

    .venv\\Scripts\\python positions.py game1

Needs the result of names.py. Writes positions.png and positions.json. In the map our team always
attacks to the right: the halves in which we defended the right goal are turned around. Which goal
that was shows from where our goalkeeper stood. In case the keeper wasn't found, say it yourself:

    .venv\\Scripts\\python positions.py game1 --defended left     (the goal we defended first)
"""

import argparse
import json
import os
import re

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from game import OUT_OF_SIGHT
from names import read_names

SMOOTH = 2.0  # yards; positions aren't more exact than that on the far side
STEP = 0.1  # seconds
RAMP = ["#ffffff", "#cce3fd", "#b6d5f8", "#9dc8f7", "#84b9f3", "#6aabf1", "#519ced", "#338ced", "#257de0", "#2370cd",
        "#1b64be", "#1757ac", "#0f4a96", "#0e3d7e"]  # one hue, light to dark: a little to a lot of time
INK, SOFT, LINE = "#191919", "#666666", "#b9b9b9"
TEAM = "Whole team"


def field_size(folder):
    """Length and width in yards."""
    file = str(np.load(os.path.join(folder, "state.npz"))["map"])
    if file.endswith(".json"):
        file = os.path.join(os.path.dirname(file), json.load(open(file, encoding="utf-8"))[0]["folder"], "map.npz")
    sizes = json.loads(str(np.load(file)["sizes"]))
    return np.array([sizes["length"], sizes["width"]])


def spells(folder, end):
    """[(from, to), ...] in seconds: the parts of the video in which was played."""
    breaks = read_names(os.path.join(folder, "names.txt"))[2]
    file = os.path.join(folder, "halftime.json")
    found = json.load(open(file, encoding="utf-8")) if os.path.exists(file) else None
    breaks = sorted([*breaks, *([found] if found else [])])
    out, start = [], 0.0
    for a, b in breaks:
        if a > start:
            out.append((start, a))
        start = max(start, b)
    return [*out, (start, end + 1)] if start < end else out


def defended_right(parts, keeper_t, keeper_x, length, first=None):
    """For every part of the game: did we defend the right goal?"""
    out = []
    for a, b in parts:
        x = keeper_x[(keeper_t >= a) & (keeper_t < b)]
        middle = np.median(x) / length if len(x) >= 200 else 0.5  # 20 seconds
        out.append(None if 0.3 < middle < 0.7 else bool(middle > 0.5))
    if None in out and first:  # the longest break is halftime
        rest = max(range(1, len(parts)), key=lambda n: parts[n][0] - parts[n - 1][1], default=len(parts))
        return [(first == "right") == (n < rest) for n in range(len(parts))]
    if None in out:
        a, b = parts[out.index(None)]
        raise SystemExit(
            f"can't tell which goal we defended from {a // 60:.0f}:{a % 60:02.0f} to {b // 60:.0f}:{b % 60:02.0f}. "
            "Check the times of both halves and the goalkeepers, or say which goal it was first with --defended left or right"
        )
    return out


def filled(t, place):
    """Positions at even times. Over short gaps the way is known well enough; longer ones are left out."""
    t, first = np.unique(t, return_index=True)
    place = place[first]
    out = []
    for s in np.split(np.arange(len(t)), np.flatnonzero(np.diff(t) > OUT_OF_SIGHT) + 1):
        even = np.arange(t[s[0]], t[s[-1]] + STEP / 2, STEP)
        out.append(np.column_stack([np.interp(even, t[s], place[s, i]) for i in (0, 1)]))
    return np.concatenate(out)


def density(place, size):
    """Share of the time per square yard, on a grid of half yards, seen from above (far side at the top)."""
    cells = np.ceil(size * 2).astype(int)
    grid, _, _ = np.histogram2d(place[:, 1], place[:, 0], bins=(cells[1], cells[0]), range=((0, size[1]), (0, size[0])))
    grid = cv2.GaussianBlur(grid, (0, 0), SMOOTH * 2, borderType=cv2.BORDER_REFLECT)
    return grid[::-1] / grid.sum() * 4


def colored(grid, most, shape):
    grid = np.clip(cv2.resize(grid, shape, interpolation=cv2.INTER_LINEAR) / most, 0, 1) * (len(RAMP) - 1)
    ramp = np.array([[int(c[i : i + 2], 16) for i in (1, 3, 5)] for c in RAMP], float)
    return Image.fromarray(np.stack([np.interp(grid, np.arange(len(RAMP)), ramp[:, i]) for i in range(3)], -1).round().astype(np.uint8))


def draw(file, people, size):
    """people: [(name, minutes or None, positions)]"""
    font = {s: ImageFont.load_default(s) for s in (22, 26, 34, 44)}
    maps = [density(place, size) for _, _, place in people]
    # The same colors for everybody. Goalkeepers stand still much more, they'd make all others pale.
    most = max(np.percentile(m, 99.5) for (name, _, _), m in zip(people, maps) if not name.startswith("GK"))
    wide, columns, gap = 560, min(4, len(people)), 44
    high = round(wide * size[1] / size[0])
    lines = -(-len(people) // columns)
    top, below = 190, 104
    sheet = Image.new("RGB", (columns * (wide + gap) + gap, top + lines * (high + below) + 30), "white")
    pen = ImageDraw.Draw(sheet)
    pen.text((gap, 26), "Where each player spent their time", INK, font[44])
    pen.text((gap, 84), "Our team attacks to the right in both halves. The dot is the average position. The numbers show the share of the time in each third.", SOFT, font[26])
    pen.text((gap, 134), "Little time", SOFT, font[26])
    left = gap + 140
    for i in range(300):
        color = colored(np.full((2, 2), i / 299), 1, (1, 1)).getpixel((0, 0))
        pen.line([(left + i, 138), (left + i, 160)], color)
    pen.rectangle([left - 1, 137, left + 300, 161], outline=LINE)
    pen.text((left + 316, 134), "A lot of time", SOFT, font[26])
    out = []
    for n, ((name, minutes, place), grid) in enumerate(zip(people, maps)):
        x, y = gap + n % columns * (wide + gap), top + n // columns * (high + below) + 44
        title = name.replace("GK", "Goalkeeper") if name.startswith("GK") else name
        pen.text((x, y - 42), title, INK, font[34])
        if minutes:
            pen.text((x + wide, y - 34), f"{minutes:.0f} min", SOFT, font[26], anchor="ra")
        sheet.paste(colored(grid, most, (wide, high)), (x, y))
        for third in (1, 2):
            for v in range(0, high, 14):
                pen.line([(x + wide * third // 3, y + v), (x + wide * third // 3, y + v + 6)], LINE, 1)
        pen.rectangle([x, y, x + wide, y + high], outline="#8a8a8a", width=2)
        a, b = place.mean(0) / size
        a, b = x + a * wide, y + (1 - b) * high
        pen.ellipse([a - 11, b - 11, a + 11, b + 11], fill="white")
        pen.ellipse([a - 8, b - 8, a + 8, b + 8], fill=INK)
        shares = np.histogram(place[:, 0], bins=3, range=(0, size[0]))[0] / len(place)
        for third, (share, word) in enumerate(zip(shares, ("own third", "middle", "front third"))):
            pen.text((x + wide * (third + 0.5) / 3, y + high + 6), f"{share:.0%} {word}", SOFT, font[22], anchor="ma")
        out.append({"player": name, "average": [round(float(v), 1) for v in place.mean(0)],
                    "thirds": [round(float(s), 3) for s in shares], "seconds": round(len(place) * STEP)})
    sheet.save(file)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder")
    ap.add_argument("--defended", choices=["left", "right"], help="the goal we defended first, in case it can't be told from the goalkeeper")
    args = ap.parse_args()
    data, size = np.load(os.path.join(args.folder, "final.npz")), field_size(args.folder)
    info = json.load(open(next(os.path.join(args.folder, p, "clip.json") for p in sorted(os.listdir(args.folder))
                               if os.path.exists(os.path.join(args.folder, p, "clip.json"))), encoding="utf-8"))
    names, rows = [str(n) for n in data["names"]], data["rows"]
    rows = rows[np.isfinite(rows[:, -2:]).all(1)]
    who, t, place = rows[:, 0].astype(int), rows[:, 1] / info["fps"], np.clip(rows[:, -2:], 0, size)
    keeper = np.isin(who, [q for q, name in enumerate(names) if name.startswith("GK")])
    parts = [(a, b) for a, b in spells(args.folder, t.max()) if ((t >= a) & (t < b)).any()]
    turned = defended_right(parts, t[keeper], place[keeper, 0], size[0], args.defended)
    for (a, b), right in zip(parts, turned):
        print(f"{a // 60:.0f}:{a % 60:02.0f} to {b // 60:.0f}:{b % 60:02.0f}: we defended the {'right' if right else 'left'} goal")
    minutes = {}
    for line in open(os.path.join(args.folder, "final.txt"), encoding="utf-8"):
        found = re.match(r"\s*(.+?): on the field\s+([\d.]+) min", line)
        if found:
            minutes[found[1]] = float(found[2])
    people = []
    for q, name in enumerate(names):
        some = []
        for (a, b), right in zip(parts, turned):
            k = (who == q) & (t >= a) & (t < b)
            if k.any():
                way = filled(t[k], place[k])
                some.append(size - way if right else way)
        if some:
            people.append((name, minutes.get(name), np.concatenate(some)))
    people.sort(key=lambda p: (p[0].startswith("GK"), len(p[0]), p[0]))
    team = [p[2] for p in people if not p[0].startswith("GK")]
    people.insert(0, (TEAM, None, np.concatenate(team)))
    out = draw(os.path.join(args.folder, "positions.png"), people, size)
    with open(os.path.join(args.folder, "positions.json"), "w", encoding="utf-8") as f:
        json.dump({"size": size.round(1).tolist(), "players": out}, f, indent=1)
    for p in out:
        print(f"{p['player']:>10}: own third {p['thirds'][0]:4.0%}, middle {p['thirds'][1]:4.0%}, front third {p['thirds'][2]:4.0%}")


if __name__ == "__main__":
    main()
