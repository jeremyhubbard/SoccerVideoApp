"""A strip of snapshots per track (one every few seconds), to see if it stays on one person."""

import json
import sys

import cv2
import numpy as np

folder, step = sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 4.0
info = json.load(open(folder + "/clip.json", encoding="utf-8"))
data = np.load(folder + "/tracks.npz")
rows, names = data["rows"], data["names"]
numbers = [int(n) for n in np.unique(rows[:, 0]) if (rows[:, 0] == n).sum() >= 40]
columns = int(info["frames"] / info["fps"] / step)
W, H = 90, 120
sheet = np.full((len(numbers) * H, columns * W + 60, 3), 40, np.uint8)
cap = cv2.VideoCapture(info["video"])
for c in range(columns):
    wanted = c * step * info["fps"]
    cap.set(cv2.CAP_PROP_POS_FRAMES, round(info["start"] * info["fps"] + wanted // info["every"] * info["every"]))
    here = rows[rows[:, 1] == wanted // info["every"] * info["every"]]
    ok, frame = cap.read()
    for n, _, x1, y1, x2, y2, _ in here if ok else []:
        if int(n) in numbers:
            crop = frame[max(0, int(y1) - 3) : int(y2) + 3, max(0, int(x1) - 3) : int(x2) + 3]
            scale = min((W - 4) / crop.shape[1], (H - 4) / crop.shape[0])
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            y, x = numbers.index(int(n)) * H + 2, 60 + c * W + 2
            sheet[y : y + crop.shape[0], x : x + crop.shape[1]] = crop
for k, n in enumerate(numbers):
    cv2.putText(sheet, str(n), (6, k * H + 50), 0, 0.8, (255, 255, 255), 2)
    cv2.putText(sheet, str(names[n - 1]), (4, k * H + 75), 0, 0.45, (200, 200, 200), 1)
cv2.imwrite(folder + "/snapshots.png", sheet)
