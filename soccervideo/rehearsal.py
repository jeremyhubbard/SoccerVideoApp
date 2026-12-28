"""A rehearsal of a game: the camera has to record by itself without a network, and stop once it's back.

The app switches the camera off, tells the user what to do, notices when the camera is back, and
checks what it recorded. The recording is copied into Tests; it also stays on the camera.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Callable

from soccervideo import check, games, ready
from soccervideo.pi import Pi, PiError, Stopped
from soccervideo.results import BAD, LOOK, OK, Result

SHORT_S = 60  # a shorter recording doesn't say much
_POLL_S = 5
_OFF_WAIT_S = 120
_SETTLE_S = 15  # from the moment the network is gone until the camera is really off
_IDLE_WAIT_S = 90  # connecting stops a recording after about 5 seconds; a restart takes longer
_LIST_WAIT_S = 60  # until the drives are there after a restart

TO_DO = (
    "Now it's your turn:\n\n"
    "1. Unplug the network cable from the camera.\n"
    "2. Take the camera's power away and connect it again.\n"
    "3. Wait until its LED is red. That takes about a minute.\n"
    "4. Let it record for at least 2 minutes. Walk around in front of it, and say something.\n"
    "5. Plug the network cable back in.\n\n"
    "The app notices by itself when the camera is back."
)


def _wait(seconds: float, stopped: Callable) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if stopped():
            raise Stopped
        time.sleep(0.1)


def _sessions(camera: Pi) -> dict | None:
    """{session: recording} on the camera, or None if it doesn't answer."""
    try:
        return {recording["session"]: recording for recording in camera.recordings()}
    except PiError:
        return None


def rehearse(
    camera: Pi, storage: Path, say: Callable, stopped: Callable, picture: Path, flip: bool = False, parts: list | None = None
) -> list:
    """parts: see check.recording()."""
    check.need_ffmpeg()
    say(-1, "Asking the camera...")
    ready.must_be_ready(camera)
    before = set(_sessions(camera) or ())
    if stopped():
        raise Stopped

    camera.switch_off()
    gone, deadline = 0, time.monotonic() + _OFF_WAIT_S
    while gone < 2:  # once can be a hiccup
        say(-1, "Switching the camera off. Leave the cable and the power connected...")
        _wait(_POLL_S, stopped)
        gone = gone + 1 if _sessions(camera) is None else 0
        if time.monotonic() > deadline:
            raise PiError("The camera didn't switch off.")
    say(-1, "Almost off. Leave the cable and the power connected for a few more seconds...")
    _wait(_SETTLE_S, stopped)

    say(-1, TO_DO)
    while _sessions(camera) is None:
        say(-1, TO_DO)
        _wait(_POLL_S, stopped)

    say(-1, "The camera is back. Waiting until it stops recording and has saved everything...")
    some, deadline = [], time.monotonic() + _IDLE_WAIT_S
    while True:
        try:
            if not camera.is_recording():
                some.append(Result(OK, "Back on the network", "It doesn't record any more"))
                break
        except PiError:
            pass  # still starting, or the cable was only just plugged in
        if time.monotonic() > deadline:
            some.append(Result(BAD, "Back on the network", "It didn't stop recording by itself."))
            break
        _wait(1, stopped)
    try:
        camera.pause()
        new = _new_recordings(camera, before, stopped)
        if not new:
            text = (
                "There's no new recording. Was the network cable unplugged when it started, and was the LED red? "
                "If it was green, the camera was probably on another network, such as Wi-Fi."
            )
            return [Result(BAD, "Recorded by itself", text), *some]
        folder = copy_to_tests(camera, new[0], storage, say, stopped)
    finally:
        try:
            camera.resume()
        except PiError:
            pass  # the pause ends by itself after five minutes
    if len(new) > 1:
        text = f"Yes, but it made {len(new)} recordings. Was it switched on more than once? This is about the largest one."
        some.insert(0, Result(LOOK, "Recorded by itself", text))
    else:
        some.insert(0, Result(OK, "Recorded by itself", "Yes, without a network and without this app"))
    game = games.read_game(folder)
    found = check.recording(game, say, stopped, picture, flip, parts)
    if game.size < SHORT_S * check.BYTES_PER_SECOND:
        some.append(Result(LOOK, "Rehearsal", "The recording is under a minute, which doesn't say much. Let it record longer next time."))
    return some + found


def _new_recordings(camera: Pi, before: set, stopped: Callable) -> list:
    """What wasn't there before, the largest first."""
    deadline = time.monotonic() + _LIST_WAIT_S
    while True:
        now = _sessions(camera) or {}
        new = [recording for session, recording in now.items() if session not in before]
        if new or time.monotonic() > deadline:
            return sorted(new, key=lambda recording: recording["size"], reverse=True)
        _wait(1, stopped)


def copy_to_tests(camera: Pi, recording: dict, storage: Path, say: Callable, stopped: Callable) -> Path:
    size = recording["size"]
    if shutil.disk_usage(storage).free < size * 1.02:
        raise PiError(f"There isn't enough space in {storage} to copy the recording. It's still on the camera.")
    folder = storage / games.TESTS / recording["session"]
    return camera.copy(
        recording, storage, lambda done: say(done / max(1, size), "Copying the recording to this computer"), stopped, folder
    )
