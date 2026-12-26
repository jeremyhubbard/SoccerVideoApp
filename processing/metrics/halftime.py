"""Find halftime with a quick look through the whole game, about a minute.

    .venv\\Scripts\\python halftime.py VIDEO game2

    .venv\\Scripts\\python halftime.py VIDEO game2 --from 13:00 --to 58:00

Counts the light and dark shirts on the field in the pictures that are stored whole, one every 8
seconds; the ones between are skipped, which makes it fast (needs ffmpeg, like the stitching). Halftime is a long stretch around the
middle of the game with clearly fewer players of one of the teams. Writes game2/halftime.json, which
detect_game.py reads to leave that time out. When in doubt nothing is found and nothing left out,
for example if both teams warm up on the field.
"""

import argparse
import json
import os
import re
import subprocess
import tempfile

import cv2
import numpy as np

FEW = 0.7  # of the usual number of players
SHORTEST = 120  # seconds
MARGIN = 25  # seconds at both ends that are searched anyway


def quiet(times, light, dark):
    """(from, to) in seconds of the longest quiet stretch around the middle, or None."""
    if len(times) < 30 or not np.median(light) or not np.median(dark):
        return None
    share = np.minimum(light / np.median(light), dark / np.median(dark))
    share = np.array([np.median(share[np.abs(times - t) <= 25]) for t in times])
    low = np.flatnonzero(share < FEW)
    best = None
    for run in np.split(low, np.flatnonzero(np.diff(low) > 2) + 1):
        if not len(run):
            continue
        start, end = times[run[0]], times[run[-1]]
        middle = ((start + end) / 2 - times[0]) / (times[-1] - times[0])
        if end - start >= SHORTEST and 0.3 < middle < 0.7 and (best is None or end - start > best[1] - best[0]):
            best = (float(start), float(end))
    return best and (best[0] + MARGIN, best[1] - MARGIN)


def whole_pictures(video, begin, end, width, height):
    """(second, picture) for the pictures that are stored whole."""
    command = ["ffmpeg", "-hide_banner", "-nostats", "-skip_frame", "nokey", "-copyts", "-ss", str(begin), "-to", str(end), "-i", video]
    command += ["-an", "-vf", "showinfo", "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    with tempfile.TemporaryDirectory() as place:
        name, seconds, pictures = os.path.join(place, "log.txt"), [], 0
        with open(name, "w") as log:
            run = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=log)
        size = width * height * 3
        try:
            while len(data := run.stdout.read(size)) == size:
                pictures += 1
                if len(seconds) < pictures:
                    with open(name, encoding="utf-8", errors="replace") as log:
                        seconds = re.findall(r"pts_time:\s*([\d.]+)", log.read())
                if len(seconds) >= pictures:
                    yield float(seconds[pictures - 1]), np.frombuffer(data, np.uint8).reshape(height, width, 3)
        finally:
            run.stdout.close()
            run.kill()
            run.wait()


def main():
    from detect import YOLO, find, layout, stay_awake
    from detect_game import clock
    from track import group, on_field, torso_color

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("video")
    ap.add_argument("folder")
    ap.add_argument("--from", dest="begin", type=clock, default=0, help="minutes and seconds in the video")
    ap.add_argument("--to", dest="end", type=clock, default=None)
    args = ap.parse_args()
    stay_awake()
    cap = cv2.VideoCapture(args.video)
    fps, count = cap.get(cv2.CAP_PROP_FPS), cap.get(cv2.CAP_PROP_FRAME_COUNT)
    width, height = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if not cap.isOpened() or not width:
        ap.error("can't open the video")
    outline = np.array(json.load(open(os.path.join(args.folder, "field.json"), encoding="utf-8"))["outline"], np.float32)
    far, near, _ = layout(outline, width, height)
    model, times, light, dark = YOLO("yolo11s.pt"), [], [], []
    for second, frame in whole_pictures(args.video, args.begin, args.end or count / fps, width, height):
        found = find(model, frame, far + near, 0.15)
        found = np.column_stack([np.zeros(len(found)), found]).astype(np.float32)
        shirts = [group(torso_color(frame, row[1:5])) for row in found[on_field(found, outline, height)]]
        times.append(second)
        light.append(shirts.count("white"))
        dark.append(shirts.count("dark") + shirts.count("blue"))
    found = quiet(np.array(times), np.array(light), np.array(dark))
    with open(os.path.join(args.folder, "halftime.json"), "w", encoding="utf-8") as fh:
        json.dump(found, fh)
    if found:
        print("halftime: leaving out {:.0f}:{:02.0f} to {:.0f}:{:02.0f}".format(*divmod(int(found[0]), 60), *divmod(int(found[1]), 60)))
    else:
        print("no clear halftime found, searching everything")


if __name__ == "__main__":
    main()
