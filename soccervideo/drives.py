"""The drive test: how fast the camera's USB drives are, and whether the backup takes over.

speed() lets the camera write test data to each drive. pull() makes a recording, during which the user
pulls out the main drive. The camera then has to go on by itself on the other one, in a new file.
"""

from __future__ import annotations

import contextlib
import dataclasses
import threading
import time
from pathlib import Path
from typing import Callable

from soccervideo import check, ready, rehearsal
from soccervideo.pi import TOO_OLD, Pi, PiError, Stopped
from soccervideo.results import BAD, LOOK, OK, Result

_ONE_DRIVE_S = 45  # about, to measure its speed
_HOLDS_S = 90  # of video fit in the camera's memory while a drive pauses

_POLL_S = 2
# Recorded before the drive is pulled out. The camera's system holds new video back for 30 seconds and
# more before it's really on the drive: after 42 seconds nothing was there yet (2026-12-23).
_BEFORE_S = 90
_AFTER_S = 30  # and after that on the other one
_USUAL_GAP_S = 50  # of video that's missing: what wasn't on the drive yet, and about 5 s for the switch
_START_WAIT_S = 180
_PULL_WAIT_S = 300
_SWITCH_WAIT_S = 90
_BACK_WAIT_S = 300  # until it's plugged in again
_USABLE_WAIT_S = 120  # after that; its file system may have to be checked first


# -- speed


def speed(camera: Pi, say: Callable, stopped: Callable) -> list:
    say(-1, "Asking the camera...")
    answer = camera.ready()
    if answer["recording"]:
        raise PiError("The camera is recording. Stop the recording first.")
    drives = answer["drives"]
    if not drives:
        raise PiError("There's no USB drive in the camera.")
    some = []
    for number, drive in enumerate(drives):
        if stopped():
            raise Stopped
        name = f"Drive {drive['name']}"
        if "device" not in drive:
            raise PiError(TOO_OLD)
        if not drive["writable"]:
            some.append(Result(BAD, name, "The camera can't write to it. Unplug it and plug it in again."))
            continue
        some.append(judge_speed(name, _measured(camera, drive, number / len(drives), 1 / len(drives), say, stopped)))
    if len(drives) == 1:
        some.append(Result(LOOK, "Backup drive", "There's only one drive in the camera. If it fails during a game, the recording stops."))
    return some


def _measured(camera: Pi, drive: dict, begin: float, part: float, say: Callable, stopped: Callable) -> dict:
    """Asks in the background, so Stop works right away. The camera then still finishes and cleans up."""
    answers = []

    def ask() -> None:
        try:
            answers.append(camera.speed(drive["device"]))
        except Exception as exc:
            answers.append(exc)

    began = time.monotonic()
    threading.Thread(target=ask, daemon=True).start()
    while not answers:
        done = min(0.95, (time.monotonic() - began) / _ONE_DRIVE_S)
        say(begin + part * done, f"Writing test data to {drive['name']}. Leave the drives plugged in...")
        rehearsal._wait(0.2, stopped)
    if isinstance(answers[0], Exception):
        raise answers[0]
    return answers[0]


def judge_speed(name: str, measured: dict) -> Result:
    """measured: the answer of the camera's "speed" command."""
    if measured.get("error"):
        return Result(BAD, name, f"{measured['error']}.")
    fast, needed = measured["top_speed_mb_per_s"], measured["needed_mb_per_s"]
    behind = measured["most_behind_s"]
    longest = max((length for _, length in measured["pauses"]), default=0)
    text = f"{fast:.0f} MB per second, {fast / needed:.0f} times what the video needs. "
    text += f"Its longest pause was {longest:.1f} s." if longest else "It never paused."
    level = OK
    if fast < 1.2 * needed or behind >= _HOLDS_S / 2:
        level, text = BAD, text + " That's too slow for recording. Use another drive."
    elif fast < 3 * needed or behind >= _HOLDS_S / 6:
        level, text = LOOK, text + " That's enough, but with little to spare."
    return Result(level, name, text)


# -- pulling out the main drive


@dataclasses.dataclass
class _Watch:
    """Follows the recording. began: when each file started, on this computer's clock."""

    camera: Pi
    stopped: Callable
    began: dict = dataclasses.field(default_factory=dict)
    file: str = ""  # that it's recording to right now, "" if none
    seconds: float = 0  # of that file

    def look(self) -> None:
        rehearsal._wait(_POLL_S, self.stopped)
        self.file, self.seconds = "", 0
        try:
            answer = self.camera.measure()
        except PiError:
            return
        now, progress = time.monotonic(), answer["progress"]
        if answer["recording"] and progress:
            self.file, self.seconds = progress["file"], progress["seconds"]
            # The camera's answer can be a few seconds old, so the earliest is the best.
            self.began[self.file] = min(now - self.seconds, self.began.get(self.file, now))

    def names(self) -> list | None:
        """The drives that are in the camera, None if it doesn't answer."""
        try:
            return self.camera.drive_names()
        except PiError:
            return None


@dataclasses.dataclass
class Course:
    main: str = ""  # the drive that's pulled out
    spare: str = ""
    first: str = ""  # the file on it, as "session/video.ts"
    second: str = ""  # the one after it, "" if the camera didn't go on
    asked: bool = False  # the user was told to pull it out
    pulled: bool = False  # and the app has noticed that
    gap: float | None = None  # seconds of video that are missing in between
    seen: bool = False  # the drive is plugged in again
    back: bool = False  # and it works
    saved: str = ""  # why stopping went wrong


def pull(
    camera: Pi, storage: Path, say: Callable, stopped: Callable, picture: Path, flip: bool = False, measured: list | None = None
) -> list:
    """measured gets a check.Part for each video."""
    check.need_ffmpeg()
    say(-1, "Asking the camera...")
    drives = ready.must_be_ready(camera)["drives"]
    if any("device" not in drive for drive in drives):
        raise PiError(TOO_OLD)
    names = [drive["name"] for drive in drives if drive["writable"] and drive["hours"] > 0]
    if len(names) != 2 or names[0] == names[1]:
        raise PiError("This test needs exactly two drives in the camera, with different names and some free space on both.")
    if stopped():
        raise Stopped

    course, watch = Course(), _Watch(camera, stopped)
    say(-1, "Starting the recording. This can take a minute...")
    camera.start_recording()
    try:
        _record(course, watch, names, say)
    except BaseException as exc:
        with contextlib.suppress(PiError):
            camera.stop_recording()
        if course.pulled or (course.asked and isinstance(exc, Stopped)):
            _remind(course, exc)
        raise
    say(-1, "Stopping, and waiting until everything is saved...")
    try:
        camera.stop_recording()
    except PiError as exc:
        course.saved = str(exc)
    try:
        _plug_in_again(course, watch, say)
        parts = _copy(camera, course, storage, say, stopped)
    except (Stopped, PiError) as exc:
        if course.pulled and not course.back:
            _remind(course, exc)
        raise
    return judge(course, parts, watch, say, stopped, picture, flip, measured)


def _remind(course: Course, exc: BaseException) -> None:
    if isinstance(exc, (Stopped, PiError)):
        why = "Stopped." if isinstance(exc, Stopped) else str(exc)
        raise PiError(f"{why} Is the drive {course.main} still out? Then plug it back in.") from None


def _record(course: Course, watch: _Watch, drives: list, say: Callable) -> None:
    deadline = time.monotonic() + _START_WAIT_S
    while watch.seconds < _BEFORE_S:
        left = max(10, round((_BEFORE_S - watch.seconds) / 10) * 10)
        say(-1, "Leave both drives in for now.\n\nThe camera first records on its main drive, long enough for a part of it to be "
            f"really stored there. About {left} seconds to go.")
        watch.look()
        if time.monotonic() > deadline:
            raise PiError("The camera didn't keep recording, so the test has stopped.")
    course.first = watch.file
    course.main = _drive_of(watch.camera, course.first)
    if course.main not in drives:
        raise PiError("The app couldn't find out which drive the camera is recording to.")
    course.spare = next(name for name in drives if name != course.main)

    to_do = (
        f"Now pull out the drive {course.main}.\n\n"
        f"Leave {course.spare} and the network cable plugged in, and look at the camera's LED: it should turn "
        "raspberry (purple-red) within about half a minute.\n\nThe app notices by itself when the drive is out."
    )
    wrong = f"That was {course.spare}. Plug it back in.\n\nThen pull out {course.main}."
    course.asked, text, deadline = True, to_do, time.monotonic() + _PULL_WAIT_S
    while True:
        say(-1, text)
        watch.look()
        if watch.file and watch.file != course.first:
            drive = _drive_of(watch.camera, watch.file)
            if drive == course.spare:
                course.pulled, course.second = True, watch.file
                break
            if drive == course.main:
                course.first = watch.file  # a new file for another reason, such as a corrected clock
        names = watch.names()
        if names is not None and not course.pulled:
            if course.main not in names:
                course.pulled, deadline = True, time.monotonic() + _SWITCH_WAIT_S
                text = f"The drive is out. Waiting for the camera to go on with {course.spare}...\n\nDon't plug anything in yet."
            else:
                text = to_do if course.spare in names else wrong
        if time.monotonic() > deadline:
            if course.pulled:
                return
            raise PiError(f"The drive {course.main} wasn't pulled out, so the test has stopped.")

    deadline = time.monotonic() + _SWITCH_WAIT_S
    while watch.seconds < _AFTER_S and time.monotonic() < deadline:
        say(-1, f"It goes on with {course.spare}. Is the LED raspberry (purple-red)?\n\nLeave the drive out for another half a minute.")
        watch.look()


def _drive_of(camera: Pi, file: str) -> str:
    """The name of the drive that a file is on, "" if that isn't known (yet)."""
    session, _, name = file.partition("/")
    with contextlib.suppress(PiError):
        devices = [v["drive"] for r in camera.recordings() if r["session"] == session for v in r["files"] if v["name"] == name]
        if devices:
            return next((d["name"] for d in camera.ready()["drives"] if d["device"] == devices[0]), "")
    return ""


def _plug_in_again(course: Course, watch: _Watch, say: Callable) -> None:
    text, deadline = f"Now plug {course.main} back in.\n\nUse the same USB port.", time.monotonic() + _BACK_WAIT_S
    while time.monotonic() < deadline:
        say(-1, text)
        rehearsal._wait(_POLL_S, watch.stopped)
        try:
            found = [drive for drive in watch.camera.ready()["drives"] if drive["name"] == course.main]
        except PiError:
            continue
        if found and not course.seen:
            course.seen, deadline = True, time.monotonic() + _USABLE_WAIT_S
            text = f"{course.main} is plugged in again.\n\nWaiting until the camera can use it. It may have to check the drive first."
        course.back = any(drive["writable"] for drive in found)
        if course.back:
            return


def _copy(camera: Pi, course: Course, storage: Path, say: Callable, stopped: Callable) -> dict:
    """{file as in course: the copy} of what's on the drives."""
    files, copies = [file for file in (course.first, course.second) if file], {}
    camera.pause()
    try:
        for recording in camera.recordings():
            wanted = [file for file in files if file.partition("/")[0] == recording["session"]]
            if wanted:
                folder = rehearsal.copy_to_tests(camera, recording, storage, say, stopped)
                copies.update({file: folder / file.partition("/")[2] for file in wanted})
    finally:
        with contextlib.suppress(PiError):
            camera.resume()  # otherwise the pause ends by itself after five minutes
    return {file: copy for file, copy in copies.items() if copy.is_file()}


def judge(
    course: Course, parts: dict, watch: _Watch, say: Callable, stopped: Callable, picture: Path, flip: bool, report: list | None = None
) -> list:
    measured = {}
    for number, (file, copy) in enumerate(parts.items()):
        say(number / len(parts), "Checking what was recorded")
        measured[file] = check.measure(copy, stopped=stopped)
        if report is not None:
            drive = course.main if file == course.first else course.spare
            report.append(check.Part(f"{copy.name} on {drive}", measured[file], False, None))
    before, after = measured.get(course.first), measured.get(course.second)
    if before and before.pictures > 1 and after:
        course.gap = max(0.0, watch.began[course.second] - watch.began[course.first] - before.seconds)
    shown = course.second if after and after.pictures > 1 else course.first
    if shown in parts and measured[shown].pictures > 1:
        check.save_picture(parts[shown], measured[shown].seconds / 2, picture, flip)

    some = []
    if not course.second:
        some.append(Result(BAD, "Took over", f"No. The camera didn't go on with {course.spare} within {_SWITCH_WAIT_S} seconds."))
    elif course.first.partition("/")[0] != course.second.partition("/")[0]:
        some.append(Result(LOOK, "Took over", f"Yes, with {course.spare}, but the recorder had to restart for it."))
    else:
        some.append(Result(OK, "Took over", f"Yes, the camera went on with {course.spare} by itself"))
    if course.gap is not None:
        level = OK if course.gap <= _USUAL_GAP_S else LOOK if course.gap <= 2 * _USUAL_GAP_S else BAD
        tail = f"Up to {_USUAL_GAP_S} s is normal, because the newest video wasn't on the drive yet."
        some.append(Result(level, "Missing", f"About {course.gap:.0f} s of video are missing between the two parts. {tail}"))
    if course.saved:
        some.append(Result(BAD, "Stopping", course.saved))
    some.append(_before(course, before))
    if course.second:
        some += _after(course, after)
    if course.back:
        some.append(Result(OK, f"Drive {course.main}", "It works again after plugging it back in"))
    elif course.seen:
        text = "It's plugged in again, but the camera can't use it. Restart the camera (Camera..., More)."
        some.append(Result(BAD, f"Drive {course.main}", text))
    else:
        some.append(Result(LOOK, f"Drive {course.main}", "It wasn't plugged in again. Don't forget it before the next game."))
    return some


def _before(course: Course, found: check.Measured | None) -> Result:
    what = "Before pulling"
    if found is None:
        return Result(BAD if course.back else LOOK, what, f"The video on {course.main} couldn't be copied.")
    if found.pictures < 2:
        return Result(BAD, what, f"Nothing of the video on {course.main} can be played.")
    text = f"{check.clock(found.seconds)} on {course.main}, it can be played"
    if found.damaged > 5:
        return Result(LOOK, what, f"{text}, but the picture is damaged in {found.damaged} places.")
    return Result(OK, what, text)


def _after(course: Course, found: check.Measured | None) -> list:
    what = "After pulling"
    if found is None:
        return [Result(BAD, what, f"The video on {course.spare} couldn't be copied.")]
    wrong = [result for result in check.judge(found) if result.level != OK]
    if wrong:
        return [dataclasses.replace(result, what=f"{what}: {result.what}") for result in wrong]
    return [Result(OK, what, f"{check.clock(found.seconds)} on {course.spare}, picture and sound are fine")]
