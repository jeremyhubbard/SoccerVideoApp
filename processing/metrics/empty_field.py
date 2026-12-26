"""A picture of the field without players: the middle value of many pictures from the game.

    .venv\\Scripts\\python empty_field.py VIDEO -o game2/empty_field.png
"""

import argparse
import os
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("video")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--pictures", type=int, default=32)
    args = ap.parse_args()
    cap = cv2.VideoCapture(args.video)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if total < args.pictures:
        ap.error("can't read the video")
    frames = np.linspace(total * 0.03, total * 0.97, args.pictures).astype(int)

    def fetch(some):
        cap, out = cv2.VideoCapture(args.video), []
        for i in some:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
            ok, frame = cap.read()
            if ok:
                out.append(frame)
        return out

    with ThreadPoolExecutor(4) as pool:
        pictures = [p for some in pool.map(fetch, np.array_split(frames, 4)) for p in some]
    out = np.empty_like(pictures[0])
    for y in range(0, len(out), 64):  # in strips, to save memory
        out[y : y + 64] = np.median([p[y : y + 64] for p in pictures], axis=0)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    cv2.imwrite(args.out, out)
    # Did the camera move? Compare the first and last pictures with the whole.
    small = [cv2.cvtColor(p, cv2.COLOR_BGR2GRAY).astype(np.float32) for p in (out, pictures[0], pictures[-1])]
    window = cv2.createHanningWindow(small[0].shape[::-1], cv2.CV_32F)
    for name, p in (("start", small[1]), ("end", small[2])):
        (dx, dy), _ = cv2.phaseCorrelate(small[0], p, window)
        print(f"camera at the {name} of the game: moved {dx:+.1f}, {dy:+.1f} px")


if __name__ == "__main__":
    main()
