"""Step 4: give the rows of game.png their names, and sort the unclear pictures by those examples.

    .venv\\Scripts\\python names.py game1

Reads game1/names.txt, one line per player: the name or number, then the rows that clearly show
only that player. Names starting with "ignore" are for people who don't play, one line for each
kind of person (ignore-referee, ignore-parents). Rows left out are sorted by the script:

    47 = A
    23 = C F
    ignore-referee = L
    break = 20:30-23:30

"break" is halftime, in minutes and seconds of the video. There can be several, for example one
for the time after the game. If you know when somebody was not on the field, say so; leave out
the half minute around a substitution:

    47 off = 5:40-9:50, 15:30-20:30

If different players kept goal, say who and when, otherwise the keeper is just called GK:

    53 in goal = 0:00-20:30

If you say how many may play at once, keeper included, the script warns when it sees more for
a minute or longer. Then either somebody is mixed up, or there really was one too many:

    players = 8

Writes final.npz, final.txt and final.png. If a picture in final.png is in the wrong row, say
where it is and who it really is (row 15, minute 9 is number 8), and everything is sorted again:

    .venv\\Scripts\\python names.py game1 --fix 15 9 8

Such corrections are kept in names.txt, as the time and place in the video: 8 = @567.3,1200,340
"""

import argparse
import os

import numpy as np

from game import LETTERS, OFF_FIELD, chosen, load_parts, report
from players import rules, standing

AROUND = 45.0  # seconds before and after a moment that show who is on the field
ABSENT = 0.4  # how much more a player must look the part if not seen around that time
UNSURE = 0.15  # a piece must look at least this much more like the player than like the average


def read_names(file):
    """Rows per player, corrections: (player, second, x, y), breaks: (from, to) in seconds, and
    the times somebody was off the field or in goal: (player, from, to)."""
    out, fixes, breaks, off, goal, limit = {}, [], [], [], [], None

    def times(text):
        return [[60 * int(m) + float(s) for m, s in (x.split(":") for x in span.split("-"))] for span in text.split(",")]

    for line in open(file, encoding="utf-8"):
        line = line.split("#")[0].strip()
        if line:
            name, letters = line.split("=")
            name = name.strip()
            if name == "players":
                limit = int(letters)
            elif name == "break":
                breaks += times(letters)
            elif name.endswith(" off"):
                off += [(name[:-4].strip(), *span) for span in times(letters)]
            elif name.endswith(" in goal"):
                goal += [(name[:-8].strip(), *span) for span in times(letters)]
            elif letters.strip().startswith("@"):
                fixes.append((name, *map(float, letters.strip()[1:].split(","))))
            else:
                out[name] = [LETTERS.index(x) for x in letters.split()]
    return out, fixes, breaks, off, goal, limit


def too_many(times, breaks, limit):
    """Warnings for every minute or more with too many players. times: when each one was seen."""
    seconds = np.arange(0, int(max(t.max() for t in times.values())) + 2)
    there = np.zeros((len(times), len(seconds)), bool)
    for on, t in zip(there, times.values()):
        t = np.sort(t)
        for s in np.split(t, np.flatnonzero(np.diff(t) > OFF_FIELD) + 1):
            on[int(s[0]) : int(s[-1]) + 1] = True
    for start, end in breaks:
        there[:, (seconds >= start) & (seconds <= end)] = False
    names, out = list(times), []
    clock = lambda t: f"{t // 60:.0f}:{t % 60:02.0f}"
    crowded = np.flatnonzero(there.sum(0) > limit)
    for spell in np.split(crowded, np.flatnonzero(np.diff(crowded) > 5) + 1):
        if len(spell) < 60:
            continue
        near = np.array([[np.abs(t - x).min() < 1.0 for x in spell] for t in times.values()])
        most = near.sum(0)
        together = int(np.percentile(most, 95))  # not the moment of a substitution
        who = [n for n, share in zip(names, there[:, spell].mean(1)) if share > 0.5]
        text = f"more than {limit} players from {clock(spell[0])} to {clock(spell[-1])}: {', '.join(who)}. "
        if together > limit:
            text += f"{together} of them were in sight together, look at {clock(np.median(spell[most == together]))}"
        else:
            text += f"Never more than {together} in sight together, so probably somebody is mixed up"
        out.append(text)
    return out


def add_fixes(folder, info, rows, cover, wrong):
    """Turn "the picture in this row at this minute" into a time and place, kept in names.txt.

    wrong: (row, minute, who it really is)"""
    last = np.load(os.path.join(folder, "final.npz"))
    labels, seen = list(last["names"]), last["rows"]
    ids = {(r[0], r[1], r[4]): i for i, r in enumerate(rows)}  # frame, left, bottom
    lines = []
    for row, minute, name in wrong:
        if row not in labels:
            raise SystemExit(f"there is no row {row} in final.png")
        mine = seen[seen[:, 0] == labels.index(row)]
        k = np.array([ids[(r[1], r[2], r[5])] for r in mine])
        shown = [a for a, _, m in chosen(info, rows, cover, [k]) if m == int(minute)]
        if not shown:
            raise SystemExit(f"row {row} has no picture at minute {minute}")
        f, x1, _, x2, y2 = rows[shown[0], :5]
        lines.append(f"{name} = @{f / info['fps']:.3f},{(x1 + x2) / 2:.0f},{y2:.0f}  # was in row {row}, minute {minute}\n")
    with open(os.path.join(folder, "names.txt"), "a", encoding="utf-8") as file:
        file.writelines(lines)


def learn(parts, owner):
    """What tells these players apart all game long: near or far, in any light."""
    middle = np.mean([parts[owner == n].mean(0) for n in np.unique(owner)], axis=0)
    spread = (parts - middle).astype(np.float64)
    basis = np.linalg.eigh(spread.T @ spread)[1][:, ::-1][:, :60].T  # the 60 directions people differ in most
    z = (parts - middle) @ basis.T
    noise = np.mean([np.cov(z[owner == n].T) for n in np.unique(owner) if (owner == n).sum() > 1], axis=0)
    noise = 0.8 * noise + 0.2 * np.trace(noise) / len(noise) * np.eye(len(noise))
    size, turn = np.linalg.eigh(noise)
    return middle, basis.T @ turn @ np.diag(size**-0.5)


def absent(who, middle, seconds, players):
    """0.5 for players seen just before or just after a piece, down to -0.5 for players seen neither.

    Substitutions last minutes, so a few seconds of somebody on the bench are a mix-up. Someone
    coming on is only seen afterwards, someone going off only before."""
    out = np.zeros((len(who), players))
    for a in range(len(who)):
        away = middle - middle[a]
        sides = []
        for side in ((away < 0) & (away > -AROUND), (away > 0) & (away < AROUND)):
            side &= who >= 0
            sides.append(np.bincount(who[side], weights=seconds[side], minlength=players))
        out[a] = np.minimum((np.maximum(*sides) + seconds[a]) / (0.4 * AROUND), 1) - 0.5
    return out


def assign(score, weight, never, chain, told, prior, off):
    """Most fitting player per piece; nobody is in two places at once.

    Pieces of one chain support each other. score: pieces x players, off: who can't be it."""
    n, players = score.shape
    who = np.full(n, -1)
    given = np.flatnonzero(told >= 0)
    score = score.copy()
    score[given] = -1
    score[given, told[given]] = 1  # pulls the rest of its chain along
    total = score * weight[:, None]
    support = np.zeros((chain.max() + 1, players))
    np.add.at(support, chain, total)
    mass = np.bincount(chain, weights=weight, minlength=len(support))
    fit = 0.5 * score + 0.5 * support[chain] / np.maximum(mass[chain], 1e-9)[:, None] + ABSENT * prior
    fit[off] = -1
    fit[given] = -1
    fit[given, told[given]] = 9  # what a person said is certain
    for a in given:
        fit[never[a] & (told != told[a]), told[a]] = -1
    order = np.sort(fit, axis=1)
    sure = (order[:, -1] - order[:, -2]) * np.sqrt(weight)
    taken = np.zeros((n, players), bool)  # a conflicting piece already is this player
    for a in np.argsort(-sure):
        choice = np.where(taken[a], -np.inf, fit[a])
        best = int(choice.argmax())
        if choice[best] > UNSURE:
            who[a] = best
            taken[never[a], best] = True
    for _ in range(5):  # hand a piece over if that improves the whole
        changed = 0
        for a in range(n):
            now = fit[a, who[a]] if who[a] >= 0 else UNSURE
            for q in np.argsort(-fit[a])[:3]:
                gain = (fit[a, q] - now) * weight[a]
                if q == who[a] or gain <= 0:
                    continue
                rivals = np.flatnonzero(never[a] & (who == q))
                gain -= sum((fit[r, q] - UNSURE) * weight[r] for r in rivals)
                if gain > 0:
                    who[rivals] = -1
                    who[a] = q
                    changed += 1
                    break
        for a in np.flatnonzero(who < 0):
            for q in np.argsort(-fit[a]):
                if fit[a, q] > UNSURE and not (never[a] & (who == q)).any():
                    who[a] = q
                    changed += 1
                    break
        if not changed:
            break
    return who


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder")
    ap.add_argument("--fix", nargs=3, action="append", metavar=("ROW", "MINUTE", "PLAYER"),
                    help="correct one picture; can be given several times")
    args = ap.parse_args()
    state = np.load(os.path.join(args.folder, "state.npz"))
    info, rows, _, looks = load_parts(args.folder, float(state["until"]))
    fps, rate, cover = info["fps"], info["fps"] / info["every"], state["cover"]
    yards, noise, _ = standing(rows, fps, str(state["map"]))
    pieces = np.split(state["ids"], np.cumsum(state["lengths"])[:-1])
    if args.fix:
        add_fixes(args.folder, info, rows, cover, args.fix)
    given, fixes, breaks, off_times, goal, limit = read_names(os.path.join(args.folder, "names.txt"))
    names = list(dict.fromkeys([*given, *(name for name, *_ in fixes)]))
    middle = np.array([(rows[p[0], 0] + rows[p[-1], 0]) / 2 for p in pieces]) / fps
    play = ~np.any([(middle > start) & (middle < end) for start, end in breaks] + [np.zeros(len(pieces), bool)], axis=0)
    pieces, middle = [p for p, k in zip(pieces, play) if k], middle[play]
    letter, chain = state["letter"][play], state["chain"][play]
    fixed = np.full(len(pieces), -1)
    for q, letters in enumerate(given.values()):
        fixed[np.isin(letter, letters)] = q
    told = np.full(len(pieces), -1)
    for name, second, x, y in fixes:
        miss = [
            np.abs(np.column_stack([(rows[p, 0] / fps - second) * 1000, (rows[p, 1] + rows[p, 3]) / 2 - x, rows[p, 4] - y])).max(1).min()
            for p in pieces
        ]
        a = int(np.argmin(miss))
        if miss[a] > 40 or name not in names:
            print(f"correction not used: {name} at {second} s")
            continue
        told[a] = fixed[a] = names.index(name)

    parts, piece_of = [], []
    known = np.isfinite(looks[:, 0])
    for a, p in enumerate(pieces):
        good = p[known[p] & (cover[p] < 0.3)]
        good = good if len(good) >= 2 else p[known[p]]
        for part in np.array_split(good, max(1, len(good) // 5)):
            parts.append(looks[part].astype(np.float32).mean(0))
            piece_of.append(a)
    parts, piece_of = np.stack(parts), np.array(piece_of)
    weight = np.array([min(len(p) / rate, 6) for p in pieces])
    never, _ = rules(pieces, rows, yards, fps, rate)
    span = np.array([(rows[p[0], 0], rows[p[-1], 0]) for p in pieces]) / fps
    for q in np.unique(told[told >= 0]):  # a small jump between two pictures a person named doesn't matter
        mine = np.flatnonzero(told == q)
        together = np.minimum(span[mine, 1][:, None], span[mine, 1]) - np.maximum(span[mine, 0][:, None], span[mine, 0]) > 0.1
        never[np.ix_(mine, mine)] &= together
    off = np.zeros((len(pieces), len(names)), bool)
    for name, start, end in off_times:
        if name not in names:
            raise SystemExit(f"names.txt says when {name} was off, but has no rows for {name}")
        off[(middle > start) & (middle < end), names.index(name)] = True
    example = fixed.copy()
    example[(fixed >= 0) & (told < 0) & off[np.arange(len(pieces)), fixed]] = -1
    minute = np.array([rows[p[0], 0] / fps // 60 for p in pieces])

    def scores(example, without=None):
        """How much every piece looks like each player, judged by the examples."""
        use = example[piece_of] >= 0
        if without is not None:
            use &= ~without[piece_of]
        middle, change = learn(parts[use], example[piece_of][use])
        z = (parts - middle) @ change
        z /= np.linalg.norm(z, axis=1)[:, None]
        centers = np.stack([z[use & (example[piece_of] == q)].mean(0) for q in range(len(names))])
        centers /= np.linalg.norm(centers, axis=1)[:, None]
        s = np.zeros((len(pieces), len(names)))
        np.add.at(s, piece_of, z @ centers.T)
        return s / np.bincount(piece_of, minlength=len(pieces))[:, None]

    # Honest check: name the examples of each stretch of the game with the examples of the rest.
    right = total = 0
    for block in np.unique(minute // 4):
        away = minute // 4 == block
        if len(np.unique(example[~away & (example >= 0)])) < len(names):
            continue
        s = scores(example, away)
        some = away & (example >= 0) & (weight > 1)
        right += (s[some].argmax(1) == example[some]).sum()
        total += some.sum()
    print(f"check: {right} of {total} example pieces recognized without having seen those minutes")

    seconds = np.array([len(p) for p in pieces]) / rate
    others = [q for q, name in enumerate(names) if name.startswith("ignore")]  # they come and go
    prior = np.zeros((len(pieces), len(names)))
    for _ in range(6):
        who = assign(scores(example), weight, never, chain, told, prior, off)
        prior = absent(who, middle, seconds, len(names))
        prior[:, others] = 0
        if (who == example).all():
            break
        example = who
    for a in np.flatnonzero((told >= 0) & (who != told)):
        print(f"correction not used: {names[told[a]]} at {middle[a]:.0f} s, they are somewhere else at that time")
    for q, name in enumerate(names):
        print(f"{name:>15}: {seconds[who == q].sum():5.0f} s, of the examples kept {seconds[(who == q) & (fixed == q)].sum() / max(1, seconds[fixed == q].sum()):.0%}")
    print(f"         nobody: {seconds[who < 0].sum():5.0f} s")
    keep = [q for q, name in enumerate(names) if q not in others and (who == q).any()]
    players = [np.concatenate([p for p, w in zip(pieces, who) if w == q]) for q in keep]
    labels = [names[q] for q in keep]
    if len(state["keeper"]):
        k, left = state["keeper"].astype(int), np.ones(len(state["keeper"]), bool)
        for name in dict.fromkeys(name for name, *_ in goal):
            t = rows[k, 0] / fps
            mine = left & np.any([(t >= start) & (t <= end) for keeper, start, end in goal if keeper == name], axis=0)
            if mine.any():
                players.append(k[mine])
                labels.append(f"GK {name}")
                left &= ~mine
        if left.any() and not goal:
            players.insert(0, k)
            labels.insert(0, "GK")
    for start, end in breaks:
        players = [k[(rows[k, 0] / fps < start) | (rows[k, 0] / fps > end)] for k in players]
    report(args.folder, "final", info, rows, yards, noise, cover, players, labels)
    if limit:
        times = {}
        for name, k in zip(labels, players):  # a player in goal is the same person
            times.setdefault(name.removeprefix("GK "), []).append(rows[k, 0] / fps)
        warnings = too_many({name: np.concatenate(t) for name, t in times.items() if sum(map(len, t))}, breaks, limit)
        print("\n".join(warnings) or f"never more than {limit} players for a minute")
        with open(os.path.join(args.folder, "final.txt"), "a", encoding="utf-8") as file:
            file.write("".join(f"\n{w}" for w in warnings))


if __name__ == "__main__":
    main()
