"""Make a measured field available in the app, so that new games there only need a few clicks.

    .venv\\Scripts\\python add_field.py bu16_b ..\\SoccerVideoApp\\fields\\bu16 --name "BU16 hall" --spots spots.json

bu16_b was measured with fit_field.py. spots.json lists easy places to click, such as line corners:
[{"text": "left blue box, corner", "x": "bleft", "y": "btop"}, ...], in the names used in lines.json.
Writes the lines and the lens (no picture of the hall, because it could show people).
"""

import argparse
import json
import os

import numpy as np

from locate_field import curve, level


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("known")
    ap.add_argument("out")
    ap.add_argument("--name", required=True)
    ap.add_argument("--spots", required=True)
    args = ap.parse_args()
    data = np.load(args.known + "/map.npz")
    lines = json.load(open(args.known + "/lines.json", encoding="utf-8"))["lines"]
    value = json.loads(str(data["sizes"]))
    size = [value["length"], value["width"]]
    os.makedirs(args.out, exist_ok=True)
    np.savez_compressed(args.out + "/map.npz", **{k: data[k] for k in ("place", "angles", "lens", "centers", "sizes")})
    json.dump({"lines": [{k: v for k, v in ln.items() if k != "points"} for ln in lines]}, open(args.out + "/lines.json", "w"), indent=1)

    drawing, spots = [], []
    for ln in lines:
        path = curve(ln, value, 60)[:, :2]
        inside = ((path > -0.1) & (path < np.array(size) + 0.1)).all(1)
        drawing.append({"color": ln["color"], "path": path[inside].round(2).tolist()})
    for spot in json.load(open(args.spots, encoding="utf-8")):
        x, y = float(level(spot["x"], value)), float(level(spot["y"], value))
        gap = np.nan_to_num(np.hypot(*(data["ground"] - [x, y]).transpose(2, 0, 1)), nan=1e9)
        v, u = np.unravel_index(gap.argmin(), gap.shape)
        about = [int(u), int(v)] if gap.min() < 0.3 else None  # where it was in the first game there
        spots.append({**spot, "at": [round(x, 2), round(y, 2)], "about": about})
        print(f"{spot['text']}: {x:.1f}, {y:.1f} yd, in the picture at {about}")
    screen = {"name": args.name, "layout": str(data["layout"]) if "layout" in data else "cut", "size": [round(s, 1) for s in size], "drawing": drawing, "spots": spots}
    json.dump(screen, open(args.out + "/screen.json", "w", encoding="utf-8"), indent=1)


if __name__ == "__main__":
    main()
