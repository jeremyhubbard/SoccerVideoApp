"""What the app remembers between runs. Kept in the user's own settings folder."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from pathlib import Path


def settings_file() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "SoccerVideoApp" / "settings.json"


@dataclasses.dataclass
class Settings:
    storage: str = ""  # the folder with one folder per game
    pi_address: str = "raspberrypi.local"
    pi_user: str = "pi"
    pi_works: bool = False  # the camera has answered with this address and user name
    calibration: str = ""  # the last one used, as a file name in the calibrations folder
    steps: list = dataclasses.field(default_factory=lambda: ["stitch", "metrics"])
    metrics: list = dataclasses.field(default_factory=lambda: ["distance", "speed", "minutes"])
    team: str = "white"
    keeper: str = "red"
    flip: bool = False  # play recordings upside down, for a camera that hangs that way
    widen: bool = True  # play recordings with normal proportions, not squeezed as they're recorded

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        """Anything missing or unreadable gets its default: settings never stop the app."""
        settings = cls()
        try:
            data = json.loads((path or settings_file()).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return settings
        if isinstance(data, dict):
            for field in dataclasses.fields(cls):
                value = data.get(field.name)
                if type(value) is type(getattr(settings, field.name)):
                    setattr(settings, field.name, value)
        return settings

    def save(self, path: Path | None = None) -> None:
        path = path or settings_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        new = path.with_suffix(".new")
        new.write_text(json.dumps(dataclasses.asdict(self), indent=2), encoding="utf-8")
        new.replace(path)
