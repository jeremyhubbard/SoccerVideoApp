"""The processing steps: which command each one runs, and what its output means."""

from __future__ import annotations

import dataclasses
import os
import re
import shutil
import sys
from pathlib import Path

from soccervideo import fields, measuring

ROOT = Path(__file__).resolve().parent.parent
PROCESSING = ROOT / "processing"
STITCH = PROCESSING / "stitching" / "stereo_stitch.py"
METRICS = PROCESSING / "metrics"

_STITCH_PROGRESS = re.compile(r"(\d+)/(\d+) frames done.*?(?:about ([\d.]+) h left)?$")
_SEARCH_PROGRESS = re.compile(r"^(\d+) min: (done|already done|FAILED)")


def processing_python() -> Path:
    folder = PROCESSING / ".venv"
    return folder / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


@dataclasses.dataclass
class Step:
    title: str
    command: list
    cwd: Path
    minutes: float = 0  # length of the video, to turn "20 min: done" into progress
    made: tuple = ()  # (temporary, final) file: gets its real name only once it's complete

    def progress(self, line: str):
        """(fraction done or None, text for the user or None) for one line of output."""
        match = _STITCH_PROGRESS.search(line)
        if match:
            done, total, hours = int(match[1]), int(match[2]), match[3]
            left = f", about {float(hours) * 60:.0f} min left" if hours else ""
            return done / max(1, total), f"{self.title}{left}"
        match = _SEARCH_PROGRESS.match(line)
        if match and self.minutes:
            done = min(1.0, (int(match[1]) + 10) / self.minutes)
            return done, f"{self.title}, {match[1]} min into the game"
        return None, None


class NotReady(Exception):
    """This step needs something from the user first. The text says what."""


def check_tools() -> None:
    if not processing_python().is_file():
        raise NotReady('The video processing isn\'t installed yet. Run "uv sync" in the processing folder.')
    if shutil.which("ffmpeg") is None:
        raise NotReady("ffmpeg is missing. It's needed for all video processing (see the README).")


def next_calibration(game) -> Path:
    """The calibration for stitching this game now. Becomes calibration.json once the new video is complete: until
    then that one belongs to the old video. It's kept if stitching is stopped, so that it goes on with the same one."""
    return game.folder / "calibration_new.json"


def calibrate(game) -> Step:
    """Work out how the two pictures fit together, from several moments of the game: processing/stitching/panorama.py."""
    return Step("Calibrating", _align(game, next_calibration(game), "--auto"), STITCH.parent)


def shape(file: Path, rectangle: bool) -> Step:
    """Choose the outline of the picture. It's part of the calibration, because measuring has to know it too."""
    command = [processing_python(), STITCH, "shape", "rectangle" if rectangle else "natural", "-c", file]
    return Step("Calibrating", command, STITCH.parent)


def calibrate_by_hand(game, seconds: float, rectangle: bool = False) -> list:
    """From one moment that a person chose. Then stitches one picture to look at. See use_trial()."""
    look = [processing_python(), STITCH, "stitch-preview", game.folder / longest(game), "--time", f"{seconds:g}"]
    look += ["-c", trial(game), "-o", preview_file(game)]
    return [
        Step("Calibrating", _align(game, trial(game), "--time", f"{seconds:g}"), STITCH.parent),
        shape(trial(game), rectangle),
        Step("Making a preview", look, STITCH.parent),
    ]


def _align(game, file: Path, *moment) -> list:
    if game.missing:
        raise NotReady(f"These videos are missing: {', '.join(game.missing)}. Copy the game again.")
    video = game.folder / longest(game)
    return [processing_python(), STITCH, "align", video, *moment, "-c", file, "--rotate-halves", "180", "--model", "panorama"]


def trial(game) -> Path:
    """A calibration made by hand that nobody has agreed to yet."""
    return game.folder / "calibration_trial.json"


def stitching_notes(game) -> Path:
    """How fast each stitching went, how busy the computer was, and what held it up. Written by speed.py."""
    return game.folder / "stitching_notes.txt"


def stitch(game, even_join: bool = True) -> Step:
    file = next_calibration(game)
    if game.missing:
        raise NotReady(f"These videos are missing: {', '.join(game.missing)}. Copy the game again.")
    command = [processing_python(), STITCH, "process", game.folder, "-c", file, "-o", game.unfinished, "--keep-audio",
               "--notes", stitching_notes(game)]
    command += [] if even_join else ["--no-even-join"]
    return Step("Stitching", command, STITCH.parent, made=(game.unfinished, game.stitched))


def longest(game) -> str:
    return max(game.videos, key=lambda name: (game.folder / name).stat().st_size)


def preview_file(game) -> Path:
    return game.folder / "calibration_preview.png"


def metrics(game, team: str, keeper: str, minutes: float) -> list:
    """The steps that can run now. Raises NotReady if a person has to do something first."""
    if not game.stitched.is_file():
        raise NotReady("Stitch this game first.")
    if not game.field_marked:
        raise NotReady("The field isn't marked in this game yet, so distances can't be measured. Click Mark the field...")
    python, folder, setup = processing_python(), game.metrics, measuring.Setup.load(game.metrics)
    views = folder / "views.json"  # there if somebody bumped the camera
    group = [python, METRICS / "game.py", folder, "--map", views if views.is_file() else folder / "map.npz"]
    group += ["--team", team] + (["--keeper", keeper] if keeper else [])
    group += (["--defended", setup.defended] if setup.defended else []) + (["--until", setup.end] if setup.end else [])
    find = [python, METRICS / "detect_game.py", game.stitched, folder, *_times(setup)]
    steps = [Step("Finding the players", find, METRICS, minutes)]
    if not (game.players_named and (folder / "state.npz").is_file()):  # the names belong to the rows found before
        steps.append(Step("Telling the players apart", group, METRICS))
        steps.append(Step("Cutting out pictures of the players", close_ups(game).command, METRICS))
    if game.players_named:
        steps.append(Step("Measuring", [python, METRICS / "names.py", folder], METRICS))
    return steps


def _times(setup: measuring.Setup) -> list:
    out = ["--from", measuring.clock(setup.begin)] if setup.begin else []
    return out + (["--to", measuring.clock(setup.end)] if setup.end else [])


def close_ups(game) -> Step:
    return Step("Cutting out pictures of the players", [processing_python(), METRICS / "closeups.py", game.metrics, "game"], METRICS)


def sort_players(game, fixes: dict) -> Step:
    """fixes: {(row, minute) of the result: who it really is}"""
    command = [processing_python(), METRICS / "names.py", game.metrics]
    for (row, minute), who in fixes.items():
        command += ["--fix", row, minute, who]
    return Step("Sorting the players", command, METRICS)


def positions(game, defended: str = "") -> Step:
    command = [processing_python(), METRICS / "positions.py", game.metrics] + (["--defended", defended] if defended else [])
    return Step("Drawing the position map", command, METRICS)


def empty_field(game) -> Step:
    command = [processing_python(), METRICS / "empty_field.py", game.stitched, "-o", game.metrics / "empty_field.png"]
    return Step("Making a picture of the empty field (about half a minute)", command, METRICS)


def measure_field(game, field: fields.Field, calibration: Path, setup: measuring.Setup) -> Step:
    command = [processing_python(), METRICS / "views.py", game.stitched, game.metrics, "--known", field.folder]
    command += ["--stitch", calibration, *_times(setup)]
    return Step("Measuring the field (about 2 minutes)", command, METRICS)


def calibration_of(game) -> Path:
    """The calibration this game was stitched with. Any other one would give wrong distances."""
    copy = game.folder / "calibration.json"
    if not copy.is_file():
        raise NotReady(
            "This game was stitched before the lens correction, and can't be measured like that. Right-click on it and "
            "choose Stitch again."
        )
    return copy


def environment() -> dict:
    """For the processing programs: say everything at once, and in the same encoding everywhere. OpenCV doesn't
    remark on single damaged pictures (-8: quiet), because that would hide why something didn't work."""
    return {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1", "OPENCV_FFMPEG_LOGLEVEL": "-8"}
