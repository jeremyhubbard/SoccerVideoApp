"""Step 3 for a whole game: one line per player, with substitutions.

    .venv\\Scripts\\python game.py game1 --map clip1/map.npz --team white --keeper red --until 2710

game1 holds the parts written by detect.py (game1/part0, game1/part600, ...). Players are told
apart as in players.py, minute by minute, and the minutes are joined by how the players look.
Someone missing for up to 45 seconds counts as hidden, not substituted; for hidden moments over
5 seconds the player's own average distance per minute is used.
Writes game.npz, game.txt and game.png (a picture of every player for every minute).
"""

import argparse
import glob
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

from players import LETTERS, clean_pieces, crowding, describe, from_goal, own_keeper, regroup, run_numbers, standing
from track import even_out, follow

OUT_OF_SIGHT = 5.0  # seconds; over longer gaps the path is unknown
OFF_FIELD = 45.0  # seconds; missing for less than this means hidden, not substituted


def load_parts(folder, until):
    rows, colors, looks, info = [], [], [], None
    infos = [(json.load(open(f, encoding="utf-8")), os.path.dirname(f)) for f in glob.glob(folder + "/part*/clip.json")]
    for info, part in sorted(infos, key=lambda x: x[0]["start"]):
        r = np.load(part + "/detections.npz")["rows"].astype(np.float64)
        r[:, 0] += round(info["start"] * info["fps"])
        keep = r[:, 0] < until * info["fps"]
        rows.append(r[keep])
        colors.append(np.load(part + "/colors.npz")["colors"][keep])
        looks.append(np.load(part + "/looks.npz")["looks"][keep])
        assert len(looks[-1]) == len(rows[-1]) == len(colors[-1])
    return info, np.concatenate(rows), np.concatenate(colors), np.concatenate(looks)


def stretches(t):
    """Index ranges without a long absence."""
    return [s for s in np.split(np.arange(len(t)), np.flatnonzero(np.diff(t) > OUT_OF_SIGHT) + 1) if t[s[-1]] - t[s[0]] > 1]


def chosen(info, rows, cover, players):
    """One picture per player per minute, the clearest one: (sighting, player, minute)."""
    wanted = []
    for r, k in enumerate(players):
        minute = (rows[k, 0] / info["fps"] // 60).astype(int)
        for m in np.unique(minute):
            some = k[minute == m]
            if len(some) < 20:
                continue
            tall = rows[some, 4] - rows[some, 2]
            wanted.append((some[np.argmax(np.minimum(tall, 180) - 400 * cover[some])], r, m))
    return wanted


def pictures(file, info, rows, cover, players, names):
    """One row per player, one column per minute."""
    W, H, wanted = 60, 90, chosen(info, rows, cover, players)
    last = max(m for _, _, m in wanted) + 1
    sheet = np.full((len(players) * H + 16, last * W + 75, 3), 40, np.uint8)
    for m in range(last):
        cv2.putText(sheet, str(m), (m * W + 90, 12), 0, 0.42, (0, 255, 255), 1)
    for r, name in enumerate(names):
        cv2.putText(sheet, name, (4, r * H + 60), 0, 0.6, (255, 255, 255), 2)
    # Jumping around in the video is slow: keep the pictures for the next time.
    store = os.path.join(os.path.dirname(file), "pictures.npz")
    kept = dict(np.load(store)) if os.path.exists(store) else {}

    def label(k):
        return "%d_%d_%d" % (rows[k, 0], rows[k, 1], rows[k, 4])

    def fetch(share):
        cap = cv2.VideoCapture(info["video"])
        for k in share:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(rows[k, 0]))
            ok, frame = cap.read()
            if not ok:
                continue
            x1, y1, x2, y2 = rows[k, 1:5].astype(int)
            crop = frame[max(0, y1 - 2) : y2 + 3, max(0, x1 - 2) : x2 + 3]
            scale = min((W - 3) / crop.shape[1], (H - 3) / crop.shape[0])
            kept[label(k)] = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)

    missing = sorted((k for k, _, _ in wanted if label(k) not in kept), key=lambda k: rows[k, 0])
    if missing:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(fetch, np.array_split(missing, 4)))
        np.savez(store, **kept)
    for k, r, m in wanted:
        if label(k) in kept:
            crop = kept[label(k)]
            sheet[r * H + 16 : r * H + 16 + crop.shape[0], m * W + 75 : m * W + 75 + crop.shape[1]] = crop
    cv2.imwrite(file, sheet)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder")
    ap.add_argument("--map", required=True, help="map.npz from fit_field.py, or views.json from views.py")
    ap.add_argument("--team", default="white", choices=["white", "blue", "red", "dark"])
    ap.add_argument("--keeper", choices=["white", "blue", "red", "dark"])
    ap.add_argument("--defended", choices=["left", "right"],
                    help="the goal we defended first; finds our keeper by that instead of by shirt color, "
                         "if halftime.py found the halftime (otherwise --keeper is used)")
    ap.add_argument("--until", type=float, default=1e9, help="end of the game, in seconds of the video")
    ap.add_argument("--alike", type=float, default=0.45, help="how alike to join across minutes")
    args = ap.parse_args()
    began = time.time()

    def say(text):
        print(f"[{time.time() - began:4.0f} s] {text}", flush=True)

    info, rows, colors, looks = load_parts(args.folder, args.until)
    fps, rate = info["fps"], info["fps"] / info["every"]
    yards, noise, sizes = standing(rows, fps, args.map)
    even = even_out(colors)
    crowd, cover = crowding(rows, even)
    tracks = [np.array(tr.rows) for tr in follow(rows, even, fps)]
    say(f"{len(rows)} sightings, {len(tracks)} tracks")
    pieces = clean_pieces(args.team, tracks, rows, colors, even, crowd, yards, looks, fps, rate)
    halftime = os.path.join(args.folder, "halftime.json")
    halftime = json.load(open(halftime)) if args.defended and os.path.exists(halftime) else None
    if args.defended and not halftime:
        if not args.keeper:
            ap.error("no halftime known, so the keeper can't be found by the goal: use --keeper as well")
        say("no halftime known, so our keeper is looked for by shirt color")
        args.defended = None
    red = clean_pieces(args.keeper, tracks, rows, colors, even, crowd, yards, looks, fps, rate) if args.keeper and not args.defended else []
    if args.defended:
        red = []
        middle = np.mean(halftime) * fps
        other = {"left": "right", "right": "left"}[args.defended]
        halves = [(args.defended, lambda f: f < middle), (other, lambda f: f >= middle)]
        own = [own_keeper(goal, [p for p in tracks if when(rows[p[0], 0])], rows, colors, even, crowd,
                          yards, looks, cover, sizes, fps, rate, args.team) for goal, when in halves]
        say("our keeper seen " + " and ".join(f"{len(k) / rate:.0f} s" for k in own) + " in the two halves")
    look = describe(pieces, looks, cover, rate)
    say(f"{len(pieces)} clean pieces of {args.team}, {len(red)} of {args.keeper}")
    chains = []
    people = regroup(pieces, rows, yards, look, fps, rate, args.alike, chains=chains)
    say(f"{len(people)} groups")

    def length(c, some):
        return sum(len(some[a]) for a in c) / rate

    people.sort(key=lambda c: -length(c, pieces))
    center = np.stack([look[c].T @ [min(len(pieces[a]) / rate, 3) for a in c] for c in people[:12]])
    center /= np.linalg.norm(center, axis=1)[:, None]
    print("seconds per group:", [round(length(c, pieces)) for c in people[:16]])
    print("likeness between the largest groups:")
    print(np.array2string(center @ center.T, precision=2, suppress_small=True))
    players = [np.concatenate([pieces[a] for a in c]) for c in people if length(c, pieces) >= 60][: len(LETTERS)]
    names = list(LETTERS[: len(players)])
    if red:
        others = regroup(red, rows, yards, describe(red + pieces, looks, cover, rate)[: len(red)], fps, rate, args.alike)
        others = [c for c in others if length(c, red) >= 20]
        far = from_goal(others, red, yards, sizes)
        for c, d in sorted(zip(others, far), key=lambda x: -length(x[0], red)):
            t = rows[np.concatenate([red[a] for a in c]), 0] / fps
            print(f"in {args.keeper}: seen {length(c, red):.0f} s between {t.min():.0f} and {t.max():.0f} s, typically {d:.0f} yd from a goal")
        near = [c for c, d in zip(others, far) if d < 12]
        if near:
            players.insert(0, np.concatenate([red[a] for c in near for a in c]))
            names.insert(0, "GK")

    if args.defended:
        players.insert(0, np.concatenate(own))
        names.insert(0, "GK")

    chain_of, row_of = np.zeros(len(pieces), int), np.full(len(pieces), -1)
    for i, c in enumerate(chains):
        chain_of[c] = i
    for i, c in enumerate(people):
        row_of[c] = i
    np.savez_compressed(
        os.path.join(args.folder, "state.npz"),
        ids=np.concatenate(pieces), lengths=[len(p) for p in pieces], chain=chain_of, letter=row_of, cover=cover,
        keeper=players[0] if names[0] == "GK" else [], until=args.until, map=os.path.abspath(args.map),
    )
    report(args.folder, "game", info, rows, yards, noise, cover, players, names)
    say("done")


def report(folder, title, info, rows, yards, noise, cover, players, names):
    """The table, the positions and the picture sheet."""
    fps, rate = info["fps"], info["fps"] / info["every"]
    lines, saved, sorted_players = [], [], []
    for name, k in zip(names, players):
        k = k[np.unique(rows[k, 0], return_index=True)[1]]
        sorted_players.append(k)
        t = rows[k, 0] / fps
        parts = [(t[s[-1]] - t[s[0]], *run_numbers(t[s], yards[k[s]], noise[k[s]], rate)) for s in stretches(t)]
        gaps = np.diff(t)
        hidden = gaps[(gaps > OUT_OF_SIGHT) & (gaps <= OFF_FIELD)].sum()
        played = sum(p[0] for p in parts) + hidden
        # The way from where somebody vanished to where they turn up again is often a jump that nobody
        # ran. So the distance is measured only while in sight, and gaps count with that same pace.
        clear = [s for s in np.split(np.arange(len(t)), np.flatnonzero(gaps > 0.5) + 1) if t[s[-1]] - t[s[0]] >= 1]
        clear = [(t[s[-1]] - t[s[0]], run_numbers(t[s], yards[k[s]], noise[k[s]], rate)[0]) for s in clear]
        in_sight = sum(c[0] for c in clear)
        distance = sum(c[1] for c in clear) / max(in_sight, 1e-9) * played
        best = max(parts, key=lambda p: p[2])
        lines.append(
            f"{name:>5}: on the field {played / 60:4.1f} min, {distance:5.0f} yd ({distance / played * 60:3.0f} per min), "
            f"top speed {best[2]:4.1f} mph at {int(best[3] // 60)}:{best[3] % 60:04.1f}, in sight {in_sight / played:3.0%}"
        )
        saved.append(np.column_stack([np.full(len(k), len(saved)), rows[k], yards[k]]))
    with open(os.path.join(folder, title + ".txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    np.savez_compressed(os.path.join(folder, title + ".npz"), rows=np.concatenate(saved), names=np.array(names))
    pictures(os.path.join(folder, title + ".png"), info, rows, cover, sorted_players, names)


if __name__ == "__main__":
    main()
