"""Is a recording good? Measures one video file with ffmpeg, and says what that means in plain words."""

from __future__ import annotations

import dataclasses
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable

from soccervideo.pi import PiError, Stopped
from soccervideo.results import BAD, LOOK, OK, Result

PICTURES_PER_SECOND = 30
BYTES_PER_SECOND = 1.5e6  # about, of a StereoRec recording

# Every other second one tiny gray picture: enough to see a covered, dark or frozen lens.
_EVERY_S = 2
_WIDTH, _HEIGHT = 64, 32
_HALF = _WIDTH // 2
# Frozen: the tiny picture stays the same this often in a row. From one to the next, real recordings
# change by 0.3 or more on average, even of an empty room (measured 2026-12-23), and a frozen one by 0.
_FROZEN = 5
_SAME = 0.2
_START_S = 3  # not counted for the frame rate: the first pictures arrive in a bunch
_DARKER = 80  # between the lenses. A lit and a dim room side by side give about 60.
# A skip: this much longer than normal between two pictures, or this much sound missing. In good recordings
# pictures are at most 0.076 s apart, and the sound is never more than 0.01 s off (measured 2026-12-28).
_SKIP_S = 0.05
_HOLE_S = 0.08
_HOLE_SPREAD_S = 3  # ffmpeg can spread a hole in the sound over about 2 s
NOTICED_S = 0.25  # a skip that somebody watching would notice
_SHOWN = 20  # at most this many skips are listed, the longest ones
_CLOCK_PART_S = 90  # a first part up to this long is from the clock being corrected after power-up
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_LENSES = ("left", "right")


@dataclasses.dataclass
class Lens:
    brightness: float  # 0 to 255
    contrast: float  # how much the picture varies; a covered lens has next to none
    frozen_s: float


@dataclasses.dataclass
class Measured:
    seconds: float = 0
    pictures: int = 0
    rate: float = 0  # pictures per second
    skips: list = dataclasses.field(default_factory=list)  # (at, seconds, pictures up to there) where the picture stops
    thinned_s: float = 0  # missing besides those, a picture here and there
    holes: list = dataclasses.field(default_factory=list)  # (at, seconds) where sound is missing
    sound_seconds: float | None = None  # None: no sound
    sound_late: float = 0  # how much later than the picture it starts
    loudest: float | None = None  # dB, 0 is the maximum
    damaged: int = 0  # places where the picture couldn't be read
    lenses: list = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class Part:
    """One video of a recording, for check_details.py."""

    name: str
    found: Measured
    clock_part: bool  # see judge()
    before: int | None


def need_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        raise PiError("ffmpeg is missing. It's needed to check videos (see the README).")


def clock(seconds: float) -> str:
    whole = int(round(seconds))
    hours = f"{whole // 3600}:{whole // 60 % 60:02}" if whole >= 3600 else f"{whole // 60}"
    return f"{hours}:{whole % 60:02}"


def _read(command: list, take: Callable, stopped: Callable) -> str:
    """Run it and give its output to take(stream). Returns what it said on stderr. Stop ends it."""
    over = threading.Event()
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors, creationflags=_NO_WINDOW
        )

        def watch() -> None:
            while not over.wait(0.2):
                if stopped():
                    process.kill()
                    return

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            take(process.stdout)
            process.wait()
        finally:
            over.set()
            watcher.join()
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
        if stopped():
            raise Stopped
        errors.seek(0)
        return errors.read().decode("utf-8", "replace")


def _holes(times: list) -> list:
    """(at, seconds) where sound is missing. times: of its packets, which are all equally long."""
    if len(times) < 3:
        return []
    far = min(100, len(times) - 1)  # over many packets, because single ones arrive unsteadily
    step = statistics.median(b - a for a, b in zip(times, times[far:])) / far
    if step <= 0:
        return []
    late = [at - times[0] - n * step for n, at in enumerate(times)]
    window, some, n = max(1, round(_HOLE_SPREAD_S / step)), [], 0
    while n < len(late) - 1:
        if late[min(n + window, len(late) - 1)] - late[n] <= _HOLE_S:
            n += 1
            continue
        start = next(k for k in range(n + 1, len(late)) if late[k] - late[n] > _HOLE_S / 2)
        end = min(start + window, len(late) - 1)
        some.append((times[start - 1] - times[0], late[end] - late[n]))
        n = end
    return some


def measure(video: Path, said: Callable = lambda part: None, stopped: Callable = lambda: False) -> Measured:
    """said() gets the fraction done. Reads every picture, so this takes about 1/25 of the video's length."""
    found = Measured()
    times = {"video": [], "audio": []}

    def packets(stream) -> None:
        for line in stream:
            words = line.decode("ascii", "replace").strip().split(",")
            if len(words) >= 3 and words[1] in times:
                try:
                    times[words[1]].append(float(words[2]))
                except ValueError:
                    pass  # N/A

    _read(["ffprobe", "-v", "error", "-show_entries", "packet=codec_type,pts_time", "-of", "csv", str(video)], packets, stopped)
    pictures, sound = sorted(times["video"]), sorted(times["audio"])
    if len(pictures) < 2:
        return found
    found.pictures, found.seconds = len(pictures), pictures[-1] - pictures[0]
    steady = [at for at in pictures if at >= pictures[0] + _START_S] if found.seconds > 2 * _START_S else pictures
    found.rate = (len(steady) - 1) / max(0.001, steady[-1] - steady[0])
    normal = 1 / PICTURES_PER_SECOND
    found.skips = [
        (a - pictures[0], b - a - normal, n) for n, (a, b) in enumerate(zip(pictures, pictures[1:]), 1) if b - a - normal > _SKIP_S
    ]
    skipped = sum(seconds for at, seconds, _ in found.skips if at + pictures[0] >= steady[0])
    found.thinned_s = max(0.0, steady[-1] - steady[0] - (len(steady) - 1) * normal - skipped)
    if len(sound) > 1:
        found.sound_seconds, found.sound_late = sound[-1] - sound[0], sound[0] - pictures[0]
        found.holes = [(at + found.sound_late, seconds) for at, seconds in _holes(sound)]
        # volumedetect reports at the level "info"
        command = ["ffmpeg", "-hide_banner", "-nostats", "-i", str(video), "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"]
        for line in _read(command, lambda stream: stream.read(), stopped).splitlines():
            if "max_volume:" in line:
                found.loudest = float(line.split("max_volume:")[1].split()[0])

    total, size = max(1, found.seconds / _EVERY_S), _WIDTH * _HEIGHT
    sums, before, same, longest = [[0.0, 0.0], [0.0, 0.0]], [b"", b""], [0, 0], [0, 0]
    count = 0

    def samples(stream) -> None:
        nonlocal count
        while len(picture := stream.read(size)) == size:
            count += 1
            for lens in (0, 1):
                start = lens * _HALF
                half = b"".join(picture[row + start : row + start + _HALF] for row in range(0, size, _WIDTH))
                mean = sum(half) / len(half)
                sums[lens][0] += mean
                sums[lens][1] += (sum(value * value for value in half) / len(half) - mean * mean) ** 0.5
                change = sum(abs(a - b) for a, b in zip(half, before[lens])) / len(half) if before[lens] else _SAME
                same[lens] = same[lens] + 1 if change < _SAME else 0
                longest[lens], before[lens] = max(longest[lens], same[lens]), half
            said(min(1.0, count / total))

    command = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-map", "0:v:0"]
    command += ["-vf", f"fps=1/{_EVERY_S},scale={_WIDTH}:{_HEIGHT},format=gray", "-f", "rawvideo", "-"]
    errors = _read(command, samples, stopped)
    found.damaged = sum(1 for line in errors.splitlines() if line.strip())
    if count:
        found.lenses = [Lens(sums[n][0] / count, sums[n][1] / count, longest[n] * _EVERY_S) for n in (0, 1)]
    return found


def judge(found: Measured, clock_part: bool = False, before: int | None = None) -> list:
    """clock_part: the clock was corrected at its end, which upsets the times of the pictures and the sound.
    before: pictures in the parts before this one, if that's known."""
    if found.pictures < 2:
        return [Result(BAD, "Picture", "There's no readable picture in this file.")]
    some = [Result(OK, "Length", clock(found.seconds))]

    off = abs(found.rate - PICTURES_PER_SECOND)
    level = OK if off < 0.3 or clock_part else LOOK if off < 1 else BAD
    some.append(Result(level, "Frame rate", f"{found.rate:.1f} pictures per second" + ("" if level == OK else f", should be {PICTURES_PER_SECOND}")))

    gaps = _skips(found.skips, "Gaps", "The picture stops", before)
    # With a wrong frame rate, that's what is reported.
    if level == OK and not clock_part and found.thinned_s > max(0.5, found.seconds / 1000):
        more = f"About {found.thinned_s * PICTURES_PER_SECOND:.0f} single pictures are missing, spread over the recording."
        gaps = Result(BAD if gaps.level == BAD else LOOK, "Gaps", f"{gaps.detail} {more}" if found.skips else more)
    some.append(gaps)

    if not found.damaged:
        some.append(Result(OK, "Damage", f"All {found.pictures} pictures can be read"))
    else:
        level = LOOK if found.damaged <= 5 else BAD
        places = "1 place" if found.damaged == 1 else f"{found.damaged} places"
        some.append(Result(level, "Damage", f"The picture is damaged in about {places}. One at the very end is normal if the power was cut."))

    some.append(_sound(found, clock_part))
    if found.sound_seconds is not None and not clock_part:
        some.append(_skips(found.holes, "Gaps in the sound", "Sound is missing"))
    for lens, name in zip(found.lenses, _LENSES):
        some.append(_lens(lens, f"Picture on the {name}"))
    if len(found.lenses) != 2:
        some.append(Result(BAD, "Picture", "No picture could be read."))
    elif abs(found.lenses[0].brightness - found.lenses[1].brightness) > _DARKER:
        darker = _LENSES[found.lenses[0].brightness > found.lenses[1].brightness]
        some.append(Result(LOOK, "Lenses", f"The {darker} picture is much darker than the other one. Is it darker there, or is something in front of the lens?"))
    return some


def _skips(skips: list, what: str, happens: str, before: int | None = None) -> Result:
    """skips: (at, seconds, ...). How many, how long in all, and where the noticeable ones are.

    before: pictures in the parts before this one. Stitching puts all pictures one after the other without
    the pauses, so the times in the stitched video are different ones.
    """
    if not skips:
        return Result(OK, what, "None")
    total, longest = sum(skip[1] for skip in skips), max(skip[1] for skip in skips)
    level = BAD if longest > 1 or total > 5 else LOOK if longest > NOTICED_S or total > 1 else OK

    def place(skip: tuple) -> str:
        at, seconds = skip[:2]
        text = f"{_short(seconds)} s at {clock(at)}"
        stitched = clock((before + skip[2]) / PICTURES_PER_SECOND) if before is not None else clock(at)
        return text if stitched == clock(at) else f"{text} ({stitched} when stitched)"

    if len(skips) == 1:
        text = f"{happens} once, for {place(skips[0])}."
    else:
        noticed = sum(1 for skip in skips if skip[1] > NOTICED_S)
        shown = sorted(sorted(skips, key=lambda skip: -skip[1])[: min(_SHOWN, max(3, noticed))])
        which = "" if len(shown) == len(skips) else f"The {len(shown)} longest: "
        text = f"{happens} {len(skips)} times, {_short(total)} s in all. {which}{', '.join(map(place, shown))}."
    return Result(level, what, text + (" That's hardly noticeable." if level == OK else ""))


def _short(seconds: float) -> str:
    return f"{seconds:.1f}" if seconds >= 0.1 else f"{seconds:.2f}"


def _sound(found: Measured, clock_part: bool) -> Result:
    if found.sound_seconds is None:
        return Result(LOOK, "Sound", "There's no sound. Is the microphone plugged in?")
    if found.loudest is None or found.loudest < -60:
        return Result(LOOK, "Sound", "The sound is silent. Is the microphone switched on?")
    # It normally goes on for 2.5 to 3.5 seconds after the last picture.
    longer = found.sound_late + found.sound_seconds - found.seconds
    if not clock_part and (abs(found.sound_late) > 0.5 or not -1 < longer < 6):
        return Result(LOOK, "Sound", f"There's {clock(found.sound_seconds)} of sound with {clock(found.seconds)} of video. Some of one is missing.")
    return Result(OK, "Sound", f"There from beginning to end, loudest {found.loudest:.0f} dB")


def _lens(lens: Lens, what: str) -> Result:
    if lens.brightness < 20:
        return Result(BAD, what, "Black. Is the lens cap still on, or a cable loose?")
    if lens.contrast < 4:
        return Result(BAD, what, "There's nothing to see in it. Is the lens covered?")
    if lens.frozen_s >= _FROZEN * _EVERY_S:
        return Result(LOOK, what, f"It doesn't change for {clock(lens.frozen_s)}. Is it frozen?")
    return Result(OK, what, "There, with enough light and detail")


def save_picture(video: Path, seconds: float, file: Path, flip: bool = False) -> None:
    """One picture of both lenses, to look at. Nothing happens if that isn't possible."""
    turn = "split[l][r];[l]crop=iw/2:ih:0:0,hflip,vflip[a];[r]crop=iw/2:ih:iw/2:0,hflip,vflip[b];[a][b]hstack," if flip else ""
    command = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{seconds:.2f}", "-i", str(video), "-frames:v", "1"]
    command += ["-vf", f"{turn}scale=1600:-2", "-q:v", "3", str(file)]
    try:
        subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=60, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        pass


def _is_clock_part(names: list, name: str, seconds: float) -> bool:
    return len(names) > 1 and name == names[0] and seconds < _CLOCK_PART_S


def _parts(names: list, lengths: dict) -> list:
    if len(names) < 2:
        return []
    if len(names) == 2 and _is_clock_part(names, names[0], lengths.get(names[0], _CLOCK_PART_S)):
        text = f"2, the first one {clock(lengths[names[0]])}. That's normal: after power-up the camera corrects its clock and starts a new file."
        return [Result(OK, "Parts", text)]
    return [Result(LOOK, "Parts", f"{len(names)}, so the recording was interrupted. A few seconds are missing between them.")]


def recording(
    game, said: Callable, stopped: Callable, picture: Path | None = None, flip: bool = False, parts: list | None = None
) -> list:
    """Check all videos of a game. said(fraction, text). parts gets a Part for each."""
    need_ffmpeg()
    some = []
    here = [name for name in game.videos if name not in game.missing]
    lengths, pictures = {}, 0
    sizes = [max(1, (game.folder / name).stat().st_size) for name in here]
    for number, name in enumerate(here):
        text = f"Checking part {number + 1} of {len(here)}" if len(here) > 1 else "Checking the recording"
        before = sum(sizes[:number])
        said(before / sum(sizes), text)
        found = measure(
            game.folder / name, lambda part: said((before + part * sizes[number]) / sum(sizes), f"{text}: {part:.0%}"), stopped
        )
        lengths[name] = found.seconds
        # Without all parts there's no stitching, and no telling where in it this would be.
        part = Part(name, found, _is_clock_part(game.videos, name, found.seconds), None if game.missing else pictures)
        if parts is not None:
            parts.append(part)
        for result in judge(found, part.clock_part, part.before):
            some.append(dataclasses.replace(result, what=f"Part {number + 1}: {result.what}") if len(game.videos) > 1 else result)
        pictures += found.pictures
        if picture and not picture.exists() and found.pictures > 1:
            save_picture(game.folder / name, found.seconds / 2, picture, flip)
    missing = [Result(BAD, "Files", f"Missing: {', '.join(game.missing)}. Copy the game again.")] if game.missing else []
    return missing + _parts(game.videos, lengths) + some
