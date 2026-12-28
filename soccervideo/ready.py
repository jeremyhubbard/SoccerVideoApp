"""Ready for the game? Asks the camera about everything that matters, then makes a short test recording."""

from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path
from typing import Callable

from soccervideo import check
from soccervideo.pi import Pi, PiError, Stopped, version
from soccervideo.results import BAD, LOOK, OK, Result

TEST_S = 10
GAME_HOURS = 2.5  # that much has to fit
_COLD, _WARM = 65, 75  # °C while it's not recording. At 80 the camera pauses recording.


def judge(camera: dict, now: float) -> list:
    """camera: the answer of the camera's "ready" command."""
    some = []
    if camera["recorder"]:
        some.append(Result(OK, "Recorder", "It's running"))
    else:
        some.append(Result(BAD, "Recorder", "It doesn't answer. If the camera was just switched on, wait a minute and try again."))
    if camera["by_itself"]:
        some.append(Result(OK, "Start at the field", "It records by itself when it's switched on without a network"))
    else:
        some.append(Result(BAD, "Start at the field", "Recording by itself is switched off, so it wouldn't record without this app."))
    some += _drives(camera["drives"], camera["labels"])
    if camera["microphone"]:
        some.append(Result(OK, "Microphone", "It's plugged in"))
    else:
        some.append(Result(LOOK, "Microphone", "None found. The video would have no sound."))

    flags = int(camera["throttled"] or "0", 16)
    if flags & 0x1:
        some.append(Result(BAD, "Power", "The voltage is too low right now. Use another power supply, power bank or cable."))
    elif flags & 0x10000:
        some.append(Result(LOOK, "Power", "The voltage was too low since it was switched on. Check the power supply and its cable."))
    elif camera["throttled"]:
        some.append(Result(OK, "Power", "The voltage was fine since it was switched on"))

    warmth = camera["temperature"]
    if warmth is not None:
        level = OK if warmth < _COLD else LOOK if warmth < _WARM else BAD
        tail = "" if level == OK else ". It gets warmer while recording, and pauses at 80 °C. Let it cool down first."
        some.append(Result(level, "Temperature", f"{warmth:.0f} °C{tail}"))

    off = abs(camera["clock"] - now)
    if off < 120:
        some.append(Result(OK, "Clock", "It's right. It stands still while the camera is off, so at the field the recording can get an earlier time."))
    else:
        some.append(Result(LOOK, "Clock", f"It's about {off / 60:.0f} minutes off, so the recording would get the wrong time."))

    if camera["newer"]:
        some.append(Result(LOOK, "Software", f"{version(camera)}. There's a newer version: click \"Update now\" in the Camera window."))
    else:
        tail = "the newest version" if camera["newer"] is False else "couldn't look for a newer version, that needs internet"
        some.append(Result(OK, "Software", f"{version(camera)}; {tail}"))
    return some


def must_be_ready(camera: Pi) -> dict:
    """The camera's answer. PiError if a longer test can't work: it's recording, or something is wrong."""
    answer = camera.ready()
    if answer["recording"]:
        raise PiError("The camera is recording. Stop the recording first.")
    wrong = [result for result in judge(answer, time.time()) if result.level == BAD]
    if wrong:
        raise PiError(f"The camera isn't ready for this. {wrong[0].what}: {wrong[0].detail}")
    return answer


def _drives(drives: list, labels: list) -> list:
    some = []
    for drive in drives:
        if drive["writable"]:
            some.append(Result(OK, f"Drive {drive['name']}", f"It works, with room for about {drive['hours']:.0f} hours"))
        else:
            some.append(Result(BAD, f"Drive {drive['name']}", "The camera can't write to it. Unplug it and plug it in again."))
    usable = [drive["hours"] for drive in drives if drive["writable"]]
    if not usable:
        return some + [Result(BAD, "Drives", "There's no USB drive that it can record to.")]
    names = [drive["name"] for drive in drives]
    missing = [label for label in labels if label not in names]
    some += [Result(LOOK, f"Drive {label}", "It isn't plugged in.") for label in missing]
    if len(usable) == 1 and not missing:  # any second drive is a backup, whatever it's called
        some.append(Result(LOOK, "Backup drive", "There's only one drive that works. If it fails during the game, the recording stops."))
    if max(usable) < GAME_HOURS:
        if sum(usable) >= GAME_HOURS:
            some.append(Result(LOOK, "Space", "A game doesn't fit on one drive, so it would be split over two."))
        else:
            some.append(Result(BAD, "Space", f"There's only room for {sum(usable):.1f} hours. Copy games to this computer and delete them from the camera."))
    return some


def test_recording(camera: Pi, said: Callable, stopped: Callable, picture: Path, flip: bool, parts: list | None = None) -> list:
    """A few seconds straight to this computer: both lenses, frame rate and sound. The video isn't kept."""
    place = Path(tempfile.mkdtemp(prefix="soccervideo-"))
    folder = place / "test"
    try:
        try:
            text = camera.record_here(
                folder, TEST_S, lambda seconds, size: said(min(1, seconds / TEST_S), "Making a short test recording..."), stopped
            )
        except PiError as exc:
            return [Result(BAD, "Test recording", str(exc))]
        if stopped():
            raise Stopped
        said(-1, "Checking the test recording...")
        found = check.measure(folder / "video.ts", stopped=stopped)
        if parts is not None:
            parts.append(check.Part("Test recording", found, False, None))
        some = check.judge(found)
        if "ended early" in text or found.seconds < TEST_S / 2:
            some.insert(0, Result(BAD, "Test recording", text if "ended early" in text else "It's too short."))
        if found.pictures > 1:
            check.save_picture(folder / "video.ts", found.seconds / 2, picture, flip)
        return some
    finally:
        shutil.rmtree(place, ignore_errors=True)


def ready(camera: Pi, said: Callable, stopped: Callable, picture: Path, flip: bool = False, parts: list | None = None) -> list:
    """parts: see check.recording()."""
    check.need_ffmpeg()
    said(-1, "Asking the camera...")
    answer = camera.ready()
    if answer["recording"]:
        raise PiError("The camera is recording. Stop the recording first.")
    if stopped():
        raise Stopped
    some = judge(answer, time.time())
    if answer["recorder"]:
        said(-1, "Starting a short test recording...")
        some += test_recording(camera, said, stopped, picture, flip, parts)
    return some
