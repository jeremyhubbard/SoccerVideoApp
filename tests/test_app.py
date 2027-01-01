"""Everything that works without a camera, and copying through the camera's real tool.

    .venv\\Scripts\\python -m unittest discover tests

The copying tests need the StereoRec project in the folder stereorec, or where STEREOREC_REPO says.
"""

import dataclasses
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget  # noqa: E402

from soccervideo import check, check_details, drives, endurance, find, games, pi, ready, rehearsal, results, steps  # noqa: E402
from soccervideo.camera_dialog import CameraDialog  # noqa: E402
from soccervideo.colors_dialog import ColorsDialog, difference  # noqa: E402
from soccervideo.graphs import Graphs, scale  # noqa: E402
from soccervideo.player import Player  # noqa: E402
from soccervideo import settings as settings_module  # noqa: E402
from soccervideo.settings import Settings  # noqa: E402
from soccervideo.window import Window  # noqa: E402
from soccervideo.work import Job  # noqa: E402

STEREOREC = Path(os.environ.get("STEREOREC_REPO") or Path(__file__).resolve().parent.parent / "stereorec")
RESULT = " 47: on the field 24.0 min,  2241 yd ( 93 per min), top speed 13.8 mph at 8:27.3, in sight 63%\n"


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name, content=b""):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return path

    def game(self, name="20261222_131124", videos=("video.ts",), **state):
        for video in videos:
            self.write(f"{name}/{video}", b"x" * 1000)
        self.write(f"{name}/state.json", json.dumps({"session_id": name, "video_files": list(videos), **state}))
        return games.read_game(self.dir / name)


class SettingsTest(Folder):
    def setUp(self):
        super().setUp()
        self.file = self.dir / "a" / "settings.json"
        self.options = self.dir / "a" / "options.json"

    def change(self, **options):
        self.options.write_text(json.dumps({**json.loads(self.options.read_text()), **options}))

    def test_round_trip_and_bad_values(self):
        self.assertEqual(Settings.load(self.file), Settings())
        self.assertFalse(self.options.exists())  # only when the app starts, or saves
        some = Settings(storage="D:/Games", metrics=["speed"], rectangle=True, team="blue", flip=True)
        some.save(self.file)
        self.assertEqual(Settings.load(self.file), some)
        self.assertNotIn("storage", json.loads(self.options.read_text()))
        self.change(our_shirts="pink", clean_up_the_seam="no", unknown=1, remove_edge_distortion=True)
        self.assertEqual(Settings.load(self.file), dataclasses.replace(some, rectangle=False, team="white"))
        for file in (self.file, self.options):
            for broken in ("", "[]", "{"):
                file.write_text(broken)
                Settings.load(self.file)
        self.assertEqual(Settings.load(self.file), Settings())
        self.assertIn(str(self.options), Settings.load(self.file).problem)

    def test_the_first_run_makes_the_options_file(self):
        self.assertEqual(Settings.start(self.file), Settings())
        self.assertTrue(json.loads(self.options.read_text())["clean_up_the_seam"])
        self.change(stitch=False)
        self.assertEqual(Settings.start(self.file).steps, ["metrics"])  # not made again

    def test_options_of_an_older_version_are_kept(self):
        self.write("a/settings.json", '{"storage": "D:/Games", "team": "blue", "steps": ["stitch"], "rectangle": true}')
        settings = Settings.start(self.file)
        self.assertEqual((settings.storage, settings.team, settings.steps, settings.rectangle), ("D:/Games", "blue", ["stitch"], True))
        written = json.loads(self.options.read_text())
        self.assertEqual([written[k] for k in ("stitch", "measure_speed", "our_shirts", "remove_edge_distortion")], [True, False, "blue", False])
        self.assertEqual(Settings.load(self.file), settings)

    def test_edits_made_while_the_app_is_open_stay(self):
        settings = Settings.start(self.file)
        self.change(our_shirts="blue", clean_up_the_seam=False)
        settings.keeper, settings.even_join = "dark", True
        settings.team = "red"  # changed in both: the app is the last one
        settings.save(self.file)
        settings.save(self.file)
        now = Settings.load(self.file)
        self.assertEqual((now.team, now.keeper, now.even_join), ("red", "dark", False))
        self.options.write_text("{oops")
        settings.save(self.file)
        self.assertEqual((self.options.parent / "options_unreadable.json").read_text(), "{oops")


class GamesTest(Folder):
    def test_find_games(self):
        self.game("20261219_100000")
        self.game("20261222_131124", ["video.ts", "video_2.ts"])
        self.write("no_state/video.ts")
        self.write("broken/state.json", "{")
        found = games.find_games(self.dir)
        self.assertEqual([game.title for game in found], ["2026-12-22 13:11", "2026-12-19 10:00"])
        self.assertEqual((found[0].size, found[0].status), (2000, "Not stitched yet"))
        self.assertEqual(games.find_games(""), [])

    def test_renamed_folder_and_status(self):
        game = self.game()
        (self.dir / game.session).rename(self.dir / "Our team vs them")
        game = games.find_games(self.dir)[0]
        self.assertEqual(game.title, "Our team vs them (2026-12-22 13:11)")
        game.stitched.write_bytes(b"")
        self.assertEqual(game.status, "Stitched")
        self.write("Our team vs them/metrics/final.txt", RESULT)
        self.assertEqual(game.status, "Measured")
        (game.folder / "video.ts").unlink()
        self.assertIn("missing", games.read_game(game.folder).status)

    def test_status_of_a_stopped_stitching(self):
        game = self.game()
        parts = steps.stitch(game).made[0].name + ".chunks"
        self.write(f"{game.session}/{parts}/manifest.json", '{"start": 0, "end": 4000}')
        self.assertEqual(game.status, "Stitching stopped at 0%")
        self.write(f"{game.session}/{parts}/chunk_00000.mp4.done", "1800")
        self.write(f"{game.session}/{parts}/chunk_00001.mp4.part.mp4", "half")  # doesn't count
        self.assertEqual(game.status, "Stitching stopped at 45%")
        game.stitched.write_bytes(b"")  # there's a complete one from before
        self.assertEqual(game.status, "Stitched, stitching again stopped at 45%")
        self.write(f"{game.session}/{parts}/manifest.json", "{")
        self.assertEqual(game.status, "Stitched")

    def test_rename(self):
        game = self.game(videos=["video.ts", "video_2.ts"])
        games.rename(game, "  Blue   team: 3/4?  ")
        game = games.find_games(self.dir)[0]
        self.assertEqual(game.title, "Blue team: 3/4? (2026-12-22 13:11)")
        self.assertEqual((game.folder.name, game.videos), ("20261222_131124", ["video.ts", "video_2.ts"]))
        games.rename(game, " ")
        self.assertEqual(games.find_games(self.dir)[0].title, "2026-12-22 13:11")

    def test_test_recordings_are_marked(self):
        self.game("Tests/20261223_200000", session_id="20261223_200000")
        self.game("20261222_131124")
        found = games.find_games(self.dir)
        self.assertEqual([(g.title, g.is_test) for g in found], [("Test 2026-12-23 20:00", True), ("2026-12-22 13:11", False)])

    def test_what_can_be_played(self):
        game = self.game(videos=["video.ts", "video_2.ts"])
        self.assertEqual([name for name, _ in game.playable()], ["Recording, part 1 of 2", "Recording, part 2 of 2"])
        game.stitched.write_bytes(b"")
        (game.folder / "video.ts").unlink()
        some = games.read_game(game.folder).playable()
        self.assertEqual([(name, file.name) for name, file in some], [
            ("Stitched video", "20261222_131124_stitched.mp4"), ("Recording", "video_2.ts"),
        ])

    def test_a_video_name_cannot_point_elsewhere(self):
        self.write("bad/state.json", json.dumps({"video_files": ["../../secret.ts"]}))
        self.assertEqual(games.read_game(self.dir / "bad").videos, ["secret.ts"])

    def test_only_the_chosen_metrics(self):
        players, notes = games.read_results(self.write("final.txt", RESULT + "\n9 players at 34:20\n"))
        self.assertEqual(notes, ["9 players at 34:20"])
        headings, rows = games.table(players, ["speed"])
        self.assertEqual(headings, ["Player", "Top speed (mph)", "At", "In sight (%)"])
        self.assertEqual(rows, [["47", "13.8", "8:27.3", "63"]])
        self.assertEqual(games.table(players, ["distance", "minutes"])[1], [["47", "24.0", "2241", "93", "63"]])


class StepsTest(Folder):
    def test_progress(self):
        step = steps.Step("Stitching", [], self.dir)
        line = "[process] 1800/7200 frames done (3/12 chunks), 25.1 fps, about 0.5 h left"
        self.assertEqual(step.progress(line), (0.25, "Stitching, about 30 min left"))
        self.assertEqual(step.progress("[process] 2 workers"), (None, None))
        step = steps.Step("Finding the players", [], self.dir, minutes=40)
        self.assertEqual(step.progress("10 min: done, 8 min so far"), (0.5, "Finding the players, 10 min into the game"))

    def test_what_is_missing_is_said(self):
        game = self.game()
        with self.assertRaisesRegex(steps.NotReady, "Stitch this game first"):
            steps.metrics(game, "white", "red", 40)
        game.stitched.write_bytes(b"")
        with self.assertRaisesRegex(steps.NotReady, "field"):
            steps.metrics(game, "white", "red", 40)
        self.write(f"{game.session}/metrics/field.json")
        self.write(f"{game.session}/metrics/map.npz")
        self.assertEqual(len(steps.metrics(game, "white", "red", 40)), 3)
        self.write(f"{game.session}/metrics/names.txt")
        self.assertEqual(len(steps.metrics(game, "white", "red", 40)), 4)
        with self.assertRaisesRegex(steps.NotReady, "video_2.ts"):
            game = self.game(videos=["video.ts", "video_2.ts"])
            (game.folder / "video_2.ts").unlink()
            steps.stitch(games.read_game(game.folder))
        with self.assertRaisesRegex(steps.NotReady, "video_2.ts"):
            steps.calibrate(games.read_game(game.folder))

    def test_stitching_options(self):
        game = self.game()
        used = steps.next_calibration(game)
        self.assertIn(used, steps.stitch(game).command)
        self.assertNotIn("--no-even-join", steps.stitch(game).command)
        self.assertIn(steps.stitching_notes(game), steps.stitch(game).command)
        self.assertIn("--no-even-join", steps.stitch(game, even_join=False).command)
        self.assertTrue({used, "--auto", "panorama"} <= set(steps.calibrate(game).command))
        for chosen, word in ((False, "natural"), (True, "rectangle")):
            self.assertTrue({"shape", word, used} <= set(steps.shape(used, chosen).command))
            self.assertIn(word, steps.calibrate_by_hand(game, 2280, chosen)[1].command)
        align, shape, look = steps.calibrate_by_hand(game, 2280)
        self.assertIn(steps.trial(game), shape.command)
        for step in (align, look):  # not used before somebody has looked at it
            self.assertTrue({steps.trial(game), "2280"} <= set(step.command))
            self.assertNotIn(used, step.command)

    def test_only_the_calibration_a_game_was_stitched_with(self):
        game = self.game()
        with self.assertRaisesRegex(steps.NotReady, "Stitch again"):
            steps.calibration_of(game)
        copy = self.write(f"{game.session}/calibration.json", "{}")
        self.assertEqual(steps.calibration_of(game), copy)


# Runs the camera's real copy tool on a folder that stands in for its drives.
FAKE_CAMERA = """
import json, sys
sys.path.insert(0, {repo!r})
from stereorec import recording_pause
recording_pause.RUN_DIR = {run!r}
recording_pause.is_confirmed = lambda: True
from tools import copy_videos
copy_videos.drive_folders = lambda: {drives!r}
copy_videos._fsync_dir = lambda folder: None  # not possible on Windows
{extra}
sys.exit(copy_videos.main(["--ssh", sys.argv[1]]))
"""


@unittest.skipUnless((STEREOREC / "tools" / "copy_videos.py").is_file(), "needs the StereoRec project")
@unittest.skipUnless(sys.platform == "win32", "only done on Windows")
class AwakeTest(unittest.TestCase):
    def test_the_computer_stays_awake_during_a_job(self):
        import ctypes

        def asked():  # setting it tells what it was before
            before = ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(0x80000000)) & 0xFFFFFFFF
            ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(before))
            return bool(before & 1)

        for fails in (False, True):
            during = []

            def work(job):
                during.append(asked())
                if fails:
                    raise ValueError("no")

            Job(work).run()  # on this thread, to see what's left afterwards
            self.assertEqual((during, asked()), ([True], False))


class CopyTest(Folder):
    def setUp(self):
        super().setUp()
        (self.dir / "run").mkdir()
        self.storage = self.dir / "storage"
        self.storage.mkdir()
        self.first, self.second = os.urandom(5 * 1024 * 1024 + 3), os.urandom(1000)
        # One game, split over both drives.
        for drive, name, content in (("a", "video.ts", self.first), ("b", "video_2.ts", self.second), ("a", "video_10.ts", b"end")):
            self.write(f"{drive}/20261222_131124/{name}", content)
            self.write(f"{drive}/20261222_131124/state.json", "{}")
        self.camera = pi.Pi("camera.local", "pi")
        self.connect()

    def connect(self, extra=""):
        drives = {"sda1": str(self.dir / "a"), "sdb1": str(self.dir / "b")}
        code = FAKE_CAMERA.format(repo=str(STEREOREC), run=str(self.dir / "run"), drives=drives, extra=textwrap.dedent(extra))
        file = self.write("camera.py", code)
        self.camera._command = lambda *words: [sys.executable, str(file), pi.shlex.join(words)]

    def copy(self, stopped=lambda: False):
        said = []
        folder = self.camera.copy(self.camera.recordings()[0], self.storage, said.append, stopped)
        return folder, said

    def test_a_split_game_is_put_back_together(self):
        self.camera.pause()
        folder, said = self.copy()
        self.camera.resume()
        self.assertEqual((folder / "video.ts").read_bytes(), self.first)
        self.assertEqual((folder / "video_2.ts").read_bytes(), self.second)
        game = games.find_games(self.storage)[0]
        self.assertEqual(game.videos, ["video.ts", "video_2.ts", "video_10.ts"])
        self.assertEqual(said, sorted(said))
        self.assertEqual(said[-1], len(self.first) + len(self.second) + 3)
        self.assertEqual(list(folder.glob("*.part")), [])

    def test_stop_and_go_on(self):
        calls = []
        with self.assertRaises(pi.Stopped):
            self.copy(lambda: len(calls) >= 3 or calls.append(1))
        self.assertEqual(games.find_games(self.storage), [])  # half a game isn't a game
        part = self.storage / "20261222_131124" / "video.ts.part"
        self.assertEqual(part.stat().st_size, 3 * 1024 * 1024)
        folder, _ = self.copy()
        self.assertEqual((folder / "video.ts").read_bytes(), self.first)

    def test_what_is_there_is_not_copied_again(self):
        folder, _ = self.copy()
        before = (folder / "video.ts").stat().st_mtime_ns
        self.copy()
        self.assertEqual((folder / "video.ts").stat().st_mtime_ns, before)

    # -- deleting

    def on_camera(self):
        return sorted(file.name for drive in "ab" for file in (self.dir / drive).rglob("*.ts"))

    def delete(self, folder, stopped=lambda: False):
        said = []
        self.camera.delete(self.camera.recordings()[0], folder, said.append, stopped)
        return said

    def test_delete_a_copied_game(self):
        folder, _ = self.copy()
        said = self.delete(folder)
        self.assertEqual(self.on_camera(), [])
        self.assertEqual(self.camera.recordings(), [])
        self.assertEqual((folder / "video.ts").read_bytes(), self.first)
        self.assertEqual(said, sorted(said))
        self.assertLessEqual(said[-1], 1)

    def test_a_copy_that_differs_keeps_the_game_on_the_camera(self):
        folder, _ = self.copy()
        everything = self.on_camera()
        good = (folder / "video_10.ts").read_bytes()
        (folder / "video_10.ts").write_bytes(b"enD")  # same size
        with self.assertRaisesRegex(pi.PiError, "isn't the same.*Nothing was deleted"):
            self.delete(folder)
        (folder / "video_10.ts").unlink()
        with self.assertRaisesRegex(pi.PiError, "Nothing was deleted"):
            self.delete(folder)
        self.assertEqual(self.on_camera(), everything)
        (folder / "video_10.ts").write_bytes(good)
        self.delete(folder)
        self.assertEqual(self.on_camera(), [])

    def test_stop_at_any_moment_deletes_nothing(self):
        folder, _ = self.copy()
        everything, last = self.on_camera(), []
        for limit in range(100):
            calls = []
            try:
                self.delete(folder, lambda: len(calls) >= limit or calls.append(1))
            except pi.Stopped:
                self.assertEqual(self.on_camera(), everything)
                last.append(limit)
            else:
                break
        self.assertGreater(len(last), 6)  # including the moment the camera is ready
        self.assertEqual(self.on_camera(), [])

    def test_camera_without_the_delete_command(self):
        folder, _ = self.copy()
        self.connect("copy_videos.main = lambda argv, real=copy_videos.main: real(['x'] if 'delete' in argv[1] else argv)")
        with self.assertRaisesRegex(pi.PiError, "too old"):
            self.delete(folder)

    def test_copying_again_after_a_part_was_deleted(self):
        folder, _ = self.copy()
        (self.dir / "a" / "20261222_131124" / "video.ts").unlink()
        self.copy()
        self.assertEqual(games.find_games(self.storage)[0].videos, ["video.ts", "video_2.ts", "video_10.ts"])

    def test_damaged_on_the_way(self):
        self.write("storage/20261222_131124/video.ts.part", b"something else")
        with self.assertRaisesRegex(pi.PiError, "intact"):
            self.copy()
        self.assertFalse((self.storage / "20261222_131124" / "video.ts").exists())
        self.copy()  # and the next try starts over

    def test_connection_breaks(self):
        self.connect("""
            real = copy_videos.send
            def send(*args):
                real(*args)
                print("Connection reset by peer", file=sys.stderr)
                return 255
            copy_videos.send = send
        """)
        with self.assertRaises(pi.PiError):
            self.copy()
        self.assertEqual(games.find_games(self.storage), [])

    def test_start_and_stop_recording(self):
        # Stands in for the recorder: it does what the switch says, if there's a drive.
        recorder = """
            from stereorec import recording_switch
            def report():
                on = recording_switch.is_on()
                problem = {problem!r} if on else None
                return {{"wanted": on, "recording": on and not problem, "saved": not on, "problem": problem}}
            recording_switch.read_report = report
        """
        self.connect(recorder.format(problem=None))
        self.assertEqual(self.camera.recording_status(), "The camera isn't recording.")
        self.camera.start_recording()
        self.assertEqual(self.camera.recording_status(), "The camera is recording.")
        self.camera.stop_recording()
        self.assertEqual(self.camera.recording_status(), "The camera isn't recording.")
        self.connect(recorder.format(problem="no_drive"))
        with self.assertRaisesRegex(pi.PiError, "no USB drive"):
            self.camera.start_recording()
        self.connect("copy_videos._SETTLE_S = copy_videos._START_WAIT_S = 0")
        with self.assertRaisesRegex(pi.PiError, "doesn't answer"):
            self.camera.start_recording()

    # -- recording straight to this computer. The camera's side is tested in StereoRec.

    def record(self, code, stopped=lambda: False):
        self.connect(f"""
            import time, os
            from stereorec import recording_switch
            out = sys.stdout.buffer
            def direct(seconds):
                recording_switch.turn_on()
                {code}
            copy_videos.direct = direct
            recording_switch.read_report = lambda: {{"wanted": recording_switch.is_on(), "recording": False, "saved": True, "problem": None}}
        """)
        self.said = []
        folder = self.storage / "Tests" / "20261223_200000"
        return folder, self.camera.record_here(folder, 60, lambda *a: self.said.append(a), stopped)

    def test_record_here(self):
        folder, text = self.record("out.write(b'v' * 3000000); return 0")
        self.assertEqual((folder / "video.ts").read_bytes(), b"v" * 3000000)
        self.assertIn("is saved", text)
        self.assertEqual(self.said[-1][1], 3000000)
        game = games.find_games(self.storage)[0]
        self.assertEqual((game.title, game.recording, game.missing), ("Test 2026-12-23 20:00", False, []))

    def test_record_here_keeps_what_arrived(self):
        folder, text = self.record("out.write(b'v' * 1000); print('The connection was too slow.', file=sys.stderr); return 1")
        self.assertEqual((folder / "video.ts").stat().st_size, 1000)
        self.assertIn("ended early", text)
        self.assertIn("too slow", text)

    def test_record_here_that_does_not_start(self):
        with self.assertRaisesRegex(pi.PiError, "already recording"):
            self.record("print('The camera is already recording.', file=sys.stderr); return 1")
        self.assertEqual(list((self.storage / "Tests").iterdir()), [])

    def test_stopping_still_gets_the_last_seconds(self):
        loop = "[(out.write(b'v' * 1000), out.flush(), time.sleep(0.05)) for _ in iter(recording_switch.is_on, False)]"
        folder, text = self.record(f"{loop}; out.write(b'end'); return 0", lambda: len(self.said) > 5)
        self.assertTrue((folder / "video.ts").read_bytes().endswith(b"vend"))
        self.assertIn("is saved", text)

    def test_copying_again_keeps_the_name(self):
        folder, _ = self.copy()
        games.rename(games.read_game(folder), "Final")
        self.copy()
        self.assertEqual(games.read_game(folder).name, "Final")

    def test_look_after_the_camera(self):
        self.connect("""
            from stereorec import recording_switch
            recording_switch.read_report = lambda: None
            answers = {
                "info": {"version": "abc", "date": "2026-12-23", "temperature": 51.6,
                         "drives": [{"name": "STEREOREC", "free": 60e9, "hours": 10.8}]},
                "update": {"updated": True, "version": "def", "date": "2026-12-24"},
                "logs": {"text": "\u00b0 log"},
            }
            real = copy_videos.main
            copy_videos.main = lambda argv: print(json.dumps(answers[argv[1]])) if argv[1] in answers else real(argv)
        """)
        self.assertEqual(self.camera.info().splitlines()[1:], [
            "Software: abc, from 2026-12-23", "Temperature: 52 °C (recording pauses at 80 °C)",
            "Drive STEREOREC: 60 GB free, about 11 hours of video",
        ])
        self.assertIn("doesn't answer", self.camera.info())  # the recorder, but the rest is still told
        self.assertEqual(self.camera.update(), "The camera is updated to def, from 2026-12-24.")
        self.assertEqual(self.camera.logs(), "° log")

    def test_measuring_a_drive(self):
        self.connect("""
            from tools import device_commands
            device_commands.speed = lambda device: {"top_speed_mb_per_s": 30.0, "device": device}
            device_commands.info = lambda folders: {"drives": [{"name": "MAIN"}, {"name": "SPARE"}]}
        """)
        self.assertEqual(self.camera.speed("sda1"), {"top_speed_mb_per_s": 30.0, "device": "sda1"})
        self.assertEqual(self.camera.drive_names(), ["MAIN", "SPARE"])
        self.connect("""
            real = copy_videos.main
            copy_videos.main = lambda argv: 2 if argv[1].startswith("speed") else real(argv)
        """)
        with self.assertRaisesRegex(pi.PiError, "too old"):
            self.camera.speed("sda1")

    def test_led_colors(self):
        config = self.write("config.json", json.dumps({"led_enabled": True, "led_state_colors": {"RECORDING": [255, 0, 0]}, "framerate": 30}))
        self.connect(f"""
            import os
            os.environ["STEREOREC_CONFIG"] = {str(config)!r}
            from stereorec import led_control, recording_switch, util
            recording_switch.report({{"wanted": False, "recording": False, "saved": True, "problem": None}})
            util._fsync_dir = lambda path: None
        """)
        answer = self.camera.colors()
        self.assertEqual((answer["enabled"], answer["leds"], answer["colors"]["RECORDING"]), (True, 3, [255, 0, 0]))
        self.camera.show_color("RECORDING_BACKUP", (255, 0, 1))
        shown = next(self.dir.rglob("led_show"))
        self.assertEqual(json.loads(shown.read_text())[:3], [255, 0, 1])
        self.camera.end_show_color()
        self.assertFalse(shown.exists())
        self.camera.set_colors({"RECORDING_BACKUP": (255, 0, 1), "UPDATING": (0, 9, 9)})
        self.assertEqual(json.loads(config.read_text()), {
            "led_enabled": True, "led_state_colors": {"RECORDING": [255, 0, 0], "RECORDING_BACKUP": [255, 0, 1]},
            "framerate": 30, "led_update_color": [0, 9, 9],
        })
        with self.assertRaisesRegex(pi.PiError, "doesn't know"):
            self.camera.show_color("DISCO", (1, 2, 3))

    def test_messages(self):
        for text, expected in (
            ("ssh: Could not resolve hostname x", "wasn't found"),
            ("pi@x: Permission denied (publickey).", "Set up connection"),
            ("python: can't open file '/opt/stereorec/tools/copy_videos.py': [Errno 2] No such file or directory", "too old"),
        ):
            self.assertIn(expected, pi.explain(text))

    def test_addresses_ssh_could_misread(self):
        for address, user in (("-oProxyCommand=calc", "pi"), ("", "pi"), ("a b", "pi"), ("camera", "-l")):
            with self.assertRaises(pi.PiError):
                pi.Pi(address, user)


class CheckTest(Folder):
    """With small videos made by ffmpeg: a moving picture on each side, and a tone."""

    def video(self, name="video.ts", left="testsrc2", right="testsrc2", seconds=6, rate=30, sound="sine=frequency=500", extra=()):
        def side(source):
            return ["-f", "lavfi", "-i", f"{source}{':' if '=' in source else '='}s=320x180:r={rate}:d={seconds}"]

        file = self.dir / name
        file.parent.mkdir(parents=True, exist_ok=True)
        command = ["ffmpeg", "-v", "error", "-y", *side(left), *side(right)]
        command += ["-f", "lavfi", "-t", str(seconds), "-i", sound] if sound else []
        command += ["-filter_complex", "[0][1]hstack[v]", "-map", "[v]", *(["-map", "2:a"] if sound else []), *extra]
        subprocess.run([*command, "-g", "30", "-pix_fmt", "yuv420p", str(file)], check=True)
        return file

    def judged(self, file):
        """{what: level}, only for what isn't fine"""
        return {r.what: r.level for r in check.judge(check.measure(file)) if r.level != results.OK}

    def test_a_good_one(self):
        said = []
        found = check.measure(self.video(), said.append)
        self.assertEqual({r.what for r in check.judge(found) if r.level != results.OK}, set())
        self.assertAlmostEqual(found.rate, 30, delta=0.1)
        self.assertEqual((found.pictures, found.damaged, said[-1]), (180, 0, 1.0))

    def test_covered_and_dark_lenses(self):
        self.assertEqual(self.judged(self.video(left="color=black")), {"Picture on the left": "bad", "Lenses": "look"})
        self.assertEqual(self.judged(self.video(right="color=gray")), {"Picture on the right": "bad"})

    def test_a_frozen_lens(self):
        self.assertEqual(self.judged(self.video(right="smptebars", seconds=16, extra=["-c:v", "libx264"])), {"Picture on the right": "look"})

    def test_sound(self):
        self.assertEqual(self.judged(self.video(sound="")), {"Sound": "look"})
        self.assertEqual(self.judged(self.video(sound="anullsrc")), {"Sound": "look"})
        half = check.measure(self.video(seconds=12, extra=["-af", "atrim=0:5"]))
        self.assertEqual([check.judge(half, first)[4].level for first in (False, True)], ["look", "ok"])

    def test_frame_rate_and_gaps(self):
        self.assertEqual(self.judged(self.video(rate=25)), {"Frame rate": "bad"})
        gap = self.video(seconds=20, extra=["-bsf:v", "setts=ts=TS+gte(N\\,300)*60"])
        found = check.measure(gap)
        self.assertEqual(len(found.skips), 1)
        self.assertAlmostEqual(found.skips[0][0], 10, delta=0.2)
        self.assertAlmostEqual(found.skips[0][1], 2, delta=0.1)
        self.assertEqual(self.judged(gap)["Gaps"], "bad")

    def test_several_skips(self):
        # 0.2 s at 5 s, 0.4 s at 10 s, and the sound is complete
        found = check.measure(self.video(seconds=20, extra=["-bsf:v", "setts=ts=TS+gte(N\\,150)*6+gte(N\\,300)*12"]))
        self.assertEqual([round(skip[1], 1) for skip in found.skips], [0.2, 0.4])
        self.assertEqual((found.holes, round(found.thinned_s, 1)), ([], 0))
        gaps = next(r for r in check.judge(found) if r.what == "Gaps")
        self.assertEqual(gaps.level, "look")
        self.assertIn("2 times, 0.6 s in all. 0.2 s at 0:05, 0.4 s at 0:10.", gaps.detail)
        # in the second part, after 60 s of pictures; stitching leaves out the pauses
        gaps = next(r for r in check.judge(found, False, 1800) if r.what == "Gaps")
        self.assertIn("0.2 s at 0:05 (1:05 when stitched), 0.4 s at 0:10 (1:10 when stitched).", gaps.detail)

    def test_every_noticeable_skip_is_listed(self):
        skips = [(n * 10, 0.1 + 0.3 * (n % 2), n * 300) for n in range(1, 13)]
        detail = check._skips(skips, "Gaps", "The picture stops").detail
        self.assertIn("12 times, 3.0 s in all. The 6 longest: 0.4 s at 0:10, 0.4 s at 0:30,", detail)
        self.assertEqual(check._skips([(n, 2, n) for n in range(90)], "Gaps", "").detail.count(" at "), check._SHOWN)

    def test_the_details(self):
        lens = check.Lens(100, 40, 4)
        skips = [(197.8, 1.74, 5934)] + [(300 + n, 0.1, 9000 + n) for n in range(30)]
        first = check.Measured(seconds=600, pictures=17900, rate=29.8, sound_seconds=602, sound_late=-0.02, loudest=-12.5, lenses=[lens, lens])
        second = dataclasses.replace(first, skips=skips, holes=[(3700.04, 0.5)], damaged=2, thinned_s=1)
        some = [check.Part("video.ts", first, False, 0), check.Part("video_2.ts", second, False, 60000)]
        text = check_details.text("Final", some)
        for expected in (
            "===== Final", "All 2 parts", "Skips in the picture: 31, 4.74 s in all", "--- video_2.ts", "Frame rate: 29.800",
            "Number: 31, of which 1 longer than 0.25 s", "Longest: 1.74 s", "Damaged places: 2", "besides those: about 30",
            "Starts 0.02 s before the picture", "Loudest: -12.5 dB", "Brightness: 100", "Longest time without any change: 4 s",
        ):
            self.assertIn(expected, text)
        self.assertRegex(text, r"3:17\.8 +1\.74 +36:37\.8\n")
        self.assertRegex(text, r"1:01:40\.0 +0\.50\n")
        self.assertEqual(text.count("  0.10  "), 30)  # every one
        # without all parts, nothing about stitching. And files with next to nothing in them
        alone = check_details.text("", [check.Part("video.ts", second, True, None)])
        self.assertNotIn("stitched", alone)
        self.assertNotIn("All 1", alone)
        self.assertIn("corrected its clock", alone)
        self.assertIn("no readable picture", check_details.text("", [check.Part("a", check.Measured(), False, 0)]))
        self.assertIn("Sound\n  None", check_details.text("", [check.Part("a", check.Measured(seconds=9, pictures=270), False, 0)]))

    def test_how_bad_skips_are(self):
        for skips, level in (
            ([], "ok"), ([(5, 0.1)], "ok"), ([(5, 0.3)], "look"), ([(n, 0.2) for n in range(6)], "look"),
            ([(5, 1.2)], "bad"), ([(n, 0.2) for n in range(30)], "bad"),
        ):
            self.assertEqual(check._skips(skips, "Gaps", "The picture stops").level, level, skips)

    def test_single_missing_pictures(self):
        def gaps(thinned, rate=30.0, first=False):
            found = check.Measured(seconds=5400, pictures=161000, rate=rate, thinned_s=thinned)
            return next(r for r in check.judge(found, first) if r.what == "Gaps")

        self.assertEqual((gaps(2).level, gaps(30, rate=25).level, gaps(30, first=True).level), ("ok", "ok", "ok"))
        self.assertEqual(gaps(30).level, "look")
        self.assertIn("900 single pictures", gaps(30).detail)
        # every 150th picture is missing
        found = check.measure(self.video(seconds=100, extra=["-bsf:v", "setts=ts=TS+floor(N/150)"]))
        self.assertEqual(found.skips, [])
        self.assertAlmostEqual(found.thinned_s, 19 / 30, delta=0.05)

    def test_holes_in_the_sound(self):
        hole = self.video(seconds=20, extra=["-c:a", "aac", "-ar", "48000", "-bsf:a", "setts=ts=TS+gte(N\\,469)*0.5/TB"])
        found = check.measure(hole)
        self.assertEqual((len(found.holes), found.skips), (1, []))
        self.assertAlmostEqual(found.holes[0][0], 10, delta=0.2)
        self.assertAlmostEqual(found.holes[0][1], 0.5, delta=0.02)
        self.assertEqual(self.judged(hole), {"Gaps in the sound": "look"})
        self.assertNotIn("Gaps in the sound", [r.what for r in check.judge(found, True)])
        # spread over 2 s, and the normal unsteadiness of up to 0.007 s
        step = 1024 / 48000
        times = [n * step + 0.007 * (n % 3 - 1) + 0.4 * min(1, max(0, n * step - 30) / 2) for n in range(3000)]
        (at, seconds), = check._holes(times)
        self.assertAlmostEqual(at, 30, delta=0.5)
        self.assertAlmostEqual(seconds, 0.4, delta=0.03)
        self.assertEqual(check._holes([n * step + 0.007 * (n % 3 - 1) for n in range(3000)]), [])

    def test_damage(self):
        file = self.video(seconds=10)
        content = bytearray(file.read_bytes())
        for part in (3, 5, 7):  # like bytes that never reached the drive
            at = len(content) * part // 10 // 188 * 188
            content[at : at + 188 * 40] = os.urandom(188 * 40)
        file.write_bytes(content)
        self.assertIn("Damage", self.judged(file))
        file.write_bytes(b"not a video")
        self.assertEqual(self.judged(file), {"Picture": "bad"})

    def test_a_whole_recording(self):
        for name in ("video.ts", "video_2.ts"):
            self.video(f"20261222_131124/{name}")
        self.write("20261222_131124/state.json", json.dumps({"video_files": ["video.ts", "video_2.ts", "video_3.ts"]}))
        game, said, picture = games.read_game(self.dir / "20261222_131124"), [], self.dir / "picture.jpg"
        some = check.recording(game, lambda part, text: said.append((part, text)), lambda: False, picture, True)
        self.assertEqual([(r.what, r.level) for r in some if r.level != results.OK], [("Files", "bad"), ("Parts", "look")])
        self.assertEqual([r.what for r in some[:3]], ["Files", "Parts", "Part 1: Length"])
        self.assertIn("Part 2: Sound", [r.what for r in some])
        self.assertGreater(picture.stat().st_size, 1000)
        self.assertEqual([part for part, _ in said], sorted(part for part, _ in said))
        with self.assertRaises(pi.Stopped):
            check.recording(game, lambda *a: None, lambda: True)

    def test_a_short_first_part_is_normal(self):
        for lengths, level in (({"1": 30, "2": 900}, "ok"), ({"1": 900, "2": 900}, "look"), ({"2": 900}, "look")):
            self.assertEqual([r.level for r in check._parts(["1", "2"], lengths)], [level])
        self.assertEqual(check._parts(["1", "2", "3"], {"1": 30, "2": 900, "3": 5})[0].level, "look")
        self.assertEqual(check._parts(["1"], {"1": 30}), [])

    def test_reports(self):
        some = [results.Result(results.OK, "Clock", "It's right"), results.Result(results.LOOK, "Größe", "°")]
        self.assertEqual(results.load(""), [])
        self.assertEqual(results.load(self.dir), [])
        results.new_stem(self.dir, "ready")
        results.save(self.dir, "20261222_100000_ready", "", some)
        results.save(self.dir, "20261223_100000_recording", "Final", some[:1])
        self.write("Tests/Results/20261224_100000_ready.json", "{broken")
        self.write("Tests/Results/20261222_100000_ready.jpg", b"x")
        new, old = results.load(self.dir)
        self.assertEqual((new.kind, new.title, new.level, new.picture), ("recording", "Final", "ok", None))
        self.assertEqual((old.kind, old.results, old.level), ("ready", some, "look"))
        self.assertTrue(old.picture.is_file())

    # -- ready for the game?

    GOOD = {
        "version": "abc", "date": "2026-12-23", "newer": False, "recorder": True, "recording": False, "by_itself": True,
        "labels": ["MAIN", "SPARE"], "microphone": True, "temperature": 50.0, "throttled": "0x0", "clock": 1000.0,
        "drives": [{"name": "MAIN", "writable": True, "hours": 10.0}, {"name": "SPARE", "writable": True, "hours": 9.0}],
    }

    def test_what_the_camera_says(self):
        def drives(*some):
            return {"drives": [{"name": name, "writable": writable, "hours": hours} for name, writable, hours in some]}

        for change, expected in (
            ({}, {}),
            ({"recorder": False}, {"Recorder": "bad"}),
            ({"by_itself": False}, {"Start at the field": "bad"}),
            ({"microphone": False}, {"Microphone": "look"}),
            ({"throttled": "0x50005"}, {"Power": "bad"}),
            ({"throttled": "0x50000"}, {"Power": "look"}),
            ({"throttled": None, "temperature": None, "newer": None}, {}),
            ({"temperature": 70.0}, {"Temperature": "look"}),
            ({"temperature": 78.0}, {"Temperature": "bad"}),
            ({"clock": 5000.0}, {"Clock": "look"}),
            ({"newer": True}, {"Software": "look"}),
            (drives(), {"Drives": "bad"}),
            (drives(("MAIN", True, 10)), {"Drive SPARE": "look"}),
            (drives(("SPARE", True, 10)), {"Drive MAIN": "look"}),
            (drives(("MAIN", False, 0), ("SPARE", True, 9)), {"Drive MAIN": "bad", "Backup drive": "look"}),
            ({"labels": ["MAIN"], **drives(("MAIN", True, 9))}, {"Backup drive": "look"}),
            ({"labels": ["MAIN"], **drives(("MAIN", True, 9), ("OTHER", True, 9))}, {}),
            (drives(("MAIN", True, 2), ("SPARE", True, 2)), {"Space": "look"}),
            (drives(("MAIN", True, 1), ("SPARE", True, 1)), {"Space": "bad"}),
        ):
            some = ready.judge({**self.GOOD, **change}, 1000.0)
            self.assertEqual({r.what: r.level for r in some if r.level != results.OK}, expected, change)

    def ready(self, camera, stopped=lambda: False):
        self.parts, places, make = [], [], tempfile.mkdtemp
        with mock.patch.object(tempfile, "mkdtemp", lambda **k: places.append(make(dir=self.dir)) or places[-1]):
            try:
                return {r.what: r.level for r in ready.ready(camera, lambda *a: None, stopped, self.dir / "picture.jpg", False, self.parts)}
            finally:
                self.assertFalse([place for place in places if os.path.exists(place)])  # the video isn't kept

    def test_the_test_recording(self):
        camera = mock.Mock()
        camera.ready.return_value = {**self.GOOD, "clock": time.time()}
        video = self.video(seconds=10).read_bytes()

        def record(folder, seconds, said, stopped):
            folder.mkdir()
            (folder / "video.ts").write_bytes(video)
            return "The test recording is saved on this computer."

        camera.record_here = record
        found = self.ready(camera)
        self.assertEqual(set(found.values()), {"ok"})
        self.assertIn("Picture on the right", found)
        self.assertIn("Pictures: 300", check_details.text("", self.parts))
        self.assertTrue((self.dir / "picture.jpg").is_file())
        with self.assertRaises(pi.Stopped):
            self.ready(camera, lambda: True)
        camera.record_here = mock.Mock(side_effect=pi.PiError("No picture from the lenses."))
        self.assertEqual(self.ready(camera)["Test recording"], "bad")
        camera.record_here.reset_mock()
        camera.ready.return_value["recorder"] = False
        self.assertEqual(self.ready(camera)["Recorder"], "bad")
        camera.ready.return_value["recording"] = True
        with self.assertRaisesRegex(pi.PiError, "is recording"):
            self.ready(camera)
        camera.record_here.assert_not_called()


class FakeCamera:
    """Goes through a rehearsal: each entry of answers is what list says next, None if it's off."""

    def __init__(self, answers, size=2000, recording=(False,), answer=None):
        self.answers, self.size, self.states, self.answer, self.did = list(answers), size, list(recording), answer, []

    def ready(self):
        return {**CheckTest.GOOD, "clock": time.time(), **(self.answer or {})}

    def recordings(self):
        now = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if now is None:
            raise pi.PiError("The camera wasn't found.")
        return [{"session": s, "size": self.size, "files": []} for s in now]

    def is_recording(self):
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    def __getattr__(self, name):  # switch_off, pause, resume
        return lambda: self.did.append(name)

    def copy(self, recording, storage, said, stopped, folder):
        self.did.append(f"copy {recording['session']}")
        said(recording["size"])
        folder.mkdir(parents=True)
        (folder / "video.ts").write_bytes(b"x" * recording["size"])
        games.write_state(folder, {"session_id": folder.name, "video_files": ["video.ts"]})
        return folder


class RehearsalTest(Folder):
    OLD, NEW = "20261222_100000", "20261222_100500"  # its clock stood still, so the new one looks old

    def rehearse(self, camera, stopped=lambda: False):
        self.said = []
        with mock.patch.multiple(
            rehearsal, _POLL_S=0, _SETTLE_S=0, _OFF_WAIT_S=1, _IDLE_WAIT_S=1, _LIST_WAIT_S=1
        ), mock.patch.object(check, "recording", return_value=[results.Result(results.OK, "Length", "2:00")]):
            some = rehearsal.rehearse(camera, self.dir, lambda part, text: self.said.append(text), stopped, self.dir / "p.jpg")
        return {r.what: r.level for r in some}

    def test_it_goes_well(self):
        # Before, one hiccup, off, back; then the drives need a moment.
        camera = FakeCamera([[self.OLD], None, [self.OLD], None, None, None, None, [], [], [self.OLD, self.NEW]], 100_000_000, [True, False])
        self.assertEqual(self.rehearse(camera), {"Recorded by itself": "ok", "Back on the network": "ok", "Length": "ok"})
        self.assertEqual(camera.did, ["switch_off", "pause", f"copy {self.NEW}", "resume"])
        self.assertIn(rehearsal.TO_DO, self.said)
        self.assertTrue(games.read_game(self.dir / "Tests" / self.NEW).is_test)

    def test_what_can_go_wrong(self):
        off = [[self.OLD], None, None, None]
        self.assertEqual(self.rehearse(FakeCamera([*off, [self.OLD]]))["Recorded by itself"], "bad")
        some = self.rehearse(FakeCamera([*off, [self.OLD, self.NEW, "20261222_101000"]], recording=[True]))
        self.assertEqual(some, {"Recorded by itself": "look", "Back on the network": "bad", "Rehearsal": "look", "Length": "ok"})
        with self.assertRaisesRegex(pi.PiError, "didn't switch off"):
            self.rehearse(FakeCamera([[self.OLD]]))

    def test_not_started_if_it_cannot_work(self):
        for answer, text in (({"recording": True}, "is recording"), ({"drives": []}, "no USB drive")):
            camera = FakeCamera([[]], answer=answer)
            with self.assertRaisesRegex(pi.PiError, text):
                self.rehearse(camera)
            self.assertEqual(camera.did, [])

    def test_stop_while_the_camera_is_off(self):
        camera = FakeCamera([[self.OLD], None])
        with mock.patch.object(rehearsal, "_wait", side_effect=[None, None, None, pi.Stopped]), self.assertRaises(pi.Stopped):
            rehearsal.rehearse(camera, self.dir, lambda *a: None, lambda: False, self.dir / "p.jpg")
        self.assertEqual(camera.did, ["switch_off"])


class EnduranceTest(unittest.TestCase):
    """A camera whose clock runs 15 s per question; the app's own clock follows it."""

    def setUp(self):
        self.now, self.polls, self.did, self.shown = 0.0, 0, [], []
        self.change = lambda n, answer: answer  # what's different at the nth question
        self.hours = 10.0
        for patch in (
            mock.patch.object(endurance.time, "monotonic", lambda: self.now),
            mock.patch.object(endurance.time, "sleep", self.sleep),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def sleep(self, seconds):
        self.now += seconds

    def ready(self):
        drives = [{"name": "MAIN", "writable": True, "hours": self.hours}, {"name": "SPARE", "writable": True, "hours": 0.0}]
        return {**CheckTest.GOOD, "clock": time.time(), "drives": drives}

    def measure(self):
        self.polls += 1
        seconds = self.now + 4
        progress = {"file": "20261223_220000/video.ts", "frames": int(seconds * 30 + 12), "seconds": seconds, "waiting": 0.1, "waited": 0.4}
        answer = {
            "wanted": True, "recording": True, "problem": None, "progress": progress, "temperature": 60.0,
            "camera_temperature": 65.0, "throttled": "0x0",
        }
        answer = self.change(self.polls, answer)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def start_recording(self):
        self.did.append("start")

    def stop_recording(self):
        self.did.append("stop")

    def run_it(self, minutes=20, stopped=lambda: False):
        self.samples, self.said = [], []
        some = endurance.run(
            self, minutes, self.samples, lambda part, text: self.said.append((part, text)), stopped,
            lambda: self.shown.append(len(self.samples)),
        )
        self.assertEqual(self.did, ["start", "stop"])
        self.found = {r.what: r.detail for r in some}
        return {r.what: r.level for r in some if r.level != results.OK}

    def test_a_good_one(self):
        self.assertEqual(self.run_it(), {})
        self.assertEqual(len(self.samples), 80)
        self.assertEqual(self.shown, list(range(1, 81)))
        self.assertEqual([s["rate"] for s in self.samples[:2]], [None, None])  # the first pictures come in a bunch
        self.assertTrue(all(abs(s["rate"] - 30) < 0.1 for s in self.samples[2:]))
        self.assertEqual(self.found["Length"], "20:00, as planned")
        self.assertIn("20261223_220000", self.found["Recording"])
        self.assertEqual([part for part, _ in self.said[2:-1]], sorted(part for part, _ in self.said[2:-1]))

    def test_what_can_go_wrong(self):
        def at(first, last=10**6, progress=(), **changes):
            def change(n, answer):
                if not first <= n <= last:
                    return answer
                return {**answer, **changes, "progress": {**answer["progress"], **dict(progress)}}
            return change

        for change, expected in (
            (at(40, temperature=77.0), {"Processor": "look"}),
            (at(40, temperature=81.0), {"Processor": "bad"}),
            (at(40, camera_temperature=80.0), {}),  # not a reliable value, so no warning
            (at(1, camera_temperature=None, temperature=None, throttled=None), {}),
            (at(10, 20, throttled="0x10001"), {"Power": "bad"}),
            (at(1, throttled="0x50000"), {"Power": "look"}),
            (at(30, progress={"waited": 20.0}), {"Drive": "look"}),
            (at(30, progress={"waited": 60.0}), {"Drive": "bad"}),
            (at(30, progress={"file": "20261223_220000/video_2.ts"}), {"Interruptions": "bad"}),
            (at(30, 33, recording=False, problem="too_hot"), {"Interruptions": "bad"}),
            (at(30, wanted=False, recording=False), {"Length": "bad"}),
        ):
            self.now, self.polls, self.did, self.change = 0.0, 0, [], change
            self.assertEqual(self.run_it(), expected)

    def test_a_pause_of_the_drive_is_shown_where_it_happened(self):
        def change(n, answer):
            answer["progress"]["waited"] = 0.4 if n < 30 else 7.0
            return answer

        self.change = change
        self.run_it()
        self.assertEqual([n for n, s in enumerate(self.samples, 1) if s["waiting"] > 1], [30])
        self.assertIn("7.0 s behind, after 7 min", self.found["Drive"])

    def test_slow_pictures(self):
        def change(n, answer):
            if n >= 40:
                answer["progress"]["frames"] -= 100
            return answer

        self.change = change
        self.assertEqual(self.run_it(), {"Frame rate": "look"})

    def test_a_camera_that_does_not_answer(self):
        self.change = lambda n, answer: pi.PiError("timed out") if 20 <= n < 40 else answer
        self.assertEqual(self.run_it(), {"Connection": "look"})
        self.assertEqual(len(self.samples), 60)
        self.now, self.polls, self.did = 0.0, 0, []
        self.change = lambda n, answer: pi.PiError("timed out") if n >= 20 else answer
        self.assertEqual(self.run_it(), {"Length": "bad", "Connection": "look"})

    def test_stopping_it_still_gives_a_report(self):
        self.assertEqual(self.run_it(stopped=lambda: self.now > 300), {"Length": "look"})
        self.assertIn("5:0", self.found["Length"])

    def test_not_started_if_it_cannot_work(self):
        self.hours = 2.6
        with self.assertRaisesRegex(pi.PiError, "only room for 156 minutes"):
            self.run_it(180)
        self.assertEqual(self.did, [])

    def test_a_mistake_in_the_app_does_not_leave_it_recording(self):
        self.change = lambda n, answer: ValueError("oops")
        with self.assertRaises(ValueError):
            self.run_it()
        self.assertEqual(self.did, ["start", "stop"])

    def test_scales(self):
        self.assertEqual(scale([50, 60], (40, 85)), (40, 100, 20))
        self.assertEqual(scale([], (0, 10)), (0, 10, 5))
        for values in ([0.0, 63.5], [12.3, 30.1], [1e5]):
            low, high, step = scale(values, (0, 10))
            self.assertTrue(low <= min(values) and high >= max(values) and 2 <= round((high - low) / step) <= 6, (low, high, step))


class DrivesTest(Folder):
    """A camera with two drives and a clock of its own. events: {seconds: what happens then}."""

    SESSION = "20261223_230000"
    REAL_BEFORE_S = drives._BEFORE_S

    def setUp(self):
        super().setUp()
        self.now, self.did, self.said, self.events = 0.0, [], [], {}
        self.inside, self.device, self.on = ["MAIN", "SPARE"], {"MAIN": "sda1", "SPARE": "sdb1"}, ""
        self.files, self.began, self.takes_over, self.answers = {}, 0.0, 8, True
        self.lengths = {}  # of the copies, by file
        self.broken = []
        for patch in (
            mock.patch.object(drives, "_BEFORE_S", 30),
            mock.patch.object(drives.time, "monotonic", lambda: self.now),
            mock.patch.object(drives.rehearsal, "_wait", self.wait),
            mock.patch.object(drives.rehearsal, "copy_to_tests", self.copy_to_tests),
            mock.patch.object(check, "measure", lambda copy, stopped: self.lengths.get(copy.name, self.good(30))),
            mock.patch.object(check, "save_picture", lambda video, at, picture, flip: self.did.append(f"picture {video.name}")),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def good(self, seconds, **changes):
        lens = check.Lens(100, 40, 0)
        return check.Measured(**{**dict(
            seconds=seconds, pictures=int(seconds * 30), rate=30.0, sound_seconds=seconds + 3, loudest=-20,
            lenses=[lens, lens],
        ), **changes})

    def wait(self, seconds, stopped):
        self.now += seconds
        for at in sorted(at for at in self.events if at <= self.now):
            self.events.pop(at)()
        if stopped():
            raise pi.Stopped

    def new_file(self, drive):
        name = f"video_{len(self.files) + 1}.ts" if self.files else "video.ts"
        self.files[name], self.on, self.began = drive, drive, self.now

    def out(self, drive):
        self.inside.remove(drive)
        if drive == self.on:
            self.on = ""
            if self.takes_over is not None:
                self.events[self.now + self.takes_over] = lambda: self.new_file(self.inside[0])

    def back(self, drive, device="sdc1"):
        self.inside.append(drive)
        self.device[drive] = device

    # What the app asks the camera.
    def ready(self):
        some = [{"name": n, "device": self.device[n], "writable": n not in self.broken, "hours": 9.0} for n in self.inside]
        return {**CheckTest.GOOD, "clock": time.time(), "drives": some}

    def start_recording(self):
        self.did.append("start")
        self.new_file("MAIN")

    def stop_recording(self):
        self.did.append("stop")
        self.on = ""

    def measure(self):
        if not self.answers:
            raise pi.PiError("The camera wasn't found.")
        name = list(self.files)[-1]
        seconds = (self.now - self.began) // 5 * 5  # it reports every 5 seconds
        return {"recording": bool(self.on), "progress": {"file": f"{self.SESSION}/{name}", "seconds": seconds} if self.on else None}

    def drive_names(self):
        return list(self.inside)

    def recordings(self):
        files = [{"name": n, "size": 9, "drive": self.device[d]} for n, d in self.files.items() if d in self.inside]
        return [{"session": self.SESSION, "size": 9, "files": files}] if files else []

    def __getattr__(self, name):
        if name in ("pause", "resume"):
            return lambda: self.did.append(name)
        raise AttributeError(name)

    def copy_to_tests(self, camera, recording, storage, say, stopped):
        folder = storage / "Tests" / recording["session"]
        folder.mkdir(parents=True)
        for file in recording["files"]:
            (folder / file["name"]).write_bytes(b"x")
        return folder

    def pull(self, stopped=lambda: False):
        self.parts = []
        some = drives.pull(self, self.dir, lambda part, text: self.said.append(text), stopped, self.dir / "p.jpg", False, self.parts)
        self.details = {r.what: r.detail for r in some}
        return {r.what: r.level for r in some}

    GOOD = {"Took over": "ok", "Missing": "ok", "Before pulling": "ok", "After pulling": "ok", "Drive MAIN": "ok"}

    def test_the_backup_takes_over(self):
        self.events = {50: lambda: self.out("MAIN"), 130: lambda: self.back("MAIN")}
        self.lengths = {"video.ts": self.good(48, damaged=1)}  # 2 of its 50 seconds got lost
        self.assertEqual(self.pull(), self.GOOD)
        self.assertEqual([part.name.split(" on ")[1] for part in self.parts], ["MAIN", "SPARE"])
        self.assertEqual(self.did, ["start", "stop", "pause", "resume", "picture video_2.ts"])
        self.assertRegex(self.details["Missing"], r"About (9|10|11|12) s")
        order = [next(n for n, text in enumerate(self.said) if start in text) for start in
                 ("Leave both drives in", "Now pull out the drive MAIN", "It goes on with SPARE", "Now plug MAIN back in")]
        self.assertEqual(order, sorted(order))

    def test_enough_is_stored_before_the_drive_is_pulled_out(self):
        asked = []

        def say(part, text):
            if text.startswith("Now pull out") and not asked:
                asked.append(self.now - self.began)
                self.events = {self.now + 4: lambda: self.out("MAIN"), self.now + 80: lambda: self.back("MAIN")}

        self.lengths = {"video.ts": self.good(60)}
        with mock.patch.object(drives, "_BEFORE_S", self.REAL_BEFORE_S):
            some = drives.pull(self, self.dir, say, lambda: False, self.dir / "p.jpg")
        self.assertTrue(90 <= asked[0] < 100)
        self.assertEqual({r.what: r.level for r in some}, self.GOOD)  # though more than 40 s are missing
        self.assertRegex(next(r.detail for r in some if r.what == "Missing"), "About 4[0-9] s.* is normal")

    def test_the_wrong_drive_and_a_corrected_clock(self):
        self.events = {
            40: lambda: self.new_file("MAIN"), 50: lambda: self.out("SPARE"), 70: lambda: self.back("SPARE"),
            90: lambda: self.out("MAIN"), 170: lambda: self.back("MAIN", "sdd1"),
        }
        self.lengths = {"video_2.ts": self.good(50)}
        self.assertEqual(self.pull(), self.GOOD)
        self.assertEqual([part.name.split(" on ")[1] for part in self.parts], ["MAIN", "SPARE"])
        self.assertIn("That was SPARE", " ".join(self.said))
        self.assertRegex(self.details["Missing"], r"About (6|7|8|9|10) s")

    def test_what_can_go_wrong(self):
        self.takes_over = None
        self.events = {50: lambda: self.out("MAIN"), 200: lambda: self.back("MAIN")}
        self.assertEqual(self.pull(), {"Took over": "bad", "Before pulling": "ok", "Drive MAIN": "ok"})

    def test_a_drive_that_does_not_come_back(self):
        self.takes_over = 70
        self.events = {50: lambda: self.out("MAIN")}
        self.lengths = {"video_2.ts": self.good(30, rate=20.0)}
        self.assertEqual(self.pull(), {
            "Took over": "ok", "Before pulling": "look", "After pulling: Frame rate": "bad", "Drive MAIN": "look",
        })

    def test_a_drive_that_is_back_but_does_not_work(self):
        self.events = {50: lambda: self.out("MAIN"), 130: lambda: (self.back("MAIN"), self.broken.append("MAIN"))}
        self.lengths = {"video.ts": self.good(48)}
        self.assertEqual(self.pull(), {**self.GOOD, "Drive MAIN": "bad"})
        self.assertIn("can't use it", self.details["Drive MAIN"])
        self.assertIn("MAIN is plugged in again", self.said[-3] + self.said[-4])
        self.assertLess(self.now, 130 + 2 * drives._USABLE_WAIT_S)

    def test_nothing_readable_and_a_long_gap(self):
        self.takes_over = 70
        self.events = {50: lambda: self.out("MAIN"), 190: lambda: self.back("MAIN")}
        self.lengths = {"video.ts": self.good(45)}
        self.assertEqual(self.pull()["Missing"], "look")
        shutil.rmtree(self.dir / "Tests")
        self.files, self.now = {}, 0.0
        self.events = {50: lambda: self.out("MAIN"), 190: lambda: self.back("MAIN")}
        self.lengths = {"video.ts": check.Measured()}
        some = self.pull()
        self.assertEqual((some["Before pulling"], "Missing" in some), ("bad", False))

    def test_nobody_pulls_it_or_stop(self):
        with self.assertRaisesRegex(pi.PiError, "wasn't pulled out"):
            self.pull()
        self.assertEqual(self.did, ["start", "stop"])
        self.files, self.now = {}, 0.0
        self.events = {50: lambda: self.out("MAIN")}
        with self.assertRaisesRegex(pi.PiError, "Stopped. Is the drive MAIN still out"):
            self.pull(lambda: "MAIN" not in self.inside)
        self.back("MAIN")
        self.files, self.now, self.events = {}, 0.0, {50: lambda: self.out("MAIN")}
        with self.assertRaisesRegex(pi.PiError, "MAIN still out"):  # while waiting for it to be plugged in again
            self.pull(lambda: "plug MAIN back in" in self.said[-1])
        self.assertEqual(self.did, ["start", "stop"] * 3)

    def test_the_connection_drops_for_a_moment(self):
        self.events = {
            10: lambda: setattr(self, "answers", False), 25: lambda: setattr(self, "answers", True),
            60: lambda: self.out("MAIN"), 140: lambda: self.back("MAIN"),
        }
        self.lengths = {"video.ts": self.good(59)}
        self.assertEqual(self.pull(), self.GOOD)
        self.assertEqual([part.name.split(" on ")[1] for part in self.parts], ["MAIN", "SPARE"])

    def test_not_started_without_two_drives(self):
        self.inside = ["MAIN"]
        with self.assertRaisesRegex(pi.PiError, "exactly two drives"):
            self.pull()
        self.assertEqual(self.did, [])

    def test_speed(self):
        measured = {"top_speed_mb_per_s": 31.4, "needed_mb_per_s": 1.57, "most_behind_s": 0.1, "pauses": []}
        answers = {"sda1": measured, "sdb1": {"error": "It's full, so its speed can't be measured"}}
        self.speed = lambda device: answers[device]
        some = drives.speed(self, lambda part, text: self.assertLessEqual(part, 1), lambda: False)
        self.assertEqual([(r.level, r.what) for r in some], [("ok", "Drive MAIN"), ("bad", "Drive SPARE")])
        self.assertEqual(some[0].detail, "31 MB per second, 20 times what the video needs. It never paused.")
        for change, level in (
            ({"top_speed_mb_per_s": 4.0}, "look"), ({"top_speed_mb_per_s": 1.6}, "bad"),
            ({"most_behind_s": 20.0, "pauses": [[3.0, 1.5], [9.0, 20.0]]}, "look"), ({"most_behind_s": 50.0}, "bad"),
        ):
            self.assertEqual(drives.judge_speed("x", {**measured, **change}).level, level)
        with self.assertRaises(pi.Stopped):
            drives.speed(self, lambda *a: None, lambda: True)

        def lost(device):
            raise pi.PiError("The connection to the camera broke off.")

        self.speed = lost
        with self.assertRaisesRegex(pi.PiError, "broke off"):
            drives.speed(self, lambda *a: None, lambda: False)


class FindTest(unittest.TestCase):
    def search(self, macs, cameras=(), key=True):
        """What's found if SSH answers at every address in macs."""
        with mock.patch.multiple(
            find, own_networks=lambda: [find.around("192.168.1.5", 24)], answers_ssh=lambda ip: ip in macs,
            known_macs=lambda: macs, working_name=lambda ip: {"192.168.1.24": "soccer.local"}.get(ip, ip),
        ), mock.patch.object(pi, "KEY", mock.Mock(is_file=lambda: key)), mock.patch.object(
            pi.Pi, "is_camera", lambda self: self.target.split("@")[1] in cameras
        ):
            return find.find_cameras("pi", lambda part: None, lambda: False)

    def test_the_most_certain_wins(self):
        macs = {"192.168.1.9": "aa:bb:cc:00:00:01", "192.168.1.100": "dc:a6:32:00:00:01", "192.168.1.24": "b8:27:eb:00:00:01"}
        self.assertEqual([f.title for f in self.search(macs, ["192.168.1.24"])], ["soccer.local (the camera, 192.168.1.24)"])
        for key in (True, False):  # not set up yet
            found = [f.title for f in self.search(macs, key=key)]
            self.assertEqual(found, ["soccer.local (Raspberry Pi, 192.168.1.24)", "192.168.1.100 (Raspberry Pi)"])
        self.assertEqual([f.title for f in self.search({"192.168.1.9": "aa:bb:cc:00:00:01"})], ["192.168.1.9 (unknown device)"])
        self.assertEqual(self.search({}), [])

    def test_what_counts_as_ssh(self):
        real = socket.create_connection
        for greeting, expected in ((b"SSH-2.0-OpenSSH_9.2p1 Debian-2\r\n", True), (b"HTTP/1.1 400\r\n", False), (b"", False)):
            with socket.create_server(("127.0.0.1", 0)) as server:
                def serve():
                    connection, _ = server.accept()
                    with connection:
                        connection.sendall(greeting)

                threading.Thread(target=serve, daemon=True).start()
                port = server.getsockname()[1]
                with mock.patch.object(find.socket, "create_connection", lambda a, timeout: real((a[0], port), timeout)):
                    self.assertEqual(find.answers_ssh("127.0.0.1"), expected)

    def test_only_home_networks_are_searched(self):
        self.assertEqual(str(find.around("192.168.1.5", 24)), "192.168.1.0/24")
        self.assertEqual(str(find.around("10.1.2.3", 8)), "10.1.2.0/24")  # never millions of addresses
        for address, prefix in (("8.8.8.8", 24), ("127.0.0.1", 8), ("169.254.1.1", 16), ("fe80::1", 64), ("10.0.0.1", 32)):
            self.assertIsNone(find.around(address, prefix), address)

    def test_hardware_addresses_on_every_system(self):
        for line in (
            "  192.168.1.24          b8-27-eb-01-02-03     dynamic",
            "? (192.168.1.24) at b8:27:eb:1:2:3 on en0 ifscope [ethernet]",
            "192.168.1.24     0x1         0x2         b8:27:eb:01:02:03     *        eth0",
        ):
            self.assertEqual(find.read_macs(line), {"192.168.1.24": "b8:27:eb:01:02:03"})

    def test_looking_leaves_no_trace(self):
        with mock.patch.object(pi.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=b'{"recordings": []}')) as run:
            self.assertTrue(pi.Pi("a", "pi").is_camera())
        self.assertIn(f"UserKnownHostsFile={os.devnull}", run.call_args[0][0])
        self.assertNotIn("StrictHostKeyChecking=accept-new", run.call_args[0][0])


class SetupTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows opens the terminal through Python")
    def test_terminal_window(self):
        said = """it's "$HOME" \\ ok"""
        with mock.patch.object(pi.subprocess, "Popen") as started:
            pi._console("print('before')", [sys.executable, "-c", "import sys; print(sys.argv[1]); sys.exit(3)", said], "print('code', code)")
        command = started.call_args[0][0]
        self.assertEqual(started.call_args[1], {"creationflags": subprocess.CREATE_NEW_CONSOLE})
        shown = subprocess.run(command, capture_output=True, text=True, timeout=30).stdout
        self.assertEqual(sorted(shown.splitlines()), sorted(["before", said, "code 3"]))
        for opens in (pi.open_terminal, pi.open_setup):
            with mock.patch.object(pi.subprocess, "Popen") as started, mock.patch.object(pi, "make_key", return_value="ssh-ed25519 AAAA x"):
                self.assertTrue(opens(pi.Pi("camera.local", "pi")))
            code = started.call_args[0][0][2]
            compile(code, "terminal", "exec")
            self.assertIn("pi@camera.local", code)

    def test_the_key_can_only_run_the_copy_tool(self):
        line = pi.authorized_line("ssh-ed25519 AAAA SoccerVideoApp")
        self.assertTrue(line.startswith('restrict,command="sudo -n /opt/stereorec/'))
        self.assertIn('copy_videos.py --ssh \\"$SSH_ORIGINAL_COMMAND\\"" ssh-ed25519 AAAA', line)


class WindowTest(Folder):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(Settings, "save")
        patch.start()
        self.addCleanup(patch.stop)

    def wait(self, window):
        end = time.monotonic() + 20
        while window.job is not None:
            self.qt.processEvents()
            time.sleep(0.01)
            self.assertLess(time.monotonic(), end)

    def test_choosing_metrics_changes_the_table(self):
        game = self.game()
        self.write(f"{game.session}/metrics/final.txt", RESULT)
        window = Window(Settings(storage=str(self.dir)))
        window.table.selectRow(0)
        self.assertEqual(window.results.columnCount(), 7)
        window.metrics["speed"].setChecked(False)
        self.assertEqual(window.results.columnCount(), 5)
        self.assertTrue(window.start_button.isEnabled())

    def test_stitching_options_and_their_places(self):
        window = Window(Settings(storage=str(self.dir)))
        usual, advanced = (window.option_tabs.widget(n) for n in (0, 1))
        self.assertEqual(window.option_tabs.tabText(1), "Advanced options")
        self.assertTrue(advanced.isAncestorOf(window.even_join) and window.even_join.isChecked())
        self.assertTrue(advanced.isAncestorOf(window.odd_outline) and window.odd_outline.isChecked())
        with mock.patch.object(Settings, "save"):
            for ticked in (False, True):  # ticked: the odd outline, and not the rectangle
                window.odd_outline.setChecked(ticked)
                window.remember()
                self.assertEqual(window.settings.rectangle, not ticked)
                self.assertEqual(Window(window.settings).odd_outline.isChecked(), ticked)
        self.assertEqual(window.even_join.text(), "Clean up the seam")
        self.assertEqual(window.odd_outline.text(), "Remove Edge Distortion (Odd Video Outline)")
        for tab in (usual, advanced):
            self.assertFalse(tab.isAncestorOf(window.start_button))  # always there

    def test_closing_saves_the_options(self):
        mock.patch.stopall()
        file = self.dir / "settings" / "settings.json"
        with mock.patch.object(settings_module, "settings_file", return_value=file):
            window = Window(Settings.start())
            window.odd_outline.setChecked(False)
            window.even_join.setChecked(False)
            window.stitch.setChecked(False)
            window.team.setCurrentText("dark")
            window.close()
            again = Window(Settings.start())
            self.assertFalse(again.odd_outline.isChecked() or again.even_join.isChecked() or again.stitch.isChecked())
            self.assertEqual(again.team.currentText(), "dark")
            with mock.patch("soccervideo.window.QDesktopServices.openUrl", return_value=True) as opened:
                again.options_button.click()
            self.assertEqual(Path(opened.call_args[0][0].toLocalFile()), file.with_name("options.json"))

    def test_calibrating_by_hand(self):
        game = self.game(videos=["video.ts", "video_2.ts"])
        window = Window(Settings(storage=str(self.dir)))
        window.table.selectRow(0)
        told, answers = [], [QDialog.Rejected, QDialog.Accepted]

        def fill_in(dialog):
            moment = dialog.findChild(QLineEdit)
            if moment is None:  # Does this fit?
                return answers.pop(0)
            ok = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
            self.assertTrue(any("of 2 (min:sec)" in label.text() for label in dialog.findChildren(QLabel)))
            for wrong in ("2280", "1:75", ""):
                moment.setText(wrong)
                ok.click()
                self.assertEqual(dialog.result(), QDialog.Rejected)  # still open
            moment.setText("38:00")
            ok.click()
            return dialog.result()

        def made(game, seconds, rectangle):
            self.assertEqual((seconds, rectangle), (2280, False))
            steps.trial(game).write_text("mine")
            return []

        with mock.patch.object(steps, "check_tools"), mock.patch.object(steps, "calibrate_by_hand", side_effect=made), \
                mock.patch.object(QMessageBox, "information", side_effect=lambda *a: told.append(a[2])), \
                mock.patch.object(QDialog, "exec", fill_in):
            for used in (False, True):
                self.menu(window)["Calibrate by hand..."].trigger()
                self.wait(window)
                self.assertFalse(steps.trial(game).exists())
                self.assertEqual(steps.next_calibration(game).is_file(), used)
        self.assertEqual((len(told), answers), (6, []))
        self.assertIn("choose Stitch to use it", window.said.text())

    def test_a_game_that_cannot_be_calibrated(self):
        first, second = self.game("20261219_100000"), self.game("20261222_131124")
        window = Window(Settings(storage=str(self.dir), steps=["stitch"]))
        window.table.selectAll()
        fails = steps.Step("Calibrating", [sys.executable, "-c", "import sys; sys.exit('too dark')"], self.dir)
        with mock.patch.object(steps, "check_tools"), mock.patch.object(steps, "calibrate", return_value=fails) as tried, \
                mock.patch.object(steps, "stitch") as stitch:
            window.process()
            self.assertFalse(window.start_button.isEnabled())
            self.wait(window)
        self.assertEqual(tried.call_count, 2)  # the other game had its chance too
        stitch.assert_not_called()
        self.assertIn("too dark", window.said.text())
        self.assertIn("Calibrate by hand", window.said.text())
        self.assertTrue(window.start_button.isEnabled())

    def test_stitching_checks_the_recording(self):
        good, bad = results.Result(results.OK, "Gaps", "None"), results.Result(results.BAD, "Gaps", "27 times")
        for number, (outcome, text, saved) in enumerate((
            ([good], "done. The recording is fine.", 1), ([good, bad], "done. The check found problems", 1),
            (OSError("Disk full"), "done. Checking the recording didn't work: Disk full", 0),
            (pi.Stopped(), "is stitched, but its recording isn't checked", 0),
        )):
            storage = self.dir / str(number)
            game = self.game(f"{number}/20261222_131124", session_id="20261222_131124")
            window = Window(Settings(storage=str(storage)))
            window.table.selectRow(0)
            for metric in window.metrics.values():
                metric.setChecked(False)

            def recording(checked, said, stopped, picture, flip, parts):
                self.assertTrue(game.stitched.is_file())  # not before
                if isinstance(outcome, Exception):
                    raise outcome
                parts.append(check.Part("video.ts", check.Measured(seconds=100, pictures=3000, rate=30), False, 0))
                return outcome

            made = steps.Step("Stitching", [sys.executable, "-c", f"open({str(game.stitched)!r}, 'w').close()"], self.dir)
            calibrated = steps.Step("Calibrating", [sys.executable, "-c", f"open({str(steps.next_calibration(game))!r}, 'w').write('new')"], self.dir)
            with mock.patch.object(steps, "check_tools"), mock.patch.object(steps, "calibrate", return_value=calibrated), \
                    mock.patch.object(steps, "shape", side_effect=lambda file, rectangle: steps.Step("Calibrating", [sys.executable, "-c", ""], self.dir)) as shaped, \
                    mock.patch.object(steps, "stitch", return_value=made), mock.patch.object(check, "recording", side_effect=recording) as ran:
                window.odd_outline.setChecked(not saved)
                for again in (False, True):  # the second time it's stitched already
                    window.process()
                    self.wait(window)
                    if not again:
                        self.assertIn(text, window.said.text())
                shaped.assert_called_once_with(steps.next_calibration(game), saved)
                self.assertEqual(ran.call_count, 1)
            self.assertTrue(game.stitched.is_file())
            self.assertTrue((game.folder / "calibration.json").is_file())  # for marking the field later
            self.assertEqual(["Pictures: 3000" in report.text for report in results.load(storage)], [True] * saved)

    def test_steps_run_report_fail_and_stop(self):
        def step(code):
            return steps.Step("Trying", [sys.executable, "-c", code], self.dir)

        window = Window(Settings(storage=str(self.dir)))
        window.begin(lambda job: job.do(step("print('[process] 5/10 frames done')")))
        self.wait(window)
        self.assertEqual(window.said.text(), "Done")
        window.begin(lambda job: job.do(step("import sys; print('no such camera'); sys.exit(3)")))
        self.wait(window)
        self.assertIn("no such camera", window.said.text())
        # A video that isn't complete never gets its real name.
        half, whole = self.dir / "half.mp4", self.dir / "whole.mp4"
        for code, complete in ((1, False), (0, True)):
            made = step(f"import sys; open({str(half)!r}, 'w').close(); sys.exit({code})")
            made.made = (half, whole)
            window.begin(lambda job: job.do(made))
            self.wait(window)
            self.assertEqual(whole.exists(), complete)
        # Stopping also ends what the step started itself.
        child = "import time, pathlib; time.sleep(3); pathlib.Path('still_there').touch()"
        window.begin(lambda job: job.do(step(f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])")))
        time.sleep(1)
        window.stop()
        self.wait(window)
        self.assertIn("Stopped", window.said.text())
        time.sleep(3)
        self.assertFalse((self.dir / "still_there").exists())

    def colors_dialog(self, **answer):
        colors = {
            "BOOTING": [0, 0, 255], "IDLE": [0, 255, 0], "RECORDING": [255, 0, 0], "RECORDING_BACKUP": [255, 0, 1],
            "RECOVERING": [255, 255, 0], "ERROR": [255, 0, 255], "UPDATING": [0, 60, 60], "TEMP_WARNING": [60, 40, 0], "TEMP_DANGER": [60, 40, 0],
        }
        self.camera = mock.Mock(**{f"{name}.return_value": None for name in ("show_color", "end_show_color", "set_colors")})
        dialog = ColorsDialog(self.camera, {"enabled": True, "leds": 3, "colors": colors, **answer})
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        return dialog

    def until(self, true):
        end = time.monotonic() + 10
        while not true():
            self.qt.processEvents()
            time.sleep(0.01)
            self.assertLess(time.monotonic(), end)

    def test_choosing_led_colors(self):
        dialog, camera = self.colors_dialog(), self.camera
        self.assertFalse(dialog.save_button.isEnabled() or dialog.undo_button.isEnabled())
        dialog.list.setCurrentRow(3)
        self.assertIn("a lot like: Recording.", dialog.alike.text())
        self.until(lambda: camera.show_color.call_count)
        self.wait(dialog)
        camera.show_color.assert_called_once_with("RECORDING_BACKUP", (255, 0, 1))  # not the first row too
        for blue in (100, 150, 200):  # dragging
            dialog.picker.setCurrentColor(QColor(255, 80, blue))
        self.assertEqual(dialog.alike.text().strip(), "")
        self.until(lambda: camera.show_color.call_count == 2)
        self.wait(dialog)
        self.assertEqual(camera.show_color.call_args[0], ("RECORDING_BACKUP", (255, 80, 200)))
        dialog._show_again()
        self.wait(dialog)
        self.assertEqual(camera.show_color.call_count, 3)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No) as question:
            dialog.reject()
        question.assert_called_once()
        self.assertTrue(dialog.isVisible())
        camera.set_colors.side_effect = pi.PiError("The camera is recording.")
        dialog.save_button.click()
        self.assertFalse(dialog.picker.isEnabled())
        self.wait(dialog)
        self.assertIn("is recording", dialog.said.text())
        self.assertTrue(dialog.save_button.isEnabled())
        camera.set_colors.side_effect = None
        dialog.save_button.click()
        self.wait(dialog)
        camera.set_colors.assert_called_with({"RECORDING_BACKUP": (255, 80, 200)})
        self.assertIn("Saved", dialog.said.text())
        self.assertFalse(dialog.save_button.isEnabled())
        dialog.undo_button.click()  # back to how it was, also after saving
        self.assertEqual(dialog.colors["RECORDING_BACKUP"], (255, 0, 1))
        self.assertTrue(dialog.save_button.isEnabled())
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            dialog.reject()
        self.until(lambda: not dialog.isVisible())
        self.assertTrue(dialog.job is None)

    def test_closing_the_led_colors_ends_the_one_shown(self):
        dialog, camera = self.colors_dialog(), self.camera
        hold = threading.Event()
        camera.show_color.side_effect = lambda *args: hold.wait(10) and None
        self.until(lambda: camera.show_color.call_count)
        dialog.reject()  # while the camera is still busy with it
        camera.end_show_color.assert_not_called()
        hold.set()
        self.until(lambda: not dialog.isVisible())
        camera.end_show_color.assert_called_once()

    def test_led_colors_that_cannot_be_shown(self):
        dialog, camera = self.colors_dialog(), self.camera
        camera.show_color.side_effect = pi.PiError("The recorder doesn't answer")
        self.until(lambda: "doesn't answer" in dialog.said.text())
        dialog._show_again()
        self.assertIsNone(dialog.job)  # not again and again
        dialog.reject()
        self.assertFalse(dialog.isVisible())
        dialog = self.colors_dialog(enabled=False, leds=1)
        self.assertEqual(dialog.list.count(), 8)
        dialog.picker.setCurrentColor(QColor(1, 2, 3))
        dialog._settle.timeout.emit()
        self.camera.show_color.assert_not_called()
        dialog.save_button.click()
        self.wait(dialog)
        self.camera.set_colors.assert_called_once_with({"BOOTING": (1, 2, 3)})
        self.assertFalse(dialog.live.isEnabled())

    def test_keys_in_the_color_picker(self):
        dialog = self.colors_dialog()
        for key in (Qt.Key_Return, Qt.Key_Enter):
            QTest.keyClick(dialog.picker, key)
            self.assertTrue(dialog.isVisible() and dialog.picker.isVisible())
        QTest.keyClick(dialog.picker, Qt.Key_Escape)
        self.assertTrue(dialog.picker.isVisibleTo(dialog))
        self.until(lambda: not dialog.isVisible())

    def test_colors_that_look_alike(self):
        self.assertAlmostEqual(difference((60, 0, 0), (255, 0, 0)), 0)  # only darker
        self.assertLess(difference((255, 0, 0), (255, 0, 1)), 1)
        self.assertGreater(difference((255, 0, 0), (255, 60, 0)), 10)
        self.assertGreater(difference((0, 0, 0), (255, 255, 255)), 50)

    def test_led_colors_from_the_camera_window(self):
        dialog = CameraDialog("soccer.local", "pi")
        with mock.patch.object(pi.Pi, "colors", return_value={"enabled": True, "leds": 0, "colors": {}}), mock.patch(
            "soccervideo.camera_dialog.ColorsDialog"
        ) as window:
            dialog.choose_colors()
            self.wait(dialog)
        window.return_value.exec.assert_called_once()
        self.assertEqual(window.call_args[0][0].target, "pi@soccer.local")
        with mock.patch.object(pi.Pi, "colors", side_effect=pi.PiError(pi.TOO_OLD)):
            dialog.choose_colors()
            self.wait(dialog)
        self.assertIn("too old", dialog.said.text())

    def test_find_camera_button(self):
        dialog = CameraDialog("old.local", "pi")
        self.assertEqual(dialog.chosen_address(), "old.local")
        two = [find.Found("soccer.local", "192.168.1.24", True, False), find.Found("192.168.1.30", "192.168.1.30", True, False)]
        for result, text in ((two, "several"), ([], "No camera found"), (pi.PiError("Not connected"), "Not connected")):
            effect = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
            with mock.patch.object(find, "find_cameras", **effect):
                dialog.find_button.click()
                self.assertFalse(dialog.show_button.isEnabled())
                self.wait(dialog)
            self.assertIn(text, dialog.said.text())
            self.assertTrue(dialog.show_button.isEnabled())
            self.assertEqual(dialog.chosen_address(), "soccer.local")  # a failed search changes nothing
        dialog.address.setCurrentIndex(1)
        self.assertEqual(dialog.chosen_address(), "192.168.1.30")
        dialog.address.setEditText("typed.local")
        self.assertEqual(dialog.chosen_address(), "typed.local")

    def test_recording_buttons(self):
        dialog = CameraDialog("soccer.local", "pi")
        with mock.patch.object(pi.Pi, "start_recording", side_effect=pi.PiError("There's no USB drive")):
            dialog.start_button.click()
            self.assertFalse(dialog.stop_button.isEnabled())
            self.wait(dialog)
        self.assertIn("no USB drive", dialog.said.text())
        self.assertIsNone(dialog.worked)
        answer = threading.Event()
        with mock.patch.object(pi.Pi, "start_recording", lambda camera: answer.wait(10) and None):
            dialog.start_button.click()
            dialog.reject()  # not before the camera has answered
            self.assertIsNotNone(dialog.job)
            answer.set()
            self.wait(dialog)
        self.assertIn("is recording", dialog.said.text())
        self.assertEqual(dialog.worked, ("soccer.local", "pi"))
        self.assertTrue(dialog.close_button.isEnabled())
        with mock.patch.object(pi.Pi, "stop_recording", return_value=None):
            dialog.stop_button.click()
            self.wait(dialog)
        self.assertIn("saved", dialog.said.text())
        dialog.address.setEditText("not valid")
        dialog.check_button.click()
        self.assertIn("valid address", dialog.said.text())

    def test_other_commands(self):
        dialog = CameraDialog("soccer.local", "pi")
        with mock.patch.object(pi.Pi, "info", return_value="\n".join(["line"] * 9)):
            dialog.check_button.click()
            self.wait(dialog)
        self.assertGreaterEqual(dialog.said.height(), dialog.said.heightForWidth(dialog.said.width()))
        with mock.patch.object(pi.Pi, "switch_off", return_value=None) as off:
            for answer, calls in ((QMessageBox.No, 0), (QMessageBox.Yes, 1)):
                with mock.patch.object(QMessageBox, "question", return_value=answer):
                    dialog.switch_off()
                self.wait(dialog)
                self.assertEqual(off.call_count, calls)
        self.assertIn("LEDs are off", dialog.said.text())
        shown = []
        them = {"network": "StereoRec", "wifi_password": "one", "page": "http://10.5.5.1", "page_password": "two"}
        with mock.patch.object(pi.Pi, "passwords", return_value=them), mock.patch.object(
            QMessageBox, "exec", lambda box: shown.append(box.informativeText())
        ):
            dialog.show_passwords()
            self.wait(dialog)
        self.assertIn("one", shown[0])
        self.assertNotIn("one", dialog.said.text())
        file = self.dir / "logs.txt"
        with mock.patch.object(pi.Pi, "logs", return_value="° log"), mock.patch.object(
            QFileDialog, "getSaveFileName", return_value=(str(file), "")
        ):
            dialog.save_logs()
            self.wait(dialog)
        self.assertEqual(file.read_text(encoding="utf-8"), "° log")

    def test_record_to_this_computer(self):
        window = Window(Settings(storage=str(self.dir)))

        def record(camera, folder, seconds, said, stopped):
            self.assertEqual(seconds, 300)
            said(61, 91e6)
            self.game(f"Tests/{folder.name}")
            return "Saved."

        self.game()
        window.tests.length.setCurrentText("5 minutes")
        with mock.patch.object(pi.Pi, "record_here", record):
            window.tests.record_button.click()
            self.wait(window)
        self.assertEqual(window.said.text(), "Saved.")
        self.assertTrue(window.selected()[0].is_test)
        self.assertEqual(window.tests.recording.currentData(), str(window.selected()[0].folder))  # checking it is one click
        self.assertTrue(window.play_button.isEnabled())

    def test_checking_a_recording_and_the_results(self):
        self.game("20261222_131124")
        self.game("20261223_150848")
        window = Window(Settings(storage=str(self.dir)))
        tab = window.tests
        self.assertEqual((tab.recording.count(), tab.said.text(), tab.picture.isHidden()), (2, "No tests yet.", True))
        tab.recording.setCurrentIndex(1)
        checked = []

        def recording(game, said, stopped, picture, flip, parts):
            checked.append(game.session)
            parts.append(check.Part("video.ts", check.Measured(seconds=1211, pictures=36330, rate=30), False, 0))
            picture.write_bytes(b"")
            if len(checked) == 2:
                raise pi.Stopped
            return [results.Result(results.OK, "Length", "20:11"), results.Result(results.LOOK, "Sound", "Silent")]

        with mock.patch.object(check, "recording", recording):
            for text in ("take a look at: Sound.", "Stopped."):
                tab.check_button.click()
                self.assertFalse(tab.check_button.isEnabled() or tab.ready_button.isEnabled() or tab.record_button.isEnabled())
                self.wait(window)
                self.assertIn(text, window.said.text())
        self.assertEqual(window.details.toPlainText().count("Pictures: 36330"), 1)  # not of the stopped one
        self.assertEqual(checked, ["20261222_131124"] * 2)  # the choice stays
        self.assertEqual(len(list((self.dir / "Tests" / "Results").iterdir())), 2)  # nothing of the stopped one
        self.assertEqual([tab.history.item(0, n).text() for n in (1, 2)], ["Recording: 2026-12-22 13:11", "Take a look"])
        self.assertEqual([tab.found.item(1, n).text() for n in range(3)], ["Take a look", "Sound", "Silent"])
        self.assertEqual(len(window.games), 2)  # the results aren't a game
        # the report is saved, and there after a restart
        results.save(self.dir, "20200101_100000_recording", "Old", [results.Result(results.OK, "Length", "")])
        window = Window(Settings(storage=str(self.dir)))
        tab = window.tests
        self.assertEqual((tab.report_button.isHidden(), window.details.toPlainText()), (False, ""))
        tab.report_button.click()
        self.assertTrue(window.details_button.isChecked())
        self.assertIn("Pictures: 36330", window.details.toPlainText())
        self.assertLessEqual(window.details.textCursor().blockNumber(), 1)  # at its beginning
        tab.history.selectRow(1)
        self.assertTrue(tab.report_button.isHidden())  # made before there were reports

    def test_the_ready_button(self):
        window = Window(Settings(storage=str(self.dir)))
        good, bad = results.Result(results.OK, "Clock", ""), results.Result(results.BAD, "Power", "")
        for some, text, further in (([good], "Ready for the game.", True), ([good, bad], "Not ready. Problem with: Power.", False)):
            with mock.patch.object(ready, "ready", return_value=some):
                window.tests.ready_button.click()
                self.wait(window)
            self.assertIn(text, window.said.text())
            self.assertEqual("LED is red" in window.said.text(), further)
        with mock.patch.object(ready, "ready", side_effect=pi.PiError("The camera is recording.")):
            window.tests.ready_button.click()
            self.wait(window)
        self.assertEqual(window.said.text(), "The camera is recording.")

    def test_the_endurance_button_and_its_graphs(self):
        window = Window(Settings(storage=str(self.dir)))
        tab, go, live = window.tests, threading.Event(), []
        self.assertTrue(tab.graphs.isHidden())

        def run(camera, minutes, samples, say, stopped, show):
            for t in (0, 15, 30):
                samples.append({"t": t, "rate": None if t < 30 else 30.0, "processor": 60.0 + t, "lenses": None, "waiting": 0.1})
                show()
            go.wait(10)
            return [results.Result(results.OK, "Length", f"{minutes}")]

        with mock.patch.object(endurance, "run", run), mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            tab.endurance_length.setCurrentText("1 hour")
            tab.endurance_button.click()
            end = time.monotonic() + 10
            while len(tab.graphs.samples) < 3 and time.monotonic() < end:
                self.qt.processEvents()
            live.append((tab.graphs.isHidden(), tab.endurance_button.isEnabled(), "right now" in tab.said.text()))
            go.set()
            self.wait(window)
        self.assertEqual(live, [(False, False, True)])
        self.assertEqual((tab.history.item(0, 1).text(), tab.found.item(0, 2).text()), ("Endurance test: 1 hour", "60"))
        self.assertEqual([s["processor"] for s in tab.graphs.samples], [60.0, 75.0, 90.0])  # from the saved report

    def test_graphs_draw_anything(self):
        graphs = Graphs()
        graphs.resize(700, 320)
        nothing = {"rate": None, "processor": None, "lenses": None, "waiting": None}
        some = {"rate": 12.0, "processor": 95.0, "lenses": 20.0, "waiting": 88.0}
        for samples in ([], [{"t": 0, **some}], [{"t": 0, **nothing}, {"t": 15, **nothing}], [{"t": 0, **some}, {"t": 15}],
                        [{"t": n * 15, **(some if n % 3 else nothing)} for n in range(900)]):
            graphs.show_samples(samples)
            for at in (None, 0, len(samples) - 1):
                graphs.at = at if samples else None
                self.assertFalse(graphs.grab().isNull())

    def test_the_rehearsal_button(self):
        window = Window(Settings(storage=str(self.dir)))
        tab, go = window.tests, threading.Event()

        def rehearse(camera, storage, say, stopped, picture, flip, parts):
            while not go.wait(0.05):
                say(-1, "Your turn\n\nUnplug the cable")
            return [results.Result(results.OK, "Recorded by itself", "Yes")]

        with mock.patch.object(rehearsal, "rehearse", rehearse):
            with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No):
                tab.rehearse_button.click()
            self.assertIsNone(window.job)
            with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                tab.rehearse_button.click()
            end = time.monotonic() + 10
            while tab.guide.isHidden() and time.monotonic() < end:
                self.qt.processEvents()
            self.assertEqual((tab.guide.text(), tab.rehearse_button.isEnabled()), ("Your turn\n\nUnplug the cable", False))
            self.assertEqual(window.said.text(), "Your turn")
            go.set()
            self.wait(window)
        self.assertTrue(tab.guide.isHidden())
        self.assertIn("went well", window.said.text())
        self.assertEqual(tab.history.item(0, 1).text(), "Field rehearsal")

    def test_the_drive_buttons(self):
        window = Window(Settings(storage=str(self.dir)))
        tab, go = window.tests, threading.Event()
        with mock.patch.object(drives, "speed", return_value=[results.Result(results.OK, "Drive MAIN", "31 MB")]):
            tab.speed_button.click()
            self.wait(window)
        self.assertEqual((tab.history.item(0, 1).text(), window.said.text()), ("Drive speed", "The drives are fast enough."))

        def pull(camera, storage, say, stopped, picture, flip, parts):
            while not go.wait(0.05):
                say(-1, "Now pull out the drive MAIN.\n\nLeave SPARE in")
            return [results.Result(results.OK, "Took over", "Yes")]

        def press(word):
            def show(box):
                self.assertIn("Cancel", box.defaultButton().text())
                next(button for button in box.buttons() if word in button.text()).click()
            return mock.patch.object(QMessageBox, "exec", show)

        with mock.patch.object(drives, "pull", pull):
            with press("Cancel"):
                tab.pull_button.click()
            self.assertIsNone(window.job)
            with press("Start"):
                tab.pull_button.click()
            end = time.monotonic() + 10
            while tab.guide.isHidden() and time.monotonic() < end:
                self.qt.processEvents()
            self.assertEqual((window.said.text(), tab.pull_button.isEnabled()), ("Now pull out the drive MAIN.", False))
            go.set()
            self.wait(window)
        self.assertTrue(tab.guide.isHidden())
        self.assertIn("The backup works", window.said.text())
        self.assertIn("Pulling out a drive", [tab.history.item(row, 1).text() for row in range(2)])

    def test_terminal(self):
        dialog = CameraDialog("soccer.local", "jo")
        for opened, text in ((True, "new window"), (False, "ssh -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new jo@soccer.local")):
            with mock.patch.object(pi, "open_terminal", return_value=opened) as terminal:
                dialog.open_terminal()
            self.assertEqual(terminal.call_args[0][0].target, "jo@soccer.local")
            self.assertIn(text, dialog.said.text())
        dialog.address.setEditText("-oProxyCommand=calc")
        with mock.patch.object(pi.subprocess, "Popen") as started:
            dialog.open_terminal()
        started.assert_not_called()
        self.assertIn("valid address", dialog.said.text())

    def test_rename_button(self):
        self.game()
        window = Window(Settings(storage=str(self.dir)))
        self.assertFalse(window.rename_button.isEnabled())
        window.table.selectRow(0)
        for answer, title in ((("Final", True), "Final (2026-12-22 13:11)"), (("x", False), "Final (2026-12-22 13:11)")):
            with mock.patch.object(QInputDialog, "getText", return_value=answer):
                window.rename_button.click()
            self.assertEqual(window.table.item(0, 0).text(), title)
        self.assertTrue(window.rename_button.isEnabled())  # still selected

    def menu(self, window):
        """{text: action} of the menu for the selected games."""
        menu = window.game_menu()
        self.addCleanup(menu.deleteLater)
        return {action.text(): action for action in menu.actions() if action.text()}

    def test_the_menu_offers_what_is_possible(self):
        self.game("20261219_100000")
        newer = self.game("20261222_131124")
        newer.stitched.write_bytes(b"")
        steps.stitching_notes(newer).write_text("fast")
        window = Window(Settings(storage=str(self.dir)))

        def possible():
            return [text.split(" (")[0] for text, action in self.menu(window).items() if action.isEnabled()]

        window.table.selectRow(0)
        self.assertEqual(possible(), [
            "Play", "Stitch again...", "Calibrate by hand...", "Check the recording", "Rename...", "Open folder", "Stitching speed", "Delete the stitched video...", "Delete the game...",
        ])
        window.table.selectRow(1)
        self.assertEqual(possible(), ["Play", "Stitch", "Calibrate by hand...", "Check the recording", "Rename...", "Open folder", "Delete the game..."])
        window.table.selectAll()
        with mock.patch.object(window, "process_games") as process:
            self.menu(window)["Stitch"].trigger()
        (some, stitch, metrics), _ = process.call_args
        self.assertEqual(([game.session for game in some], stitch, metrics), (["20261219_100000"], True, False))
        self.assertEqual(possible(), ["Stitch", "Stitch again...", "Delete the stitched video...", "Delete 2 games..."])
        window.table.selectRow(0)
        self.assertNotIn("Stitch", self.menu(window))
        window.table.selectRow(1)
        window.job = mock.Mock()  # busy
        self.assertEqual(possible(), ["Play", "Open folder"])
        window.job = None

    def test_stitch_again(self):
        game = self.game()
        game.stitched.write_text("old")
        kept = self.write(f"{game.session}/calibration.json", "old")
        window = Window(Settings(storage=str(self.dir)))
        window.table.selectRow(0)
        half = self.dir / "half.mp4"

        def stitch(code):
            code = f"import sys; open({str(half)!r}, 'w').write('new'); sys.exit({code})"
            return steps.Step("Stitching", [sys.executable, "-c", code], self.dir, made=(half, game.stitched))

        calibrated = steps.Step("Calibrating", [sys.executable, "-c", f"open({str(steps.next_calibration(game))!r}, 'w').write('new')"], self.dir)
        with mock.patch.object(steps, "check_tools"), mock.patch.object(steps, "calibrate", return_value=calibrated) as tried, \
                mock.patch.object(steps, "shape", side_effect=lambda file, rectangle: steps.Step("Calibrating", [sys.executable, "-c", ""], self.dir)) as shaped, \
                mock.patch.object(window, "check_stitched", return_value=""), mock.patch.object(steps, "stitch") as made, \
                mock.patch.object(window, "confirm_stitch_again", return_value=False) as asked:
            def again():
                self.menu(window)["Stitch again..."].trigger()
                self.wait(window)
                return game.stitched.read_text()

            self.assertEqual(again(), "old")
            made.assert_not_called()
            asked.return_value = True
            made.return_value = stitch(1)
            self.assertEqual(again(), "old")  # it didn't work, so nothing is lost
            self.assertEqual(kept.read_text(), "old")  # still belongs to the old video
            made.return_value = stitch(0)
            player = window.player = mock.Mock()
            self.assertEqual(again(), "new")
            player.close.assert_called_once()
            window.player = None
            self.assertEqual(tried.call_count, 1)  # going on after a stop keeps the calibration
            self.assertEqual(kept.read_text(), "new")
            again()
            self.assertEqual(tried.call_count, 2)  # but a complete video is followed by a new one

    def test_right_click(self):
        self.game("20261219_100000")
        self.game("20261222_131124")
        window = Window(Settings(storage=str(self.dir)))
        window.show()
        self.addCleanup(window.close)
        opened = []
        with mock.patch.object(window, "game_menu", side_effect=lambda: opened.append(window.selected()) or mock.Mock()):
            for row in (1, 0):
                spot = window.table.visualItemRect(window.table.item(row, 0)).center()
                QTest.mouseClick(window.table.viewport(), Qt.RightButton, pos=spot)
                window.table.customContextMenuRequested.emit(spot)
            window.table.customContextMenuRequested.emit(window.table.viewport().rect().bottomLeft())  # no game there
        self.assertEqual([[game.session for game in some] for some in opened], [["20261219_100000"], ["20261222_131124"]])

    def test_check_from_the_menu(self):
        self.game("20261219_100000")
        self.game("20261222_131124")
        window = Window(Settings(storage=str(self.dir)))
        window.table.selectRow(1)
        with mock.patch.object(window.tests, "check_recording") as checks:
            self.menu(window)["Check the recording"].trigger()
        checks.assert_called_once()
        self.assertEqual(Path(window.tests.recording.currentData()).name, "20261219_100000")
        self.assertIs(window.tabs.currentWidget(), window.tests)

    def test_delete_from_the_menu(self):
        def recycle(path):  # never the real one
            shutil.rmtree(path) if path.is_dir() else path.unlink()
            return True

        keep, game = self.game("20261219_100000"), self.game("20261222_131124")
        game.stitched.write_bytes(b"")
        window = Window(Settings(storage=str(self.dir)))
        window.table.selectRow(0)
        with mock.patch.object(games, "recycle", side_effect=recycle) as recycled, \
                mock.patch.object(window, "confirm_recycle", return_value=False) as asked:
            self.menu(window)["Delete the game..."].trigger()
            recycled.assert_not_called()
            asked.return_value = True
            player = window.player = mock.Mock()
            self.menu(window)["Delete the stitched video..."].trigger()
            player.close.assert_called_once()
            window.player = None
            self.assertEqual((game.stitched.exists(), (game.folder / "video.ts").exists()), (False, True))
            self.assertEqual(window.table.item(0, 2).text(), "Not stitched yet")
            recycled.side_effect = lambda path: False
            with mock.patch.object(QMessageBox, "warning") as told:
                self.menu(window)["Delete the game..."].trigger()
            self.assertIn(game.title, told.call_args[0][2])
            self.assertIn("Moved 0 of 1", window.said.text())
            recycled.side_effect = recycle
            self.menu(window)["Delete the game..."].trigger()
        self.assertFalse(game.folder.exists())
        self.assertEqual([g.folder for g in window.games], [keep.folder])

    def test_deleting_asks_with_the_safe_answer_as_default(self):
        window = Window(Settings())
        shown = []
        with mock.patch.object(QMessageBox, "exec", lambda box: shown.append((box.defaultButton().text(), box.informativeText()))):
            self.assertFalse(window.confirm_recycle("Delete", ["Game 1"], 5e9, "Why"))
        self.assertIn("Cancel", shown[0][0])
        self.assertIn("Game 1", shown[0][1])

    def test_player(self):
        game = self.game(videos=["video.ts", "video_2.ts"])
        for name in game.videos:  # each half: red above, blue or green below
            command = ["ffmpeg", "-v", "error", "-y"]
            for color in ("red", "blue", "red", "lime"):
                command += ["-f", "lavfi", "-i", f"color={color}:s=160x90:r=30:d=1"]
            graph = "[0][1]vstack[l];[2][3]vstack[r];[l][r]hstack"
            subprocess.run([*command, "-filter_complex", graph, "-pix_fmt", "yuv420p", str(game.folder / name)], check=True)
        window = Window(Settings(storage=str(self.dir)))
        window.table.selectRow(0)
        window.play()
        player = window.player

        def until(done):
            end = time.monotonic() + 15
            while not done():
                self.qt.processEvents()
                time.sleep(0.01)
                self.assertLess(time.monotonic(), end)

        def colors():
            """Above and below, in the left and the right half."""
            picture = player.picture.grab().toImage()
            w, h = picture.width(), picture.height()
            size = player.picture.shown_size()
            found = []
            for x in (-0.25, 0.25):
                for y in (-0.25, 0.25):
                    c = picture.pixelColor(int(w / 2 + x * size.width()), int(h / 2 + y * size.height()))
                    found.append(max(("red", c.red()), ("green", c.green()), ("blue", c.blue()), key=lambda v: v[1])[0])
            return found

        until(lambda: player.picture.image is not None and player.player.duration() > 0)
        self.assertEqual(colors(), ["red", "blue", "red", "green"])
        player.flip.setChecked(True)  # each half in its own place
        self.assertEqual(colors(), ["blue", "red", "green", "red"])
        self.assertTrue(window.settings.flip)
        wide = player.picture.shown_size()
        self.assertAlmostEqual(wide.width() / wide.height(), 320 / 180 * 4056 / 1920, delta=0.01)
        player.widen.setChecked(False)
        squeezed = player.picture.shown_size()
        self.assertAlmostEqual(squeezed.width() / squeezed.height(), 320 / 180, delta=0.01)
        self.assertEqual(colors(), ["blue", "red", "green", "red"])
        self.assertFalse(window.settings.widen)
        until(lambda: player.choice.currentIndex() == 1)  # the second part follows by itself
        until(lambda: player.player.position() > 0)
        player.close()
        (game.folder / "video.ts").unlink()  # Windows refuses this if the player still has it
        until(lambda: window.player is None)

    def in_camera_window(self, window, act, result=CameraDialog.Rejected):
        """Opens the camera window, does act(dialog), closes it, and returns the login that's remembered."""

        def use(dialog):
            act(dialog)
            return result

        with mock.patch.object(CameraDialog, "exec", use):
            window.open_camera()
        return window.settings.pi_address, window.settings.pi_user

    @staticmethod
    def enter(dialog, address, user):
        dialog.address.setEditText(address)
        dialog.user.setText(user)

    def check_camera(self, dialog, works=True):
        with mock.patch.object(pi.Pi, "info", **({"return_value": "Fine"} if works else {"side_effect": pi.PiError("No")})):
            dialog.check_button.click()
            self.wait(dialog)

    def test_the_camera_window_remembers_a_login(self):
        for opens, press in (("open_setup", lambda dialog: dialog.setup_button.click()), ("open_terminal", CameraDialog.open_terminal)):
            window = Window(Settings())

            def only_typed(dialog):
                self.enter(dialog, "10.0.0.5", "someone")

            def log_in(dialog):
                self.enter(dialog, "10.0.0.5", "someone")
                press(dialog)

            def wrong_then_corrected(dialog):
                self.enter(dialog, "10.0.0.6", "wrong")
                press(dialog)
                self.enter(dialog, "10.0.0.7", "right")
                press(dialog)

            def corrected_and_checked(dialog):
                self.enter(dialog, "10.0.0.6", "wrong")
                self.check_camera(dialog, works=False)
                self.enter(dialog, "10.0.0.7", "right")
                self.check_camera(dialog)

            def changed_afterwards(dialog):
                self.check_camera(dialog)
                self.enter(dialog, "10.0.0.8", "accident")

            def moved(dialog):
                self.enter(dialog, "10.0.0.9", "right")
                self.check_camera(dialog)

            with mock.patch.object(pi, opens, return_value=True), mock.patch.object(window, "choose_storage") as choose:
                self.assertEqual(self.in_camera_window(window, only_typed), ("raspberrypi.local", "pi"))
                self.assertEqual(self.in_camera_window(window, log_in), ("10.0.0.5", "someone"))
                self.assertEqual(self.in_camera_window(window, wrong_then_corrected), ("10.0.0.7", "right"))
                self.assertFalse(window.settings.pi_works)
                self.assertEqual(self.in_camera_window(window, corrected_and_checked), ("10.0.0.7", "right"))
                self.assertTrue(window.settings.pi_works)
                # From here on one is known to work: a login that may not doesn't replace it.
                self.assertEqual(self.in_camera_window(window, log_in), ("10.0.0.7", "right"))
                self.assertEqual(self.in_camera_window(window, changed_afterwards), ("10.0.0.7", "right"))
                self.assertEqual(self.in_camera_window(window, moved), ("10.0.0.9", "right"))
            choose.assert_not_called()  # recording needs no folder on this computer

    def test_copying_uses_the_login_that_was_typed(self):
        window = Window(Settings(storage=str(self.dir), pi_address="10.0.0.7", pi_user="right", pi_works=True))
        asked = []
        for works, remembered in ((False, ("10.0.0.7", "right")), (True, ("10.0.0.5", "someone"))):
            answer = {"return_value": []} if works else {"side_effect": pi.PiError("No")}
            with mock.patch.object(pi.Pi, "pause", lambda camera: asked.append(camera.target)), mock.patch.object(pi.Pi, "resume"), \
                    mock.patch.object(pi.Pi, "recordings", **answer), mock.patch.object(window, "choose_recordings") as choose:
                self.in_camera_window(window, lambda dialog: self.enter(dialog, "10.0.0.5", "someone"), CameraDialog.Accepted)
                self.wait(window)
            self.assertEqual(choose.called, works)
            self.assertEqual((window.settings.pi_address, window.settings.pi_user), remembered)
        self.assertEqual(asked, ["someone@10.0.0.5"] * 2)

    def test_closing_while_searching(self):
        dialog = CameraDialog("", "pi")

        def search(user, said, stopped):
            while not stopped():
                time.sleep(0.01)
            raise pi.Stopped

        with mock.patch.object(find, "find_cameras", search):
            dialog.find_button.click()
            dialog.reject()
        self.assertIsNone(dialog.job)

    def test_deleting_from_the_list(self):
        copied, new = "20261222_131124", "20261223_100000"
        self.game(copied)
        window = Window(Settings(storage=str(self.dir)))
        recordings = [
            {"session": s, "size": 1000, "files": [{"name": "video.ts", "size": 1000, "drive": "sda1"}]} for s in (new, copied)
        ]
        camera = mock.Mock()

        def press_delete(rows, confirmed):
            """Select these rows, press the button, then Cancel if the list is still open."""
            camera.reset_mock()

            def use(dialog):
                table = dialog.findChild(QTableWidget)
                table.setSelectionMode(QTableWidget.MultiSelection)
                for row in rows:
                    table.selectRow(row)
                done = []
                dialog.accepted.connect(lambda: done.append(1))
                next(b for b in dialog.findChildren(QPushButton) if b.text().startswith("Delete")).click()
                return QDialog.Accepted if done else QDialog.Rejected

            with mock.patch.object(QDialog, "exec", use), mock.patch.object(QMessageBox, "information") as told, mock.patch.object(
                window, "confirm_delete", return_value=confirmed
            ) as asked:
                window.choose_recordings(camera, recordings)
                self.wait(window)
            camera.copy.assert_not_called()
            camera.resume.assert_called()
            return told.called, asked.called, [call[0][0]["session"] for call in camera.delete.call_args_list]

        self.assertEqual(press_delete([], True), (True, False, []))
        self.assertEqual(press_delete([0], True), (True, False, []))  # not copied yet
        self.assertEqual(press_delete([0, 1], True), (True, False, []))
        self.assertEqual(press_delete([1], False), (False, True, []))
        self.assertEqual(press_delete([1], True), (False, True, [copied]))
        self.assertEqual(camera.delete.call_args[0][1], self.dir / copied)
        self.assertIn("Deleted 1 of 1", window.said.text())
        camera.delete.side_effect = pi.PiError("It differs.")
        press_delete([1], True)
        self.assertIn("Deleted 0 of 1", window.said.text())
        self.assertIn("It differs.", window.said.text())

    def test_the_safe_answer_is_the_default(self):
        window = Window(Settings())
        shown = []

        def look(box):
            shown.append((box.defaultButton().text(), box.informativeText()))

        with mock.patch.object(QMessageBox, "exec", look):
            self.assertFalse(window.confirm_delete(window, [f"Game {n}" for n in range(12)], 5e9))
        self.assertIn("Cancel", shown[0][0])
        self.assertIn("and 2 more", shown[0][1])
        self.assertIn("5.0 GB", shown[0][1])

    def test_planned_metrics_cannot_be_chosen(self):
        window = Window(Settings())
        planned = [box for box in window.findChildren(QCheckBox) if "planned" in box.text()]
        self.assertEqual(len(planned), len(games.PLANNED))
        self.assertFalse(any(box.isEnabled() for box in planned))


if __name__ == "__main__":
    unittest.main()
