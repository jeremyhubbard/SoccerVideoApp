"""The main window. Games: a list on the left, what to do with them on the right. Tests: see tests_tab.py."""

from __future__ import annotations

import shutil
import time
import traceback
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFontDatabase, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from soccervideo import ball, games, measuring, pi, results, steps
from soccervideo.camera_dialog import CameraDialog
from soccervideo.measure_screens import MeasureScreens
from soccervideo.pi import PiError, Stopped
from soccervideo.settings import SHIRTS, Settings, options_file
from soccervideo.tests_tab import TestsTab, check_and_save
from soccervideo.work import Job, video_minutes

_BYTES_PER_MINUTE = 91e6  # of a StereoRec recording


def gigabytes(size: float) -> str:
    return f"{size / 1e9:.1f} GB"


def shortened(titles: list, most: int = 10) -> str:
    more = [f"and {len(titles) - most} more"] if len(titles) > most else []
    return "\n".join(titles[:most] + more)


def filled_table(headings: list, rows: list) -> QTableWidget:
    table = QTableWidget()
    fill(table, headings, rows)
    table.verticalHeader().hide()
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.ExtendedSelection)
    table.horizontalHeader().setStretchLastSection(True)
    return table


def fill(table: QTableWidget, headings: list, rows: list) -> None:
    table.setColumnCount(len(headings))
    table.setHorizontalHeaderLabels(headings)
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            table.setItem(r, c, QTableWidgetItem(str(text)))
    table.resizeColumnsToContents()
    for c in range(len(headings) - 1):  # the last one takes what's left
        table.setColumnWidth(c, table.columnWidth(c) + 20)


class Window(MeasureScreens, QMainWindow):
    def __init__(self, settings: Settings | None = None):
        super().__init__()
        self.settings = settings or Settings.load()
        self.games: list = []
        self.job: Job | None = None
        self.setWindowTitle("Soccer Video")
        self.resize(1180, 760)

        self.storage = QLabel()
        self.storage.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.choose_storage_button = QPushButton("Choose folder...")
        self.choose_storage_button.clicked.connect(self.choose_storage)
        top = QHBoxLayout()
        top.addWidget(QLabel("Games are stored in:"))
        top.addWidget(self.storage, 1)
        top.addWidget(self.choose_storage_button)

        self.table = filled_table(["Game", "Size", "Status"], [])
        self.table.itemSelectionChanged.connect(self.show_game)
        self.table.itemDoubleClicked.connect(lambda item: self.play())
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.open_menu)
        self.player = self.ball_screen = None
        self.copy_button = QPushButton("Camera...")
        self.copy_button.setToolTip("Start or stop recording, or copy recordings to this computer")
        self.copy_button.clicked.connect(self.open_camera)
        self.play_button = QPushButton("Play")
        self.play_button.clicked.connect(self.play)
        self.rename_button = QPushButton("Rename...")
        self.rename_button.clicked.connect(self.rename)
        self.folder_button = QPushButton("Open folder")
        self.folder_button.clicked.connect(self.open_folder)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        buttons = QHBoxLayout()
        for button in (self.copy_button, self.play_button, self.rename_button, self.folder_button, self.refresh_button):
            buttons.addWidget(button)
        left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.table)
        column.addLayout(buttons)

        self.options = self._options()
        self.results = filled_table([], [])
        self.results.setSelectionMode(QAbstractItemView.NoSelection)
        self.notes = QLabel()
        self.notes.setWordWrap(True)
        right = QWidget()
        column = QVBoxLayout(right)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.options)
        column.addWidget(QLabel("<b>Results</b>"))
        column.addWidget(self.results, 1)
        column.addWidget(self.notes)
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([560, 620])
        self.tests = TestsTab(self)
        self.tabs = QTabWidget()
        self.tabs.addTab(split, "Games")
        self.tabs.addTab(self.tests, "Tests")

        self.said = QLabel(self.settings.problem or "Ready")
        self.said.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.stop_button = QPushButton("Stop")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop)
        self.details_button = QPushButton("Details")
        self.details_button.setCheckable(True)
        self.details = QPlainTextEdit(readOnly=True, maximumBlockCount=5000)
        self.details.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))  # some of it is in columns
        self.details.setVisible(False)
        self.details_button.toggled.connect(self.details.setVisible)
        bottom = QHBoxLayout()
        bottom.addWidget(self.bar, 1)
        bottom.addWidget(self.stop_button)
        bottom.addWidget(self.details_button)

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addLayout(top)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.said)
        layout.addLayout(bottom)
        layout.addWidget(self.details)
        self.setCentralWidget(page)
        self.refresh()

    def _options(self) -> QGroupBox:
        box = QGroupBox("What to do with the selected games")
        self.stitch = QCheckBox("Stitch the two pictures into one wide video, and check the recording")
        self.stitch.setToolTip("Every game is calibrated first, from its own recording. That takes less than a minute.")
        self.stitch.setChecked("stitch" in self.settings.steps)
        self.even_join = QCheckBox("Clean up the seam")
        self.even_join.setToolTip("Keeps people from jumping where the two pictures meet. Takes a little longer. Things right behind somebody very close can bend a little.")
        self.even_join.setChecked(self.settings.even_join)
        self.odd_outline = QCheckBox("Remove Edge Distortion (Odd Video Outline)")
        self.odd_outline.setToolTip(
            "People and lines keep their shape best, but the video has black, curved edges. Without this, the video is a full "
            "rectangle: the sides are enlarged to fill it, so long lines bend more, and people at the sides look larger."
        )
        self.odd_outline.setChecked(not self.settings.rectangle)
        self.options_button = QPushButton("Open the options file")
        self.options_button.setToolTip(
            "All options of both tabs, for your user account. The app saves them there when it closes. What you change in the "
            "file counts from the next start."
        )
        self.options_button.clicked.connect(self.open_options)

        self.metrics = {}
        usual, advanced = QWidget(), QWidget()
        layout = QVBoxLayout(advanced)
        layout.addWidget(self.odd_outline)
        layout.addWidget(self.even_join)
        layout.addStretch()
        layout.addWidget(self.options_button, 0, Qt.AlignLeft)
        layout = QVBoxLayout(usual)
        layout.addWidget(self.stitch)
        layout.addWidget(QLabel("Measure the players:"))
        for key, name in games.METRICS.items():
            self.metrics[key] = QCheckBox(name)
            self.metrics[key].setChecked("metrics" in self.settings.steps and key in self.settings.metrics)
            self.metrics[key].toggled.connect(self.show_game)
        for name in games.PLANNED:
            self.metrics[name] = QCheckBox(f"{name} (planned)")
            self.metrics[name].setEnabled(False)
        columns = QHBoxLayout()
        columns.setContentsMargins(24, 0, 0, 0)
        for some in (list(games.METRICS), list(games.PLANNED)):
            column = QVBoxLayout()
            for key in some:
                column.addWidget(self.metrics[key])
            columns.addLayout(column)
        layout.addLayout(columns)

        self.team, self.keeper = QComboBox(), QComboBox()
        self.team.addItems(SHIRTS)
        self.keeper.addItems(SHIRTS)
        self.team.setCurrentText(self.settings.team)
        self.keeper.setCurrentText(self.settings.keeper)
        shirts = QHBoxLayout()
        shirts.setContentsMargins(24, 0, 0, 0)
        for text, choice in (("Our shirts:", self.team), ("Our goalkeeper:", self.keeper)):
            shirts.addWidget(QLabel(text))
            shirts.addWidget(choice)
        shirts.addStretch()
        layout.addLayout(shirts)
        self.field_button = QPushButton("Mark the field...")
        self.field_button.setToolTip("Once per game, before the players are searched")
        self.field_button.clicked.connect(self.mark_field)
        self.names_button = QPushButton("Name the players...")
        self.names_button.setToolTip("After the players are found: say who is who, and correct the result")
        self.names_button.clicked.connect(self.name_players)
        screens = QHBoxLayout()
        screens.setContentsMargins(24, 0, 0, 0)
        screens.addWidget(self.field_button)
        screens.addWidget(self.names_button)
        self.map_button = QPushButton("Position map...")
        self.map_button.setToolTip("Where on the field each player spent their time")
        self.map_button.clicked.connect(self.position_map)
        screens.addWidget(self.map_button)
        self.ball_button = QPushButton("Ball and shots...")
        self.ball_button.setToolTip("Watch the game, and click when and where the ball is won, lost and shot")
        self.ball_button.clicked.connect(self.mark_ball)
        screens.addWidget(self.ball_button)
        screens.addStretch()
        layout.addLayout(screens)
        self.start_button = QPushButton("Start")
        self.start_button.clicked.connect(self.process)
        self.option_tabs = QTabWidget()
        self.option_tabs.addTab(usual, "Options")
        self.option_tabs.addTab(advanced, "Advanced options")
        layout = QVBoxLayout(box)
        layout.addWidget(self.option_tabs)
        layout.addWidget(self.start_button)  # below both
        return box

    # -- what's on screen ----------------------------------------------------

    def refresh(self) -> None:
        chosen = {game.folder for game in self.selected()}
        self.storage.setText(self.settings.storage or "not chosen yet")
        self.games = games.find_games(self.settings.storage)
        fill(self.table, ["Game", "Size", "Status"], [[g.title, gigabytes(g.size), g.status] for g in self.games])
        self.table.clearSelection()
        self.table.setSelectionMode(QAbstractItemView.MultiSelection)
        for row, game in enumerate(self.games):
            if game.folder in chosen:
                self.table.selectRow(row)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tests.refresh(self.games, self.job is not None)
        self.show_game()

    def selected(self) -> list:
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        return [self.games[row] for row in rows if row < len(self.games)]

    def chosen_metrics(self) -> list:
        return [key for key in games.METRICS if self.metrics[key].isChecked()]

    def show_game(self) -> None:
        """The results of the selected game, with the ticked metrics."""
        busy = self.job is not None
        some = self.selected()
        self.start_button.setEnabled(bool(some) and not busy)
        self.rename_button.setEnabled(len(some) == 1 and not busy)
        self.play_button.setEnabled(len(some) == 1 and bool(some[0].playable()))
        self.field_button.setEnabled(len(some) == 1 and not busy and some[0].stitched.is_file())
        self.names_button.setEnabled(len(some) == 1 and not busy and (some[0].metrics / "game.txt").is_file())
        self.map_button.setEnabled(len(some) == 1 and not busy and (some[0].metrics / "final.npz").is_file())
        self.ball_button.setEnabled(len(some) == 1 and some[0].stitched.is_file())
        for button in (self.copy_button, self.choose_storage_button, self.refresh_button):
            button.setEnabled(not busy)
        fill(self.results, [], [])
        self.notes.setText("")
        if len(some) != 1:
            self.notes.setText("Select one game to see its results." if self.games else "No games in this folder yet.")
            return
        clicked = [text for text in [ball.summary(some[0].metrics)] if text]
        final, first = some[0].metrics / "final.txt", some[0].metrics / "game.txt"
        file = final if final.is_file() else first
        if not file.is_file():
            self.notes.setText("\n".join(["This game hasn't been measured yet.", *clicked]))
            return
        players, notes = games.read_results(file)
        fill(self.results, *games.table(players, self.chosen_metrics()))
        if file == first:
            notes.insert(0, "The players don't have names yet, so one player can be in several rows.")
        self.notes.setText("\n".join(notes + clicked))

    def remember(self) -> None:
        self.settings.even_join = self.even_join.isChecked()
        self.settings.rectangle = not self.odd_outline.isChecked()
        self.settings.steps = (["stitch"] if self.stitch.isChecked() else []) + (["metrics"] if self.chosen_metrics() else [])
        self.settings.metrics = self.chosen_metrics() or self.settings.metrics
        self.settings.team, self.settings.keeper = self.team.currentText(), self.keeper.currentText()
        try:
            self.settings.save()
        except OSError as exc:
            self.details.appendPlainText(f"Could not save the settings: {exc}")

    # -- jobs ----------------------------------------------------------------

    def begin(self, work, then=None) -> None:
        """Run work(job) in the background, then then(job) if it went well."""
        self.job = job = Job(work, self)
        job.progress.connect(self.show_progress)
        job.line.connect(self.details.appendPlainText)

        def ended(well: bool, text: str) -> None:
            job.wait()
            self.job = None
            self.stop_button.setEnabled(False)
            self.bar.setRange(0, 1000)
            self.bar.setValue(1000 if well else 0)
            self.said.setText(text)
            self.details.appendPlainText(text)
            self.refresh()
            if well and then:
                then(job)

        job.ended.connect(ended)
        self.stop_button.setEnabled(True)
        self.tests.enable(True)
        self.show_game()
        job.start()

    def show_details(self, text: str) -> None:
        """Open the Details panel with this text, from its first line."""
        self.details_button.setChecked(True)
        self.details.appendPlainText(text)
        document = self.details.document()
        start = document.findBlockByNumber(max(0, document.blockCount() - text.count("\n") - 1))
        self.details.moveCursor(QTextCursor.End)
        self.details.setTextCursor(QTextCursor(start))

    def show_progress(self, fraction: float, text: str) -> None:
        self.said.setText(text)
        self.bar.setRange(0, 1000 if fraction >= 0 else 0)  # 0 to 0 shows "busy"
        if fraction >= 0:
            self.bar.setValue(int(fraction * 1000))

    def stop(self) -> None:
        if self.job is not None:
            self.said.setText("Stopping...")
            self.stop_button.setEnabled(False)
            self.job.stop()

    def process(self) -> None:
        stitch, metrics = self.stitch.isChecked(), bool(self.chosen_metrics())
        if not (stitch or metrics):
            QMessageBox.information(self, "Nothing to do", "Tick what to do first.")
            return
        self.process_games(self.selected(), stitch, metrics)

    def process_games(self, some: list, stitch: bool, metrics: bool, again: bool = False) -> None:
        """again: also stitch games that are stitched already. The old video stays until the new one is complete."""
        even_join, rectangle = self.even_join.isChecked(), not self.odd_outline.isChecked()
        team, keeper = self.team.currentText(), self.keeper.currentText()
        self.remember()
        storage, flip, checked = self.settings.storage, self.settings.flip, []

        def work(job: Job) -> str:
            steps.check_tools()
            told = []
            for game in some:
                found = ""
                try:
                    if stitch and (again or not game.stitched.is_file()):
                        self.calibrate(job, game)
                        job.do(steps.shape(steps.next_calibration(game), rectangle))
                        job.do(steps.stitch(game, even_join))
                        steps.next_calibration(game).replace(game.folder / "calibration.json")
                        found = self.check_stitched(job, storage, game, flip)
                        checked.append(game)
                    if metrics:
                        for step in steps.metrics(game, team, keeper, video_minutes(game.stitched)):
                            job.do(step)
                        if not game.players_named:
                            told.append(f"{game.title}: the players are found, but don't have names yet. Click Name the players...{found}")
                            continue
                    told.append(f"{game.title}: done.{found}")
                except steps.NotReady as exc:  # the other games can still go on
                    told.append(f"{game.title}: {exc}{found}")
            return "\n".join(told)

        self.begin(work, lambda job: self.tests.load(newest=True) if checked else None)

    @staticmethod
    def check_stitched(job: Job, storage: str, game, flip: bool) -> str:
        """Check the recording of a game that was just stitched. Returns what to tell the user about it.

        After stitching, so the video is there whatever happens here. Measuring goes on in any case.
        """
        try:
            level = results.worst(check_and_save(job, storage, game, flip))
        except Stopped:
            raise PiError(
                f"Stopped. {game.title} is stitched, but its recording isn't checked. You can still do that on the Tests tab."
            ) from None
        except Exception as exc:
            job.line.emit(traceback.format_exc())
            return f" Checking the recording didn't work: {exc}"
        return {
            results.OK: " The recording is fine.",
            results.LOOK: " Take a look at what the check of the recording found, on the Tests tab.",
            results.BAD: " The check found problems in the recording: see the Tests tab.",
        }[level]

    @staticmethod
    def calibrate(job: Job, game) -> None:
        """Every game gets its own calibration. One that's there already was made by hand, or stitching was stopped."""
        if steps.next_calibration(game).is_file():
            job.line.emit("Using the calibration that was made for this game before.")
            return
        step = steps.calibrate(game)  # says itself if videos are missing
        try:
            job.do(step)
        except steps.NotReady as exc:
            raise steps.NotReady(f"{exc} Right-click on the game and choose Calibrate by hand.") from None

    def calibrate_by_hand(self, game) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Calibrate by hand: {game.title}")
        moment = QLineEdit("0:12")
        moment.setPlaceholderText("minutes:seconds, like 38:00")
        form = QFormLayout(dialog)
        text = QLabel(
            "Usually the app does this by itself when it stitches a game. If that doesn't work, or posts lean in the stitched "
            "video, choose the moment yourself. Pick one with lots of detail in the middle, but no players there. Posts or "
            "walls should be in the picture: they show what's upright."
        )
        text.setWordWrap(True)
        form.addRow(text)
        where = "the video"
        if len(game.videos) > 1:  # the time counts from the start of this part
            where = f"part {game.videos.index(steps.longest(game)) + 1} of {len(game.videos)}"
        form.addRow(f"Moment in {where} (min:sec)", moment)
        chosen = []

        def check() -> None:
            """Keeps the dialog open until the time can be used."""
            try:
                chosen[:] = [measuring.seconds(moment.text())]
            except measuring.Unclear as exc:
                QMessageBox.information(dialog, "Calibrate by hand", str(exc))
                return
            dialog.accept()

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(check)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return
        seconds, rectangle = chosen[0], not self.odd_outline.isChecked()  # not from the dialog: that's gone when the work runs

        def work(job: Job) -> str:
            steps.check_tools()
            for step in steps.calibrate_by_hand(game, seconds, rectangle):
                job.do(step)
            return "The calibration is ready. Check the preview."

        self.begin(work, lambda job: self.check_calibration(game))

    def check_calibration(self, game) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Does this fit?")
        picture = QLabel()
        picture.setPixmap(QPixmap(str(steps.preview_file(game))).scaledToWidth(1100, Qt.SmoothTransformation))
        buttons = QDialogButtonBox()
        buttons.addButton("Use this calibration", QDialogButtonBox.AcceptRole)
        buttons.addButton("Throw it away", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(
            "Look at the middle: lines should run straight on, and nobody should appear twice. Posts and walls should "
            "stand upright. Black corners are normal: without them, parts of the field would be missing."
        ))
        layout.addWidget(picture)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted:
            steps.trial(game).replace(steps.next_calibration(game))
            again = "Stitch again" if game.stitched.is_file() else "Stitch"
            self.said.setText(f"The calibration is saved. Right-click on the game and choose {again} to use it.")
        else:
            steps.trial(game).unlink(missing_ok=True)
            self.said.setText("The calibration was thrown away.")

    # -- right click on a game -----------------------------------------------

    def open_menu(self, spot) -> None:
        if self.table.itemAt(spot) is None:  # below the last game
            return
        menu = self.game_menu()
        menu.exec(self.table.viewport().mapToGlobal(spot))
        menu.deleteLater()

    def game_menu(self) -> QMenu:
        """What can be done with the selected games. What can't be done right now is grey."""
        some, free = self.selected(), self.job is None
        one = len(some) == 1
        to_stitch = [game for game in some if not game.stitched.is_file() and not game.missing]
        stitched = [game for game in some if game.stitched.is_file()]
        menu = QMenu(self)

        def add(text: str, act, possible: bool):
            action = menu.addAction(text.replace("&", "&&"))
            action.triggered.connect(lambda: act())
            action.setEnabled(possible)
            return action

        menu.setDefaultAction(add("Play", self.play, one and bool(some[0].playable())))
        menu.addSeparator()
        if to_stitch or not stitched:
            add("Stitch", lambda: self.process_games(to_stitch, True, False), free and bool(to_stitch))
        if stitched:
            again = [game for game in stitched if not game.missing]
            add("Stitch again...", lambda: self.stitch_again(again), free and bool(again))
        add("Calibrate by hand...", lambda: self.calibrate_by_hand(some[0]), free and one and not some[0].missing)
        add("Check the recording", lambda: self.check_game(some[0]), free and one and len(some[0].missing) < len(some[0].videos))
        menu.addSeparator()
        add("Rename...", self.rename, free and one)
        add("Open folder", self.open_folder, one)
        add("Stitching speed", lambda: self.open_notes(some[0]), one and steps.stitching_notes(some[0]).is_file())
        menu.addSeparator()
        add("Delete the stitched video...", lambda: self.delete_stitched(stitched), free and bool(stitched))
        add("Delete the game..." if one else f"Delete {len(some)} games...", lambda: self.delete_games(some), free and bool(some))
        return menu

    def stitch_again(self, some: list) -> None:
        if not self.confirm_stitch_again([game.title for game in some]):
            return
        for screen in (self.player, self.ball_screen):  # Windows can't replace a video that's open
            if screen is not None:
                screen.close()
        self.process_games(some, True, False, again=True)

    def confirm_stitch_again(self, titles: list) -> bool:
        box = QMessageBox(QMessageBox.Question, "Stitch again", "Calibrate and stitch again?", parent=self)
        box.setInformativeText(
            f"{shortened(titles)}\n\nThe new video replaces the old one once it's complete. Until then the old one stays, also "
            "if you stop. Don't have it open when stitching ends, or it can't be replaced.\n\nField marks, measurements and "
            "ball positions stay as they are. They were made in the old video and don't fit the new one: mark the field again."
        )
        yes = box.addButton("Stitch again", QMessageBox.AcceptRole)
        box.setDefaultButton(box.addButton(QMessageBox.Cancel))
        box.exec()
        return box.clickedButton() is yes

    def check_game(self, game) -> None:
        self.tests.choose(game.folder)
        self.tabs.setCurrentWidget(self.tests)  # the result is shown there
        self.tests.check_recording()

    def delete_stitched(self, some: list) -> None:
        self.recycle(
            "Delete the stitched video", [(game.title, game.stitched) for game in some],
            "The recordings and the measurements stay, so you can stitch again. Then mark the "
            "field again too: the old marks won't fit.",
        )

    def delete_games(self, some: list) -> None:
        self.recycle(
            "Delete from this computer", [(game.title, game.folder) for game in some],
            "This is everything in the game's folder: the recording, the stitched video and the measurements. "
            "Recordings on the camera stay. If you already deleted them there, these are the only copies.",
        )

    def recycle(self, heading: str, some: list, text: str) -> None:
        """some: (title, file or folder). Asks first."""
        try:
            size = sum(games.size_of(path) for _, path in some)
        except OSError as exc:
            QMessageBox.warning(self, heading, f"This can't be read: {exc}")
            return
        if not self.confirm_recycle(heading, [title for title, _ in some], size, text):
            return
        for screen in (self.player, self.ball_screen):  # Windows can't move a video that's open
            if screen is not None:
                screen.close()
        failed = [title for title, path in some if not games.recycle(path)]
        self.said.setText(f"Moved {len(some) - len(failed)} of {len(some)} to the recycle bin.")
        self.refresh()
        if failed:
            QMessageBox.warning(
                self, heading,
                f"These couldn't be moved to the recycle bin:\n\n{shortened(failed)}\n\nMaybe a file is open in another "
                "program, or this drive has no recycle bin. You can still delete them yourself with Open folder.",
            )

    def confirm_recycle(self, heading: str, titles: list, size: float, text: str) -> bool:
        box = QMessageBox(QMessageBox.Warning, heading, f"Move {gigabytes(size)} to the recycle bin?", parent=self)
        box.setInformativeText(
            f"{shortened(titles)}\n\n{text}\n\nThe space is free once you empty the recycle bin. Videos that are too large "
            "for the recycle bin may be deleted for good."
        )
        yes = box.addButton("Delete", QMessageBox.DestructiveRole)
        box.setDefaultButton(box.addButton(QMessageBox.Cancel))
        box.exec()
        return box.clickedButton() is yes

    # -- copying -------------------------------------------------------------

    def choose_storage(self) -> bool:
        folder = QFileDialog.getExistingDirectory(self, "Where should the games be stored?", self.settings.storage)
        if folder:
            self.settings.storage = str(Path(folder))
            self.remember()
            self.refresh()
        return bool(folder)

    def open_folder(self) -> None:
        some = self.selected()
        folder = some[0].folder if some else self.settings.storage
        if str(folder):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def open_options(self) -> None:
        self.remember()  # so that it shows what's on screen
        file = options_file()
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(file))):  # no program for this kind of file
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(file.parent)))

    def open_notes(self, game) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(steps.stitching_notes(game))))

    def play(self) -> None:
        some = self.selected()
        videos = some[0].playable() if len(some) == 1 else []
        if not videos:
            return
        try:
            from soccervideo.player import Player
        except ImportError as exc:  # installed before there was a player
            QMessageBox.information(self, "Play", f'The player isn\'t installed yet. Run "uv sync" in the app\'s folder. ({exc})')
            return
        if self.player is not None:
            self.player.close()
        self.player = player = Player(some[0].title, videos, self.settings.flip, self.settings.widen, self)

        def gone() -> None:
            if self.player is player:
                self.player = None

        def flipped(on: bool) -> None:
            self.settings.flip = on
            self.remember()

        def widened(on: bool) -> None:
            self.settings.widen = on
            self.remember()

        player.destroyed.connect(gone)
        player.flipped.connect(flipped)
        player.widened.connect(widened)
        player.show()

    def rename(self) -> None:
        game = self.selected()[0]
        before = game.name or (game.folder.name if game.folder.name != game.session else "")
        text = "What should this game be called? Leave it empty for only the date and time."
        name, well = QInputDialog.getText(self, "Rename", text, text=before)
        if not well:
            return
        try:
            games.rename(game, name)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Rename", f"The name couldn't be saved: {exc}")
        self.refresh()

    def open_camera(self) -> None:
        dialog = CameraDialog(self.settings.pi_address, self.settings.pi_user, self)
        copy = dialog.exec() == QDialog.Accepted
        if dialog.worked:
            self.remember_login(dialog.worked, True)
        elif dialog.tried:
            self.remember_login(dialog.tried, False)
        if copy and (self.settings.storage or self.choose_storage()):
            self.copy_from_camera(dialog.login())

    def remember_login(self, login: tuple, works: bool) -> None:
        """One that may not work never replaces one that did."""
        if works or not self.settings.pi_works:
            self.settings.pi_address, self.settings.pi_user = login
            self.settings.pi_works = works
            self.remember()

    def record_here(self, minutes: int) -> None:
        """A test recording, straight from the camera to this computer. 0 minutes: until Stop."""
        if not self.settings.storage and not self.choose_storage():
            return
        try:
            camera = pi.Pi(self.settings.pi_address, self.settings.pi_user)
        except pi.PiError as exc:
            self.said.setText(str(exc))
            return
        storage = Path(self.settings.storage)
        folder = storage / games.TESTS / time.strftime("%Y%m%d_%H%M%S")

        def work(job: Job) -> str:
            need = (minutes or 10) * _BYTES_PER_MINUTE * 1.2
            if shutil.disk_usage(storage).free < need:
                raise pi.PiError(f"There isn't enough space in {storage}: {gigabytes(need)} is needed.")
            job.say(-1, "Starting the test recording...")

            def said(seconds: float, size: int) -> None:
                length = f"{int(seconds) // 60}:{int(seconds) % 60:02}"
                text = f"Recording to this computer: {length}" + (f" of {minutes}:00" if minutes else "") + f", {gigabytes(size)}"
                job.say(min(1, seconds / 60 / minutes) if minutes else -1, text)

            return camera.record_here(folder, minutes * 60, said, job.stopped)

        def select(job: Job) -> None:
            for row, game in enumerate(self.games):
                if game.folder == folder:
                    self.table.clearSelection()
                    self.table.selectRow(row)
            self.tests.choose(folder)

        self.begin(work, select)

    def copy_from_camera(self, login: tuple) -> None:
        try:
            camera = pi.Pi(*login)
        except pi.PiError as exc:
            self.said.setText(str(exc))
            return
        self.remember_login(login, False)

        def work(job: Job) -> str:
            job.say(-1, "Asking the camera to stop recording...")
            try:
                camera.pause()
                job.result = camera.recordings()
            except pi.PiError:
                self._resume(camera)
                raise
            return "Choose what to copy."

        def answered(job: Job) -> None:
            self.remember_login(login, True)
            self.choose_recordings(camera, job.result)

        self.begin(work, answered)

    @staticmethod
    def _resume(camera: pi.Pi) -> None:
        try:
            camera.resume()
        except pi.PiError:
            pass  # the pause ends by itself after five minutes

    def choose_recordings(self, camera: pi.Pi, recordings: list) -> None:
        # Tests too: a rehearsal's recording is also on the camera. A game goes first if both are here.
        here = {game.session: game for game in sorted(self.games, key=lambda game: not game.is_test)}

        def complete(recording: dict) -> bool:
            game = here.get(recording["session"])
            return bool(game) and not game.missing and set(game.videos) >= {f["name"] for f in recording["files"]}

        def title(recording: dict) -> str:
            return games.Game(Path(recording["session"]), recording["session"], [], 0, [], False).title

        dialog = QDialog(self)
        dialog.setWindowTitle("Recordings on the camera")
        dialog.resize(640, 480)
        rows = [
            [
                title(r),
                f"{r['size'] / _BYTES_PER_MINUTE:.0f} min",
                gigabytes(r["size"]),
                "Already copied" if complete(r) else "",
            ]
            for r in recordings
        ]
        table = filled_table(["Recorded", "Length, about", "Size", ""], rows)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        buttons.addButton("Copy selected", QDialogButtonBox.AcceptRole).setDefault(True)
        delete_button = buttons.addButton("Delete from the camera...", QDialogButtonBox.ActionRole)
        delete_button.setAutoDefault(False)
        delete = []

        def selected() -> list:
            return [recordings[row] for row in sorted({index.row() for index in table.selectedIndexes()})]

        def ask_delete() -> None:
            some = selected()
            if not some:
                QMessageBox.information(dialog, "Delete from the camera", "Select the games to delete first.")
                return
            missing = [title(r) for r in some if not complete(r)]
            if missing:
                QMessageBox.information(
                    dialog, "Copy them first",
                    "These aren't completely on this computer, so they can't be deleted from the camera:\n\n"
                    + shortened(missing) + "\n\nCopy them first, or select only games that are already copied.",
                )
            elif self.confirm_delete(dialog, [title(r) for r in some], sum(r["size"] for r in some)):
                delete.extend(some)
                dialog.accept()

        delete_button.clicked.connect(ask_delete)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Select the games to copy or delete. Hold Ctrl to select several. Only copied games can be deleted." if recordings else "There are no recordings on the camera."))
        layout.addWidget(table)
        layout.addWidget(buttons)
        accepted = dialog.exec() == QDialog.Accepted
        if delete:
            self.delete_recordings(camera, [(r, title(r), here[r["session"]].folder) for r in delete])
            return
        chosen = selected()
        if not accepted or not chosen:
            self.begin(lambda job: self._resume(camera) or "Nothing copied.")
            return
        storage, total = Path(self.settings.storage), sum(r["size"] for r in chosen)

        def work(job: Job) -> str:
            before = 0
            try:
                if shutil.disk_usage(storage).free < total * 1.02:
                    raise pi.PiError(f"There isn't enough space in {storage}: {gigabytes(total)} is needed.")
                camera.pause()  # choosing may have taken longer than the pause lasts
                for number, recording in enumerate(chosen, 1):
                    def said(done: int, before=before, number=number) -> None:
                        text = f"Copying game {number} of {len(chosen)}: {gigabytes(before + done)} of {gigabytes(total)}"
                        job.say((before + done) / max(1, total), text)

                    known = here.get(recording["session"])
                    camera.copy(recording, storage, said, job.stopped, known.folder if known else None)
                    before += recording["size"]
            finally:
                self._resume(camera)
            return "All videos are copied and checked. Switch the camera off before you unplug the cable, or it starts recording."

        self.begin(work)

    def confirm_delete(self, parent: QWidget, titles: list, size: float) -> bool:
        count = "this game" if len(titles) == 1 else f"these {len(titles)} games"
        box = QMessageBox(QMessageBox.Warning, "Delete from the camera", f"Delete {count} from the camera's USB drives?", parent=parent)
        box.setInformativeText(
            f"{shortened(titles)}\n\nThis frees {gigabytes(size)} and can't be undone. The copies on this computer stay, and will "
            "then be the only ones. They're first compared with the videos on the camera, which takes a few minutes per game."
        )
        yes = box.addButton("Delete", QMessageBox.DestructiveRole)
        box.setDefaultButton(box.addButton(QMessageBox.Cancel))
        box.exec()
        return box.clickedButton() is yes

    def delete_recordings(self, camera: pi.Pi, some: list) -> None:
        """some: (recording, title, folder of the copy)"""

        def work(job: Job) -> str:
            told, deleted, freed = [], 0, 0
            try:
                camera.pause()  # choosing may have taken longer than the pause lasts
                for number, (recording, title, folder) in enumerate(some):
                    def said(part: float, number=number) -> None:
                        job.say((number + part) / len(some), f"Comparing game {number + 1} of {len(some)} with its copy, then deleting it")

                    try:
                        camera.delete(recording, folder, said, job.stopped)
                    except pi.Stopped:
                        told.append("Stopped.")
                        break
                    except pi.PiError as exc:
                        told.append(f"{title}: {exc}")
                        continue
                    deleted, freed = deleted + 1, freed + recording["size"]
            finally:
                self._resume(camera)
            told.insert(0, f"Deleted {deleted} of {len(some)} from the camera ({gigabytes(freed)}). The copies are still on this computer.")
            if deleted < len(some):
                raise pi.PiError("\n".join(told))
            return told[0]

        self.begin(work)

    def closeEvent(self, event) -> None:
        if self.job is not None:
            answer = QMessageBox.question(self, "Still busy", "Stop and close? Next time it continues where it left off.")
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            job = self.job
            job.ended.disconnect()
            job.stop()
            job.wait(40000)
        for screen in (self.player, self.ball_screen):
            if screen is not None:
                screen.close()
        self.remember()
        event.accept()
