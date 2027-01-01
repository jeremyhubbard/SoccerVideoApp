"""Marking the field and naming the players.

    .venv\\Scripts\\python -m unittest discover tests
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QRect  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from soccervideo import fields, games, measure_screens, measuring, steps  # noqa: E402
from soccervideo.field_dialog import FieldDialog  # noqa: E402
from soccervideo.measuring import Setup, Unclear  # noqa: E402
from soccervideo.names_dialog import NamesDialog, _MIXED, _NOT_OURS  # noqa: E402

LINE = "{:>5}: on the field 24.0 min,  2241 yd ( 93 per min), top speed 13.8 mph at 8:27.3, in sight 63%\n"


class Folder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.names = self.dir / "names.txt"

    def lines(self):
        return self.names.read_text(encoding="utf-8").splitlines()


def lineup(**more):
    setup = Setup(
        players=["5", "8", "9", "23", "99"], halves=[[60, 1200], [1400, 2400]], keepers=["99", "23"],
        started=[["5", "8"], ["5", "9"]], changes=[[600, ["9"], ["5"]], [900, ["5"], ["8"]]], most=3,
    )
    for name, value in more.items():
        setattr(setup, name, value)
    return setup


class MeasuringTest(Folder):
    def test_times(self):
        self.assertEqual((measuring.seconds("18:44"), measuring.seconds(" 5:07 ")), (1124, 307))
        self.assertEqual((measuring.clock(1124), measuring.clock(307)), ("18:44", "5:07"))
        for wrong in ("", "18", "18:70", "1:02:03", "a:b"):
            with self.assertRaises(Unclear):
                measuring.seconds(wrong)

    def test_players(self):
        self.assertEqual(measuring.people("5, 8,Sam B ,, 8"), ["5", "8", "Sam B"])
        for wrong in ("a=b", "9 off", "players", "ignore-x", "GK 5", "5 #"):
            with self.assertRaises(Unclear):
                measuring.people(wrong)
        with self.assertRaisesRegex(Unclear, "7"):
            measuring.people("5, 7", ["5", "8"])

    def test_who_was_off(self):
        self.assertEqual(measuring.off_times(lineup()), {
            "5": [(615, 885)],
            "8": [(915, 1200), (1400, 2400)],
            "9": [(60, 585)],
            "23": [(60, 1200), (1400, 2400)],
            "99": [(60, 1200), (1400, 2400)],
        })

    def test_a_half_without_starters_says_nothing(self):
        off = measuring.off_times(lineup(started=[[], ["5", "9"]]))
        self.assertNotIn("5", off)
        self.assertEqual(off["99"], [(60, 1200), (1400, 2400)])

    def test_mistakes_are_explained(self):
        for wrong, text in (
            (dict(changes=[[600, ["8"], ["5"]]]), "8 comes on, but is already on"),
            (dict(changes=[[600, ["5"], ["9"]]]), "already"),
            (dict(changes=[[1300, ["9"], ["5"]]]), "outside"),
            (dict(halves=[[60, 1200], [1100, 2400]]), "second half"),
            (dict(halves=[[1200, 60]]), "can't start"),
        ):
            with self.assertRaisesRegex(Unclear, text):
                measuring.check(lineup(**wrong))

    def test_names_file(self):
        rows = {"A": "8", "B": "5", "C": "8", "D": "ignore-D", "E": "23"}
        measuring.write_names(self.names, rows, lineup())
        lines = self.lines()
        for line in ("8 = A C", "5 = B", "ignore-D = D", "break = 0:00-1:00, 20:00-23:20, 40:00-1440:00",
                     "5 off = 10:15-14:45", "99 in goal = 1:00-20:00", "23 in goal = 23:20-40:00", "players = 3"):
            self.assertIn(line, lines)
        self.assertFalse([line for line in lines if line.startswith(("9 off", "99 off"))])  # they have no rows
        self.assertEqual(measuring.read_rows(self.names), rows)

    def test_what_the_app_did_not_write_is_kept(self):
        self.names.write_text("# my notes\n8 = A\n5 off = 1:00-2:00\n9 = @10.0,5,5  # was in row 5\n", encoding="utf-8")
        self.assertTrue(measuring.times_by_hand(self.names))
        for _ in range(2):  # and only once
            measuring.write_names(self.names, {"A": "5"}, Setup(players=["5"]))
        self.assertEqual(self.lines(), [
            measuring.BEGIN, "5 = A", measuring.END, "# my notes", "5 off = 1:00-2:00", "9 = @10.0,5,5  # was in row 5",
        ])
        with self.assertRaises(Unclear):
            measuring.write_names(self.names, {"A": "ignore-A"}, Setup())

    def test_the_script_reads_it_the_same_way(self):
        python = steps.processing_python()
        if not python.is_file():
            self.skipTest("the video processing isn't installed")
        import subprocess

        measuring.write_names(self.names, {"A": "8", "B": "Sam B"}, lineup(players=["8", "Sam B", "99"], started=[["8"], []], changes=[], keepers=["99", ""]))
        code = "import json,sys,names; print(json.dumps(names.read_names(sys.argv[1])))"
        run = subprocess.run([python, "-c", code, self.names], cwd=steps.METRICS, capture_output=True, text=True)
        rows, fixes, breaks, off, goal, limit = json.loads(run.stdout.splitlines()[-1])
        self.assertEqual((rows, fixes, limit), ({"8": [0], "Sam B": [1]}, [], 3))
        self.assertEqual(breaks, [[0, 60], [1200, 1400], [2400, 86400]])
        self.assertEqual((off, goal), ([["Sam B", 60, 1200]], [["99", 60, 1200]]))

    def test_setup_round_trip(self):
        lineup().save(self.dir)
        self.assertEqual(Setup.load(self.dir), lineup())
        for broken in ("", "[]", "{"):
            (self.dir / "setup.json").write_text(broken)
            self.assertEqual(Setup.load(self.dir), Setup())

    def test_saved_for_later_counts_until_sorted(self):
        measuring.write_names(self.names, {"A": "8"}, Setup())
        self.assertEqual(measuring.rows_so_far(self.dir, Setup(rows={"A": "9", "B": ""}, draft=True)), {"A": "9", "B": ""})
        self.assertEqual(measuring.rows_so_far(self.dir, Setup(rows={"A": "9", "B": ""})), {"A": "8", "B": ""})


class FieldTest(Folder):
    def setUp(self):
        super().setUp()
        self.known = fields.load()
        self.picture = self.dir / "empty.png"
        QImage(3976, 1072, QImage.Format_RGB32).save(str(self.picture))

    def dialog(self, setup=None, layout="cut"):
        return FieldDialog("Game", self.picture, self.known, setup or Setup(field="bu16"), 2700, layout)

    def test_fields_are_complete(self):
        self.assertEqual([field.key for field in self.known], ["bu11", "bu16"])
        for field in self.known:
            self.assertGreaterEqual(len(field.spots), fields.ENOUGH)
            self.assertTrue((field.folder / "lines.json").is_file() and (field.folder / "map.npz").is_file())

    def test_clicking(self):
        dialog = self.dialog()
        self.assertFalse(dialog.ok.isEnabled())
        dialog.mark(300.04, 640)
        self.assertEqual(dialog.now, 1)
        dialog.skip()
        for n in range(2, 5):
            dialog.mark(100 * n, 500)
        self.assertTrue(dialog.ok.isEnabled())
        dialog.choose(0)
        dialog.mark(301, 641)  # correct it
        self.assertEqual(dialog.clicks[0], (301, 641))
        dialog.goal.setCurrentIndex(2)
        dialog.begin.setText("1:00")
        dialog.finish()
        self.assertEqual((dialog.setup.field, dialog.setup.defended, dialog.setup.begin, dialog.setup.end), ("bu16", "right", 60, 0))
        self.assertEqual([click[0] for click in dialog.setup.clicks], [0, 2, 3, 4])
        corner = fields.corners(dialog.chosen, dialog.setup.clicks)[1]
        self.assertEqual(corner, {"x": "bleft", "y": "btop", "pixel": [200, 500]})
        self.assertEqual(self.dialog(dialog.setup).clicks, dialog.clicks)

    def test_a_field_measured_with_the_old_recordings(self):
        dialog = self.dialog(Setup(field="bu16", clicks=[[n, 5, 5] for n in range(5)]), layout="whole")
        self.assertFalse(dialog.ok.isEnabled())
        self.assertIn("can't be used", dialog.task.text())

    def test_every_field_fits_a_picture_with_the_lens_correction(self):
        dialog = self.dialog(Setup(field="bu16", clicks=[[n, 5, 5] for n in range(5)]), layout="panorama")
        self.assertTrue(dialog.ok.isEnabled())
        for data, kind in (('{"panorama": {"lens": []}, "layout": "whole"}', "panorama"), ('{"layout": "whole"}', "whole"), ("{}", "cut")):
            (self.dir / "c.json").write_text(data)
            self.assertEqual(fields.layout(self.dir / "c.json"), kind)

    def test_wrong_times(self):
        dialog = self.dialog(Setup(field="bu16", clicks=[[n, 5, 5] for n in range(5)]))
        dialog.end.setText("0:00")
        with mock.patch.object(QMessageBox, "information") as told:
            dialog.finish()
        told.assert_called_once()
        self.assertEqual(dialog.result(), 0)

    def test_earlier_results_are_set_aside(self):
        for name in ("part0/clip.json", "field.json", "names.txt", "corners.json", "setup.json", "empty_field.png"):
            (self.dir / name).parent.mkdir(exist_ok=True)
            (self.dir / name).write_text("x")
        measure_screens.set_aside(self.dir)
        self.assertTrue(all((self.dir / name).is_file() for name in ("corners.json", "setup.json", "empty_field.png")))
        moved = next(self.dir.glob("earlier_*"))
        self.assertEqual(sorted(file.name for file in moved.iterdir()), ["field.json", "names.txt", "part0"])


class NamesTest(Folder):
    def setUp(self):
        super().setUp()
        labels = ["GK", "A", "B", "C"]
        (self.dir / "game.txt").write_text("".join(LINE.format(name) for name in labels))
        (self.dir / "final.txt").write_text(LINE.format("8") + LINE.format("GK 99") + "\nmore than 8 players\n")
        self.sheet("closeups_all.png", 40, 0, 120, 170, [(r, c) for r in range(4) for c in range(3)], 4, 15)
        self.sheet("game.png", 75, 16, 60, 90, [(1, 0), (1, 4), (2, 2)], 4, 10)
        self.sheet("final.png", 75, 16, 60, 90, [(0, 0), (0, 7), (1, 3)], 2, 10)

    def sheet(self, name, left, top, wide, high, places, rows, columns):
        image = QImage(left + columns * wide, top + rows * high, QImage.Format_RGB32)
        image.fill(QColor(40, 40, 40))
        painter = QPainter(image)
        for r, c in places:
            painter.fillRect(QRect(left + c * wide, top + r * high, wide // 2, high - 10), QColor(20, 120, 60))
        painter.end()
        image.save(str(self.dir / name))

    def dialog(self, setup=None):
        return NamesDialog("Game", self.dir, setup or Setup(players=["5", "8", "99"]), 2700, (1200, 1400))

    def test_naming_the_rows(self):
        dialog = self.dialog()
        self.assertEqual(dialog.list.currentRow(), 1)  # the first one that needs a name
        self.assertEqual([minute for minute, _ in dialog.small.some], [0, 4])
        self.assertEqual(len(dialog.big.some), 3)
        dialog.name_row("8")
        dialog.name_row(_NOT_OURS)
        dialog.name_row(_MIXED)
        self.assertEqual(dialog.rows, {"A": "8", "B": "ignore-B", "C": ""})
        self.assertEqual(dialog.named(), {"A": "8", "B": "ignore-B"})
        dialog.finish(dialog.SORT)
        self.assertEqual(dialog.result(), dialog.SORT)
        self.assertEqual(dialog.setup.halves, [[0, 1200], [1400, 2700]])

    def test_sorting_needs_a_player(self):
        dialog = self.dialog()
        with mock.patch.object(QMessageBox, "information") as told:
            dialog.finish(dialog.SORT)
        told.assert_called_once()
        self.assertEqual(dialog.result(), 0)
        dialog.finish(dialog.LATER)
        self.assertEqual((dialog.result(), dialog.setup.draft), (dialog.LATER, True))

    def test_who_played_when(self):
        dialog = self.dialog()
        dialog.name_row("8")
        dialog.ticks["8"][0].setChecked(True)
        dialog.keepers[0].setCurrentIndex(dialog.keepers[0].findData("99"))
        for column, text in enumerate(("5:52", "5", "8")):
            dialog.changes.item(0, column).setText(text)
        dialog.players.setText("5, 8, 9, 99")  # what's filled in stays
        dialog.change_players()
        dialog.finish(dialog.SORT)
        self.assertEqual(dialog.setup.started, [["8"], []])
        self.assertEqual((dialog.setup.keepers, dialog.setup.changes), (["99", ""], [[352, ["5"], ["8"]]]))
        again = self.dialog(dialog.setup)
        self.assertEqual(again.changes.item(0, 1).text(), "5")
        self.assertTrue(again.ticks["8"][0].isChecked())

    def test_a_removed_player_leaves_no_trace(self):
        dialog = self.dialog(Setup(players=["5", "8"], keepers=["5", ""], started=[["8"], []], changes=[[352, ["5"], ["8"]]]))
        dialog.name_row("5")
        dialog.players.setText("8")
        with mock.patch.object(QMessageBox, "information") as told:
            dialog.finish(dialog.LATER)
        self.assertIn("5", told.call_args[0][2])  # still in a substitution, so it asks
        self.assertEqual((dialog.rows, dialog.keepers[0].currentData()), ({}, ""))

    def test_correcting_the_result(self):
        dialog = self.dialog()
        self.assertEqual(dialog.tabs.currentIndex(), 2)
        self.assertEqual([minute for minute, _ in dialog.result_tiles.some], [0, 7])
        dialog.correct("8", 7, "5")
        dialog.correct("8", 0, "ignore-other")
        dialog.correct("8", 0, "")
        self.assertEqual(dialog.fixes, {("8", 7): "5"})
        self.assertEqual(dialog.result_tiles.marks, {7: "5"})
        game = games.Game(self.dir, "x", [], 0, [], False)
        self.assertEqual(steps.sort_players(game, dialog.fixes).command[-4:], ["--fix", "8", 7, "5"])

    def test_old_close_ups_are_made_again(self):
        game = games.Game(self.dir.parent, "x", [], 0, [], False)
        with mock.patch.object(games.Game, "metrics", self.dir):
            self.assertFalse(game.close_ups_made)  # no rows yet
            (self.dir / "game.npz").write_bytes(b"")
            os.utime(self.dir / "closeups_all.png", (1, 1))
            self.assertFalse(game.close_ups_made)
            os.utime(self.dir / "closeups_all.png")
            self.assertTrue(game.close_ups_made)

    def test_named_by_hand_before(self):
        self.names.write_text("8 = A\n5 = B\nignore-parent = C\n8 off = 1:00-2:00\n27 = @5.0,1,2\n")
        dialog = self.dialog(Setup())
        self.assertEqual(dialog.setup.players, ["5", "8", "27"])
        dialog.finish(dialog.SORT)  # without step 2, which was done by hand
        self.assertEqual(dialog.result(), dialog.SORT)


# Two halves with the keeper left, then right, and a player who stays 10 yards in front of the keeper.
FAKE_GAME = """
import json, os, sys
import numpy as np
folder, halves = sys.argv[1], [(0, 100, 5, 15), (200, 300, 55, 45)]
rows = []
for a, b, keeper, player in halves:
    for t in np.arange(a, b, 0.1):
        rows += [[0, round(t * 30), 0, 0, 0, 0, 0, player, 10], [1, round(t * 30), 0, 0, 0, 0, 0, keeper, 20]]
rows = np.array(rows, float)
if len(sys.argv) > 2:
    rows = rows[rows[:, 0] == 0]
np.savez(folder + "/final.npz", rows=rows, names=["8", "GK"])
np.savez(folder + "/map.npz", sizes=json.dumps({"length": 60, "width": 40}))
np.savez(folder + "/state.npz", map=folder + "/map.npz")
os.makedirs(folder + "/part0", exist_ok=True)
json.dump({"fps": 30}, open(folder + "/part0/clip.json", "w"))
open(folder + "/names.txt", "w").write("8 = A\\nbreak = 1:40-3:20\\n")
open(folder + "/final.txt", "w").write("")
"""


class PositionsTest(Folder):
    def make(self, *options):
        import subprocess

        python = steps.processing_python()
        if not python.is_file():
            self.skipTest("the video processing isn't installed")
        game = games.Game(self.dir, "x", [], 0, [], False)
        with mock.patch.object(games.Game, "metrics", self.dir):
            subprocess.run([python, "-c", FAKE_GAME, self.dir, *options[:1]], check=True)
            self.assertFalse(game.position_map_made)
            step = steps.positions(game, *options[1:])
            run = subprocess.run([str(word) for word in step.command], cwd=step.cwd, capture_output=True, text=True)
            return run, game.position_map_made

    def test_both_halves_attack_to_the_right(self):
        run, made = self.make()
        self.assertTrue(made, run.stderr)
        players = {p["player"]: p for p in json.loads((self.dir / "positions.json").read_text())["players"]}
        self.assertEqual(players["8"]["average"], [15.0, 20.0])  # near side in one half, far side in the other
        self.assertEqual((players["8"]["thirds"], players["8"]["seconds"]), ([1, 0, 0], 200))
        self.assertEqual(players["GK"]["average"], [5.0, 20.0])

    def test_without_a_goalkeeper(self):
        run, made = self.make("no keeper")
        self.assertFalse(made)
        self.assertIn("can't tell which goal", run.stderr)
        run, made = self.make("no keeper", "left")
        self.assertTrue(made, run.stderr)


if __name__ == "__main__":
    unittest.main()
