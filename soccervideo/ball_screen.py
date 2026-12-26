"""Watch the game, and click when and where our team wins the ball, loses it or shoots."""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen, QPolygonF, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from soccervideo import ball, fields, measuring
from soccervideo.field_dialog import GOALS
from soccervideo.player import Picture, Slider, clock

_KEYS = {"won": "W", "lost": "L", "shot": "S", "goal": "G"}
_COLORS = {"won": QColor("#257de0"), "lost": QColor("#f47230"), "shot": QColor("#00b894"), "goal": QColor("#00b894")}
_INK, _SOFT, _LINE = QColor("#191919"), QColor("#666666"), QColor("#b9b9b9")
_SKIP, _STEP = 10_000, 500  # ms: normally, and while choosing the exact moment
_BEFORE = 3_000  # ms: a click in the list shows how it came to that
_NEAR = 1.0  # seconds around a moment in which its spot is shown in the picture
_SPEEDS = (0.5, 1.0, 1.5, 2.0)


def draw_symbol(painter: QPainter, at: QPointF, kind: str, size: float = 8, chosen: bool = False) -> None:
    """Every kind has its own shape, so it doesn't depend on seeing the colors."""
    if chosen:
        painter.setPen(QPen(_INK, 2))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(at, size + 6, size + 6)
    if kind == "lost":
        for color, width in ((QColor("white"), 7), (_COLORS[kind], 4)):
            painter.setPen(QPen(color, width))
            for way in (1, -1):
                painter.drawLine(at + QPointF(-size * 0.8, -size * 0.8 * way), at + QPointF(size * 0.8, size * 0.8 * way))
        return
    painter.setPen(QPen(QColor("white"), 1.5))
    painter.setBrush(_COLORS[kind])
    if kind == "won":
        painter.drawEllipse(at, size, size)
        return
    corners = 3 if kind == "shot" else 10
    reach = [size * 1.4] if kind == "shot" else [size * 1.6, size * 0.7]
    turns = [2 * math.pi * n / corners - math.pi / 2 for n in range(corners)]
    painter.drawPolygon(QPolygonF([at + QPointF(math.cos(a), math.sin(a)) * reach[n % len(reach)] for n, a in enumerate(turns)]))


class BigPicture(Picture):
    """The video. The mouse wheel enlarges the part under the mouse, dragging moves it."""

    clicked = Signal(float, float)  # in pixels of the picture

    def __init__(self):
        super().__init__()
        self.zoom, self.center = 1.0, None  # center: in pixels of the picture; None: its middle
        self.spots: list = []  # (x, y, kind)
        self.pressed = self.dragged = None

    def view(self) -> tuple:
        """(screen pixels per picture pixel, left, top)"""
        wide, high = self.image.width(), self.image.height()
        scale = min(self.width() / wide, self.height() / high) * self.zoom
        center = self.center or QPointF(wide / 2, high / 2)
        out = []
        for room, size, middle in ((self.width(), wide, center.x()), (self.height(), high, center.y())):
            start = room / 2 - middle * scale
            out.append((room - size * scale) / 2 if size * scale <= room else min(0, max(room - size * scale, start)))
        return scale, *out

    def to_picture(self, at: QPointF) -> QPointF:
        scale, left, top = self.view()
        return QPointF((at.x() - left) / scale, (at.y() - top) / scale)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.black)
        if self.image is None or self.image.isNull():
            return
        scale, left, top = self.view()
        begin, end = self.to_picture(QPointF(0, 0)), self.to_picture(QPointF(self.width(), self.height()))
        part = QRectF(begin, end).intersected(QRectF(self.image.rect()))
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawImage(QRectF(left + part.x() * scale, top + part.y() * scale, part.width() * scale, part.height() * scale), self.image, part)
        painter.setRenderHint(QPainter.Antialiasing)
        for x, y, kind in self.spots:
            draw_symbol(painter, QPointF(left + x * scale, top + y * scale), kind)

    def move_to(self, spot: QPointF, at: QPointF) -> None:
        """Put this spot of the picture there on the screen, as far as the picture reaches."""
        scale = self.view()[0]
        self.center = spot + QPointF(self.width() / 2 - at.x(), self.height() / 2 - at.y()) / scale
        scale, left, top = self.view()
        self.center = QPointF((self.width() / 2 - left) / scale, (self.height() / 2 - top) / scale)
        self.update()

    def wheelEvent(self, event) -> None:
        if self.image is None:
            return
        at = event.position()
        spot = self.to_picture(at)
        self.zoom = min(8.0, max(1.0, self.zoom * 1.25 ** (event.angleDelta().y() / 120)))
        self.move_to(spot, at)
        event.accept()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.image is not None:
            self.pressed, self.dragged = event.position(), self.to_picture(event.position())

    def mouseMoveEvent(self, event) -> None:
        if self.pressed is None:
            return
        if self.dragged is not None and (event.position() - self.pressed).manhattanLength() > 6:
            self.pressed = QPointF(-1e6, -1e6)  # from now on it's dragging, wherever the mouse goes
        if self.pressed.x() < -1e5:
            self.move_to(self.dragged, event.position())

    def mouseReleaseEvent(self, event) -> None:
        clicked = self.pressed is not None and self.pressed.x() > -1e5 and event.button() == Qt.LeftButton
        self.pressed = None
        if clicked:
            spot = self.to_picture(event.position())
            if 0 <= spot.x() < self.image.width() and 0 <= spot.y() < self.image.height():
                self.clicked.emit(spot.x(), spot.y())


class Plan(QWidget):
    """The field from above with everything clicked on it. We always attack to the right."""

    def __init__(self):
        super().__init__()
        self.size_yards, self.drawing, self.spots, self.text = None, [], [], ""  # spots: (place, kind, chosen)
        self.setMinimumSize(360, 230)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), Qt.white)
        painter.setPen(_SOFT)
        if self.text or not self.size_yards:
            painter.drawText(self.rect().adjusted(20, 20, -20, -20), Qt.AlignCenter | Qt.TextWordWrap, self.text)
            return
        length, width = self.size_yards
        scale = min((self.width() - 30) / length, (self.height() - 56) / width)
        left, bottom = (self.width() - length * scale) / 2, 28 + width * scale
        place = lambda x, y: QPointF(left + x * scale, bottom - y * scale)
        painter.setPen(QPen(_LINE, 1))
        for path in self.drawing:
            painter.drawPolyline(QPolygonF([place(*point) for point in path]))
        for third in (1, 2):
            painter.setPen(QPen(_LINE, 1, Qt.DashLine))
            painter.drawLine(place(length * third / 3, 0), place(length * third / 3, width))
        painter.setPen(QPen(_SOFT, 2))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(QRectF(place(0, width), place(length, 0)))
        for at, kind, chosen in sorted(self.spots, key=lambda spot: spot[2]):
            draw_symbol(painter, place(*at), kind, 6, chosen)
        painter.setPen(_SOFT)
        painter.drawText(QRectF(0, 4, self.width(), 20), Qt.AlignCenter, "We attack to the right in both halves \N{RIGHTWARDS ARROW}")
        fitting = painter.fontMetrics()
        x = (self.width() - sum(fitting.horizontalAdvance(text) + 36 for text in ball.KINDS.values())) / 2
        for kind, text in ball.KINDS.items():
            y = bottom + 15
            draw_symbol(painter, QPointF(x + 8, y), kind, 5)
            painter.setPen(_INK)
            painter.drawText(QPointF(x + 20, y + fitting.ascent() / 2 - 1), text)
            x += fitting.horizontalAdvance(text) + 36


class BallScreen(QWidget):
    changed = Signal()

    def __init__(self, title: str, video: Path, metrics: Path, field: str = "", parent=None):
        """field: key of the marked field in fields/, only for drawing its lines."""
        super().__init__(parent, Qt.Window)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(f"Ball won, lost and shots: {title}")
        self.resize(1360, 900)
        self.metrics = metrics
        self.marks = ball.Marks.load(metrics)
        self.ground = ball.Ground(metrics)
        self.kind = ""  # what is being marked right now
        self.go_on = False  # play on after that

        self.picture = BigPicture()
        self.picture.clicked.connect(self.place)
        self.sound = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.sound)
        self.player.setVideoSink(self.picture.sink)
        self.task = QLabel()
        self.task.setWordWrap(True)
        self.task.setMinimumHeight(38)

        self.play_button = QPushButton("Pause")
        self.back_button, self.forward_button = QPushButton(), QPushButton()
        self.slider = Slider(Qt.Horizontal)
        self.time = QLabel("0:00")
        self.speed = QComboBox()
        for speed in _SPEEDS:
            self.speed.addItem(f"{speed:g} x", speed)
        self.speed.setCurrentIndex(_SPEEDS.index(1.0))
        self.speed.setToolTip("How fast the video plays")
        row = QHBoxLayout()
        for widget in (self.play_button, self.back_button, self.forward_button):
            row.addWidget(widget)
        row.addWidget(self.slider, 1)
        row.addWidget(self.time)
        row.addWidget(self.speed)

        self.kind_buttons = {}
        kinds = QHBoxLayout()
        for kind, text in ball.KINDS.items():
            self.kind_buttons[kind] = button = QPushButton(f"{text} ({_KEYS[kind]})")
            button.setMinimumHeight(40)
            button.clicked.connect(lambda _=False, kind=kind: self.mark(kind))
            kinds.addWidget(button)
        self.no_spot_button = QPushButton("Save without a spot (Enter)")
        self.cancel_button = QPushButton("Cancel (Esc)")
        for button in (self.no_spot_button, self.cancel_button):
            button.setMinimumHeight(40)
            kinds.addWidget(button)

        self.plan = Plan()
        self.list = self._table(["Time", "What", "Where"])
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.delete_button = QPushButton("Delete the selected one (Del)")
        self.table = self._table(["", *ball.THIRDS, "Total"])
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.goal = QComboBox()
        for key, text in GOALS.items():
            self.goal.addItem(text, key)
        self.goal.setCurrentIndex(max(0, self.goal.findData(self.marks.defended)))
        self.half = QLabel()
        self.half_button = QPushButton("It starts at this moment")
        half = QHBoxLayout()
        half.addWidget(self.half)
        half.addWidget(self.half_button)
        half.addStretch()
        form = QFormLayout()
        form.addRow("Our team first defended:", self.goal)
        form.addRow("The second half starts at:", half)

        middle, right = QVBoxLayout(), QVBoxLayout()
        middle.addWidget(self.list, 1)
        middle.addWidget(self.delete_button)
        right.addWidget(self.table, 1)
        right.addLayout(form)
        below = QHBoxLayout()
        below.addWidget(self.plan, 4)
        below.addLayout(middle, 3)
        below.addLayout(right, 4)
        layout = QVBoxLayout(self)
        layout.addWidget(self.task)
        layout.addWidget(self.picture, 3)
        layout.addLayout(row)
        layout.addLayout(kinds)
        layout.addLayout(below, 2)

        known = next((some for some in fields.load() if some.key == field), None)
        if self.ground:
            self.plan.size_yards = self.ground.size
            self.plan.drawing = [line["path"] for line in known.drawing] if known else []

        # The keys work wherever was clicked last, so no button may keep them for itself.
        for button in self.findChildren(QPushButton):
            button.setFocusPolicy(Qt.NoFocus)
        self.slider.setFocusPolicy(Qt.NoFocus)
        self.speed.setFocusPolicy(Qt.NoFocus)
        self.goal.setFocusPolicy(Qt.NoFocus)
        keys = {
            "Space": self.play_or_pause, "Left": self.back_button.click, "Right": self.forward_button.click,
            "Return": self.no_spot_button.click, "Enter": self.no_spot_button.click, "Escape": self.cancel_button.click,
            "Delete": self.delete_button.click, **{key: self.kind_buttons[kind].click for kind, key in _KEYS.items()},
        }
        for key, do in keys.items():
            QShortcut(QKeySequence(key), self, activated=do)

        self.play_button.clicked.connect(self.play_or_pause)
        self.back_button.clicked.connect(lambda: self.skip(-1))
        self.forward_button.clicked.connect(lambda: self.skip(1))
        self.slider.sliderMoved.connect(self.go_to)
        self.speed.currentIndexChanged.connect(lambda: self.player.setPlaybackRate(self.speed.currentData()))
        self.no_spot_button.clicked.connect(lambda: self.save_mark(None, None))
        self.cancel_button.clicked.connect(self.cancel)
        self.delete_button.clicked.connect(self.delete)
        self.list.cellClicked.connect(lambda row, _: self.look_at(row))
        self.list.itemSelectionChanged.connect(self.show_plan)
        self.goal.currentIndexChanged.connect(self.change_goal)
        self.half_button.clicked.connect(self.change_half)
        self.player.positionChanged.connect(self.moved)
        self.player.durationChanged.connect(lambda ms: self.slider.setRange(0, ms))
        self.player.playbackStateChanged.connect(self.show_state)
        self.player.errorOccurred.connect(lambda error, text: self.task.setText(f"This video can't be played: {text}"))
        self.show_marks()
        self.show_task()
        self.player.setSource(QUrl.fromLocalFile(str(video)))
        self.player.play()

    @staticmethod
    def _table(headings: list) -> QTableWidget:
        table = QTableWidget(0, len(headings))
        table.setHorizontalHeaderLabels(headings)
        table.verticalHeader().hide()
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        return table

    # -- playing -------------------------------------------------------------

    @property
    def now(self) -> int:
        """ms. Checked on 2026-12-24: the picture that's shown is less than 0.1 s from this, also right after a jump."""
        return self.player.position()

    def playing(self) -> bool:
        return self.player.playbackState() == QMediaPlayer.PlayingState

    def play_or_pause(self) -> None:
        if self.kind:
            return  # the picture stands still until the spot is clicked
        self.player.pause() if self.playing() else self.player.play()

    def go_to(self, ms: int) -> None:
        self.player.setPosition(min(max(0, int(ms)), max(0, self.player.duration() - 100)))

    def skip(self, way: int) -> None:
        self.go_to(self.now + way * (_STEP if self.kind else _SKIP))

    def moved(self, ms: int) -> None:
        if not self.slider.isSliderDown():
            self.slider.setValue(ms)
        self.time.setText(f"{clock(ms)} / {clock(self.player.duration())}")
        self.show_spots()

    def show_state(self) -> None:
        self.play_button.setText("Pause" if self.playing() else "Play")

    def show_spots(self) -> None:
        self.picture.spots = [(x, y, kind) for t, kind, x, y in self.marks.spots if x is not None and abs(t - self.now / 1000) <= _NEAR]
        self.picture.update()

    # -- marking -------------------------------------------------------------

    def show_task(self, first: str = "") -> None:
        for button in (self.no_spot_button, self.cancel_button):
            button.setVisible(bool(self.kind))
        self.play_button.setEnabled(not self.kind)
        self.half_button.setEnabled(not self.kind)
        step = "0.5 s" if self.kind else "10 s"
        self.back_button.setText(f"- {step}")
        self.forward_button.setText(f"+ {step}")
        self.picture.setCursor(Qt.CrossCursor if self.kind else Qt.ArrowCursor)
        if self.kind:
            text = (f"<b>{ball.KINDS[self.kind]}: click on the ground where the ball was.</b> Not quite the right moment? "
                    "The left and right arrow keys move half a second.")
        else:
            text = ("Press a key or button when our team wins the ball, loses it, or shoots. The video waits while you click the spot. "
                    "The mouse wheel enlarges the picture, and dragging moves it. The space bar pauses.")
        self.task.setText(f"<b>{first}</b> {text}" if first else text)

    def mark(self, kind: str) -> None:
        if not self.kind:
            self.go_on = self.playing()
            self.player.pause()
        self.kind = kind
        self.show_task()

    def place(self, x: float, y: float) -> None:
        if not self.kind:
            return
        if self.ground and self.ground.at(self.now / 1000, x, y) is None:
            self.show_task("That spot isn't on the field.")
            return
        self.save_mark(round(x, 1), round(y, 1))

    def save_mark(self, x, y) -> None:
        if not self.kind:
            return
        number = self.marks.add([round(self.now / 1000, 2), self.kind, x, y])
        self.save()
        self.show_marks(number)
        self.done()

    def cancel(self) -> None:
        if self.kind:
            self.done()

    def done(self) -> None:
        self.kind = ""
        self.show_task()
        if self.go_on:
            self.player.play()

    def look_at(self, number: int) -> None:
        if not self.kind:
            self.go_to(self.marks.spots[number][0] * 1000 - _BEFORE)

    def delete(self) -> None:
        number = self.chosen()
        if self.kind or number is None:
            return
        del self.marks.spots[number]
        self.save()
        self.show_marks()

    def change_goal(self) -> None:
        self.marks.defended = self.goal.currentData()
        self.save()
        self.show_marks(self.chosen())

    def change_half(self) -> None:
        self.marks.second_half = round(self.now / 1000, 2)
        self.save()
        self.show_marks(self.chosen())

    def save(self) -> None:
        """After every click, so nothing is lost however this ends."""
        self.marks.save(self.metrics)
        self.changed.emit()

    # -- what's on screen ----------------------------------------------------

    def chosen(self) -> int | None:
        rows = self.list.selectionModel().selectedRows()
        return rows[0].row() if rows else None

    def show_marks(self, choose: int | None = None) -> None:
        self.where = ball.places(self.marks, self.ground)
        length = self.ground.size[0] if self.ground else 1
        self.list.blockSignals(True)
        self.list.clearSelection()
        self.list.setRowCount(len(self.marks.spots))
        for row, ((seconds, kind, x, _), place) in enumerate(zip(self.marks.spots, self.where)):
            third = ball.THIRDS[min(2, int(place[0] / length * 3))] if place else "No spot" if x is None else "Clicked"
            for column, text in enumerate((measuring.clock(seconds), ball.KINDS[kind], third)):
                self.list.setItem(row, column, QTableWidgetItem(text))
        if choose is not None:
            self.list.selectRow(choose)
            self.list.scrollToItem(self.list.item(choose, 0))
        self.list.blockSignals(False)
        known = bool(self.ground) and not self.marks.missing()
        rows = ball.counts(self.marks, self.where, length)
        self.table.setRowCount(len(rows))
        for row, (name, thirds, total) in enumerate(rows):
            for column, text in enumerate((name, *(thirds if known else ("-",) * 3), total)):
                self.table.setItem(row, column, QTableWidgetItem(str(text)))
        self.half.setText(measuring.clock(self.marks.second_half) if self.marks.second_half else "not set")
        self.show_plan()
        self.show_spots()

    def show_plan(self) -> None:
        if not self.ground:
            self.plan.text = ("The field of this game isn't marked yet. You can click already: once you've done \"Mark the field...\" "
                              "in the main window, everything you clicked shows up here.")
        elif self.marks.missing():
            self.plan.text = f"To see the spots here, say {self.marks.missing()}, on the right."
        else:
            self.plan.text = ""
        chosen = self.chosen()
        self.plan.spots = [(place, spot[1], n == chosen) for n, (spot, place) in enumerate(zip(self.marks.spots, self.where)) if place]
        self.delete_button.setEnabled(chosen is not None)
        self.plan.update()

    def closeEvent(self, event) -> None:
        self.player.stop()
        self.player.setSource(QUrl())  # lets go of the file
        event.accept()
