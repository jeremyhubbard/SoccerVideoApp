"""Long jobs, on a thread of their own so the window stays usable."""

from __future__ import annotations

import collections
import contextlib
import os
import signal
import subprocess
import sys
import traceback
from typing import Callable

from PySide6.QtCore import QThread, Signal

from soccervideo import steps
from soccervideo.pi import PiError, Stopped


class Job(QThread):
    """Runs work(job), which may use say(), run() and stopped()."""

    progress = Signal(float, str)  # fraction done (below 0: unknown), text
    line = Signal(str)
    ended = Signal(bool, str)  # went well, text

    def __init__(self, work: Callable, parent=None):
        super().__init__(parent)
        self._work = work
        self._stop = False
        self._process: subprocess.Popen | None = None
        self.result = None

    def say(self, fraction: float, text: str) -> None:
        self.progress.emit(fraction, text)

    def stopped(self) -> bool:
        return self._stop

    def stop(self) -> None:
        self._stop = True
        end(self._process)

    def run(self) -> None:
        try:
            with awake():
                text = self._work(self)
        except Stopped:
            self.ended.emit(False, "Stopped. Starting again continues where it left off.")
        except (PiError, steps.NotReady) as exc:
            self.ended.emit(False, str(exc))
        except Exception as exc:
            self.line.emit(traceback.format_exc())
            self.ended.emit(False, f"Something went wrong: {exc}")
        else:
            self.ended.emit(True, text or "Done")

    def do(self, step: steps.Step) -> None:
        """Run one processing step to its end, showing its progress."""
        if self._stop:
            raise Stopped
        self.say(-1, step.title)
        command = [str(word) for word in step.command]
        self.line.emit("> " + subprocess.list2cmdline(command))
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}
        self._process = process = subprocess.Popen(
            command, cwd=step.cwd, env=steps.environment(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", **options,
        )
        last = collections.deque(maxlen=3)
        for line in process.stdout:
            line = line.rstrip()
            if line:
                last.append(line)
                self.line.emit(line)
            fraction, text = step.progress(line)
            if text:
                self.say(fraction, text)
            if self._stop:
                end(process)  # in case Stop came before the process was there
        code = process.wait()
        self._process = None
        if self._stop:
            raise Stopped
        if code != 0:
            raise steps.NotReady(f"{step.title} didn't work: " + (" ".join(last) or f"error {code}"))
        if step.made:
            step.made[0].replace(step.made[1])


@contextlib.contextmanager
def awake():
    """Keep the computer from going to sleep by itself. The screen may. Only Windows; elsewhere the user has to."""
    if sys.platform != "win32":
        yield
        return
    import ctypes

    continuous, system_required = 0x80000000, 0x1  # counts for this thread only
    ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(continuous | system_required))
    try:
        yield
    finally:
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(continuous))


def end(process: subprocess.Popen | None) -> None:
    """End a process we started, and the ones it started itself."""
    if process is None or process.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def video_minutes(video) -> float:
    command = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)]
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        return float(subprocess.run(command, capture_output=True, text=True, timeout=30, **options).stdout) / 60
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0
