"""Mark the field: click a few line corners in a picture of the empty field."""

from __future__ import annotations

import dataclasses

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QMessageBox, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from soccervideo import fields, measuring

_DONE, _NOW = QColor("#ffd400"), QColor("#ff3b30")
_LINES = {"blue": QColor("#5b8cff"), "yellow": QColor("#ffd84d"), "white": QColor("#ffffff")}
_ZOOM = 1.5  # screen pixels per picture pixel in the enlarged part
GOALS = {"": "I don't know", "left": "The left goal", "right": "The right goal"}


def draw_mark(painter: QPainter, at: QPointF, text: str, color: QColor) -> None:
    painter.setPen(QPen(color, 2))
    painter.drawLine(at + QPointF(-9, 0), at + QPointF(9, 0))
    painter.drawLine(at + QPointF(0, -9), at + QPointF(0, 9))
    painter.fillRect(QRectF(at.x() + 6, at.y() - 22, 18, 16), QColor(0, 0, 0, 170))
    painter.drawText(QRectF(at.x() + 6, at.y() - 22, 18, 16), Qt.AlignCenter, text)


class Part(QWidget):
    """The picture, or an enlarged part of it, with the marked spots."""

    clicked = Signal(float, float)  # in pixels of the picture

    def __init__(self, picture: QPixmap, zoom: float = 0):
        super().__init__()
        self.picture, self.zoom = picture, zoom  # 0: the whole picture
        self.center = QPointF(picture.width() / 2, picture.height() / 2)
        self.marks: list = []  # (x, y, text, color)
        self.frame = QRectF()  # drawn around the enlarged part
        self.setCursor(Qt.CrossCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding if zoom else QSizePolicy.Preferred)
        self.setMinimumSize(500, 260 if zoom else 180)

    def view(self) -> tuple:
        """(part of the picture that's shown, screen pixels per picture pixel, left, top)."""
        if self.zoom:
            wide, high = self.width() / self.zoom, self.height() / self.zoom
            return QRectF(self.center.x() - wide / 2, self.center.y() - high / 2, wide, high), self.zoom, 0, 0
        scale = min(self.width() / self.picture.width(), self.height() / self.picture.height())
        left, top = (self.width() - self.picture.width() * scale) / 2, (self.height() - self.picture.height() * scale) / 2
        return QRectF(self.picture.rect()), scale, left, top

    def to_screen(self, x: float, y: float) -> QPointF:
        part, scale, left, top = self.view()
        return QPointF((x - part.x()) * scale + left, (y - part.y()) * scale + top)

    def paintEvent(self, event) -> None:
        part, scale, left, top = self.view()
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.black)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawPixmap(QRectF(left, top, part.width() * scale, part.height() * scale), self.picture, part)
        if not self.frame.isNull():
            painter.setPen(QPen(_NOW, 2))
            painter.drawRect(QRectF(self.to_screen(self.frame.left(), self.frame.top()), self.to_screen(self.frame.right(), self.frame.bottom())))
        for x, y, text, color in self.marks:
            draw_mark(painter, self.to_screen(x, y), text, color)

    def mousePressEvent(self, event) -> None:
        part, scale, left, top = self.view()
        x, y = (event.position().x() - left) / scale + part.x(), (event.position().y() - top) / scale + part.y()
        if event.button() == Qt.LeftButton and 0 <= x < self.picture.width() and 0 <= y < self.picture.height():
            self.clicked.emit(x, y)


class Plan(QWidget):
    """The field from above, with the spots to click."""

    def __init__(self):
        super().__init__()
        self.field, self.now, self.done = None, 0, set()
        self.setFixedHeight(230)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#2f6b3a"))
        if self.field is None:
            return
        length, width = self.field.size
        scale = min((self.width() - 40) / length, (self.height() - 40) / width)
        left, bottom = (self.width() - length * scale) / 2, (self.height() + width * scale) / 2
        place = lambda x, y: QPointF(left + x * scale, bottom - y * scale)
        for line in self.field.drawing:
            painter.setPen(QPen(_LINES[line["color"]], 2))
            painter.drawPolyline(QPolygonF([place(*point) for point in line["path"]]))
        for n, spot in enumerate(self.field.spots):
            color = _NOW if n == self.now else _DONE if n in self.done else QColor("#dddddd")
            at = place(*spot["at"])
            painter.setPen(QPen(Qt.black, 1))
            painter.setBrush(color)
            painter.drawEllipse(at, 9, 9)
            painter.drawText(QRectF(at.x() - 9, at.y() - 9, 18, 18), Qt.AlignCenter, str(n + 1))
        painter.setPen(Qt.white)
        painter.drawText(self.rect().adjusted(0, 0, 0, -2), Qt.AlignHCenter | Qt.AlignBottom, "The camera stands on this side")


class FieldDialog(QDialog):
    def __init__(self, title: str, picture, known: list, setup: measuring.Setup, length: float, layout: str, parent=None):
        """picture: file; known: fields.load(); length: of the video in seconds; layout: of its calibration."""
        super().__init__(parent)
        self.setWindowTitle(f"Mark the field: {title}")
        self.resize(1360, 860)
        self.known, self.length, self.layout_of_video = known, length, layout
        self.setup = dataclasses.replace(setup)
        self.clicks = {int(n): (x, y) for n, x, y in setup.clicks}
        self.now = 0
        pixmap = QPixmap(str(picture))
        self.whole, self.close_up, self.plan = Part(pixmap), Part(pixmap, _ZOOM), Plan()
        self.whole.clicked.connect(self.look_at)
        self.close_up.clicked.connect(self.mark)

        self.field = QComboBox()
        for field in known:
            self.field.addItem(field.name, field.key)
        self.field.setCurrentIndex(max(0, self.field.findData(setup.field)))
        self.field.currentIndexChanged.connect(self.change_field)
        self.task = QLabel()
        self.task.setWordWrap(True)
        self.spots = QListWidget()
        self.spots.currentRowChanged.connect(self.choose)
        self.skip_button = QPushButton("I can't see this one")
        self.skip_button.clicked.connect(self.skip)
        self.begin = QLineEdit(measuring.clock(setup.begin))
        self.end = QLineEdit(measuring.clock(setup.end or length))
        self.goal = QComboBox()
        for key, text in GOALS.items():
            self.goal.addItem(text, key)
        self.goal.setCurrentIndex(max(0, self.goal.findData(setup.defended)))
        form = QFormLayout()
        form.addRow("Field:", self.field)
        times = QHBoxLayout()
        times.addWidget(self.begin)
        times.addWidget(QLabel("to"))
        times.addWidget(self.end)
        form.addRow("The game is in the video from", times)
        form.addRow("Our team first defended", self.goal)
        note = QLabel("Leave out the warm-up and the time after the game. Halftime is found automatically.")
        note.setWordWrap(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.ok = self.buttons.addButton("Measure the field", QDialogButtonBox.AcceptRole)
        self.buttons.accepted.connect(self.finish)
        self.buttons.rejected.connect(self.reject)

        left = QVBoxLayout()
        left.addWidget(self.task)
        left.addWidget(self.close_up, 3)
        left.addWidget(QLabel("The whole picture. Click in it to enlarge another part:"))
        left.addWidget(self.whole, 2)
        side = QWidget()
        side.setFixedWidth(400)
        right = QVBoxLayout(side)
        right.setContentsMargins(0, 0, 0, 0)
        right.addWidget(self.plan)
        right.addWidget(self.spots, 1)
        right.addWidget(self.skip_button)
        right.addLayout(form)
        right.addWidget(note)
        right.addWidget(self.buttons)
        layout = QHBoxLayout(self)
        layout.addLayout(left, 1)
        layout.addWidget(side)
        self.show_field()

    @property
    def chosen(self) -> fields.Field:
        return self.known[self.field.currentIndex()]

    def change_field(self) -> None:
        self.clicks = {}
        self.show_field()

    def show_field(self) -> None:
        self.plan.field = self.chosen
        self.spots.blockSignals(True)
        self.spots.clear()
        self.spots.addItems([""] * len(self.chosen.spots))
        self.spots.blockSignals(False)
        self.choose(next((n for n in range(len(self.chosen.spots)) if n not in self.clicks), 0))

    def choose(self, n: int) -> None:
        """Go to a spot, and to where it probably is in the picture."""
        self.now = n
        at = self.clicks.get(n) or self.chosen.spots[n]["about"]
        if at:
            self.close_up.center = QPointF(*at)
        self.update_marks()

    def look_at(self, x: float, y: float) -> None:
        self.close_up.center = QPointF(x, y)
        self.update_marks()

    def mark(self, x: float, y: float) -> None:
        self.clicks[self.now] = (round(x, 1), round(y, 1))
        self.go_on()

    def skip(self) -> None:
        self.clicks.pop(self.now, None)
        self.go_on()

    def go_on(self) -> None:
        """To the next spot that isn't marked; stay if that was the last one."""
        after = [n for n in range(self.now + 1, len(self.chosen.spots)) if n not in self.clicks]
        self.choose(after[0]) if after else self.update_marks()

    def update_marks(self) -> None:
        spots, clicks = self.chosen.spots, self.clicks
        for n, spot in enumerate(spots):
            self.spots.item(n).setText(f"{n + 1}. {spot['text']}" + ("   ✓" if n in clicks else ""))
        self.spots.blockSignals(True)
        self.spots.setCurrentRow(self.now)
        self.spots.blockSignals(False)
        marks = [(x, y, str(n + 1), _NOW if n == self.now else _DONE) for n, (x, y) in clicks.items()]
        self.close_up.marks = self.whole.marks = marks
        self.whole.frame = self.close_up.view()[0]
        self.plan.now, self.plan.done = self.now, set(clicks)
        right_kind = self.chosen.layout == self.layout_of_video
        if not right_kind:
            self.task.setText(
                "<b>This field can't be used for this game yet.</b> It was measured with recordings from before "
                "2026-12-22. The camera's picture has changed since then, so the distances would be wrong. The field "
                "has to be measured once with a new recording."
            )
        elif len(clicks) >= fields.ENOUGH and self.now in clicks:
            self.task.setText(f"<b>{len(clicks)} spots are marked.</b> Check that each cross is exactly on its corner, then click Measure the field.")
        else:
            again = "Click again to correct it." if self.now in clicks else "Click exactly on it in the enlarged picture."
            self.task.setText(f"<b>Spot {self.now + 1}: {spots[self.now]['text']}.</b> {again} The drawing on the right shows where it is on the field.")
        self.ok.setEnabled(right_kind and len(clicks) >= fields.ENOUGH)
        for widget in (self.whole, self.close_up, self.plan):
            widget.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.whole.frame = self.close_up.view()[0]

    def finish(self) -> None:
        try:
            begin, end = measuring.seconds(self.begin.text()), measuring.seconds(self.end.text())
            if not begin < end:
                raise measuring.Unclear("The game can't end before it starts.")
        except measuring.Unclear as exc:
            QMessageBox.information(self, "Mark the field", str(exc))
            return
        self.setup.field, self.setup.defended = self.chosen.key, self.goal.currentData()
        self.setup.clicks = [[n, x, y] for n, (x, y) in sorted(self.clicks.items())]
        self.setup.begin, self.setup.end = begin, end if end < int(self.length) else 0
        self.accept()
