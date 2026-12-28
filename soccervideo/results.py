"""What the tests found. Every report is kept, so versions and enclosures can be compared.

    <storage>/Tests/Results/20261223_210000_ready.json, and .jpg if there's a picture with it
"""

from __future__ import annotations

import dataclasses
import json
import time
from pathlib import Path

from soccervideo import games

OK, LOOK, BAD = "ok", "look", "bad"
WORDS = {OK: "OK", LOOK: "Take a look", BAD: "Problem"}


@dataclasses.dataclass
class Result:
    level: str
    what: str
    detail: str


@dataclasses.dataclass
class Report:
    kind: str  # "ready", "recording", "rehearsal", "endurance", "speed" or "backup"
    title: str
    when: str  # 2026-12-23 21:00
    results: list
    picture: Path | None = None
    samples: list = dataclasses.field(default_factory=list)  # measured during the test, see endurance.py
    text: str = ""  # everything measured in its video, see check_details.py

    @property
    def level(self) -> str:
        return worst(self.results)


def worst(some: list) -> str:
    levels = {result.level for result in some}
    return next((level for level in (BAD, LOOK) if level in levels), OK)


def folder(storage: str | Path) -> Path:
    return Path(storage) / games.TESTS / "Results"


def picture_file(storage: str | Path, stem: str) -> Path:
    return folder(storage) / f"{stem}.jpg"


def new_stem(storage: str | Path, kind: str) -> str:
    """The name for a new report's files. Makes the folder for them."""
    folder(storage).mkdir(parents=True, exist_ok=True)
    while (folder(storage) / f"{(stem := time.strftime('%Y%m%d_%H%M%S') + '_' + kind)}.json").exists():
        time.sleep(0.1)  # two in the same second
    return stem


def save(storage: str | Path, stem: str, title: str, some: list, samples: list = (), text: str = "") -> None:
    report = {
        "kind": stem.rpartition("_")[2], "title": title, "when": time.strftime("%Y-%m-%d %H:%M"),
        "results": [dataclasses.asdict(result) for result in some], "samples": list(samples), "text": text,
    }
    file = folder(storage) / f"{stem}.json"
    new = file.with_suffix(".new")
    new.write_text(json.dumps(report), encoding="utf-8")
    new.replace(file)


def load(storage: str | Path) -> list:
    """All reports, newest first. Files that aren't reports are skipped."""
    found = []
    if not str(storage):
        return found
    for file in sorted(folder(storage).glob("*.json"), reverse=True):
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            some = [Result(str(r["level"]), str(r["what"]), str(r["detail"])) for r in data["results"]]
            if any(result.level not in WORDS for result in some):
                continue
            samples = [
                {key: value for key, value in sample.items() if value is None or isinstance(value, (int, float))}
                for sample in data.get("samples", ()) if isinstance(sample["t"], (int, float))
            ]
            picture = picture_file(storage, file.stem)
            if not picture.is_file():
                picture = None
            found.append(Report(str(data["kind"]), str(data["title"]), str(data["when"]), some, picture, samples, str(data.get("text", ""))))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return found
