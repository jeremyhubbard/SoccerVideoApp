"""Clicking when and where the ball is won, lost and shot.

    .venv\\Scripts\\python -m unittest discover tests
"""

import array
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtMultimedia import QMediaPlayer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from soccervideo import ball, measure_screens, measuring  # noqa: E402
from soccervideo.ball_screen import BallScreen  # noqa: E402
from soccervideo.settings import Settings  # noqa: E402
from soccervideo.window import Window  # noqa: E402


def write_map(file, shift=0.0, length=60.0, width=40.0):
    """A field seen straight from above: 600 x 400 pixels, 10 per yard, with nothing known in the top 5 rows."""
    yards = array.array("f")
    for row in range(400):
        for column in range(600):
            yards.extend((float("nan"),) * 2 if row < 5 else (column / 10 + shift, 40 - row / 10))
    sizes = json.dumps({"length": length, "width": width, "r": 10})
    file.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as box:
        for name, kind, shape, data in (("ground", "<f4", (400, 600, 2), yards.tobytes()), ("sizes", f"<U{len(sizes)}", (), sizes.encode("utf-32-le"))):
            head = (repr({"descr": kind, "fortran_order": False, "shape": shape}) + "\n").encode()
            box.writestr(name + ".npy", io.BytesIO(b"\x93NUMPY\x01\x00" + struct.pack("<H", len(head)) + head + data).getvalue())


class Folder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.metrics = self.dir / "metrics"

    def measured(self):
        write_map(self.metrics / "map.npz")
        (self.metrics / "field.json").write_text("{}")


class MarksTest(Folder):
    def test_round_trip_in_the_order_of_the_game(self):
        marks = ball.Marks("left", 1300)
        self.assertEqual(marks.add([50.0, "won", 1, 2]), 0)
        self.assertEqual(marks.add([20.0, "goal", None, None]), 0)
        self.assertEqual(marks.add([30.0, "lost", 3, 4]), 1)
        marks.save(self.metrics)
        self.assertEqual(ball.Marks.load(self.metrics), marks)
        self.assertEqual([spot[0] for spot in marks.spots], [20, 30, 50])

    def test_starts_with_what_is_known(self):
        self.assertEqual(ball.Marks.load(self.metrics), ball.Marks())
        measuring.Setup(defended="right").save(self.metrics)
        (self.metrics / "halftime.json").write_text("[1143.1, 1340.6]")
        self.assertEqual(ball.Marks.load(self.metrics), ball.Marks("right", 1340.6))
        measuring.Setup(defended="right", halves=[[0, 1100], [1300, 2400]]).save(self.metrics)
        self.assertEqual(ball.Marks.load(self.metrics).second_half, 1300)

    def test_a_damaged_file_is_never_taken_for_empty(self):
        self.metrics.mkdir()
        for broken in ("", "[]", "{}", '{"defended": "", "second_half": 0, "spots": [[1]]}'):
            (self.metrics / "ball.json").write_text(broken)
            with self.assertRaises(measuring.Unclear):
                ball.Marks.load(self.metrics)
            self.assertIn("can't be read", ball.summary(self.metrics))

    def test_summary(self):
        self.assertEqual(ball.summary(self.metrics), "")
        ball.Marks(spots=[[1, "won", 1, 1], [2, "shot", 1, 1], [3, "goal", 1, 1]]).save(self.metrics)
        self.assertEqual(ball.summary(self.metrics), "Ball won 1, lost 0, shots 2, goals 1")

    def test_marking_the_field_again_keeps_the_clicks(self):
        self.measured()
        ball.Marks(spots=[[1, "won", 1, 1]]).save(self.metrics)
        measure_screens.set_aside(self.metrics)
        self.assertFalse((self.metrics / "map.npz").exists())
        self.assertEqual(len(ball.Marks.load(self.metrics).spots), 1)


class GroundTest(Folder):
    def test_pixels_become_yards(self):
        self.assertFalse(ball.Ground(self.metrics))
        write_map(self.metrics / "map.npz")
        self.assertFalse(ball.Ground(self.metrics))  # nobody has said that it fits
        (self.metrics / "field.json").write_text("{}")
        ground = ball.Ground(self.metrics)
        self.assertEqual(ground.size, (60, 40))
        for got, wanted in zip(ground.at(0, 150.4, 100), (15, 30)):
            self.assertAlmostEqual(got, wanted, 4)
        self.assertIsNone(ground.at(0, 150, 3))  # not a number there
        self.assertIsNone(ground.at(0, 600, 100))
        self.assertIsNone(ground.at(0, -1, 100))

    def test_a_little_beside_the_line_is_on_it_and_far_away_is_off(self):
        self.measured()
        write_map(self.metrics / "map.npz", shift=-5)
        ground = ball.Ground(self.metrics)
        self.assertEqual(ground.at(0, 30, 100)[0], 0)
        self.assertIsNone(ground.at(0, 10, 100))

    def test_a_camera_that_was_moved(self):
        self.measured()
        write_map(self.metrics / "view1" / "map.npz")
        write_map(self.metrics / "view2" / "map.npz", shift=2)
        views = [{"from": 0, "to": 100, "folder": "view1"}, {"from": 100, "to": 200, "folder": "view2"}]
        (self.metrics / "views.json").write_text(json.dumps(views))
        ground = ball.Ground(self.metrics)
        self.assertEqual([round(ground.at(t, 100, 100)[0]) for t in (5, 99, 100, 150)], [10, 10, 12, 12])

    def test_always_attacking_to_the_right(self):
        self.measured()
        ground = ball.Ground(self.metrics)
        spots = [[10, "won", 100, 100], [500, "won", 100, 100], [20, "goal", None, None]]
        rounded = lambda marks: [place and tuple(round(p) for p in place) for place in ball.places(marks, ground)]
        self.assertEqual(rounded(ball.Marks("left", 300, spots)), [(10, 30), (50, 10), None])
        self.assertEqual(rounded(ball.Marks("right", 300, spots)), [(50, 10), (10, 30), None])
        self.assertEqual(rounded(ball.Marks("", 300, spots)), [None] * 3)
        self.assertEqual(rounded(ball.Marks("left", 0, spots)), [None] * 3)

    def test_counts(self):
        marks = ball.Marks("left", 9, [[1, "won", 0, 0], [2, "shot", 0, 0], [3, "goal", 0, 0], [4, "lost", None, None]])
        found = ball.counts(marks, [(0, 1), (45, 1), (60, 1), None], 60)
        self.assertEqual(found, [("Ball won", [1, 0, 0], 1), ("Ball lost", [0, 0, 0], 1), ("Shots", [0, 0, 2], 2), ("Goals", [0, 0, 1], 1)])


class ScreenTest(Folder):
    """Without a video: the player's place and state are told by the test."""

    def screen(self, field=""):
        screen = BallScreen("Game", self.dir / "none.mp4", self.metrics, field)
        self.addCleanup(screen.close)
        self.at, self.state, self.did = 60_000, QMediaPlayer.PlayingState, []
        screen.player = mock.Mock(
            position=lambda: self.at, duration=lambda: 2_700_000, playbackState=lambda: self.state,
            play=lambda: self.did.append("play"), pause=lambda: self.did.append("pause"), setPosition=lambda ms: self.did.append(ms),
        )
        screen.picture.image = QImage(600, 400, QImage.Format_RGB32)
        return screen

    def show(self, screen):
        screen.show()
        screen.activateWindow()  # the keys only work in the active window
        self.assertTrue(QTest.qWaitForWindowActive(screen))

    def saved(self):
        return ball.Marks.load(self.metrics).spots

    def test_mark_with_the_keys_and_the_mouse(self):
        self.measured()
        screen = self.screen("bu16")
        self.show(screen)
        QTest.keyClick(screen, Qt.Key_W)
        self.assertEqual((screen.kind, self.did), ("won", ["pause"]))
        QTest.keyClick(screen, Qt.Key_Left)  # half a second, instead of ten
        self.assertEqual(self.did.pop(), 59_500)
        self.at = 59_500
        scale, left, top = screen.picture.view()
        QTest.mouseClick(screen.picture, Qt.LeftButton, pos=QPointF(left + 100 * scale, top + 100 * scale).toPoint())
        (seconds, kind, x, y), = self.saved()
        self.assertEqual((seconds, kind), (59.5, "won"))
        self.assertAlmostEqual(x, 100, delta=1 / scale + 0.1)
        self.assertAlmostEqual(y, 100, delta=1 / scale + 0.1)
        self.assertEqual((screen.kind, self.did[-1]), ("", "play"))  # it goes on by itself
        QTest.keyClick(screen, Qt.Key_Left)
        self.assertEqual(self.did[-1], 49_500)

    def test_without_a_spot_and_cancel(self):
        screen = self.screen()
        self.state = QMediaPlayer.PausedState
        self.show(screen)
        QTest.keyClick(screen, Qt.Key_G)
        QTest.keyClick(screen, Qt.Key_Escape)
        self.assertFalse((self.metrics / "ball.json").exists())
        QTest.keyClick(screen, Qt.Key_Return)  # nothing is being marked
        QTest.keyClick(screen, Qt.Key_G)
        QTest.keyClick(screen, Qt.Key_S)  # changed their mind: a shot
        QTest.keyClick(screen, Qt.Key_Return)
        self.assertEqual(self.saved(), [[60, "shot", None, None]])
        self.assertNotIn("play", self.did)  # it was paused before, so it stays paused
        self.assertEqual(screen.list.item(0, 2).text(), "No spot")

    def test_a_click_beside_the_field_is_asked_again(self):
        self.measured()
        screen = self.screen()
        screen.place(100, 100)  # nothing is being marked
        screen.mark("lost")
        screen.place(100, 2)
        self.assertIn("isn't on the field", screen.task.text())
        self.assertEqual(screen.kind, "lost")
        screen.place(100, 100)
        self.assertEqual(self.saved(), [[60, "lost", 100, 100]])

    def test_the_list(self):
        ball.Marks("left", 300, [[10, "won", 100, 100], [500, "lost", 100, 100]]).save(self.metrics)
        self.measured()
        screen = self.screen()
        self.assertEqual([screen.list.item(row, 2).text() for row in (0, 1)], ["Own third", "Front third"])
        self.assertEqual([screen.table.item(1, column).text() for column in range(5)], ["Ball lost", "0", "0", "1", "1"])
        self.assertFalse(screen.delete_button.isEnabled())
        screen.list.selectRow(1)
        screen.look_at(1)
        self.assertEqual(self.did, [497_000])
        self.assertEqual([chosen for _, _, chosen in screen.plan.spots], [False, True])
        screen.delete()
        self.assertEqual([spot[1] for spot in self.saved()], ["won"])

    def test_the_drawing_says_what_it_needs(self):
        screen = self.screen()
        self.assertIn("isn't marked yet", screen.plan.text)
        self.measured()
        screen = self.screen()
        self.assertIn("which goal", screen.plan.text)
        screen.goal.setCurrentIndex(screen.goal.findData("right"))
        self.assertIn("second half", screen.plan.text)
        screen.change_half()
        self.assertEqual((screen.plan.text, screen.half.text()), ("", "1:00"))
        self.assertEqual(ball.Marks.load(self.metrics), ball.Marks("right", 60))

    def test_enlarging_keeps_the_spot_under_the_mouse(self):
        picture = self.screen().picture
        picture.resize(900, 400)
        at = QPointF(500, 200)
        before = picture.to_picture(at)
        picture.zoom = 3
        picture.move_to(before, at)
        self.assertLess((picture.to_picture(at) - before).manhattanLength(), 0.01)
        picture.move_to(QPointF(0, 0), QPointF(800, 300))  # not past the edge
        self.assertEqual(picture.view()[1:], (0, 0))

    def test_dragging_is_not_a_click(self):
        screen = self.screen()
        screen.picture.resize(600, 400)
        clicks = []
        screen.picture.clicked.connect(lambda x, y: clicks.append((x, y)))
        QTest.mousePress(screen.picture, Qt.LeftButton, pos=QPointF(100, 100).toPoint())
        QTest.mouseMove(screen.picture, QPointF(160, 100).toPoint())
        QTest.mouseRelease(screen.picture, Qt.LeftButton, pos=QPointF(100, 100).toPoint())
        self.assertEqual(clicks, [])

    def test_everything_can_be_drawn(self):
        self.measured()
        spots = [[60 + n / 10, kind, 100 + 50 * n, 100] for n, kind in enumerate(ball.KINDS)]
        ball.Marks("left", 300, spots).save(self.metrics)
        screen = self.screen("bu16")
        screen.show_spots()
        screen.list.selectRow(0)
        self.assertEqual((len(screen.picture.spots), len(screen.plan.spots)), (4, 4))
        self.assertFalse(screen.grab().isNull())


class WindowTest(Folder):
    def test_open_from_the_main_window(self):
        game = self.dir / "20261222_131124"
        game.mkdir()
        (game / "video.ts").write_bytes(b"x")
        (game / "state.json").write_text(json.dumps({"session_id": game.name, "video_files": ["video.ts"]}))
        window = Window(Settings(storage=str(self.dir)))
        window.remember = lambda: None  # the user's own settings stay as they are
        window.table.selectRow(0)
        self.assertFalse(window.ball_button.isEnabled())
        (game / f"{game.name}_stitched.mp4").write_bytes(b"")
        window.refresh()
        self.assertTrue(window.ball_button.isEnabled())
        window.ball_button.click()
        screen = window.ball_screen
        self.assertTrue(screen.isVisible())
        screen.mark("won")
        screen.save_mark(None, None)
        self.assertIn("Ball won 1, lost 0", window.notes.text())
        (game / "metrics" / "ball.json").write_text("broken")
        with mock.patch.object(QMessageBox, "warning") as told:
            window.ball_button.click()
        told.assert_called_once()
        window.close()


if __name__ == "__main__":
    unittest.main()
