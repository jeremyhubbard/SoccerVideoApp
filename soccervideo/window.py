"""The main window. Games: a list on the left, what to do with them on the right. Tests: see tests_tab.py."""

from __future__ import annotations

import re
import shutil
import time
import traceback
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFontDatabase, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from soccervideo import ball, games, pi, results, steps
from soccervideo.camera_dialog import CameraDialog
from soccervideo.measure_screens import MeasureScreens
from soccervideo.pi import PiError, Stopped
from soccervideo.settings import Settings
from soccervideo.tests_tab import TestsTab, check_and_save
from soccervideo.work import Job, video_minutes

SHIRTS = ("white", "blue", "red", "dark")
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

        self.said = QLabel("Ready")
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
        self.stitch.setChecked("stitch" in self.settings.steps)
        self.calibration = QComboBox()
        self.calibrate_button = QPushButton("New calibration...")
        self.calibrate_button.clicked.connect(self.new_calibration)
        calibration = QHBoxLayout()
        calibration.setContentsMargins(24, 0, 0, 0)
        calibration.addWidget(QLabel("Calibration:"))
        calibration.addWidget(self.calibration, 1)
        calibration.addWidget(self.calibrate_button)

        self.metrics = {}
        layout = QVBoxLayout(box)
        layout.addWidget(self.stitch)
        layout.addLayout(calibration)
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
        layout.addWidget(self.start_button)
        self.fill_calibrations()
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
        self.calibrate_button.setEnabled(len(some) == 1 and not busy)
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

    def fill_calibrations(self, choose: str = "") -> None:
        choose = choose or self.settings.calibration
        self.calibration.clear()
        self.calibration.addItem("(choose one)", "")
        for name in steps.calibrations():
            self.calibration.addItem(name.removesuffix(".json"), name)
        self.calibration.setCurrentIndex(max(0, self.calibration.findData(choose)))

    def remember(self) -> None:
        self.settings.calibration = self.calibration.currentData() or ""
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
        some, calibration = self.selected(), self.calibration.currentData() or ""
        stitch, metrics = self.stitch.isChecked(), bool(self.chosen_metrics())
        team, keeper = self.team.currentText(), self.keeper.currentText()
        if not (stitch or metrics):
            QMessageBox.information(self, "Nothing to do", "Tick what to do first.")
            return
        self.remember()
        storage, flip, checked = self.settings.storage, self.settings.flip, []

        def work(job: Job) -> str:
            steps.check_tools()
            told = []
            for game in some:
                found = ""
                try:
                    if stitch and not game.stitched.is_file():
                        job.do(steps.stitch(game, calibration))
                        shutil.copyfile(steps.CALIBRATIONS / calibration, game.folder / "calibration.json")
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

    def new_calibration(self) -> None:
        game = self.selected()[0]
        dialog = QDialog(self)
        dialog.setWindowTitle("New calibration")
        name, moment = QLineEdit(game.session), QDoubleSpinBox(maximum=36000, value=12, suffix=" s", decimals=0)
        form = QFormLayout(dialog)
        text = QLabel(
            "Works out how the two pictures fit together. This is needed once, and again whenever the camera's "
            "lenses were moved. Pick a moment with lots of detail in the middle, but no players there."
        )
        text.setWordWrap(True)
        form.addRow(text)
        form.addRow("Name", name)
        form.addRow("Moment in the video", moment)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return
        file = re.sub(r"[^\w .-]", "_", name.text()).strip(" .") + ".json"
        if file == ".json" or (steps.CALIBRATIONS / file).exists():
            QMessageBox.information(self, "New calibration", "Choose a name that isn't used yet.")
            return

        def work(job: Job) -> str:
            steps.check_tools()
            for step in steps.calibrate(game, moment.value(), file):
                job.do(step)
            return "The calibration is ready. Check the preview."

        self.begin(work, lambda job: self.check_calibration(game, file))

    def check_calibration(self, game, file: str) -> None:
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
        layout.addWidget(QLabel("Look at the middle: lines should run straight on, and nobody should appear twice."))
        layout.addWidget(picture)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted:
            self.fill_calibrations(file)
            self.remember()
        else:
            (steps.CALIBRATIONS / file).unlink(missing_ok=True)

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
