"""Talking to the camera's Raspberry Pi over the network cable: recording, copying and deleting videos.

Uses the ssh program that Windows, Mac and Linux already have. On the Pi, StereoRec's
tools/copy_videos.py answers. The key this app makes can only run that tool, nothing else.
On a network the camera records only when told to by start_recording(). Copying ends a recording.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from soccervideo import games

TOOL = "/opt/stereorec/tools/copy_videos.py"
PYTHON = "/opt/stereorec/venv/bin/python"
KEY = Path.home() / ".ssh" / "soccervideo_ed25519"

_CHUNK = 1024 * 1024
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


TOO_OLD = "The camera's software is too old for this. Update StereoRec on the camera first."


class PiError(Exception):
    """Something the user should read, in plain words."""


class Stopped(Exception):
    """The user pressed Stop."""


def natural(name: str) -> list:
    """Sorts video_10 after video_2. Numbers count up across both drives, so this is recording order."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name)]


def checksum(path: Path, stopped: Callable, said: Callable = lambda size: None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            if stopped():
                raise Stopped
            digest.update(chunk)
            said(len(chunk))
    return digest.hexdigest()


def explain(error: str, code: int = 1) -> str:
    text = error.lower()
    if code == 2:  # the camera's tool doesn't know the command, or doesn't exist yet
        return TOO_OLD
    if "could not resolve" in text or "timed out" in text or "no route" in text or "refused" in text:
        return (
            "The camera wasn't found. Is it switched on and connected with the network cable? "
            "It needs about a minute after switching on. If it is, use \"Find camera\"."
        )
    if "permission denied" in text or "no such identity" in text:
        return 'This computer isn\'t allowed to connect yet. Choose "Set up connection" first.'
    if "host key verification failed" in text or "identification has changed" in text:
        return (
            "The camera identifies itself differently than before. That's normal after its memory card "
            "was set up again; otherwise something else is answering at this address."
        )
    if "copy_videos.py" in text and "no such file" in text:
        return TOO_OLD
    lines = [line for line in error.strip().splitlines() if line.strip()]
    return f"The camera reported a problem: {lines[-1]}" if lines else "The connection to the camera broke off."


class Pi:
    def __init__(self, address: str, user: str):
        for value in (address, user):
            if not _SAFE_NAME.fullmatch(value):  # also keeps ssh from reading it as an option
                raise PiError(f"This isn't a valid address or user name: {value or '(empty)'}")
        self.target = f"{user}@{address}"

    def _command(self, *words: str) -> list:
        options = ["-i", str(KEY), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
        options += ["-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3", "-o", "StrictHostKeyChecking=accept-new"]
        return ["ssh", *options, self.target, shlex.join(words)]

    def _ask(self, *words: str, timeout: float = 120) -> dict:
        try:
            result = subprocess.run(
                self._command(*words), stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, creationflags=_NO_WINDOW
            )
        except subprocess.TimeoutExpired:
            raise PiError(explain("timed out")) from None
        except OSError as exc:
            raise PiError(f"Can't start ssh: {exc}") from None
        if result.returncode != 0:
            raise PiError(explain(result.stderr.decode("utf-8", "replace"), result.returncode))
        try:
            return json.loads(result.stdout)
        except ValueError:
            raise PiError("The camera gave an answer this app doesn't understand.") from None

    def is_camera(self) -> bool:
        """Does StereoRec's copy tool answer here? Only looks, and remembers nothing about the device."""
        command = self._command("list")
        at = command.index("StrictHostKeyChecking=accept-new")
        command[at : at + 1] = ["StrictHostKeyChecking=no", "-o", f"UserKnownHostsFile={os.devnull}"]
        try:
            result = subprocess.run(
                command, stdin=subprocess.DEVNULL, capture_output=True, timeout=20, creationflags=_NO_WINDOW
            )
            return result.returncode == 0 and "recordings" in json.loads(result.stdout)
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            return False

    def start_recording(self) -> None:
        """Returns once it's recording. PiError says why if it can't."""
        self._ask("start")

    def stop_recording(self) -> None:
        """Returns once everything is on the drives."""
        self._ask("stop")

    def recording_status(self) -> str:
        status = self._ask("status", timeout=30)
        if status.get("recording"):
            return "The camera is recording."
        return f"The camera isn't recording. {status.get('problem') or ''}".strip()

    def is_recording(self) -> bool:
        return bool(self._ask("status", timeout=30).get("recording"))

    def info(self) -> str:
        """Everything worth knowing at a glance, in a few lines."""
        try:
            recording = self.recording_status()
        except PiError as exc:  # then the rest is even more useful
            recording = str(exc)
        info = self._ask("info", timeout=60)
        lines = [recording, f"Software: {version(info)}"]
        if info.get("temperature") is not None:
            lines.append(f"Temperature: {info['temperature']:.0f} °C (recording pauses at 80 °C)")
        for drive in info["drives"]:
            lines.append(f"Drive {drive['name']}: {drive['free'] / 1e9:.0f} GB free, about {drive['hours']:.0f} hours of video")
        if not info["drives"]:
            lines.append("No USB drive with recordings found.")
        return "\n".join(lines)

    def ready(self) -> dict:
        """Everything that matters before a game, see ready.py."""
        return self._ask("ready", timeout=60)

    def measure(self) -> dict:
        """How the recording is doing right now, see endurance.py."""
        return self._ask("measure", timeout=30)

    def speed(self, device: str) -> dict:
        """Measure one USB drive, see drives.py. Takes up to a minute."""
        return self._ask("speed", device, timeout=180)

    def drive_names(self) -> list:
        """The USB drives that are in the camera and can be read right now."""
        return [drive["name"] for drive in self._ask("info", timeout=60)["drives"]]

    def update(self) -> str:
        """Install the newest version now. Returns once the recorder runs again."""
        answer = self._ask("update", timeout=1300)
        if answer.get("updated"):
            return f"The camera is updated to {version(answer)}."
        return f"The camera already has the newest version on GitHub: {version(answer)}."

    def restart(self) -> None:
        self._ask("restart", timeout=30)

    def switch_off(self) -> None:
        self._ask("off", timeout=30)

    def passwords(self) -> dict:
        """The live view's: network, wifi_password, page, page_password."""
        return self._ask("passwords", timeout=30)

    def logs(self) -> str:
        return self._ask("logs")["text"]

    def colors(self) -> dict:
        """The LEDs: enabled, leds (how many) and colors {name: [red, green, blue]}, see colors_dialog.py."""
        return self._ask("colors", timeout=30)

    def show_color(self, name: str, color: tuple) -> None:
        """Try a color on the LED itself. The camera ends that after two minutes."""
        self._ask("show-color", name, *map(str, color), timeout=30)

    def end_show_color(self) -> None:
        self._ask("show-color", "off", timeout=30)

    def set_colors(self, colors: dict) -> None:
        """Save {name: color} on the camera, which uses them right away. The others stay as they are."""
        self._ask("set-colors", *(f"{name}={','.join(map(str, color))}" for name, color in colors.items()), timeout=30)

    def pause(self) -> None:
        """Stop recording, also for good, and wait until everything is on the drives."""
        self._ask("pause")

    def resume(self) -> None:
        """Copying is done. The camera then waits for start_recording() or for the cable to be unplugged."""
        self._ask("resume", timeout=30)

    def recordings(self) -> list:
        """[{session, size, files: [{name, size, drive}]}], newest first; split sessions are joined."""
        sessions = {}
        for item in self._ask("list")["recordings"]:
            if _SAFE_NAME.fullmatch(item["session"]):
                sessions.setdefault(item["session"], []).extend(
                    {**file, "drive": item["drive"]} for file in item["files"] if _SAFE_NAME.fullmatch(file["name"])
                )
        return [
            {"session": session, "size": sum(f["size"] for f in files), "files": sorted(files, key=lambda f: natural(f["name"]))}
            for session, files in sorted(sessions.items(), reverse=True)
            if files
        ]

    def record_here(self, folder: Path, seconds: int, said: Callable, stopped: Callable) -> str:
        """Record straight to this computer, into folder. Until stopped() if seconds is 0.

        said() gets the seconds since the video started coming, and the bytes so far. Returns what to
        tell the user. PiError if nothing was recorded.
        """
        folder.mkdir(parents=True)
        state = {"session_id": folder.name, "video_files": ["video.ts"], "state": "TEST"}
        over = threading.Event()

        def watch() -> None:
            while not over.wait(0.2):
                if stopped():
                    try:
                        self.stop_recording()  # then the last seconds still arrive
                    except PiError:
                        ssh.kill()
                    if not over.wait(20):
                        ssh.kill()
                    return

        size, began = 0, 0.0
        with tempfile.TemporaryFile() as errors:
            ssh = subprocess.Popen(
                self._command("direct", str(seconds)), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
                creationflags=_NO_WINDOW,
            )
            threading.Thread(target=watch, daemon=True).start()
            try:
                while data := ssh.stdout.read1(_CHUNK):
                    if not size:
                        began, video = time.monotonic(), (folder / "video.ts").open("wb")
                        games.write_state(folder, {**state, "recording_active": True})
                    video.write(data)
                    size += len(data)
                    said(time.monotonic() - began, size)
                code = ssh.wait(30)
            except OSError as exc:
                ssh.kill()
                raise PiError(f"Can't save the video on this computer: {exc.strerror or exc}. The recording has stopped.") from None
            except subprocess.TimeoutExpired:
                code = 255
            finally:
                over.set()
                if ssh.poll() is None:
                    ssh.kill()
                    ssh.wait()
                ssh.stdout.close()
                if size:
                    video.close()
                    games.write_state(folder, {**state, "recording_active": False})
                else:
                    folder.rmdir()
            errors.seek(0)
            text = errors.read().decode("utf-8", "replace")
        if not size:
            if stopped():
                raise Stopped
            raise PiError(explain(text, code))
        if code != 0 and not stopped():
            return f"The test recording ended early. What arrived is saved. {explain(text, code)}"
        return "The test recording is saved on this computer."

    def copy(self, recording: dict, storage: Path, said: Callable, stopped: Callable, folder: Path | None = None) -> Path:
        """Copy one recording into its own folder, or the given one. Goes on where an earlier try stopped."""
        folder = folder or storage / recording["session"]
        folder.mkdir(parents=True, exist_ok=True)
        done = 0
        for file in recording["files"]:
            target = folder / file["name"]
            if not (target.is_file() and target.stat().st_size == file["size"]):
                self._copy_file(recording["session"], file, target, lambda n, before=done: said(before + n), stopped)
            done += file["size"]
            said(done)
        # Last: the folder only counts as a game once everything is there. Videos that were copied
        # before, and may be gone from the camera since, still belong to it.
        names = {file["name"] for file in recording["files"]}
        before = games.read_game(folder)
        if before:
            names.update(name for name in before.videos if name not in before.missing)
        state = {
            "session_id": recording["session"],
            "video_files": sorted(names, key=natural),
            "recording_active": False,
            "state": "COPIED",
            "name": before.name if before else "",
        }
        games.write_state(folder, state)
        return folder

    def delete(self, recording: dict, folder: Path, said: Callable, stopped: Callable) -> None:
        """Delete a recording from the camera. The camera first compares it with the copy in folder.

        said() gets the fraction done. After Stopped the recording is still there.
        """
        total, done = max(1, 2 * sum(file["size"] for file in recording["files"])), 0

        def hashed(size: int) -> None:
            nonlocal done
            done += size
            said(done / total)

        words = ["delete", recording["session"]]
        for file in recording["files"]:
            try:
                words += [file["drive"], file["name"], checksum(folder / file["name"], stopped, hashed)]
            except OSError as exc:
                raise PiError(f"Can't read the copy of {file['name']}: {exc.strerror or exc}. Nothing was deleted.") from None
        deleted = False
        with tempfile.TemporaryFile() as errors:
            ssh = subprocess.Popen(
                self._command(*words), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, creationflags=_NO_WINDOW
            )
            try:
                for line in ssh.stdout:
                    word, _, value = line.decode("ascii", "replace").strip().partition(" ")
                    if word == "deleted":
                        deleted = True
                    elif stopped():
                        raise Stopped  # ends the connection, and the camera deletes nothing without the next line
                    elif word == "ready":
                        ssh.stdin.write(b"delete\n")
                        ssh.stdin.flush()
                    elif word == "checked" and value.isdecimal():
                        said((done + int(value)) / total)
                code = ssh.wait(30)
            except (OSError, subprocess.TimeoutExpired):
                code = 255  # the connection broke off
            finally:
                if ssh.poll() is None:
                    ssh.kill()
                    ssh.wait()
                ssh.stdout.close()
                try:
                    ssh.stdin.close()
                except OSError:
                    pass
            errors.seek(0)
            text = errors.read().decode("utf-8", "replace")
        if not deleted:
            raise PiError(explain(text, code))

    def _copy_file(self, session: str, file: dict, target: Path, said: Callable, stopped: Callable) -> None:
        part = target.with_name(target.name + ".part")
        digest, have = hashlib.sha256(), 0
        if part.is_file() and part.stat().st_size <= file["size"]:
            with part.open("rb") as fh:
                while chunk := fh.read(_CHUNK):
                    if stopped():
                        raise Stopped
                    digest.update(chunk)
                    have += len(chunk)
                    said(have)
        words = ("send", file["drive"], session, file["name"], str(have))
        with tempfile.TemporaryFile() as errors:
            ssh = subprocess.Popen(
                self._command(*words), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors, creationflags=_NO_WINDOW
            )
            try:
                with part.open("ab" if have else "wb") as fh:
                    while chunk := ssh.stdout.read(_CHUNK):
                        if stopped():
                            raise Stopped
                        fh.write(chunk)
                        digest.update(chunk)
                        have += len(chunk)
                        said(have)
                code = ssh.wait(30)
            except OSError as exc:
                raise PiError(f"Can't save the video on this computer: {exc.strerror or exc}") from None
            finally:
                if ssh.poll() is None:
                    ssh.kill()
                    ssh.wait()
                ssh.stdout.close()
            errors.seek(0)
            text = errors.read().decode("utf-8", "replace")
        if code != 0:
            raise PiError(explain(text, code))
        # The Pi sends the checksum of the whole file after the last byte.
        expected = re.search(r"^sha256 ([0-9a-f]{64})\s*$", text, re.M)
        if not expected or expected[1] != digest.hexdigest():
            part.unlink()  # damaged on the way, so start this file over next time
            raise PiError(f"{file['name']} didn't arrive intact. Please copy again.")
        part.replace(target)


def version(answer: dict) -> str:
    return f"{answer['version']}, from {answer['date']}" if answer.get("date") else "unknown version"


def make_key() -> str:
    """This app's own key, made on first use. Returns the public half."""
    if not KEY.is_file():
        KEY.parent.mkdir(mode=0o700, exist_ok=True)
        command = ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "SoccerVideoApp", "-f", str(KEY)]
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=30, creationflags=_NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as exc:
            raise PiError(f"Can't make a key for the connection: {exc}") from None
    return KEY.with_name(KEY.name + ".pub").read_text(encoding="utf-8").strip()


def authorized_line(public_key: str) -> str:
    """What goes into the Pi's authorized_keys: this key may run the camera's tool and nothing else."""
    command = f'sudo -n {PYTHON} {TOOL} --ssh \\"$SSH_ORIGINAL_COMMAND\\"'
    return f'restrict,command="{command}" {public_key}'


def setup_command(pi: Pi) -> list:
    """Run once in a terminal; ssh asks there for the Pi's password. The app never sees it."""
    line = shlex.quote(authorized_line(make_key()))
    file = "~/.ssh/authorized_keys"
    remote = f"umask 077; mkdir -p ~/.ssh; touch {file}; grep -qxF {line} {file} || echo {line} >> {file}; echo Done."
    return ["ssh", "-o", "StrictHostKeyChecking=accept-new", pi.target, remote]


def _console(before: str, command: list, after: str) -> None:
    """Windows: run command in a terminal window of its own. before and after are Python code."""
    code = f"import subprocess\n{before}\ncode = subprocess.run({command!r}).returncode\n{after}\n"
    subprocess.Popen([sys.executable.replace("pythonw", "python"), "-c", code], creationflags=subprocess.CREATE_NEW_CONSOLE)


def open_setup(pi: Pi) -> bool:
    """Opens a terminal for setup_command(). False if that isn't possible on this system."""
    command = setup_command(pi)
    if sys.platform != "win32":
        return False
    _console(
        "print('Type the password of the camera\\'s Raspberry Pi. Nothing appears while typing.\\n')",
        command,
        "input('\\n' + ('It worked.' if code == 0 else 'That did not work.') + ' Press Enter to close this window.')",
    )
    return True


def terminal_command(pi: Pi) -> list:
    """The user's own login, with the Pi's password. The app's key can't do this, on purpose."""
    return ["ssh", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=accept-new", pi.target]


def open_terminal(pi: Pi) -> bool:
    """Opens a terminal window that's logged in to the camera. False if there's no known terminal."""
    command = terminal_command(pi)
    if sys.platform == "win32":
        _console(
            "print('Log in with the password of the camera\\'s Raspberry Pi. Nothing appears while typing.\\n')",
            command,
            "if code == 255: input('\\nThe connection ended or did not work. Press Enter to close this window.')",
        )
        return True
    if sys.platform == "darwin":
        script = f'tell application "Terminal"\nactivate\ndo script "{shlex.join(command)}"\nend tell'
        return subprocess.run(["osascript", "-e", script], capture_output=True).returncode == 0
    for name, option in (("x-terminal-emulator", "-e"), ("gnome-terminal", "--"), ("konsole", "-e"), ("xterm", "-e")):
        if shutil.which(name):
            subprocess.Popen([name, option, *command], start_new_session=True)
            return True
    return False
