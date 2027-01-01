"""What the app remembers between runs, in two files in the user's own settings folder.

options.json    the options on screen, with names to read. Made on the first run. People may edit it.
settings.json   the rest: where the games are, and how to reach the camera
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from pathlib import Path

from soccervideo import games

SHIRTS = ("white", "blue", "red", "dark")


def settings_file() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "SoccerVideoApp" / "settings.json"


def options_file(settings: Path | None = None) -> Path:
    return (settings or settings_file()).with_name("options.json")


def _read(file: Path) -> dict | None:
    """None if it isn't there or can't be understood."""
    try:
        data = json.loads(file.read_text(encoding="utf-8-sig"))  # some editors put a mark in front
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write(file: Path, data: dict) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    new = file.with_suffix(".new")
    new.write_text(json.dumps(data, indent=2), encoding="utf-8")
    new.replace(file)


@dataclasses.dataclass
class Settings:
    storage: str = ""  # the folder with one folder per game
    pi_address: str = "raspberrypi.local"
    pi_user: str = "pi"
    pi_works: bool = False  # the camera has answered with this address and user name
    even_join: bool = True  # stitching: shift near things so that they don't jump where the two pictures meet
    rectangle: bool = False  # stitching: fill the whole picture instead of a black outline, with more distortion
    steps: list = dataclasses.field(default_factory=lambda: ["stitch", "metrics"])
    metrics: list = dataclasses.field(default_factory=lambda: ["distance", "speed", "minutes"])
    team: str = "white"
    keeper: str = "red"
    flip: bool = False  # play recordings upside down, for a camera that hangs that way
    widen: bool = True  # play recordings with normal proportions, not squeezed as they're recorded

    # Not saved, so without a type:
    problem = ""  # what to tell the user about the options file
    _known = None  # the options as they were last read or saved

    @classmethod
    def start(cls, path: Path | None = None) -> "Settings":
        """When the app starts. Makes the options file if there is none."""
        settings = cls.load(path)
        if not options_file(path).exists():
            try:
                settings.save(path)
            except OSError as exc:
                settings.problem = f"Could not make the options file: {exc}"
        return settings

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        """Anything missing or unreadable gets its default: settings never stop the app."""
        settings = cls()
        data = _read(path or settings_file()) or {}
        for field in dataclasses.fields(cls):  # older versions kept the options here too
            value = data.get(field.name)
            if type(value) is type(getattr(settings, field.name)):
                setattr(settings, field.name, value)
        file = options_file(path)
        options = _read(file)
        if options is not None:
            settings._use(options)
        elif file.exists():
            settings.problem = f"The options file couldn't be read, so the usual options are used: {file}"
        settings._known = settings.options()
        return settings

    def options(self) -> dict:
        """What's in the options file."""
        measured = self.metrics if "metrics" in self.steps else []
        return {
            "stitch": "stitch" in self.steps,
            **{f"measure_{key}": key in measured for key in games.METRICS},
            "our_shirts": self.team,
            "our_goalkeeper": self.keeper,
            "remove_edge_distortion": not self.rectangle,
            "clean_up_the_seam": self.even_join,
            "play_upside_down": self.flip,
            "play_with_normal_proportions": self.widen,
        }

    def _usable(self, options: dict) -> dict:
        """Without what the app doesn't know or can't use."""
        return {
            key: options[key] for key, now in self.options().items()
            if type(options.get(key)) is type(now) and (not isinstance(now, str) or options[key] in SHIRTS)
        }

    def _use(self, options: dict) -> None:
        options = {**self.options(), **self._usable(options)}
        metrics = [key for key in games.METRICS if options[f"measure_{key}"]]
        self.steps = (["stitch"] if options["stitch"] else []) + (["metrics"] if metrics else [])
        self.metrics = metrics or self.metrics
        self.team, self.keeper = options["our_shirts"], options["our_goalkeeper"]
        self.rectangle, self.even_join = not options["remove_edge_distortion"], options["clean_up_the_seam"]
        self.flip, self.widen = options["play_upside_down"], options["play_with_normal_proportions"]

    def save(self, path: Path | None = None) -> None:
        """Options that weren't changed in the app stay as they are in the file: somebody may have edited it meanwhile."""
        file, now = options_file(path), self.options()
        there = _read(file)
        if there is None and file.exists():  # a typing mistake: keep what was typed
            file.replace(file.with_name("options_unreadable.json"))
        edited = {k: v for k, v in self._usable(there or {}).items() if self._known and now[k] == self._known[k]}
        _write(file, {**now, **edited})
        self._known = now
        _write(path or settings_file(), {k: getattr(self, k) for k in ("storage", "pi_address", "pi_user", "pi_works")})
