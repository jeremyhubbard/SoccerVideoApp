"""The part of the main window that opens the screens for marking the field, naming the players, and the ball."""

from __future__ import annotations

import json
import shutil
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QMessageBox, QScrollArea, QVBoxLayout, QWidget

from soccervideo import fields, measuring, steps
from soccervideo.work import video_minutes

# Everything that was found with the old marks. The corners, the setup and the empty field stay.
_RESULTS = ("part*", "view*", "views.json", "field.json", "map.*", "halftime.json", "state.npz", "game.*", "final.*",
            "positions.*", "pictures.npz", "closeups*.png", "names.txt")


def set_aside(metrics) -> None:
    """Move earlier results into a folder of their own. Nothing is deleted."""
    some = sorted({file for pattern in _RESULTS for file in metrics.glob(pattern)})
    if some:
        folder = metrics / time.strftime("earlier_%Y%m%d_%H%M%S")
        folder.mkdir()
        for file in some:
            file.rename(folder / file.name)


class MeasureScreens:
    """For Window: uses its selected(), begin(), refresh() and settings."""

    def mark_field(self) -> None:
        game = self.selected()[0]
        try:
            steps.check_tools()
            calibration = steps.calibration_of(game, self.calibration.currentData() or "")
        except steps.NotReady as exc:
            QMessageBox.information(self, "Mark the field", str(exc))
            return
        if list(game.metrics.glob("part*")):
            answer = QMessageBox.question(
                self, "Mark the field",
                "The players of this game were already searched with the field as it's marked now. If you mark it again, "
                "that has to be done again, which takes about as long as the game, and the players need names again.\n\n"
                "Mark the field again? The earlier results are kept in a folder of their own.",
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel,
            )
            if answer != QMessageBox.Yes:
                return

        def work(job) -> str:
            job.result = video_minutes(game.stitched) * 60
            if not (game.metrics / "empty_field.png").is_file():
                game.metrics.mkdir(parents=True, exist_ok=True)
                job.do(steps.empty_field(game))
            return "Mark the field."

        self.begin(work, lambda job: self.click_corners(game, calibration, job.result))

    def click_corners(self, game, calibration, length: float) -> None:
        from soccervideo.field_dialog import FieldDialog

        known, setup = fields.load(), measuring.Setup.load(game.metrics)
        if not setup.field:  # most likely the same field as last time
            setup.field = next((s.field for s in (measuring.Setup.load(g.metrics) for g in self.games) if s.field), "")
        dialog = FieldDialog(game.title, game.metrics / "empty_field.png", known, setup, length, fields.layout(calibration), self)
        if dialog.exec() != QDialog.Accepted:
            return
        setup, field = dialog.setup, dialog.chosen

        def work(job) -> str:
            set_aside(game.metrics)
            setup.rows, setup.draft = {}, False
            setup.save(game.metrics)
            measuring.write(game.metrics / "corners.json", json.dumps(fields.corners(field, setup.clicks)))
            job.do(steps.measure_field(game, field, calibration, setup))
            return "The field is measured. Check that it fits."

        self.begin(work, lambda job: self.check_field(game, calibration, length))

    def check_field(self, game, calibration, length: float) -> None:
        views = json.loads((game.metrics / "views.json").read_text(encoding="utf-8"))
        dialog = QDialog(self)
        dialog.setWindowTitle("Does this fit?")
        dialog.resize(1340, 560 if len(views) == 1 else 820)
        inside = QWidget()
        column = QVBoxLayout(inside)
        for view in views:
            if len(views) > 1:
                column.addWidget(QLabel(f"The camera was moved. From {measuring.clock(view['from'])} to {measuring.clock(view['to'])}:"))
            picture = QLabel()
            picture.setPixmap(QPixmap(str(game.metrics / view["folder"] / "map.png")).scaledToWidth(1290, Qt.SmoothTransformation))
            column.addWidget(picture)
        area = QScrollArea()
        area.setWidget(inside)
        text = QLabel(
            "The <b>yellow outline</b> should lie on the edge of the field, and the <b>thin pink lines</b> should run in the "
            "same directions as the painted ones, every 5 yards. If they're crooked, mark the spots again."
        )
        text.setWordWrap(True)
        buttons = QDialogButtonBox()
        buttons.addButton("It fits", QDialogButtonBox.AcceptRole)
        buttons.addButton("Mark the spots again", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(text)
        layout.addWidget(area)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted:
            for name in ("map.png", "map.npz", "field.json"):  # the last one says that the field is marked
                shutil.copyfile(game.metrics / views[0]["folder"] / name, game.metrics / name)
            self.said.setText("The field is marked. Next: tick what to measure and click Start. Finding the players takes about as long as the game.")
            self.show_game()
        else:
            self.click_corners(game, calibration, length)

    def name_players(self) -> None:
        game = self.selected()[0]

        def work(job) -> str:
            job.result = video_minutes(game.stitched) * 60
            if not game.close_ups_made:
                steps.check_tools()
                job.do(steps.close_ups(game))
            return "Name the players."

        self.begin(work, lambda job: self.say_who(game, job.result))

    def position_map(self) -> None:
        game = self.selected()[0]

        def work(job) -> str:
            if not game.position_map_made:
                steps.check_tools()
                job.do(steps.positions(game, measuring.Setup.load(game.metrics).defended))
            return "Ready"

        self.begin(work, lambda job: self.show_position_map(game))

    def show_position_map(self, game) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Position map: {game.title}")
        dialog.resize(1300, 860)
        picture = QLabel()
        picture.setPixmap(QPixmap(str(game.metrics / "positions.png")).scaledToWidth(1250, Qt.SmoothTransformation))
        area = QScrollArea()
        area.setWidget(picture)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(area)
        layout.addWidget(buttons)
        dialog.exec()

    def mark_ball(self) -> None:
        """In a window of its own, so it can be used while the players are being searched."""
        game = self.selected()[0]
        try:
            from soccervideo.ball_screen import BallScreen

            if self.ball_screen is not None:
                self.ball_screen.close()
            field = measuring.Setup.load(game.metrics).field
            self.ball_screen = screen = BallScreen(game.title, game.stitched, game.metrics, field, self)
        except (ImportError, OSError, ValueError, KeyError) as exc:  # Unclear is a ValueError
            QMessageBox.warning(self, "Ball and shots", f"This can't be opened: {exc}")
            return

        def gone() -> None:
            if self.ball_screen is screen:
                self.ball_screen = None

        screen.destroyed.connect(gone)
        screen.changed.connect(self.show_game)
        screen.show()

    def say_who(self, game, length: float) -> None:
        from soccervideo.names_dialog import NamesDialog

        setup, file = measuring.Setup.load(game.metrics), game.metrics / "names.txt"
        if not setup.players and not file.is_file():
            setup.players = measuring.last_players([g for g in self.games if g.folder != game.folder], setup.field)
        try:
            halftime = json.loads((game.metrics / "halftime.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            halftime = None
        dialog = NamesDialog(game.title, game.metrics, setup, length, halftime, self)
        how = dialog.exec()
        if how == dialog.LATER:
            dialog.setup.save(game.metrics)
            self.said.setText("Saved. Click Name the players... to go on.")
        if how != dialog.SORT:
            return
        rows, setup, fixes = dialog.named(), dialog.setup, dialog.fixes

        def work(job) -> str:
            steps.check_tools()
            measuring.write_names(file, rows, setup)
            setup.save(game.metrics)
            job.do(steps.sort_players(game, fixes))
            return "The players are sorted. Check the result, and correct pictures that are in the wrong row."

        self.begin(work, lambda job: self.say_who(game, length))
