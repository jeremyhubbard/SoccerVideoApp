"""The closest pictures of every row, large enough to read shirt numbers.

    .venv\\Scripts\\python closeups.py game2 game B C D     (rows of game.png)
    .venv\\Scripts\\python closeups.py game2 final 14 47    (rows of final.png)
    .venv\\Scripts\\python closeups.py game2 game           (all rows, in their order, as closeups_all.png)
"""

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from glob import glob

import cv2
import numpy as np

folder, title, want = sys.argv[1], sys.argv[2], sys.argv[3:]
video = json.load(open(sorted(glob(folder + "/part*/clip.json"))[0], encoding="utf-8"))["video"]
data = np.load(os.path.join(folder, title + ".npz"))
rows, names = data["rows"], [str(n) for n in data["names"]]
file = "closeups.png" if want else "closeups_all.png"
want = want or names
W, H, COLUMNS = 120, 170, 15
jobs = []
for r, name in enumerate(want):
    mine = rows[rows[:, 0] == names.index(name)]
    tall = mine[:, 5] - mine[:, 3]
    picked = []
    for k in np.argsort(-tall):
        if all(abs(mine[k, 1] - mine[j, 1]) > 40 for j in picked):
            picked.append(k)
        if len(picked) == COLUMNS:
            break
    jobs += [(mine[k], r, c) for c, k in enumerate(sorted(picked, key=lambda k: mine[k, 1]))]
sheet = np.full((len(want) * H, COLUMNS * W + 40, 3), 40, np.uint8)


def fetch(some):
    cap = cv2.VideoCapture(video)
    for row, r, c in some:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(row[1]))
        ok, frame = cap.read()
        if not ok:
            continue
        x1, y1, x2, y2 = row[2:6].astype(int)
        crop = frame[max(0, y1 - 3) : y2 + 3, max(0, x1 - 3) : x2 + 3]
        scale = min((W - 3) / crop.shape[1], (H - 16) / crop.shape[0])
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
        y, x = r * H + 14, c * W + 40
        sheet[y : y + crop.shape[0], x : x + crop.shape[1]] = crop
        t = row[1] / 30
        cv2.putText(sheet, f"{int(t // 60)}:{t % 60:04.1f}", (x + 2, y - 3), 0, 0.38, (0, 255, 255), 1)


jobs.sort(key=lambda j: j[0][1])
with ThreadPoolExecutor(5) as pool:
    list(pool.map(fetch, np.array_split(np.array(jobs, object), 5)))
for r, name in enumerate(want):
    cv2.putText(sheet, name, (2, r * H + 90), 0, 0.6, (255, 255, 255), 2)
cv2.imwrite(os.path.join(folder, file), sheet)
