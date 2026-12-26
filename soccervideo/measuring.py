"""What a person tells the app about a game: the field, the players, and who played when.

    metrics/setup.json   everything told, so the screens can be opened again
    metrics/names.txt    the part that processing/metrics/names.py reads. Lines that weren't written
                         by the app (corrections, or lines written by hand) are kept as they are.
"""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
NOT_OURS = "ignore"
BEGIN, END = "# --- written by the app ---", "# --- end of the app's part ---"
_AROUND = 15  # seconds before and after a substitution in which both may be on the field
_LATE = 24 * 3600


class Unclear(ValueError):
    """Something typed in doesn't make sense. The text says what."""


@dataclasses.dataclass
class Setup:
    field: str = ""
    clicks: list = dataclasses.field(default_factory=list)  # [number of the spot, x, y in the picture]
    begin: int = 0  # the part of the video to search, in seconds. 0 as the end: until the video ends
    end: int = 0
    defended: str = ""  # the goal we defended first: left, right, or empty if unknown
    players: list = dataclasses.field(default_factory=list)
    halves: list = dataclasses.field(default_factory=list)  # [[from, to], [from, to]] in seconds
    keepers: list = dataclasses.field(default_factory=lambda: ["", ""])
    started: list = dataclasses.field(default_factory=lambda: [[], []])
    changes: list = dataclasses.field(default_factory=list)  # [second, [on], [off]]
    most: int = 0  # how many of us may play at once, keeper included. 0: don't check
    rows: dict = dataclasses.field(default_factory=dict)  # {"A": "8", "B": ""}: who is in which row, "" if mixed
    draft: bool = False  # the rows were saved for later, so they aren't in names.txt yet

    @classmethod
    def load(cls, metrics: Path) -> "Setup":
        try:
            data = json.loads((metrics / "setup.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {field.name for field in dataclasses.fields(cls)}
        return cls(**{key: value for key, value in data.items() if key in known}) if isinstance(data, dict) else cls()

    def save(self, metrics: Path) -> None:
        metrics.mkdir(parents=True, exist_ok=True)
        write(metrics / "setup.json", json.dumps(dataclasses.asdict(self), indent=1))


def write(file: Path, text: str) -> None:
    new = file.with_name(file.name + ".new")
    new.write_text(text, encoding="utf-8")
    new.replace(file)


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02}"


def seconds(text: str) -> int:
    """ "18:44" -> 1124"""
    match = re.fullmatch(r"\s*(\d{1,3}):([0-5]?\d)\s*", text)
    if not match:
        raise Unclear(f'"{text.strip()}" isn\'t a time. Write minutes and seconds of the video, like 18:44.')
    return int(match[1]) * 60 + int(match[2])


def people(text: str, players: list | None = None) -> list:
    """ "8, 9" -> ["8", "9"]. players: only these are allowed."""
    some = list(dict.fromkeys(" ".join(word.split()) for word in re.split(r"[,;\n]", text) if word.strip()))
    if players is None:
        for name in some:
            bad = re.search(r"[=#@]", name) or re.search(r"( off| in goal)$", name)
            if bad or name in ("players", "break") or name.startswith(NOT_OURS) or name.startswith("GK"):
                raise Unclear(f'"{name}" can\'t be used as a name. Use the shirt number or a first name.')
        return some
    for name in some:
        if name not in players:
            raise Unclear(f'"{name}" isn\'t in the list of players.')
    return some


def last_players(games: list, field: str) -> list:
    """The players of the latest game on the same field: most likely the same team."""
    for game in games:  # newest first
        setup = Setup.load(game.metrics)
        if setup.players and setup.field == field:
            return setup.players
    return []


def off_times(setup: Setup) -> dict:
    """{player: [(from, to), ...]} when each one surely was not on the field, from the substitutions."""
    out = {name: [] for name in setup.players}
    for (begin, end), started, keeper in zip(setup.halves, setup.started, setup.keepers):
        if keeper in out:
            out[keeper].append((begin, end))  # in goal, so not one of the field players
        if not started:
            continue
        on = {name: name in started or name == keeper for name in setup.players}
        since = {name: begin for name in setup.players}
        for when, come, go in sorted(setup.changes, key=lambda change: change[0]):
            if not begin <= when < end:
                continue
            for name in [*come, *go]:
                if on[name] == (name in come):
                    raise Unclear(
                        f"At {clock(when)}, {name} comes {'on' if name in come else 'off'}, but is already "
                        f"{'on' if on[name] else 'off'} the field then. Check the changes before that, or who started."
                    )
                if name in come and when - _AROUND > since[name]:
                    out[name].append((since[name], when - _AROUND))
                on[name], since[name] = name in come, when + _AROUND
        for name in setup.players:
            if not on[name] and since[name] < end and name != keeper:
                out[name].append((since[name], end))
    return {name: times for name, times in out.items() if times}


def check(setup: Setup) -> None:
    for begin, end in setup.halves:
        if begin >= end:
            raise Unclear(f"A half can't start at {clock(begin)} and end at {clock(end)}.")
    if len(setup.halves) == 2 and setup.halves[0][1] > setup.halves[1][0]:
        raise Unclear("The second half starts before the first one ends.")
    for when, _, _ in setup.changes:
        if not any(begin <= when < end for begin, end in setup.halves):
            raise Unclear(f"The substitution at {clock(when)} is outside both halves.")
    off_times(setup)


def read_rows(file: Path) -> dict:
    """{"A": "8", "B": "ignore-B", ...} from names.txt, whoever wrote it."""
    rows = {}
    for line in file.read_text(encoding="utf-8").splitlines() if file.is_file() else []:
        name, letters = _row(line)
        rows.update({letter: name for letter in letters})
    return rows


def rows_so_far(metrics: Path, setup: Setup) -> dict:
    """names.txt counts, unless something newer was saved for later. Only the app knows the mixed rows."""
    if setup.draft:
        return dict(setup.rows)
    return {**{letter: "" for letter, name in setup.rows.items() if not name}, **read_rows(metrics / "names.txt")}


def _row(line: str) -> tuple:
    """(name, letters) of a line like "18 = F G", otherwise ("", [])."""
    name, _, value = line.split("#")[0].partition("=")
    name, letters = name.strip(), value.split()
    if name in ("", "players", "break") or name.endswith((" off", " in goal")) or not letters:
        return "", []
    return (name, letters) if all(len(x) == 1 and x in LETTERS for x in letters) else ("", [])


def by_hand(file: Path) -> list:
    """The lines of names.txt that aren't the app's and don't say who is in which row."""
    out, ours = [], False
    for line in file.read_text(encoding="utf-8").splitlines() if file.is_file() else []:
        if line.strip() in (BEGIN, END):
            ours = line.strip() == BEGIN
        elif not ours and not _row(line)[0]:
            out.append(line)
    return out


def _corrected(lines: list) -> list:
    """The names in corrections like "8 = @567.3,1200,340"."""
    return [line.partition("=")[0].strip() for line in lines if line.partition("=")[2].strip().startswith("@")]


def players_in(file: Path) -> list:
    """Our players in names.txt, for games that were named before there was a list of them."""
    names = [*read_rows(file).values(), *_corrected(by_hand(file))]
    names = [name for name in dict.fromkeys(names) if not name.startswith((NOT_OURS, "GK"))]
    return sorted(names, key=lambda name: (len(name), name))


def write_names(file: Path, rows: dict, setup: Setup) -> None:
    """rows: {"A": "8", "B": "ignore-B", ...}; rows that are left out are sorted by the script."""
    check(setup)
    kept = by_hand(file)
    names = {}
    for letter, name in sorted(rows.items()):
        names.setdefault(name, []).append(letter)
    if not any(not name.startswith(NOT_OURS) for name in names):
        raise Unclear("Name at least one of our players first.")
    corrected = set(_corrected(kept))
    lines = [f"{name} = {' '.join(letters)}" for name, letters in names.items()]
    span = lambda times: ", ".join(f"{clock(a)}-{clock(b)}" for a, b in times)
    if setup.halves:
        edges = [0, *(x for half in setup.halves for x in half), _LATE]
        lines.append(f"break = {span([(a, b) for a, b in zip(edges[::2], edges[1::2]) if a < b])}")
    for name, times in off_times(setup).items():
        if name in names or name in corrected:  # names.py doesn't know anybody else
            lines.append(f"{name} off = {span(times)}")
    for half, keeper in zip(setup.halves, setup.keepers):
        if keeper:
            lines.append(f"{keeper} in goal = {span([half])}")
    if setup.most:
        lines.append(f"players = {setup.most}")
    write(file, "\n".join([BEGIN, *lines, END, *kept]) + "\n")


def times_by_hand(file: Path) -> bool:
    """Somebody wrote into names.txt who played when. The app leaves that alone."""
    for line in by_hand(file):
        name = line.split("#")[0].partition("=")[0].strip()
        if name in ("players", "break") or name.endswith((" off", " in goal")):
            return True
    return False
