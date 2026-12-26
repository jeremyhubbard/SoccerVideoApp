"""Who is who in a new game? Suggests names by comparing with a finished game of the same team.

    .venv\\Scripts\\python suggest.py bu16_c --from bu16_b

Run it after game.py. Both teams must wear the same kit in both games. Prints the best matches for
every row of game.png; look at the pictures before writing them into names.txt.
"""

import argparse
import os

import numpy as np

from game import LETTERS, load_parts
from names import learn


def averages(looks, cover, ids):
    """Several average looks for one person or piece, from the sightings that show them clearly."""
    good = ids[np.isfinite(looks[ids, 0]) & (cover[ids] < 0.3)]
    return [looks[p].astype(np.float32).mean(0) for p in np.array_split(good, max(1, len(good) // 5)) if len(p)]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder")
    ap.add_argument("--from", dest="known", required=True, help="folder of the finished game")
    args = ap.parse_args()

    state = np.load(os.path.join(args.known, "state.npz"))
    _, rows, _, looks = load_parts(args.known, float(state["until"]))
    final = np.load(os.path.join(args.known, "final.npz"))
    labels, index = list(final["names"]), {(r[0], r[1], r[4]): i for i, r in enumerate(rows)}
    names, parts, owner = [], [], []
    for n, name in enumerate(labels):
        if name.startswith("GK"):
            continue
        ids = np.array([index[(r[1], r[2], r[5])] for r in final["rows"][final["rows"][:, 0] == n]])
        some = averages(looks, state["cover"], ids)
        parts += some
        owner += [len(names)] * len(some)
        names.append(name)
    parts, owner = np.stack(parts), np.array(owner)
    middle, change = learn(parts, owner)
    z = (parts - middle) @ change
    z /= np.linalg.norm(z, axis=1)[:, None]
    centers = np.stack([z[owner == n].mean(0) for n in range(len(names))])
    centers /= np.linalg.norm(centers, axis=1)[:, None]

    state = np.load(os.path.join(args.folder, "state.npz"))
    _, rows, _, looks = load_parts(args.folder, float(state["until"]))
    pieces = np.split(state["ids"], np.cumsum(state["lengths"])[:-1])
    groups = {}
    for a, p in zip(state["letter"], pieces):
        if a < len(LETTERS):
            groups.setdefault(int(a), []).extend(averages(looks, state["cover"], p))
    # Another day, another light: compare what sets somebody apart from the rest of that game.
    here = np.mean([np.mean(g, axis=0) for g in groups.values() if g], axis=0)
    for a in sorted(groups):
        if not groups[a]:
            continue
        z = (np.stack(groups[a]) - here) @ change
        z /= np.linalg.norm(z, axis=1)[:, None]
        score = (z @ centers.T).mean(0)
        best = np.argsort(-score)[:3]
        sure = "" if score[best[0]] - score[best[1]] > 0.15 and score[best[0]] > 0.25 else "  (not sure)"
        print(f"{LETTERS[a]}: " + ", ".join(f"{names[b]} {score[b]:.2f}" for b in best) + sure)


if __name__ == "__main__":
    main()
