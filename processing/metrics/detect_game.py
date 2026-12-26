"""Step 1 for a whole game: run detect.py in parts of ten minutes.

    .venv\\Scripts\\python detect_game.py VIDEO game2

    .venv\\Scripts\\python detect_game.py VIDEO game2 --from 13:00 --to 58:00

The second form skips the warm-up and the time after the game. Halftime is found and left out
automatically (halftime.py); if that goes wrong, say it yourself or search everything:

    .venv\\Scripts\\python detect_game.py VIDEO game2 --halftime 20:30-23:30
    .venv\\Scripts\\python detect_game.py VIDEO game2 --halftime none

Needs game2/field.json (locate_field.py). Keeps the PC awake until it's done, tries a failed part
again, and skips parts that are finished, so it can be stopped and started again.
"""

import argparse
import glob
import json
import os
import subprocess
import sys
import time

import cv2

from detect import stay_awake

HERE = os.path.dirname(os.path.abspath(__file__))
PART = 600  # seconds


def clock(text):
    minutes, seconds = text.split(":")
    return 60 * int(minutes) + int(seconds)


def halftime(args):
    """(from, to) in seconds to leave out, or None. Decided once, so that a second run does the same."""
    file = os.path.join(args.folder, "halftime.json")
    if args.halftime:
        found = None if args.halftime == "none" else [clock(x) for x in args.halftime.split("-")]
        if found and not (len(found) == 2 and found[0] < found[1]):
            raise SystemExit("--halftime should look like 20:30-23:30")
        with open(file, "w", encoding="utf-8") as fh:
            json.dump(found, fh)
    elif not os.path.exists(file):
        if glob.glob(os.path.join(args.folder, "part*", "clip.json")):
            return None  # started before halftime was left out: finish it the same way
        command = [sys.executable, os.path.join(HERE, "halftime.py"), args.video, args.folder, "--from", f"{args.begin // 60}:{args.begin % 60:02d}"]
        command += ["--to", f"{args.end // 60}:{args.end % 60:02d}"] if args.end else []
        if subprocess.run(command).returncode:
            print("could not look for halftime, searching everything", flush=True)
            return None
    return json.load(open(file, encoding="utf-8"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("video")
    ap.add_argument("folder")
    ap.add_argument("--from", dest="begin", type=clock, default=0, help="minutes and seconds in the video")
    ap.add_argument("--to", dest="end", type=clock, default=None)
    ap.add_argument("--halftime", help="for example 20:30-23:30, or none; found automatically if left out")
    args = ap.parse_args()
    stay_awake()
    cap = cv2.VideoCapture(args.video)
    length = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) / max(1, cap.get(cv2.CAP_PROP_FPS)))
    cap.release()
    if length < 1:
        ap.error("can't read the video")
    length = min(length, args.end or length)
    began, failed = time.time(), []
    file = os.path.join(args.folder, "views.json")  # the camera was bumped: a part for every position
    views = json.load(open(file, encoding="utf-8")) if os.path.exists(file) else [{"from": 0, "folder": "."}]
    cuts = [round(v["from"]) for v in views[1:] if args.begin < v["from"] < length]
    rest = halftime(args)
    rest = [round(x) for x in rest] if rest else [length, length]
    fixed = {*cuts, *(x for x in rest if args.begin < x < length)}
    tens = [s for s in range(args.begin, length, PART) if s == args.begin or not any(0 < x - s < 10 for x in fixed)]
    starts = sorted({*tens, *fixed})
    for start, stop in zip(starts, [*starts[1:], length]):
        if rest[0] <= start < rest[1]:
            continue
        view = [v["folder"] for v in views if round(v["from"]) <= start] or [views[0]["folder"]]
        out = os.path.join(args.folder, f"part{start}")
        if os.path.exists(os.path.join(out, "clip.json")):  # written last
            print(f"{start // 60} min: already done", flush=True)
            continue
        command = [sys.executable, os.path.join(HERE, "detect.py"), args.video, "--field", os.path.join(args.folder, view[-1], "field.json")]
        command += ["--start", str(start), "--seconds", str(stop - start), "-o", out]
        for attempt in range(3):
            with open(out + ".log", "w", encoding="utf-8") as log:
                if subprocess.run(command, stdout=log, stderr=subprocess.STDOUT).returncode == 0:
                    break
            time.sleep(20)  # after waking up, the graphics card needs a moment
        else:
            failed.append(start)
        print(f"{start // 60} min: {'FAILED, see ' + out + '.log' if start in failed else 'done'}, {(time.time() - began) / 60:.0f} min so far", flush=True)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
