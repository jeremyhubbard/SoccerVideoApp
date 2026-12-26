"""Step 3: work out who is who on one team, and how far and how fast each player ran.

    .venv\\Scripts\\python players.py clip1 --team white --keeper red

Needs what detect.py wrote and map.npz (fit_field.py). Tracks are cut
wherever teammates bunch up, and the clean pieces are put together again by look (learned from
this very game) and by how far someone can run in the time between. The goalkeeper is whoever
wears the keeper's color and stays closest to a goal (the referee may wear the same color).
Writes players.npz, players.txt and players.png: pictures per player, to check nobody is mixed up.
"""

import argparse
import json
import os

import cv2
import numpy as np

from track import OTHER_TEAM, add_colors, even_out, follow, group, load

NEVER_FASTER = 8.5  # yards per second (17 mph) on average between two sightings
ALIKE = 0.12  # pieces less alike than this stay apart
STEADY = 0.45  # yards off a straight run, at most, for a top speed to count
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
MPH = 3600 / 1760


def crowding(rows, colors):
    """Per detection: is a teammate close enough to swap with, and how much is covered by others."""
    feet = np.stack([(rows[:, 1] + rows[:, 3]) / 2, rows[:, 4]], 1)
    height = rows[:, 4] - rows[:, 2]
    crowd, cover = np.zeros(len(rows), bool), np.zeros(len(rows), np.float32)
    for i in np.unique(rows[:, 0]):
        k = np.flatnonzero(rows[:, 0] == i)
        b = rows[k, 1:5]
        w = np.minimum(b[:, None, 2], b[None, :, 2]) - np.maximum(b[:, None, 0], b[None, :, 0])
        h = np.minimum(b[:, None, 3], b[None, :, 3]) - np.maximum(b[:, None, 1], b[None, :, 1])
        shared = w.clip(0) * h.clip(0)
        np.fill_diagonal(shared, 0)
        shared /= ((b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1]))[:, None]
        apart = np.hypot(*np.moveaxis((feet[k][:, None] - feet[k][None]) * [1, 1.5], 2, 0)) / height[k][:, None]
        np.fill_diagonal(apart, 9)
        mate = np.linalg.norm(colors[k][:, None] - colors[k][None], axis=2) < OTHER_TEAM
        cover[k] = shared.max(1)
        crowd[k] = (((apart < 0.55) | (shared > 0.25)) & mate).any(1)
    return crowd, cover


def cut(tracks, rows, crowd, fps, rate):
    """Pieces that certainly show one person: no teammate close by, never out of sight."""
    out = []
    for track in tracks:
        run = [track[0]]
        for a, b in zip(track[:-1], track[1:]):
            if (rows[b, 0] - rows[a, 0]) / fps > 0.4 or crowd[a] != crowd[b]:
                out.append(run)
                run = []
            run.append(b)
        out.append(run)
    return [np.array(p) for p in out if len(p) >= 0.4 * rate and not crowd[p[0]]]


def describe(pieces, looks, cover, rate):
    """One description per piece, stressing what tells these teammates apart.

    Differences inside a piece (pose, blur, light) are noise, as it shows one person."""
    parts, owner = [], []
    known = np.isfinite(looks[:, 0])  # not every picture was described
    share = known[np.concatenate(pieces)].mean()
    half_second = max(2, round(0.53 * rate * share))
    for n, p in enumerate(pieces):
        good = p[(cover[p] < 0.3) & known[p]]
        for part in np.array_split(good, max(1, len(good) // half_second)):
            if len(part) >= half_second / 2:
                parts.append(looks[part].astype(np.float32).mean(0))
                owner.append(n)
    parts, owner = np.stack(parts), np.array(owner)
    middle = parts.mean(0)
    basis = np.linalg.svd(parts - middle, full_matrices=False)[2][:40]
    z = (parts - middle) @ basis.T
    noise = np.concatenate([z[owner == n] - z[owner == n].mean(0) for n in np.unique(owner) if (owner == n).sum() > 1])
    noise = np.cov(noise.T)
    noise = 0.7 * noise + 0.3 * np.trace(noise) / len(noise) * np.eye(len(noise))
    size, turn = np.linalg.eigh(noise)
    change = basis.T @ turn @ np.diag(size**-0.5)
    out = []
    for p in pieces:
        good = p[(cover[p] < 0.3) & known[p]]
        v = (looks[good if len(good) >= half_second / 2 else p[known[p]]].astype(np.float32).mean(0) - middle) @ change
        out.append(v / np.linalg.norm(v))
    return np.stack(out)


def merge(total, never, follows, people, limit):
    """Put together the two most alike groups again and again, until none are alike enough."""
    size = len(people)
    v = np.stack([total[c].sum(0) for c in people])
    ban = np.array([[never[np.ix_(a, b)].any() for b in people] for a in people])
    near = np.array([[follows[np.ix_(a, b)].max() for b in people] for a in people])
    np.fill_diagonal(ban, True)
    people = [list(c) for c in people]

    def score(k):
        """All pairs with group k, as (row, column) entries of the upper triangle."""
        s = v @ v[k] / np.maximum(np.linalg.norm(v, axis=1) * np.linalg.norm(v[k]), 1e-9) + near[k]
        table[:k, k] = np.where(ban[:k, k], -np.inf, s[:k])
        table[k, k + 1 :] = np.where(ban[k, k + 1 :], -np.inf, s[k + 1 :])

    table = np.full((size, size), -np.inf)
    for k in range(size):
        score(k)
    while size > 1:
        i, j = np.unravel_index(table.argmax(), table.shape)
        if not table[i, j] > limit:
            break
        people[i] = sorted(people[i] + people[j])
        people[j] = []
        v[i] += v[j]
        near[i] = near[:, i] = np.maximum(near[i], near[j])
        ban[i] |= ban[j]
        ban[:, i] = ban[i]
        ban[j] = ban[:, j] = True
        table[j] = table[:, j] = -np.inf
        score(i)
    return [c for c in people if c]


def rules(pieces, rows, yards, fps, rate):
    """Which pieces can't be one person, and which seem to follow on from each other."""
    first = np.array([rows[p[0], 0] for p in pieces]) / fps
    last = np.array([rows[p[-1], 0] for p in pieces]) / fps
    begin = np.array([np.median(yards[p[:4]], 0) for p in pieces])
    end = np.array([np.median(yards[p[-4:]], 0) for p in pieces])
    back = np.array([p[max(0, len(p) - round(0.8 * rate))] for p in pieces])
    speed = (end - yards[back]) / np.maximum(0.1, last - rows[back, 0] / fps)[:, None]
    together = np.minimum(last[:, None], last) - np.maximum(first[:, None], first) > 0.1
    after = ~together & (first[None] >= last[:, None] - 0.1)  # column follows row
    np.fill_diagonal(after, False)
    gap = np.maximum(first[None] - last[:, None], 0.07)
    jump = begin[None] - end[:, None]
    never = together | (after & (np.hypot(jump[..., 0], jump[..., 1]) > 2 + NEVER_FASTER * gap))
    off = jump - speed[:, None] * np.minimum(gap, 0.7)[..., None]
    follows = 0.5 * np.exp(-((np.hypot(off[..., 0], off[..., 1]) / (0.8 + 1.5 * gap)) ** 2))
    follows = np.where(after & (gap < 2), follows, 0)
    never, follows = never | never.T, np.maximum(follows, follows.T)
    np.fill_diagonal(never, False)
    return never, follows


def regroup(pieces, rows, yards, look, fps, rate, limit=ALIKE, block=60, chains=None):
    """Lists of piece numbers, one list per player: first within each minute, then across them.

    chains: an empty list, to be filled with the groups within each minute."""
    never, follows = rules(pieces, rows, yards, fps, rate)
    total = look * np.array([min(len(p) / rate, 3) for p in pieces])[:, None]
    minute = np.array([(rows[p[0], 0] + rows[p[-1], 0]) / 2 / fps // block for p in pieces]).astype(int)
    people = []
    for m in np.unique(minute):
        people += merge(total, never, follows, [[a] for a in np.flatnonzero(minute == m)], ALIKE)
    if chains is not None:
        chains += people
    return merge(total, never, follows, people, limit) if minute.min() < minute.max() else people


def clean_pieces(color, tracks, rows, colors, even, crowd, yards, looks, fps, rate):
    """The clean pieces of everyone wearing this color, in order of time."""
    mine = [p for p in tracks if group(np.median(colors[p], axis=0)) == color]
    if not mine:
        return []
    shirt = np.median(even[np.concatenate(mine)], axis=0)
    if np.hypot(shirt[1], shirt[2]) > 20:  # a strong color: the same shirt in weaker light counts too
        mine = [p for p in tracks if np.linalg.norm(np.median(even[p], 0) - shirt) < 8 or any(p is q for q in mine)]
    pieces = [p for p in cut(mine, rows, crowd, fps, rate) if np.linalg.norm(np.median(even[p], 0) - shirt) < 14]
    pieces = [p for p in pieces if np.isfinite(yards[p]).all() and np.isfinite(looks[p, 0]).any()]
    return sorted(pieces, key=lambda p: rows[p[0], 0])


def own_keeper(goal, tracks, rows, colors, even, crowd, yards, looks, cover, sizes, fps, rate, team):
    """Our keeper's sightings while we defend this goal ("left" or "right"), whatever they wear:
    the person not in a team shirt who spends the most time in front of it, then everything near
    the goal in that same shirt."""
    x = 0 if goal == "left" else sizes["length"]
    usable = lambda p: np.isfinite(yards[p]).all() and np.isfinite(looks[p, 0]).any()
    away = lambda p: np.median(np.hypot(yards[p, 0] - x, yards[p, 1] - sizes["width"] / 2))
    inside = lambda p: 0.5 < np.median(yards[p, 0]) < sizes["length"] - 0.5  # not behind the goal
    shirts = [group(np.median(colors[p], axis=0)) for p in tracks]
    others = [p for p, s in zip(tracks, shirts) if s not in (team, "blue" if team != "blue" else "white")]
    pieces = [p for p in cut(others, rows, crowd, fps, rate) if usable(p) and away(p) < 12 and inside(p)]
    if not pieces:
        return np.zeros(0, int)
    pieces.sort(key=lambda p: rows[p[0], 0])
    people = regroup(pieces, rows, yards, describe(pieces, looks, cover, rate), fps, rate)
    main = max(people, key=lambda c: sum(len(pieces[a]) for a in c))
    main = np.concatenate([pieces[a] for a in main])
    shirt, spread = np.median(even[main], axis=0), 9
    alike = [p for p in cut(tracks, rows, crowd, fps, rate) if usable(p) and away(p) < 25 and inside(p)]
    alike = [p for p in alike if np.linalg.norm(np.median(even[p], axis=0) - shirt) < spread]
    taken, keep = set(rows[main, 0]), [main]
    have = set(main.tolist())
    for p in sorted(alike, key=away):  # one person can't be in two places
        if have.isdisjoint(p.tolist()) and np.mean([f in taken for f in rows[p, 0]]) < 0.1:
            keep.append(p)
            taken.update(rows[p, 0])
    keep = np.concatenate(keep)
    return keep[np.linalg.norm(even[keep] - shirt, axis=1) < 15]  # not somebody passing in front


def from_goal(people, pieces, yards, sizes):
    """Per person: typical distance to the nearest goal, in yards."""
    goals = np.array([[0, sizes["width"] / 2], [sizes["length"], sizes["width"] / 2]])
    out = []
    for person in people:
        at = yards[np.concatenate([pieces[a] for a in person])]
        out.append(np.median(np.linalg.norm(at[:, None] - goals[None], axis=2).min(1)))
    return out


def smooth(t, seen, noise, accel, step):
    """Most likely path given shaky positions (forward filter, then backward smoothing).

    noise: 2x2 uncertainty of each position; accel: how hard players speed up and turn, yd/s2."""
    n = round((t[-1] - t[0]) / step) + 1
    at = np.round((t - t[0]) / step).astype(int)
    F = np.eye(4)
    F[0, 2] = F[1, 3] = step
    one = np.array([[step**3 / 3, step**2 / 2], [step**2 / 2, step]]) * accel**2
    Q = np.kron(one, np.eye(2))
    x, P = np.r_[seen[0], 0, 0], np.diag([1.0, 1, 16, 16])
    given = dict(zip(at, range(len(at))))
    X, PP, X1, P1 = [], [], [], []
    for i in range(n):
        if i:
            x, P = F @ x, F @ P @ F.T + Q
        X1.append(x)
        P1.append(P)
        if i in given:
            k = given[i]
            S = P[:2, :2] + noise[k]
            off = seen[k] - x[:2]
            far = off @ np.linalg.solve(S, off)
            S = P[:2, :2] + noise[k] * max(1.0, far / 9)  # a wild position counts for little
            K = np.linalg.solve(S, P[:2]).T
            x, P = x + K @ off, P - K @ P[:2]
        X.append(x)
        PP.append(P)
    for i in range(n - 2, -1, -1):
        G = np.linalg.solve(P1[i + 1], F @ PP[i]).T
        X[i] = X[i] + G @ (X[i + 1] - X1[i + 1])
    return t[0] + np.arange(n) * step, np.array(X)


def ground(rows, table):
    """Position of the feet in yards, and how uncertain it is there (shaky by 4 % of body height)."""
    x = ((rows[:, 1] + rows[:, 3]) / 2).astype(int).clip(2, table.shape[1] - 3)
    y = rows[:, 4].astype(int).clip(2, table.shape[0] - 3)
    side = (table[y, x + 2] - table[y, x - 2]) / 4
    down = (table[y + 2, x] - table[y - 2, x]) / 4
    turn = np.stack([side, down], 2) * (0.04 * (rows[:, 4] - rows[:, 2]))[:, None, None]
    return table[y, x], turn @ turn.transpose(0, 2, 1) + 0.0025 * np.eye(2)


def standing(rows, fps, file):
    """ground() for a whole game, and the sizes of the field.

    file: map.npz, or views.json (views.py) if the camera was bumped and moved during the game."""
    if not file.endswith(".json"):
        field = np.load(file)
        return *ground(rows, field["ground"]), json.loads(str(field["sizes"]))
    views = json.load(open(file, encoding="utf-8"))
    yards, noise = np.full((len(rows), 2), np.nan), np.full((len(rows), 2, 2), np.nan)
    for n, view in enumerate(views):
        field = np.load(os.path.join(os.path.dirname(file), view["folder"], "map.npz"))
        start = view["from"] if n else -np.inf
        end = views[n + 1]["from"] if n + 1 < len(views) else np.inf
        k = (rows[:, 0] >= start * fps) & (rows[:, 0] < end * fps)
        yards[k], noise[k] = ground(rows[k], field["ground"])
    return yards, noise, json.loads(str(field["sizes"]))


def run_numbers(t, place, noise, rate, accel=4.0):
    """Yards run, best speed held for one second (mph) and when, share of the time in sight."""
    ok = np.isfinite(place).all(1) & np.isfinite(noise).all((1, 2))
    t, place, noise = t[ok], place[ok], noise[ok]
    when, path = smooth(t, place, noise, accel, 1 / rate)
    distance = np.hypot(*np.diff(path[:, :2], axis=0).T).sum()
    near = np.abs(when[:, None] - t[None]).min(1) < 0.1
    speed = np.hypot(path[:, 2], path[:, 3])
    # A top speed only counts while in sight without a break, not next to one: there it is a guess.
    steady = np.zeros(len(when), bool)
    for part in np.split(t, np.flatnonzero(np.diff(t) > 0.5) + 1):
        steady |= (when > part[0] + 0.25) & (when < part[-1] - 0.25)
    # And only in a steady run: a sudden jump is a wrong position, not a sprint.
    best, moment, one = 0.0, 0.0, round(rate) + 1
    for i in range(len(when) - one + 1):
        if not steady[i : i + one].all() or speed[i : i + one].mean() <= best:
            continue
        during = (t > when[i] - 0.21) & (t < when[i + one - 1] + 0.21)
        line = np.column_stack([np.ones(during.sum()), t[during] - when[i]])
        fit, *_ = np.linalg.lstsq(line, place[during], rcond=None)
        off = np.sqrt(((place[during] - line @ fit) ** 2).sum(1).mean())
        fast = min(speed[i : i + one].mean(), np.hypot(*fit[1]) * 1.05)  # a run may bend a little
        if off < STEADY and fast > best:
            best, moment = fast, when[i]
    return distance, best * MPH, moment, near.mean()


def pictures(folder, info, rows, cover, pieces, people, names, rate):
    """One row per player, up to three pictures per piece, in order of time."""
    W, H, wanted = 70, 100, {}
    for r, person in enumerate(people):
        column = 0
        for a in person:
            p = pieces[a]
            for part in np.array_split(p, 1 if len(p) < 1.3 * rate else 2 if len(p) < 4 * rate else 3):
                k = part[np.argmin(cover[part] + 0.001 * abs(np.arange(len(part)) - len(part) // 2))]
                wanted.setdefault(int(rows[k, 0]), []).append((k, r, column))
                column += 1
    columns = 1 + max(c for v in wanted.values() for _, _, c in v)
    sheet = np.full((len(people) * H, columns * W, 3), 40, np.uint8)
    cap = cv2.VideoCapture(info["video"])
    cap.set(cv2.CAP_PROP_POS_FRAMES, round(info["start"] * info["fps"]))
    for i in range(max(wanted) + 1):
        if not cap.grab():
            break
        if i not in wanted:
            continue
        _, frame = cap.retrieve()
        for k, r, c in wanted[i]:
            x1, y1, x2, y2 = rows[k, 1:5].astype(int)
            crop = frame[max(0, y1 - 2) : y2 + 3, max(0, x1 - 2) : x2 + 3]
            scale = min((W - 3) / crop.shape[1], (H - 16) / crop.shape[0])
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            sheet[r * H + 14 : r * H + 14 + crop.shape[0], c * W : c * W + crop.shape[1]] = crop
            label = f"{names[r]} {i / info['fps']:.0f}s"
            cv2.putText(sheet, label, (c * W + 2, r * H + 11), 0, 0.4, (0, 255, 255), 1)
    cv2.imwrite(os.path.join(folder, "players.png"), sheet)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder")
    ap.add_argument("--team", default="white", choices=["white", "blue", "red", "dark"])
    ap.add_argument("--keeper", choices=["white", "blue", "red", "dark"], help="the goalkeeper's shirt")
    args = ap.parse_args()
    if args.keeper == args.team:
        ap.error("the goalkeeper's shirt must differ from the team's")
    info, _, rows = load(args.folder)
    fps = info["fps"]
    rate = fps / info["every"]  # pictures per second
    cache = os.path.join(args.folder, "colors.npz")
    colors = np.load(cache)["colors"] if os.path.exists(cache) else np.zeros((0, 3))
    if len(colors) != len(rows):
        colors = add_colors(info, rows)
        np.savez_compressed(cache, colors=colors)
    looks = np.load(os.path.join(args.folder, "looks.npz"))["looks"]
    assert len(looks) == len(rows), "looks.npz is from other detections: run detect.py again"
    field = np.load(os.path.join(args.folder, "map.npz"))
    yards, noise = ground(rows, field["ground"])

    even = even_out(colors)
    crowd, cover = crowding(rows, even)
    tracks = [np.array(tr.rows) for tr in follow(rows, even, fps)]
    pieces = clean_pieces(args.team, tracks, rows, colors, even, crowd, yards, looks, fps, rate)
    people = regroup(pieces, rows, yards, describe(pieces, looks, cover, rate), fps, rate)
    people.sort(key=lambda c: -sum(len(pieces[a]) for a in c))
    names = list(LETTERS[: len(people)])
    if args.keeper:
        red = clean_pieces(args.keeper, tracks, rows, colors, even, crowd, yards, looks, fps, rate)
        others = regroup(red, rows, yards, describe(red + pieces, looks, cover, rate)[: len(red)], fps, rate) if red else []
        others = [c for c in others if sum(len(red[a]) for a in c) >= 3 * rate]
        far = from_goal(others, red, yards, json.loads(str(field["sizes"])))
        for c, d in zip(others, far):
            seen = sum(len(red[a]) for a in c) / rate
            print(f"in {args.keeper}: seen {seen:.0f} s, typically {d:.0f} yd from a goal")
        if others and min(far) < 12:
            people.insert(0, [len(pieces) + a for a in others[int(np.argmin(far))]])
            pieces = pieces + red
            names.insert(0, "GK")
        else:
            print("no goalkeeper found")
    lines, saved = [], []
    for r, (person, name) in enumerate(zip(people, names)):
        k = np.concatenate([pieces[a] for a in person])
        k = k[np.unique(rows[k, 0], return_index=True)[1]]
        t = rows[k, 0] / fps
        if len(k) < 3 * rate:
            lines.append(f"{name}: seen {len(k) / rate:.1f} s only, not counted")
            continue
        distance, top, moment, share = run_numbers(t, yards[k], noise[k], rate)
        if share < 0.25:  # stray sightings, not a player followed through the game
            lines.append(f"{name}: seen {len(k) / rate:.1f} s in bits, not counted")
            continue
        others = [run_numbers(t, yards[k], noise[k], rate, accel) for accel in (2.5, 6.0)]
        low, high = min(o[1] for o in others), max(o[1] for o in others)
        lines.append(
            f"{name}: {distance:4.0f} yd ({min(o[0] for o in others):.0f}-{max(o[0] for o in others):.0f}), "
            f"top speed {top:4.1f} mph ({low:.1f}-{high:.1f}) at {moment:4.1f} s, "
            f"in sight {t[0]:.0f}-{t[-1]:.0f} s, {share:.0%} of it"
        )
        saved.append(np.column_stack([np.full(len(k), r), rows[k], yards[k]]))
    np.savez_compressed(os.path.join(args.folder, "players.npz"), rows=np.concatenate(saved), names=np.array(names))
    with open(os.path.join(args.folder, "players.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    pictures(args.folder, info, rows, cover, pieces, people[: len(names)], names, rate)


if __name__ == "__main__":
    main()
