"""The games in the storage folder: one folder each, with the recording and everything made from it.

    20261222_131124/
        state.json, video.ts, video_2.ts, ...   as recorded by StereoRec
        20261222_131124_stitched.mp4            made by stitching
        metrics/                                made by the player metrics
    Tests/                                      test recordings, each in a folder like the ones above
"""

from __future__ import annotations

import dataclasses
import json
import re
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QFile

TESTS = "Tests"

# What can be measured, all by the same calculation. Balls won, lost and shot are clicked instead: see ball_screen.py.
METRICS = {
    "distance": "Distance covered",
    "speed": "Top speed",
    "minutes": "Playing time",
}
PLANNED = ("Expected goals",)

_LINE = re.compile(
    r"^\s*(?P<player>.+?): on the field\s+(?P<minutes>[\d.]+) min,\s+(?P<distance>\d+) yd "
    r"\(\s*(?P<pace>\d+) per min\), top speed\s+(?P<speed>[\d.]+) mph at (?P<when>[\d:.]+), "
    r"in sight\s+(?P<sight>\d+)%"
)


@dataclasses.dataclass
class Game:
    folder: Path
    session: str
    videos: list  # names in recording order
    size: int  # bytes, of the videos that are here
    missing: list  # videos in state.json that aren't here
    recording: bool  # state.json says it was still being recorded
    name: str = ""  # what the user called it

    @property
    def stitched(self) -> Path:
        return self.folder / f"{self.session}_stitched.mp4"

    @property
    def unfinished(self) -> Path:
        """What stitching writes to. Its finished parts are next to it until the video is complete."""
        return self.folder / f"{self.session}_stitched_unfinished.mp4"

    @property
    def stitched_part(self) -> float | None:
        """How much was stitched (0 to 1) before it was stopped. None if no stitching was stopped."""
        parts = self.folder / f"{self.unfinished.name}.chunks"
        try:
            whole = json.loads((parts / "manifest.json").read_text(encoding="utf-8"))
            done = sum(int(file.read_text()) for file in parts.glob("*.done"))
            return min(1.0, done / (whole["end"] - whole["start"]))
        except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError):
            return None

    @property
    def metrics(self) -> Path:
        return self.folder / "metrics"

    @property
    def title(self) -> str:
        """The date and time if the session holds one, plus the name if somebody gave it one."""
        try:
            when = datetime.strptime(self.session, "%Y%m%d_%H%M%S").strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return self.name or self.folder.name
        if self.is_test:
            when = f"Test {when}"
        name = self.name or (self.folder.name if self.folder.name != self.session else "")
        return f"{name} ({when})" if name else when

    @property
    def is_test(self) -> bool:
        return self.folder.parent.name == TESTS

    def playable(self) -> list:
        """[(title, file)] of the videos that are here, the best one to look at first."""
        some = [("Stitched video", self.stitched)] if self.stitched.is_file() else []
        parts = [self.folder / name for name in self.videos if name not in self.missing]
        return some + [(f"Recording, part {n} of {len(parts)}" if len(parts) > 1 else "Recording", p) for n, p in enumerate(parts, 1)]

    @property
    def field_marked(self) -> bool:
        return (self.metrics / "field.json").is_file() and (self.metrics / "map.npz").is_file()

    @property
    def players_named(self) -> bool:
        return (self.metrics / "names.txt").is_file()

    @property
    def close_ups_made(self) -> bool:
        """The large pictures belong to the rows of game.png, so they must not be older than those."""
        return self._up_to_date("closeups_all.png", "game.npz")

    @property
    def position_map_made(self) -> bool:
        return self._up_to_date("positions.png", "final.npz")

    def _up_to_date(self, made: str, source: str) -> bool:
        made, source = self.metrics / made, self.metrics / source
        return made.is_file() and source.is_file() and made.stat().st_mtime >= source.stat().st_mtime

    @property
    def status(self) -> str:
        if self.missing:
            return f"{len(self.missing)} video file(s) missing"
        part = self.stitched_part
        if part is None:
            return self._finished
        stopped = f"stopped at {int(part * 100)}%"
        return f"{self._finished}, stitching again {stopped}" if self.stitched.is_file() else f"Stitching {stopped}"

    @property
    def _finished(self) -> str:
        if (self.metrics / "final.txt").is_file():
            return "Measured"
        if (self.metrics / "game.txt").is_file():
            return "Players found, not named yet"
        return "Stitched" if self.stitched.is_file() else "Not stitched yet"


def read_game(folder: Path) -> Game | None:
    try:
        state = json.loads((folder / "state.json").read_text(encoding="utf-8"))
        names = [Path(str(name)).name for name in state["video_files"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    here = [name for name in names if (folder / name).is_file()]
    return Game(
        folder=folder,
        session=str(state.get("session_id") or folder.name),
        videos=names,
        size=sum((folder / name).stat().st_size for name in here),
        missing=[name for name in names if name not in here],
        recording=bool(state.get("recording_active")),
        name=str(state.get("name") or ""),
    )


def rename(game: Game, name: str) -> None:
    """Only what it's called here. The files keep their names: the measuring scripts remember them."""
    file = game.folder / "state.json"
    write_state(game.folder, {**json.loads(file.read_text(encoding="utf-8")), "name": " ".join(name.split())})


def size_of(path: Path) -> int:
    """Bytes in this file, or in everything inside this folder."""
    files = path.rglob("*") if path.is_dir() else [path]
    return sum(file.stat().st_size for file in files if file.is_file())


def recycle(path: Path) -> bool:
    """Move a file or a whole folder to the recycle bin. False if that didn't work."""
    return bool(QFile.moveToTrash(str(path)))


def write_state(folder: Path, state: dict) -> None:
    new = folder / "state.json.new"
    new.write_text(json.dumps(state, indent=2), encoding="utf-8")
    new.replace(folder / "state.json")


def find_games(storage: str | Path) -> list:
    """All games directly inside the storage folder, and the tests, newest first."""
    if not str(storage) or not Path(storage).is_dir():
        return []
    games = []
    tests = Path(storage) / TESTS
    for folder in [*Path(storage).iterdir(), *(tests.iterdir() if tests.is_dir() else [])]:
        if folder.is_dir() and not folder.name.startswith("."):
            game = read_game(folder)
            if game and game.videos:
                games.append(game)
    return sorted(games, key=lambda game: (game.session, game.folder.name), reverse=True)


def read_results(file: Path) -> tuple:
    """(one dict per player, the warnings below the table) from final.txt or game.txt."""
    players, notes = [], []
    for line in file.read_text(encoding="utf-8").splitlines():
        match = _LINE.match(line)
        if match:
            players.append(match.groupdict())
        elif line.strip():
            notes.append(line.strip())
    return players, notes


def table(players: list, metrics: list) -> tuple:
    """(headings, rows) with only the chosen metrics."""
    columns = [("Player", "player")]
    if "minutes" in metrics:
        columns.append(("Minutes", "minutes"))
    if "distance" in metrics:
        columns += [("Distance (yd)", "distance"), ("Yards per min", "pace")]
    if "speed" in metrics:
        columns += [("Top speed (mph)", "speed"), ("At", "when")]
    columns.append(("In sight (%)", "sight"))
    return [name for name, _ in columns], [[p[key] for _, key in columns] for p in players]
