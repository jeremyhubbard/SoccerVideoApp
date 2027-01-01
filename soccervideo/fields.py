"""The fields that were measured before. On those, a few clicks are enough for a new game.

    fields/bu16/screen.json   its name, a drawing of its lines, and the spots to click
    fields/bu16/lines.json, map.npz   the painted lines and the lens, for locate_field.py

New ones are made with processing/metrics/fit_field.py and add_field.py.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

FIELDS = Path(__file__).resolve().parent.parent / "fields"
ENOUGH = 4  # spots that must be clicked


@dataclasses.dataclass
class Field:
    folder: Path
    name: str
    layout: str  # of the pictures its lens was measured in, see layout()
    size: tuple  # length and width, yards
    drawing: list  # {"color", "path": [[x, y], ...]} in yards
    spots: list  # {"text", "x", "y", "at": [x, y] in yards, "about": where it was in the first game}

    @property
    def key(self) -> str:
        return self.folder.name


def load(folder: Path | None = None) -> list:
    out = []
    for file in sorted((folder or FIELDS).glob("*/screen.json")):
        data = json.loads(file.read_text(encoding="utf-8"))
        out.append(Field(file.parent, data["name"], data["layout"], tuple(data["size"]), data["drawing"], data["spots"]))
    return out


def layout(calibration: Path) -> str:
    """Which kind of picture a calibration makes: "panorama" with the lens correction, whatever the recording. Older
    calibrations: "cut" (for recordings before 2026-12-22) or "whole"."""
    data = json.loads(calibration.read_text(encoding="utf-8"))
    return "panorama" if data.get("panorama") else data.get("layout", "cut")


def fits(field: Field, picture: str) -> bool:
    """Can this field be used in such a picture (see layout())? With the lens correction every field can: the
    calibration knows the lens, so only the field's lines and sizes are needed."""
    return picture in ("panorama", field.layout)


def corners(field: Field, clicks: list) -> list:
    """What locate_field.py wants to know."""
    return [{"x": field.spots[n]["x"], "y": field.spots[n]["y"], "pixel": [x, y]} for n, x, y in clicks]
