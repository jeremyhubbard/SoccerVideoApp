"""The notes on how fast stitching goes, and what holds it up."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

from soccervideo import steps

sys.path.insert(0, str(steps.STITCH.parent))
import speed  # noqa: E402


class SpeedTest(unittest.TestCase):
    def why(self, card, wait_shifts, wait_read, wait_save, threads=8):
        return speed.explain({"card": card, "wait_shifts": wait_shifts, "wait_read": wait_read, "wait_save": wait_save}, threads, 16)

    def test_says_what_is_slowest(self):
        self.assertIn("The processor is the slowest", self.why(0.58, 0.4, 0.02, 0))
        self.assertIn("8 of its 16 threads", self.why(0.58, 0.4, 0.02, 0))
        self.assertIn("Saving", self.why(0.62, 0, 0.05, 0.33))
        self.assertIn("Reading", self.why(0.3, 0.3, 0.4, 0))
        self.assertIn("keeps up", self.why(0.98, 0.01, 0.01, 0))
        self.assertIn("little to do", self.why(0.98, 0, 0.02, 0, threads=0))

    def test_notes(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as printed:
            file = Path(folder) / "notes.txt"
            for _ in range(2):  # stitched twice: both are kept
                notes = speed.Speed(str(file), 6)
                notes.begin("Stitching 1800 frames")
                notes.usage.append({"processor": 57.0, "graphics card": 46.0})
                for what, seconds in {"card": 6, "wait_shifts": 3.8, "wait_read": 0.2, "read": 2}.items():
                    notes.add(what, seconds)
                notes.part(1800, True)
                notes.end(1800)
            text = file.read_text(encoding="utf-8")
        self.assertEqual(text.count("Finished: 1800 frames"), 2)
        self.assertIn("processor 57%, graphics card 46%", text)
        self.assertIn("The processor is the slowest", text)
        for line in printed.getvalue().splitlines():
            self.assertTrue(line.startswith("[speed] "))
            self.assertIsNone(steps.Step("Stitching", [], ".").progress(line)[0])  # not mistaken for the progress

    def test_a_file_that_cannot_be_written_does_not_stop_the_stitching(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as printed:
            notes = speed.Speed(folder)  # a folder, not a file
            notes.begin("Stitching")
            notes.end(10)
        self.assertIn("Finished", printed.getvalue())


if __name__ == "__main__":
    unittest.main()
