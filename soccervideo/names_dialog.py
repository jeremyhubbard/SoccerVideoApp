"""Name the players: say who is who by their pictures, who played when, and correct the result."""

from __future__ import annotations

import copy

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QMenu, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSpinBox,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from soccervideo import games, measuring

# The sheets made by processing/metrics: closeups.py, and pictures() in game.py.
_CLOSE = {"left": 40, "top": 0, "wide": 120, "high": 170}
_MINUTE = {"left": 75, "top": 16, "wide": 60, "high": 90}
_EMPTY = 40  # gray level of a place without a picture
_NOT_OURS, _MIXED = "Not our player", "Mixed or unclear"
_OTHER = "ignore-other"


def tiles(sheet, row: int, kind: dict) -> list:
    """[(column, place in the sheet)] of the pictures in one row, without the empty places."""
    out = []
    for column in range((sheet.width() - kind["left"]) // kind["wide"]):
        place = QRect(kind["left"] + column * kind["wide"], kind["top"] + row * kind["high"], kind["wide"], kind["high"])
        spots = [(x, y) for x in (6, 15, 25) for y in (25, 40, 60)]
        if place.bottom() < sheet.height() and any(
            abs(sheet.pixelColor(place.x() + x, place.y() + y).red() - _EMPTY) > 2 for x, y in spots
        ):
            out.append((column, place))
    return out


class Tiles(QWidget):
    """Pictures next to each other, in as many lines as needed."""

    clicked = Signal(int)

    def __init__(self, scale: float = 1.0, clickable: bool = False):
        super().__init__()
        self.sheet, self.some, self.marks, self.scale = QPixmap(), [], {}, scale
        self.clickable, self.over = clickable, -1
        self.captions = False
        self.setMouseTracking(clickable)
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def show_tiles(self, sheet: QPixmap, some: list, captions: bool = False) -> None:
        self.sheet, self.some, self.captions, self.over = sheet, some, captions, -1
        self.updateGeometry()
        self.update()

    def cell(self) -> QSize:
        if not self.some:
            return QSize(60, 1)
        place = self.some[0][1]
        return QSize(int(place.width() * self.scale), int(place.height() * self.scale) + (16 if self.captions else 0))

    def in_a_line(self, width: int) -> int:
        return max(1, width // self.cell().width())

    def heightForWidth(self, width: int) -> int:
        return max(1, -(-len(self.some) // self.in_a_line(width))) * self.cell().height()

    def hasHeightForWidth(self) -> bool:
        return True

    def sizeHint(self) -> QSize:
        return QSize(600, self.heightForWidth(max(600, self.width())))

    def minimumSizeHint(self) -> QSize:
        return QSize(200, self.heightForWidth(max(200, self.width())))

    def place(self, i: int) -> QRect:
        cell, line = self.cell(), self.in_a_line(self.width())
        return QRect(i % line * cell.width(), i // line * cell.height(), cell.width(), cell.height())

    def at(self, position) -> int:
        return next((i for i in range(len(self.some)) if self.place(i).contains(position)), -1)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        for i, (column, source) in enumerate(self.some):
            place = self.place(i)
            if not place.intersects(event.rect()):
                continue
            top = 16 if self.captions else 0
            painter.fillRect(place, QColor(_EMPTY, _EMPTY, _EMPTY))
            painter.drawPixmap(place.adjusted(0, top, 0, 0), self.sheet, source)
            if self.captions:
                painter.setPen(QColor("#ffd400"))
                painter.drawText(QRect(place.x() + 3, place.y(), place.width(), 16), Qt.AlignVCenter, f"min {column}")
            if column in self.marks:
                painter.fillRect(place.adjusted(0, place.height() - 22, 0, 0), QColor("#d03b3b"))
                painter.setPen(Qt.white)
                painter.drawText(place.adjusted(0, place.height() - 22, 0, 0), Qt.AlignCenter, self.marks[column])
            if i == self.over:
                painter.setPen(QPen(QColor("#ffd400"), 3))
                painter.drawRect(place.adjusted(1, 1, -2, -2))

    def mouseMoveEvent(self, event) -> None:
        self.over = self.at(event.position().toPoint())
        self.setCursor(Qt.PointingHandCursor if self.over >= 0 else Qt.ArrowCursor)
        self.update()

    def leaveEvent(self, event) -> None:
        self.over = -1
        self.update()

    def mousePressEvent(self, event) -> None:
        i = self.at(event.position().toPoint())
        if self.clickable and event.button() == Qt.LeftButton and i >= 0:
            self.clicked.emit(self.some[i][0])


def scrolling(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    area.setWidget(widget)
    return area


def wrapped(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    return label


class NamesDialog(QDialog):
    SORT, LATER = 1, 2  # what exec() returns

    def __init__(self, title: str, metrics, setup: measuring.Setup, length: float, halftime=None, parent=None):
        """metrics: the game's folder with the pictures; length: of the video; halftime: (from, to) if known."""
        super().__init__(parent)
        self.setWindowTitle(f"Name the players: {title}")
        self.resize(1240, 860)
        self.metrics, self.setup, self.length = metrics, copy.deepcopy(setup), length
        self.by_hand = measuring.times_by_hand(metrics / "names.txt")
        self.rows = measuring.rows_so_far(metrics, setup)
        self.fixes: dict = {}  # (row, minute) of the result -> who it really is
        if not self.setup.players:  # named by hand before there was this screen
            self.setup.players = measuring.players_in(metrics / "names.txt")
        self.found = games.read_results(metrics / "game.txt")[0]
        self.close_ups, self.minutes = QPixmap(str(metrics / "closeups_all.png")), QPixmap(str(metrics / "game.png"))

        self.tabs = QTabWidget()
        self.tabs.addTab(self._who_tab(), "1. Who is who")
        self.tabs.addTab(self._when_tab(halftime), "2. Who played when")
        self.tabs.addTab(self._check_tab(), "3. Check the result")
        self.tabs.setTabEnabled(2, bool(self.result_rows))
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.sort_button = buttons.addButton("Sort the players", QDialogButtonBox.AcceptRole)
        self.later_button = buttons.addButton("Save for later", QDialogButtonBox.ActionRole)
        self.sort_button.clicked.connect(lambda: self.finish(self.SORT))
        self.later_button.clicked.connect(lambda: self.finish(self.LATER))
        buttons.rejected.connect(self.reject)
        for button in buttons.buttons():
            button.setAutoDefault(False)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        layout.addWidget(buttons)
        if self.found:
            self.list.setCurrentRow(next((i for i, row in enumerate(self.found) if self.is_open(row["player"])), 0))
        if self.result_rows:
            self.result_list.setCurrentRow(0)
            self.tabs.setCurrentIndex(2)

    # -- 1. who is who -------------------------------------------------------

    def _who_tab(self) -> QWidget:
        page = QWidget()
        self.players = QLineEdit(", ".join(self.setup.players))
        self.players.setPlaceholderText("Shirt numbers or first names, with commas: 5, 8, 9, 10")
        self.players.editingFinished.connect(self.change_players)
        self.list = QListWidget()
        self.list.setFixedWidth(210)
        self.list.currentRowChanged.connect(self.show_row)
        self.who = QLabel()
        self.choices = QWidget()
        self.choice_grid = QGridLayout(self.choices)
        self.choice_grid.setContentsMargins(0, 0, 0, 0)
        self.big, self.small = Tiles(), Tiles()
        pictures = QWidget()
        column = QVBoxLayout(pictures)
        column.addWidget(QLabel("The clearest pictures:"))
        column.addWidget(self.big)
        column.addWidget(QLabel("One picture from every minute. They should all show the same person:"))
        column.addWidget(self.small)
        column.addStretch()
        right = QVBoxLayout()
        right.addWidget(self.who)
        right.addWidget(self.choices)
        right.addWidget(scrolling(pictures), 1)
        body = QHBoxLayout()
        body.addWidget(self.list)
        body.addLayout(right, 1)
        line = QHBoxLayout()
        line.addWidget(QLabel("Our players:"))
        line.addWidget(self.players, 1)
        layout = QVBoxLayout(page)
        layout.addWidget(wrapped(
            "Each row should be one person. The same player can be in several rows. Name the rows where you're sure, and choose "
            f'"{_MIXED}" for the others: the app sorts those by the examples. Every player needs at least one row.'
        ))
        layout.addLayout(line)
        layout.addLayout(body, 1)
        self.list.addItems([""] * len(self.found))
        self.fill_list()
        self.make_choices()
        return page

    def is_open(self, letter: str) -> bool:
        return letter not in self.rows and letter in measuring.LETTERS

    def fill_list(self) -> None:
        for i, row in enumerate(self.found):
            letter = row["player"]
            name = self.rows.get(letter, "?")
            name = "not ours" if name.startswith(measuring.NOT_OURS) else "mixed" if name == "" else name
            text = f"Row {letter}:  {name}" if letter in measuring.LETTERS else "Goalkeeper (see step 2)"
            self.list.item(i).setText(f"{text}   ({float(row['minutes']):.0f} min)")
            self.list.item(i).setForeground(QColor("#c77d00") if self.is_open(letter) else self.palette().text().color())

    def make_choices(self) -> None:
        while self.choice_grid.count():
            self.choice_grid.takeAt(0).widget().deleteLater()
        for i, name in enumerate([*self.setup.players, _NOT_OURS, _MIXED]):
            button = QPushButton(name)
            button.setAutoDefault(False)
            button.clicked.connect(lambda checked=False, name=name: self.name_row(name))
            self.choice_grid.addWidget(button, i // 9, i % 9)

    def change_players(self) -> None:
        try:
            some = measuring.people(self.players.text())
        except measuring.Unclear as exc:
            self.players.blockSignals(True)  # the message takes the focus away, which would ask again
            QMessageBox.information(self, "Our players", str(exc))
            self.players.setText(", ".join(self.setup.players))
            self.players.blockSignals(False)
            return
        if some == self.setup.players:
            return
        gone = set(self.setup.players) - set(some)
        self.setup.players = some
        self.rows = {letter: name for letter, name in self.rows.items() if name not in gone}
        self.make_choices()
        self.fill_list()
        self.fill_when()

    def show_row(self, i: int) -> None:
        if i < 0:
            return
        letter = self.found[i]["player"]
        self.who.setText(f"<b>Who is row {letter}?</b>" if letter in measuring.LETTERS else "<b>Our goalkeeper.</b> Say in step 2 who it was.")
        self.choices.setEnabled(letter in measuring.LETTERS)
        self.big.show_tiles(self.close_ups, tiles(self.close_ups.toImage(), i, _CLOSE) if not self.close_ups.isNull() else [])
        self.small.show_tiles(self.minutes, tiles(self.minutes.toImage(), i, _MINUTE), True)

    def name_row(self, name: str) -> None:
        i = self.list.currentRow()
        letter = self.found[i]["player"]
        self.rows[letter] = {_NOT_OURS: f"{measuring.NOT_OURS}-{letter}", _MIXED: ""}.get(name, name)
        self.fill_list()
        after = [n for n in range(i + 1, len(self.found)) if self.is_open(self.found[n]["player"])]
        if after:
            self.list.setCurrentRow(after[0])

    # -- 2. who played when --------------------------------------------------

    def _when_tab(self, halftime) -> QWidget:
        page, setup = QWidget(), self.setup
        layout = QVBoxLayout(page)
        if self.by_hand:
            layout.addWidget(wrapped("The times for this game were written into names.txt by hand. They stay as they are."))
            layout.addStretch()
            return page
        end = setup.end or int(self.length)
        halves = setup.halves
        if not halves and halftime:
            halves = [[setup.begin, int(halftime[0])], [int(halftime[1]), end]]
        self.times = [QLineEdit(measuring.clock(x)) for half in halves for x in half]
        self.times += [QLineEdit() for _ in range(4 - len(self.times))]
        self.keepers, form = [QComboBox(), QComboBox()], QFormLayout()
        for n, text in enumerate(("First half, from", "Second half, from")):
            line = QHBoxLayout()
            for widget in (self.times[2 * n], QLabel("to"), self.times[2 * n + 1], QLabel("Goalkeeper:"), self.keepers[n]):
                line.addWidget(widget)
            line.addStretch()
            form.addRow(text, line)
        self.most = QSpinBox(maximum=11, value=setup.most, specialValueText="don't check")
        form.addRow("Players we may have on the field, with goalkeeper:", self.most)
        self.started = QTableWidget(0, 3)
        self.started.setHorizontalHeaderLabels(["Player", "Started 1st half", "Started 2nd half"])
        self.changes = QTableWidget(0, 3)
        self.changes.setHorizontalHeaderLabels(["Time in the video", "Comes on", "Goes off"])
        for table in (self.started, self.changes):
            table.verticalHeader().hide()
            table.setSelectionMode(QAbstractItemView.NoSelection)
            table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        for when, on, off in setup.changes:
            self.add_change(measuring.clock(when), ", ".join(on), ", ".join(off))
        for _ in range(3):
            self.add_change()
        more = QPushButton("Add a line")
        more.setAutoDefault(False)
        more.clicked.connect(lambda: self.add_change())
        left, right = QVBoxLayout(), QVBoxLayout()
        left.addWidget(QLabel("Who started, without the goalkeeper:"))
        left.addWidget(self.started)
        right.addWidget(QLabel("Substitutions, for example 5:52, comes on 23, 30, goes off 5, 21:"))
        right.addWidget(self.changes)
        right.addWidget(more)
        tables = QHBoxLayout()
        tables.addLayout(left)
        tables.addLayout(right)
        layout.addWidget(wrapped(
            "You can skip this, but it helps a lot: teammates look alike far away, and the app then knows who can't be on the "
            "field. All times are minutes and seconds of the video. A half counts only if you tick who started it."
        ))
        layout.addLayout(form)
        layout.addLayout(tables, 1)
        self.ticks: dict = {}
        self.fill_when()
        return page

    def add_change(self, *texts) -> None:
        row = self.changes.rowCount()
        self.changes.insertRow(row)
        for column in range(3):
            self.changes.setItem(row, column, QTableWidgetItem(texts[column] if texts else ""))

    def fill_when(self) -> None:
        """The players in step 2, after the list of players changed."""
        if self.by_hand:
            return
        before = {name: [box.isChecked() for box in boxes] for name, boxes in self.ticks.items()}
        for n, box in enumerate(self.keepers):
            now = box.currentData() if box.count() else self.setup.keepers[n]
            box.clear()
            box.addItem("I don't know", "")
            for name in self.setup.players:
                box.addItem(name, name)
            box.setCurrentIndex(max(0, box.findData(now)))
        self.ticks = {}
        self.started.setRowCount(len(self.setup.players))
        for row, name in enumerate(self.setup.players):
            item = QTableWidgetItem(name)
            item.setFlags(Qt.ItemIsEnabled)
            self.started.setItem(row, 0, item)
            self.ticks[name] = [QCheckBox(), QCheckBox()]
            for n, box in enumerate(self.ticks[name]):
                box.setChecked(before[name][n] if name in before else name in self.setup.started[n])
                self.started.setCellWidget(row, n + 1, box)

    def read_when(self) -> None:
        """What's typed in step 2, into the setup. Raises Unclear."""
        if self.by_hand:
            return
        setup, texts = self.setup, [line.text().strip() for line in self.times]
        halves = []
        for a, b in (texts[:2], texts[2:]):
            if bool(a) != bool(b):
                raise measuring.Unclear("A half needs both times, from and to. Or leave both empty.")
            if a:
                halves.append([measuring.seconds(a), measuring.seconds(b)])
        if texts[2] and not texts[0]:
            raise measuring.Unclear("Fill in the first half before the second one.")
        setup.halves, setup.most = halves, self.most.value()
        setup.keepers = [box.currentData() or "" for box in self.keepers]
        setup.started = [[name for name, boxes in self.ticks.items() if boxes[n].isChecked()] for n in (0, 1)]
        setup.changes = []
        for row in range(self.changes.rowCount()):
            when, on, off = (self.changes.item(row, column).text().strip() for column in range(3))
            if when or on or off:
                setup.changes.append([measuring.seconds(when), measuring.people(on, setup.players), measuring.people(off, setup.players)])
        measuring.check(setup)

    # -- 3. check the result -------------------------------------------------

    def _check_tab(self) -> QWidget:
        page, file = QWidget(), self.metrics / "final.txt"
        self.result_rows, notes = games.read_results(file) if file.is_file() else ([], [])
        self.result_sheet = QPixmap(str(self.metrics / "final.png"))
        self.result_list = QListWidget()
        self.result_list.setFixedWidth(210)
        self.result_list.addItems([f"{row['player']}   ({float(row['minutes']):.0f} min)" for row in self.result_rows])
        self.result_list.currentRowChanged.connect(self.show_result)
        self.result_tiles = Tiles(1.3, clickable=True)
        self.result_tiles.clicked.connect(self.ask_who)
        body = QHBoxLayout()
        body.addWidget(self.result_list)
        body.addWidget(scrolling(self.result_tiles), 1)
        layout = QVBoxLayout(page)
        layout.addWidget(wrapped(
            "One picture from every minute. Click a picture that shows somebody else, and say who it really is. "
            "Then click Sort the players: everything is sorted again with what you corrected."
        ))
        if notes:
            layout.addWidget(wrapped("<b>Please check:</b> " + " ".join(notes)))
        layout.addLayout(body, 1)
        return page

    def show_result(self, i: int) -> None:
        if i < 0:
            return
        row = self.result_rows[i]["player"]
        self.result_tiles.marks = {m: self.shown(who) for (r, m), who in self.fixes.items() if r == row}
        self.result_tiles.show_tiles(self.result_sheet, tiles(self.result_sheet.toImage(), i, _MINUTE), True)

    @staticmethod
    def shown(who: str) -> str:
        return "not ours" if who == _OTHER else who

    def ask_who(self, minute: int) -> None:
        row = self.result_rows[self.result_list.currentRow()]["player"]
        menu = QMenu(self)
        menu.addSection("Who is this really?")
        for name in self.setup.players:
            if name != row:
                menu.addAction(name).setData(name)
        menu.addAction(_NOT_OURS).setData(_OTHER)
        if (row, minute) in self.fixes:
            menu.addAction("It was right, undo").setData("")
        action = menu.exec(QCursor.pos())
        if action is not None and action.data() is not None:
            self.correct(row, minute, action.data())

    def correct(self, row: str, minute: int, who: str) -> None:
        if who:
            self.fixes[row, minute] = who
        else:
            self.fixes.pop((row, minute), None)
        self.show_result(self.result_list.currentRow())

    # -- done ----------------------------------------------------------------

    def named(self) -> dict:
        return {letter: name for letter, name in self.rows.items() if name}

    def finish(self, how: int) -> None:
        self.change_players()
        try:
            self.read_when()
            if how == self.SORT:
                if not any(not name.startswith(measuring.NOT_OURS) for name in self.named().values()):
                    raise measuring.Unclear("Name at least one of our players first (step 1).")
        except measuring.Unclear as exc:
            QMessageBox.information(self, "Name the players", str(exc))
            return
        self.setup.rows, self.setup.draft = dict(self.rows), how == self.LATER
        self.done(how)
