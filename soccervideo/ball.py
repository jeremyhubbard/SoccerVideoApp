"""When and where the ball was won, lost and shot, as a person clicked it.

    metrics/ball.json   {"defended": "left", "second_half": 1340.0, "spots": [[seconds, "won", x, y], ...]}

x and y are pixels of the stitched picture, or null if only the time is known. They become yards with
the measured field (map.npz), so clicks from before the field was marked count too once it is.
"""

from __future__ import annotations

import array
import ast
import dataclasses
import json
import struct
import sys
import zipfile
from pathlib import Path

from soccervideo import measuring

KINDS = {"won": "Ball won", "lost": "Ball lost", "shot": "Our shot", "goal": "Our goal"}
THIRDS = ("Own third", "Middle", "Front third")
_BESIDE = 3  # yards beside the lines that still count: the far side is only that exact


@dataclasses.dataclass
class Marks:
    defended: str = ""  # the goal we defended first: left, right, or empty if unknown
    second_half: float = 0  # seconds; 0 if unknown
    spots: list = dataclasses.field(default_factory=list)  # [seconds, kind, x, y] in the order of the game

    @classmethod
    def load(cls, metrics: Path) -> "Marks":
        """What was clicked. Before the first click: what's known about the game already."""
        file = metrics / "ball.json"
        if file.is_file():
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
                spots = [[float(t), str(kind), x, y] for t, kind, x, y in data["spots"] if kind in KINDS]
                return cls(str(data["defended"]), float(data["second_half"]), sorted(spots, key=lambda spot: spot[0]))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise measuring.Unclear(f"The clicks of this game can't be read: {file} ({exc})")
        setup = measuring.Setup.load(metrics)
        marks = cls(setup.defended)
        if len(setup.halves) == 2:
            marks.second_half = float(setup.halves[1][0])
        else:
            try:
                marks.second_half = float(json.loads((metrics / "halftime.json").read_text(encoding="utf-8"))[1])
            except (OSError, ValueError, TypeError, IndexError):
                pass
        return marks

    def save(self, metrics: Path) -> None:
        metrics.mkdir(parents=True, exist_ok=True)
        measuring.write(metrics / "ball.json", json.dumps(dataclasses.asdict(self), indent=1))

    def add(self, spot: list) -> int:
        """Returns its number in the list."""
        self.spots.append(spot)
        self.spots.sort(key=lambda some: some[0])
        return next(n for n, some in enumerate(self.spots) if some is spot)

    def missing(self) -> str:
        """What still has to be said before the direction of play is known."""
        if not self.defended:
            return "which goal we defended first"
        return "" if self.second_half else "when the second half starts"

    def turned(self, seconds: float) -> bool:
        """Did we defend the right goal then?"""
        return (self.defended == "right") == (seconds < self.second_half)


def _array(file: Path, name: str) -> tuple:
    """(shape, type, bytes) of an array in an npz file. Saves installing NumPy for one table."""
    with zipfile.ZipFile(file) as box:
        data = box.read(name + ".npy")
    wide = 2 if data[6] == 1 else 4
    start = 8 + wide + struct.unpack("<H" if wide == 2 else "<I", data[8 : 8 + wide])[0]
    head = ast.literal_eval(data[8 + wide : start].decode("latin1"))
    if head["fortran_order"]:
        raise ValueError(f"{name} in {file} is stored in an unknown way")
    return head["shape"], head["descr"], data[start:]


class _Map:
    """Where on the field every pixel of the picture is."""

    def __init__(self, file: Path):
        (self.high, self.wide, _), kind, data = _array(file, "ground")
        self.yards = array.array({"<f4": "f", "<f8": "d"}[kind])
        self.yards.frombytes(data)
        if sys.byteorder == "big":
            self.yards.byteswap()
        sizes = json.loads(_array(file, "sizes")[2].decode("utf-32-le").rstrip("\0"))
        self.size = (float(sizes["length"]), float(sizes["width"]))

    def at(self, x: float, y: float) -> tuple | None:
        column, row = int(x), int(y)
        if not (0 <= column < self.wide and 0 <= row < self.high):
            return None
        n = (row * self.wide + column) * 2
        place = self.yards[n], self.yards[n + 1]
        if not all(-_BESIDE <= p <= most + _BESIDE for p, most in zip(place, self.size)):  # also if it's not a number
            return None
        return tuple(min(max(p, 0.0), most) for p, most in zip(place, self.size))


class Ground:
    """The measured field of a game. If the camera was moved during the game, there's one map per position."""

    def __init__(self, metrics: Path):
        self.maps = []  # [(from second, _Map)]
        if not (metrics / "field.json").is_file():  # nobody has said yet that it fits
            return
        try:
            views = json.loads((metrics / "views.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            views = [{"from": 0, "folder": "."}]
        self.maps = [(float(view["from"]), _Map(metrics / view["folder"] / "map.npz")) for view in views]

    def __bool__(self) -> bool:
        return bool(self.maps)

    @property
    def size(self) -> tuple:
        return self.maps[0][1].size

    def at(self, seconds: float, x: float, y: float) -> tuple | None:
        """Yards from the left goal line and from the camera's side; None if that isn't on the field."""
        now = [some for begin, some in self.maps if begin <= seconds] or [self.maps[0][1]]
        return now[-1].at(x, y)


def places(marks: Marks, ground: Ground) -> list:
    """For every spot its place in yards, turned so that we always attack to the right; None if unknown."""
    out = []
    for seconds, _, x, y in marks.spots:
        place = ground.at(seconds, x, y) if ground and x is not None and not marks.missing() else None
        if place and marks.turned(seconds):
            place = tuple(most - p for p, most in zip(place, ground.size))
        out.append(place)
    return out


def counts(marks: Marks, where: list, length: float) -> list:
    """[(name, [own third, middle, front third], total)]. A goal is a shot too."""
    out = []
    for name, kinds in (("Ball won", ("won",)), ("Ball lost", ("lost",)), ("Shots", ("shot", "goal")), ("Goals", ("goal",))):
        some = [place for spot, place in zip(marks.spots, where) if spot[1] in kinds]
        thirds = [0, 0, 0]
        for place in some:
            if place:
                thirds[min(2, int(place[0] / length * 3))] += 1
        out.append((name, thirds, len(some)))
    return out


def summary(metrics: Path) -> str:
    """One line for the main window; empty if nothing was clicked."""
    if not (metrics / "ball.json").is_file():
        return ""
    try:
        some = [spot[1] for spot in Marks.load(metrics).spots]
    except measuring.Unclear as exc:
        return str(exc)
    shots = some.count("shot") + some.count("goal")
    return f"Ball won {some.count('won')}, lost {some.count('lost')}, shots {shots}, goals {some.count('goal')}" if some else ""
