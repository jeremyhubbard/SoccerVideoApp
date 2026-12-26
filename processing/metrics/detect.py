"""Step 1: find every person on the field in a stretch of a stitched game.

    .venv\\Scripts\\python detect.py VIDEO --field clip1/field.json --start 2400 --seconds 60 -o clip1

field.json holds the outline of the field in the picture: {"outline": [[x, y], ...]}.
Writes detections.npz, and for each person found the shirt color (colors.npz) and a description
of their looks (looks.npz, every other picture), all in one pass through the video.

The far strip of the field is searched at full detail, because players there are only about 50
pixels tall. The rest is searched at half size: players there are at least twice as tall.
In the far strip, empty stretches are left out: the search looks around the people seen during the
last second, and goes over the whole strip twice a second to find newcomers (--all: always).
Everything runs on this PC; nothing is uploaded.
"""

import argparse
import json
import os
import queue
import shutil
import threading
import time

os.environ.setdefault("YOLO_OFFLINE", "1")  # no usage statistics, no update checks

import cv2
import numpy as np
import torch
from torchvision.ops import nms
from ultralytics import YOLO

from device import best
from looks import Looks
from track import on_field, torso_color

WIDTH, HEIGHT = 1056, 416  # size of one searched part
EDGE = 3  # px
HEADROOM = 80  # px above the far edge of the field, for the heads of players standing there
AROUND = 60  # px searched left and right of the people seen before; a sprint is 25 px per picture


DEVICE, BITS = best()


def layout(outline, width, height):
    """The parts to search, (left, top, shrink): the whole far strip, the rest, and where a part
    of the far strip that begins at a given place should start from the top."""
    field = np.zeros((height, width), np.uint8)
    cv2.fillPoly(field, [outline.astype(int)], 1)
    edge = np.where(field.any(0), field.argmax(0), height)

    def top(x):
        return max(0, min(height - HEIGHT, int(edge[x : x + WIDTH].min()) - HEADROOM))

    far, near = [], []
    for x in np.linspace(0, width - WIDTH, int(np.ceil((width - 100) / (WIDTH - 100)))).round().astype(int).tolist():
        far.append((x, top(x), 1))
    wide = WIDTH * 2
    for x in np.linspace(0, width - wide, int(np.ceil((width - 100) / (wide - 100)))).round().astype(int).tolist():
        near.append((x, max(0, height - HEIGHT * 2), 2))
    return far, near, top


def around(people, top, width):
    """As few parts of the far strip as possible with all these people in them, each one whole."""
    parts, end = [], -1
    for left, right, bottom in sorted((max(0, p[0] - AROUND), min(width, p[2] + AROUND), p[3]) for p in people):
        x = int(min(left, width - WIDTH))
        if right <= end or bottom > top(x) + HEIGHT + AROUND:  # already in, or too near for this strip
            continue
        parts.append((x, top(x), 1))
        end = x + WIDTH
    return parts


def find(model, frame, parts, conf):
    """People in one picture: x1, y1, x2, y2, confidence."""
    height, width = frame.shape[:2]
    pictures = []
    for x, y, shrink in parts:
        p = frame[y : y + HEIGHT * shrink, x : x + WIDTH * shrink]
        pictures.append(p if shrink == 1 else cv2.resize(p, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA))
    results = model.predict(
        pictures, imgsz=(HEIGHT, WIDTH), conf=conf, classes=[0], quantize=BITS, device=DEVICE, verbose=False
    )
    boxes, scores = [], []
    for (x, y, shrink), result in zip(parts, results):
        b = result.boxes.xyxy.float().cpu()
        # A person cut by the edge of one part is whole in another one.
        cut = torch.zeros(len(b), dtype=torch.bool)
        if x > 0:
            cut |= b[:, 0] < EDGE
        if y > 0:
            cut |= b[:, 1] < EDGE
        if x + WIDTH * shrink < width:
            cut |= b[:, 2] > WIDTH - EDGE
        if y + HEIGHT * shrink < height:
            cut |= b[:, 3] > HEIGHT - EDGE
        boxes.append(b[~cut] * shrink + torch.tensor([x, y, x, y]))
        scores.append(result.boxes.conf.float().cpu()[~cut])
    boxes, scores = torch.cat(boxes), torch.cat(scores)
    keep = nms(boxes, scores, 0.6)
    return torch.cat([boxes[keep], scores[keep, None]], 1).numpy()


def stay_awake():
    """Ask Windows not to go to sleep until this program ends. Changes no settings."""
    if os.name == "nt":
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(0x80000001))


def read_ahead(cap, total, every, waiting, stop):
    """Read the video while the graphics card is busy with the picture before."""
    try:
        for i in range(total):
            if stop.is_set() or not cap.grab():
                break
            if i % every == 0:
                waiting.put((i, cap.retrieve()[1]))
    finally:
        waiting.put(None)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("video")
    ap.add_argument("--field", required=True, help="field.json with the outline of the field")
    ap.add_argument("--start", type=float, default=0, help="seconds")
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--every", type=int, default=3, help="use every n-th frame")
    ap.add_argument("--model", default="yolo11s.pt")
    ap.add_argument("--conf", type=float, default=0.15)
    ap.add_argument("--all", action="store_true", help="also search the empty stretches every time")
    ap.add_argument("-o", "--out", required=True, help="output folder")
    args = ap.parse_args()

    cap = cv2.VideoCapture(args.video)
    fps = cap.get(cv2.CAP_PROP_FPS)
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if not cap.isOpened() or not width:
        ap.error("can't open the video")
    cap.set(cv2.CAP_PROP_POS_FRAMES, round(args.start * fps))
    outline = np.array(json.load(open(args.field, encoding="utf-8"))["outline"], np.float32)
    far, near, top = layout(outline, width, height)
    whole, recent, searched = max(1, round(fps / args.every / 2)), [], 0
    model, looks = YOLO(args.model), Looks()

    rows, colors, seen = [], [], 0  # rows: frame, x1, y1, x2, y2, confidence
    total = round(args.seconds * fps)
    waiting, stop = queue.Queue(maxsize=4), threading.Event()
    threading.Thread(target=read_ahead, args=(cap, total, args.every, waiting, stop), daemon=True).start()
    began = said = time.time()
    stay_awake()
    try:
        while (item := waiting.get()) is not None:
            i, frame = item
            parts = far if args.all or seen % whole == 0 else around(np.concatenate(recent), top, width)
            searched += len(parts)
            found = find(model, frame, parts + near, args.conf)
            found = np.column_stack([np.full(len(found), i, np.float32), found]).astype(np.float32)
            found = found[on_field(found, outline, height)]
            rows.append(found)
            recent = [*recent, found[:, 1:5]][-2 * whole :]
            colors += [torso_color(frame, row[1:5]) for row in found]
            for row in found:
                looks.add(frame, row[1:5] if seen % 2 == 0 else None)
            seen += 1
            if time.time() - said > 30:
                said = time.time()
                left = (said - began) / (i + 1) * (total - i)
                print(f"{i / total:.0%}, about {left / 60:.0f} min left", flush=True)
    finally:
        stop.set()

    os.makedirs(args.out, exist_ok=True)
    rows = np.concatenate(rows) if rows else np.zeros((0, 6), np.float32)
    np.savez_compressed(os.path.join(args.out, "detections.npz"), rows=rows)
    np.savez_compressed(os.path.join(args.out, "colors.npz"), colors=np.array(colors, np.float32))
    np.savez_compressed(os.path.join(args.out, "looks.npz"), looks=looks.result())
    own = os.path.join(args.out, "field.json")
    if os.path.abspath(own) != os.path.abspath(args.field):
        shutil.copy(args.field, own)
    info = {"video": os.path.abspath(args.video), "start": args.start, "frames": total,
            "every": args.every, "fps": fps, "width": width, "height": height, "model": args.model}
    with open(os.path.join(args.out, "clip.json"), "w", encoding="utf-8") as fh:
        json.dump(info, fh, indent=2)
    spent = time.time() - began
    print(f"{len(rows)} people in {seen} pictures, {searched / max(1, seen * len(far)):.0%} of the far strip searched, {spent:.0f} s "
          f"({spent / (total / fps):.2f} s per second of video)")


if __name__ == "__main__":
    main()
