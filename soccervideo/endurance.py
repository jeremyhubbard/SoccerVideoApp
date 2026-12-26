"""An endurance test: a normal recording on the camera's drives, as long as a game, measured all the time.

Stop ends the recording and still gives a report. If the connection drops, the camera goes on recording
by itself, so then the test just misses some measurements.
"""

from __future__ import annotations

import contextlib
import dataclasses
import sys
import time
from typing import Callable

from soccervideo import check, ready
from soccervideo.pi import Pi, PiError, Stopped
from soccervideo.results import BAD, LOOK, OK, Result

EVERY_S = 15
_LOST_S = 600  # give up after no answer for this long
_START_S = 5  # the first pictures arrive in a bunch, so they don't count for the frame rate
TOO_HOT = 80  # °C, the processor. The camera pauses recording then.
_LENSES_HOT = 75  # °C, what the lenses' sensor is made for
_HOLDS_S = 90  # of video fit in the camera's memory while a drive pauses
_PROBLEMS = {
    "no_drive": "there was no drive it could record to",
    "drives_full": "the drives were full",
    "too_hot": "it was too hot",
    "camera": "it got no picture from the lenses",
}


@dataclasses.dataclass
class Course:
    """What happened, apart from the samples: [{t, rate, processor, lenses, waiting}], None if unknown."""

    planned_s: float
    samples: list
    lasted_s: float = 0
    files: list = dataclasses.field(default_factory=list)  # more than one: it was interrupted
    pictures: int = 0  # in counted_s
    counted_s: float = 0
    flags: int = 0  # power and heat, see vcgencmd get_throttled
    problems: set = dataclasses.field(default_factory=set)
    asked: int = 0
    missed: int = 0
    ended: str = ""  # why it was over before the time


def run(camera: Pi, minutes: int, samples: list, say: Callable, stopped: Callable, show: Callable) -> list:
    """Fills samples, and calls show() after each one."""
    say(-1, "Asking the camera...")
    answer = ready.must_be_ready(camera)
    room = max(drive["hours"] for drive in answer["drives"] if drive["writable"]) * 60
    if room < minutes + 5:
        raise PiError(f"There's only room for {room:.0f} minutes on the camera's drive. Choose a shorter test, or delete copied games.")
    if stopped():
        raise Stopped
    say(-1, "Starting the recording. This can take a minute...")
    camera.start_recording()
    course = Course(minutes * 60, samples)
    try:
        with _awake():
            _watch(camera, course, say, stopped, show)
    except BaseException:
        with contextlib.suppress(PiError):
            camera.stop_recording()
        raise
    say(-1, "Stopping, and waiting until everything is saved...")
    some = judge(course)
    try:
        camera.stop_recording()
    except PiError as exc:
        some.insert(0, Result(BAD, "Stopping", f"{exc} The camera may still be recording: look in the Camera window."))
    return some


def _watch(camera: Pi, course: Course, say: Callable, stopped: Callable, show: Callable) -> None:
    began = heard = time.monotonic()
    before: dict | None = None  # the progress at the last sample
    while (now := time.monotonic()) - began < course.planned_s:
        course.asked += 1
        try:
            answer = camera.measure()
        except PiError:
            course.missed += 1
            if now - heard > _LOST_S:
                course.ended = "The connection to the camera was lost."
                return
            say(course.lasted_s / course.planned_s, "The camera doesn't answer. It goes on recording by itself. Trying again...")
        else:
            heard = now
            if not (answer["wanted"] or answer["recording"]):
                course.ended = "The recording was stopped, but not by this test."
                return
            course.lasted_s = now - began
            before = _add(course, answer, before)
            show()
            say(course.lasted_s / course.planned_s, _describe(course))
        due = now + EVERY_S
        while time.monotonic() < min(due, began + course.planned_s):
            if stopped():
                course.lasted_s = time.monotonic() - began
                course.ended = "You stopped it."
                return
            time.sleep(0.1)
    course.lasted_s = course.planned_s


def _add(course: Course, answer: dict, before: dict | None) -> dict | None:
    """Add a sample. Returns the progress to compare the next one with."""
    now = answer["progress"] if answer["recording"] else None
    rate = waiting = None
    if answer["problem"]:
        course.problems.add(answer["problem"])
    course.flags |= int(answer["throttled"] or "0", 16)
    if now:
        if now["file"] not in course.files:
            course.files.append(now["file"])
        same = before is not None and before["file"] == now["file"]
        # Something waited longer since the last sample than ever before? Then that's this sample's value.
        waiting = max(now["waiting"], now["waited"] if not same or now["waited"] > before["waited"] else 0)
        if same and before["seconds"] >= _START_S and now["seconds"] > before["seconds"]:
            pictures, seconds = now["frames"] - before["frames"], now["seconds"] - before["seconds"]
            rate = round(pictures / seconds, 2)
            course.pictures, course.counted_s = course.pictures + pictures, course.counted_s + seconds
    course.samples.append({
        "t": round(course.lasted_s), "rate": rate, "processor": answer["temperature"],
        "lenses": answer["camera_temperature"], "waiting": waiting,
    })
    return now


def _describe(course: Course) -> str:
    last = course.samples[-1]
    text = f"Recording: {check.clock(course.lasted_s)} of {check.clock(course.planned_s)}"
    if last["processor"] is not None:
        text += f", {last['processor']:.0f} °C"
    if last["rate"] is not None:
        text += f", {last['rate']:.1f} pictures per second"
    return text


def extreme(samples: list, key: str, pick: Callable = max) -> dict | None:
    """The sample with the highest (or lowest) value."""
    return pick((s for s in samples if s.get(key) is not None), key=lambda s: s[key], default=None)


def judge(course: Course) -> list:
    some = []
    length = check.clock(course.lasted_s)
    if not course.ended:
        some.append(Result(OK, "Length", f"{length}, as planned"))
    else:
        level = LOOK if course.ended == "You stopped it." else BAD
        some.append(Result(level, "Length", f"{length} of {check.clock(course.planned_s)}. {course.ended}"))

    if len(course.files) > 1 or course.problems:
        why = " and ".join(_PROBLEMS.get(problem, problem) for problem in sorted(course.problems))
        some.append(Result(BAD, "Interruptions", f"The recording is in {len(course.files)} parts" + (f", because {why}." if why else ".")))
    elif course.files:
        some.append(Result(OK, "Interruptions", "None, it's one file"))

    lowest = extreme(course.samples, "rate", min)
    if lowest:
        rate = course.pictures / course.counted_s
        off = abs(rate - check.PICTURES_PER_SECOND)
        level = BAD if off >= 1 else LOOK if off >= 0.3 or lowest["rate"] < check.PICTURES_PER_SECOND - 2 else OK
        some.append(Result(level, "Frame rate", f"{rate:.1f} pictures per second, at its lowest {lowest['rate']:.1f}{_at(lowest)}"))
    else:
        some.append(Result(LOOK, "Frame rate", "The test was too short to measure it."))

    waiting = extreme(course.samples, "waiting")
    if waiting:
        longest = waiting["waiting"]
        level = OK if longest < _HOLDS_S / 6 else LOOK if longest < _HOLDS_S / 2 else BAD
        tail = "" if level == OK else f". The camera can hold {_HOLDS_S} s, after that video is lost. Try a faster drive."
        some.append(Result(level, "Drive", f"At most {longest:.1f} s behind{_at(waiting)}{tail}"))

    for key, what, good, bad, tail in (
        ("processor", "Processor", TOO_HOT - 5, TOO_HOT, f". At {TOO_HOT} °C the camera pauses recording."),
        ("lenses", "Lenses", _LENSES_HOT, 1000, f". They're made for up to {_LENSES_HOT} °C. More cooling would help."),
    ):
        hottest = extreme(course.samples, key)
        if hottest:
            value = hottest[key]
            level = OK if value < good else LOOK if value < bad else BAD
            some.append(Result(level, what, f"At most {value:.0f} °C{_at(hottest)}{'' if level == OK else tail}"))

    if course.flags & 0x1:
        some.append(Result(BAD, "Power", "The voltage was too low during the test. Use another power supply, power bank or cable."))
    elif course.flags & 0x10000:
        some.append(Result(LOOK, "Power", "The voltage was too low at some moment since the camera was switched on."))
    else:
        some.append(Result(OK, "Power", "The voltage was fine"))
    if course.missed > max(2, course.asked / 10):
        some.append(Result(LOOK, "Connection", f"The camera didn't answer {course.missed} of {course.asked} times, so the graphs have gaps."))
    if course.files:
        name = course.files[0].split("/")[0]
        some.append(Result(OK, "Recording", f"{name}, on the camera. Copy it and use \"Check a recording\" to check the picture and sound."))
    return some


def _at(sample: dict) -> str:
    return f", after {sample['t'] / 60:.0f} min"


@contextlib.contextmanager
def _awake():
    """Keep the computer from going to sleep. The screen may. Only Windows; elsewhere the user has to."""
    if sys.platform != "win32":
        yield
        return
    import ctypes

    continuous, system_required = 0x80000000, 0x1
    ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(continuous | system_required))
    try:
        yield
    finally:
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(continuous))
