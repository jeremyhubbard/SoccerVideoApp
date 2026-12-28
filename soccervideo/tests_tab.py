"""The Tests tab: is the camera ready, is a recording good, and what earlier tests found."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QRect, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QScrollArea, QSplitter,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from soccervideo import check, check_details, drives, endurance, pi, ready, rehearsal, results
from soccervideo.graphs import Graphs

LENGTHS = {"1 minute": 1, "5 minutes": 5, "15 minutes": 15, "1 hour": 60, "Until I click Stop": 0}
ENDURANCE = {"2 hours, like a game": 120, "1 hour": 60, "20 minutes": 20, "3 hours": 180}
_COLORS = {results.OK: "#2e9e4f", results.LOOK: "#c77d00", results.BAD: "#d03b3b"}
_KINDS = {
    "ready": "Ready for the game?", "recording": "Recording", "rehearsal": "Field rehearsal", "endurance": "Endurance test",
    "speed": "Drive speed", "backup": "Pulling out a drive",
}
_NEXT = (
    " Now switch the camera off (Camera..., More) before you unplug the cable. At the field, wait until its LED is red: "
    "then it's recording."
)


def summary(kind: str, some: list) -> str:
    level = results.worst(some)
    names = ", ".join(dict.fromkeys(result.what for result in some if result.level == level))
    if kind == "ready":
        return {
            results.OK: "Ready for the game.",
            results.LOOK: f"It can record, but take a look at: {names}.",
            results.BAD: f"Not ready. Problem with: {names}.",
        }[level]
    if kind == "rehearsal":
        return {
            results.OK: "The rehearsal went well: the camera recorded by itself, and the recording is fine.",
            results.LOOK: f"The rehearsal went well, but take a look at: {names}.",
            results.BAD: f"The rehearsal didn't go well. Problem with: {names}.",
        }[level]
    if kind == "endurance":
        return {
            results.OK: "The camera kept going without any problem.",
            results.LOOK: f"The camera kept going, but take a look at: {names}.",
            results.BAD: f"Something went wrong during the test: {names}.",
        }[level]
    if kind == "speed":
        return {
            results.OK: "The drives are fast enough.",
            results.LOOK: f"Take a look at: {names}.",
            results.BAD: f"Problem with: {names}.",
        }[level]
    if kind == "backup":
        return {
            results.OK: "The backup works: the camera went on with the other drive by itself.",
            results.LOOK: f"The test is done, but take a look at: {names}.",
            results.BAD: f"Something went wrong when the drive was pulled out: {names}.",
        }[level]
    return {
        results.OK: "This recording is fine.",
        results.LOOK: f"This recording can be used, but take a look at: {names}.",
        results.BAD: f"Something is wrong with this recording: {names}.",
    }[level]


def run_and_save(job, storage: str, kind: str, title: str, test: Callable, samples: list = ()) -> list:
    """test(job, picture file, parts) returns the results, and adds a check.Part for each video to parts.

    The results are saved, with everything that was measured in the videos as text, which also goes to Details.
    """
    stem, parts = results.new_stem(storage, kind), []
    picture = results.picture_file(storage, stem)
    try:
        some = test(job, picture, parts)
        text = check_details.text(title or _KINDS[kind], parts) if parts else ""
        results.save(storage, stem, title, some, samples, text)
    except BaseException:
        picture.unlink(missing_ok=True)
        raise
    if text:
        job.line.emit(text)
    return some


def check_and_save(job, storage: str, game, flip: bool) -> list:
    """Check a recording. Its result is then in the list on the Tests tab."""
    return run_and_save(
        job, storage, "recording", game.title,
        lambda job, picture, parts: check.recording(game, job.say, job.stopped, picture, flip, parts),
    )


class PictureBox(QWidget):
    """A picture as large as fits. Clicking opens the file."""

    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(140)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Click to open it")
        self.pixmap = QPixmap()

    def show_file(self, file: Path | None) -> None:
        self.pixmap = QPixmap(str(file)) if file else QPixmap()
        self.setVisible(not self.pixmap.isNull())
        self.update()

    def paintEvent(self, event) -> None:
        if self.pixmap.isNull():
            return
        size = self.pixmap.size().scaled(self.size(), Qt.KeepAspectRatio)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawPixmap(QRect((self.width() - size.width()) // 2, 0, size.width(), size.height()), self.pixmap)

    def mouseReleaseEvent(self, event) -> None:
        self.clicked.emit()


def _table(headings: list, choose: bool) -> QTableWidget:
    table = QTableWidget(0, len(headings))
    table.setHorizontalHeaderLabels(headings)
    table.verticalHeader().hide()
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection if choose else QAbstractItemView.NoSelection)
    table.horizontalHeader().setStretchLastSection(True)
    table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)  # room for texts of several lines
    return table


def _fit(table: QTableWidget) -> None:
    """Every column as wide as its texts, with some air: without it, short texts get cut off."""
    for column in range(table.columnCount() - 1):
        table.setColumnWidth(column, max(table.sizeHintForColumn(column), table.horizontalHeader().sectionSizeHint(column)) + 16)


def _level_item(level: str) -> QTableWidgetItem:
    item = QTableWidgetItem(results.WORDS[level])
    item.setForeground(QColor(_COLORS[level]))
    return item


class TestsTab(QWidget):
    sampled = Signal(list)  # during an endurance test, from its thread

    def __init__(self, window):
        super().__init__()
        self.window_ = window  # for its settings, and to run jobs
        self.games: list = []
        self.reports: list = []

        self.ready_button = QPushButton("Check the camera")
        self.ready_button.clicked.connect(self.check_ready)
        self.rehearse_button = QPushButton("Start the rehearsal...")
        self.rehearse_button.clicked.connect(self.rehearse)
        self.endurance_length = QComboBox()
        self.endurance_length.addItems(list(ENDURANCE))
        self.endurance_button = QPushButton("Start the test...")
        self.endurance_button.clicked.connect(self.endure)
        self.sampled.connect(self.show_live)
        self.speed_button = QPushButton("Measure the speed")
        self.speed_button.clicked.connect(self.measure_speed)
        self.pull_button = QPushButton("Pull out a drive...")
        self.pull_button.clicked.connect(self.pull_drive)
        self.recording = QComboBox()
        self.check_button = QPushButton("Check this recording")
        self.check_button.clicked.connect(self.check_recording)
        self.length = QComboBox()
        self.length.addItems(list(LENGTHS))
        self.record_button = QPushButton("Record to this computer")
        self.record_button.clicked.connect(lambda: window.record_here(LENGTHS[self.length.currentText()]))

        left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        for title, text, widgets in (
            (
                "Ready for the game?",
                "With the camera connected: checks its drives, microphone, power and software, and makes a 10-second test "
                "recording. Nothing is stored on its drives.",
                (self.ready_button,),
            ),
            (
                "Field rehearsal",
                "Like at a game: the camera starts without a network and has to record by itself. The app says what to do, "
                "and checks the recording afterwards. Takes about 6 minutes.",
                (self.rehearse_button,),
            ),
            (
                "Endurance test",
                "A normal recording on the camera's drives, as long as a game. Shows the temperature, the frame rate and "
                "whether the drive keeps up.",
                (self.endurance_length, self.endurance_button),
            ),
            (
                "Drive test",
                "Are the camera's USB drives fast enough (2 minutes)? And does the camera go on with the other drive if "
                "one is pulled out (6 minutes, the app says what to do)?",
                (self.speed_button, self.pull_button),
            ),
            (
                "Check a recording",
                "Looks for gaps, damage, missing sound and a covered lens. Takes about 5 minutes for a whole game. Full "
                "report then shows every measurement and every skip. Stitching a game does this by itself.",
                (self.recording, self.check_button),
            ),
            (
                "Record to this computer",
                "The camera sends the video straight here, for testing. Nothing is stored on its drives. If the connection "
                "drops, the recording stops.",
                (self.length, self.record_button),
            ),
        ):
            box = QGroupBox(title)
            inside = QVBoxLayout(box)
            label = QLabel(text)
            label.setWordWrap(True)
            inside.addWidget(label)
            row = QHBoxLayout()
            for widget in widgets:
                row.addWidget(widget, 1)
            inside.addLayout(row)
            column.addWidget(box)
        column.addStretch()
        scroll = QScrollArea()  # or the texts get cut off when the window isn't high enough
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidgetResizable(True)
        scroll.setWidget(left)
        for part in (left, scroll.viewport()):  # they'd be gray on the white tab
            part.setAutoFillBackground(False)

        self.guide = QLabel()  # what the user has to do during a rehearsal
        self.guide.setWordWrap(True)
        self.guide.setStyleSheet("font-size: 13pt; padding: 12px; border: 2px solid #2a78d6; border-radius: 6px;")
        self.guide.hide()
        self.history = _table(["When", "Test", "Result"], True)
        self.history.itemSelectionChanged.connect(self.show_report)
        self.said = QLabel()
        self.said.setWordWrap(True)
        self.report_button = QPushButton("Full report")
        self.report_button.setToolTip("Everything that was measured in the video, with every skip")
        self.report_button.clicked.connect(self.open_report)
        self.found = _table(["Result", "What", "Details"], False)
        self.picture = PictureBox()
        self.picture.clicked.connect(self.open_picture)
        right = QWidget()
        column = QVBoxLayout(right)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.guide)
        column.addWidget(QLabel("<b>Test results</b>"))
        column.addWidget(self.history, 2)
        row = QHBoxLayout()
        row.addWidget(self.said, 1)
        row.addWidget(self.report_button)
        column.addLayout(row)
        column.addWidget(self.found, 4)
        column.addWidget(self.picture, 3)
        self.graphs = Graphs()
        column.addWidget(self.graphs, 6)
        split = QSplitter()
        split.addWidget(scroll)
        split.addWidget(right)
        split.setSizes([380, 800])
        layout = QHBoxLayout(self)
        layout.addWidget(split)

    # -- what's on screen

    def refresh(self, all_games: list, busy: bool) -> None:
        """The window calls this whenever something may have changed."""
        chosen = self.recording.currentData()
        self.games = [game for game in all_games if len(game.missing) < len(game.videos)]
        self.recording.clear()
        for game in self.games:
            self.recording.addItem(game.title, str(game.folder))
        self.recording.setCurrentIndex(max(0, self.recording.findData(chosen)) if self.games else -1)
        self.enable(busy)
        self.load()

    def enable(self, busy: bool) -> None:
        self.ready_button.setEnabled(not busy)
        self.rehearse_button.setEnabled(not busy)
        self.endurance_button.setEnabled(not busy)
        self.speed_button.setEnabled(not busy)
        self.pull_button.setEnabled(not busy)
        self.record_button.setEnabled(not busy)
        self.check_button.setEnabled(not busy and bool(self.games))

    def choose(self, folder: Path) -> None:
        self.recording.setCurrentIndex(max(0, self.recording.findData(str(folder))))

    def load(self, newest: bool = False) -> None:
        """Show the list of earlier tests. The selected one stays selected, unless newest is wanted."""
        row = self.history.currentRow()
        before = self.reports[row] if 0 <= row < len(self.reports) else None
        self.reports = results.load(self.window_.settings.storage)
        self.history.setRowCount(len(self.reports))
        for row, report in enumerate(self.reports):
            kind = _KINDS.get(report.kind, report.kind)
            self.history.setItem(row, 0, QTableWidgetItem(report.when))
            self.history.setItem(row, 1, QTableWidgetItem(f"{kind}: {report.title}" if report.title else kind))
            self.history.setItem(row, 2, _level_item(report.level))
        _fit(self.history)
        self.history.clearSelection()
        if self.reports:
            self.history.selectRow(0 if newest or before not in self.reports else self.reports.index(before))
        self.show_report()

    def report(self) -> results.Report | None:
        rows = {index.row() for index in self.history.selectedIndexes()}
        return self.reports[rows.pop()] if len(rows) == 1 else None

    def show_report(self) -> None:
        report = self.report()
        some = report.results if report else []
        self.said.setText(summary(report.kind, some) if report else "No tests yet.")
        self.found.setRowCount(len(some))
        for row, result in enumerate(some):
            self.found.setItem(row, 0, _level_item(result.level))
            self.found.setItem(row, 1, QTableWidgetItem(result.what))
            self.found.setItem(row, 2, QTableWidgetItem(result.detail))
        _fit(self.found)
        self.report_button.setVisible(bool(report and report.text))
        self.picture.show_file(report.picture if report else None)
        self.graphs.show_samples(report.samples if report else [])

    def show_live(self, samples: list) -> None:
        self.said.setText("Endurance test: this is how it's going right now.")
        self.found.setRowCount(0)
        self.report_button.hide()
        self.picture.show_file(None)
        self.graphs.show_samples(samples)

    def open_report(self) -> None:
        report = self.report()
        if report and report.text:
            self.window_.show_details(report.text)

    def open_picture(self) -> None:
        report = self.report()
        if report and report.picture:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(report.picture)))

    # -- the tests

    def run_test(self, kind: str, title: str, test: Callable, samples: list = ()) -> None:
        """See run_and_save(). The results are shown, with the samples it collected."""
        settings = self.window_.settings
        if not settings.storage and not self.window_.choose_storage():
            return
        storage = settings.storage

        def work(job) -> str:
            try:
                some = run_and_save(job, storage, kind, title, test, samples)
            except pi.Stopped:
                raise pi.PiError("Stopped.") from None
            text = summary(kind, some)
            return text + _NEXT if kind == "ready" and results.worst(some) != results.BAD else text

        self.window_.begin(work, lambda job: self.load(newest=True))

    def check_recording(self) -> None:
        game, flip = self.games[self.recording.currentIndex()], self.window_.settings.flip

        def test(job, picture: Path, parts: list) -> list:
            return check.recording(game, job.say, job.stopped, picture, flip, parts)

        self.run_test("recording", game.title, test)

    def camera(self) -> pi.Pi | None:
        try:
            return pi.Pi(self.window_.settings.pi_address, self.window_.settings.pi_user)
        except pi.PiError as exc:
            self.window_.said.setText(str(exc))
            return None

    def check_ready(self) -> None:
        camera, flip = self.camera(), self.window_.settings.flip
        if camera:
            self.run_test("ready", "", lambda job, picture, parts: ready.ready(camera, job.say, job.stopped, picture, flip, parts))

    def rehearse(self) -> None:
        camera, settings = self.camera(), self.window_.settings
        if not camera:
            return
        question = (
            "The app switches the camera off first. After that you need to be at the camera, to unplug its network cable "
            "and switch it on again. The app tells you when.\n\nSwitch the camera off and start?"
        )
        if QMessageBox.question(self, "Field rehearsal", question) != QMessageBox.Yes:
            return

        def test(job, picture: Path, parts: list) -> list:
            return rehearsal.rehearse(camera, Path(settings.storage), job.say, job.stopped, picture, settings.flip, parts)

        self.run_test("rehearsal", "", test)
        self.guide_the_user()

    def guide_the_user(self) -> None:
        """Show what the running test says in large letters."""
        job = self.window_.job
        if job is not None:
            job.progress.connect(self.show_guide)
            job.ended.connect(self.guide.hide)

    def endure(self) -> None:
        camera, length = self.camera(), self.endurance_length.currentText()
        if not camera:
            return
        question = (
            f"The camera records on its own drives for {ENDURANCE[length]} minutes. Leave this app open and the network cable "
            "connected. For a realistic test, put the camera in its enclosure, and use the power bank from the games.\n\n"
            "Start the recording?"
        )
        if QMessageBox.question(self, "Endurance test", question) != QMessageBox.Yes:
            return
        samples: list = []

        def test(job, picture: Path, parts: list) -> list:
            return endurance.run(
                camera, ENDURANCE[length], samples, job.say, job.stopped, lambda: self.sampled.emit(list(samples))
            )

        self.run_test("endurance", length.split(",")[0], test, samples)

    def measure_speed(self) -> None:
        camera = self.camera()
        if camera:
            self.run_test("speed", "", lambda job, picture, parts: drives.speed(camera, job.say, job.stopped))

    def pull_drive(self) -> None:
        camera, settings = self.camera(), self.window_.settings
        if not camera:
            return
        box = QMessageBox(QMessageBox.Warning, "Drive test", "Pull out the main drive while the camera is recording?", parent=self)
        box.setInformativeText(
            "The app says when to pull it out, and when to plug it back in. You need to be at the camera, with both drives "
            "plugged in.\n\nPulling out a drive during a recording can damage what's on it. That's rare, but first copy the "
            "recordings that you want to keep to this computer."
        )
        start = box.addButton("Start the test", QMessageBox.AcceptRole)
        box.setDefaultButton(box.addButton(QMessageBox.Cancel))
        box.exec()
        if box.clickedButton() is not start:
            return

        def test(job, picture: Path, parts: list) -> list:
            return drives.pull(camera, Path(settings.storage), job.say, job.stopped, picture, settings.flip, parts)

        self.run_test("backup", "", test)
        self.guide_the_user()

    def show_guide(self, fraction: float, text: str) -> None:
        self.guide.setText(text)
        self.window_.said.setText(text.splitlines()[0])  # the rest is up here already
        self.guide.show()
