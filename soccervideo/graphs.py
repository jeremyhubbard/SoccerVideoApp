"""The graphs of an endurance test: one below the other, with the same time axis."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from soccervideo.endurance import TOO_HOT, extreme

# (title, unit, digits, [(key, name)], lowest and highest value that's always shown, (limit, its name), what stands out)
_GRAPHS = (
    ("Temperature", "°C", 0, [("processor", "Processor"), ("lenses", "Lenses")], (40, 85), (TOO_HOT, f"Processor: recording pauses at {TOO_HOT} °C"), max),
    ("Pictures per second", "", 1, [("rate", "Pictures per second")], (26, 32), None, min),
    ("Video waiting for the drive", "s", 1, [("waiting", "Waiting for the drive")], (0, 10), None, max),
)
_LIGHT, _DARK = ("#257de0", "#f47230"), ("#338ced", "#e76624")
_LEFT, _RIGHT, _TITLE, _BOTTOM, _GAP = 38, 14, 22, 20, 8
_STEPS = (1, 2, 5, 10, 15, 20, 30, 60, 120)


def scale(values: list, always: tuple) -> tuple:
    """(lowest, highest, step) of an axis with 2 to 5 round steps that shows everything."""
    low, high = min([*values, always[0]]), max([*values, always[1]])
    step = next(s for base in range(-1, 6) for s in (10**base, 2 * 10**base, 5 * 10**base) if (high - low) / s <= 4)
    return math.floor(low / step) * step, math.ceil(high / step) * step, step


class Graphs(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(300)
        self.setMouseTracking(True)
        self.samples: list = []
        self.at: int | None = None  # the sample the mouse points at

    def show_samples(self, samples: list) -> None:
        self.samples, self.at = list(samples), None
        self.setVisible(len(self.samples) > 1)
        self.update()

    def _span(self) -> float:
        return max(60.0, self.samples[-1]["t"])

    def _x(self, t: float) -> float:
        return _LEFT + t / self._span() * (self.width() - _LEFT - _RIGHT)

    def mouseMoveEvent(self, event) -> None:
        if self.samples:
            x = event.position().x()
            self.at = min(range(len(self.samples)), key=lambda n: abs(self._x(self.samples[n]["t"]) - x))
            self.update()

    def leaveEvent(self, event) -> None:
        self.at = None
        self.update()

    def paintEvent(self, event) -> None:
        if len(self.samples) < 2:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        self.surface = self.palette().color(QPalette.Base)
        dark = self.surface.lightness() < 128
        self.ink, self.quiet = QColor("#efefef" if dark else "#191919"), QColor("#9c9c9c" if dark else "#666666")
        self.grid, self.colors = QColor("#383838" if dark else "#e4e4e4"), _DARK if dark else _LIGHT
        painter.fillRect(self.rect(), self.surface)
        height = (self.height() - _BOTTOM) / len(_GRAPHS)
        for number, graph in enumerate(_GRAPHS):
            top = number * height + _TITLE
            self._graph(painter, graph, QRectF(_LEFT, top, self.width() - _LEFT - _RIGHT, height - _TITLE - _GAP))
        self._times(painter)
        if self.at is not None:
            self._readout(painter)

    def _text(self, painter, x: float, middle: float, text: str, color, align=Qt.AlignLeft) -> QRectF:
        width = QFontMetricsF(painter.font()).horizontalAdvance(text) + 2
        left = x if align == Qt.AlignLeft else x - width if align == Qt.AlignRight else x - width / 2
        box = QRectF(left, middle - 9, width, 18)
        painter.setPen(color)
        painter.drawText(box, Qt.AlignVCenter | Qt.AlignLeft, text)
        return box

    def _graph(self, painter, graph: tuple, area: QRectF) -> None:
        title, unit, digits, lines, always, limit, pick = graph
        lines = [line for line in lines if extreme(self.samples, line[0])]
        middle = area.top() - _TITLE / 2 - 1
        x = self._text(painter, 4, middle, f"{title} ({unit})" if unit else title, self.ink).right() + 18
        if len(lines) > 1:
            for (_, name), color in zip(lines, self.colors):
                painter.setPen(QPen(QColor(color), 2))
                painter.drawLine(QPointF(x, middle), QPointF(x + 14, middle))
                x = self._text(painter, x + 20, middle, name, self.quiet).right() + 14
        low, high, step = scale([s[key] for key, _ in lines for s in self.samples if s.get(key) is not None], always)

        def y(value: float) -> float:
            return area.bottom() - (value - low) / (high - low) * area.height()

        for n in range(round((high - low) / step) + 1):
            value = low + n * step
            painter.setPen(QPen(self.grid, 1))
            painter.drawLine(QPointF(area.left(), y(value)), QPointF(area.right(), y(value)))
            self._text(painter, area.left() - 5, y(value), f"{value:g}", self.quiet, Qt.AlignRight)
        if limit:
            pen = QPen(self.quiet, 1.5)
            pen.setDashPattern([4, 2.7])
            painter.setPen(pen)
            painter.drawLine(QPointF(area.left(), y(limit[0])), QPointF(area.right(), y(limit[0])))
            self._text(painter, area.right(), middle, limit[1], self.quiet, Qt.AlignRight)
        for (key, _), color in zip(lines, self.colors):
            painter.setPen(QPen(QColor(color), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            part = QPolygonF()
            for sample in [*self.samples, {"t": 0}]:  # the last one draws what's left
                if sample.get(key) is not None:
                    part.append(QPointF(self._x(sample["t"]), y(sample[key])))
                elif part.size():
                    painter.drawPolyline(part) if part.size() > 1 else painter.drawPoint(part.first())
                    part = QPolygonF()
        marked = [(extreme(self.samples, key, pick), key, color) for (key, _), color in zip(lines, self.colors)]
        highest = max((sample[key] for sample, key, _ in marked), default=0)
        for sample, key, color in marked:
            point = QPointF(self._x(sample["t"]), y(sample[key]))
            self._dot(painter, point, color)
            below = pick is min or sample[key] < highest  # so the labels of two lines stay apart
            if below and point.y() + 22 > area.bottom() + 4:
                below = False
            elif not below and point.y() - 21 < area.top() - 4:
                below = True
            x = min(max(point.x(), area.left() + 16), area.right() - 16)
            self._text(painter, x, point.y() + (13 if below else -12), f"{sample[key]:.{digits}f}", self.ink, Qt.AlignHCenter)
        if self.at is not None:
            sample = self.samples[self.at]
            painter.setPen(QPen(self.quiet, 1))
            painter.drawLine(QPointF(self._x(sample["t"]), area.top()), QPointF(self._x(sample["t"]), area.bottom()))
            for (key, _), color in zip(lines, self.colors):
                if sample.get(key) is not None:
                    self._dot(painter, QPointF(self._x(sample["t"]), y(sample[key])), color)

    def _dot(self, painter, point: QPointF, color: str) -> None:
        painter.setPen(QPen(self.surface, 2))
        painter.setBrush(QColor(color))
        painter.drawEllipse(point, 5, 5)
        painter.setBrush(Qt.NoBrush)

    def _times(self, painter) -> None:
        minutes = self._span() / 60
        step = next((s for s in _STEPS if minutes / s <= 8), 240)
        for n in range(int(minutes // step) + 1):
            x = self._x(n * step * 60)
            text = f"{n * step} min"
            self._text(painter, max(x, _LEFT + 14) if n else x, self.height() - _BOTTOM / 2, text, self.quiet, Qt.AlignHCenter if n else Qt.AlignLeft)

    def _readout(self, painter) -> None:
        """What the values are where the mouse is."""
        sample = self.samples[self.at]
        rows = [(f"{sample['t'] / 60:.0f} min", "since the start", None)]
        for _, unit, digits, lines, *_ in _GRAPHS:
            for (key, name), color in zip(lines, self.colors):
                if sample.get(key) is not None:
                    rows.append((f"{sample[key]:.{digits}f} {unit}".strip(), name, color))
        metrics = QFontMetricsF(painter.font())
        first = max(metrics.horizontalAdvance(value) for value, _, _ in rows) + 28
        width = first + max(metrics.horizontalAdvance(name) for _, name, _ in rows) + 18
        x = self._x(sample["t"]) + 12
        box = QRectF(x if x + width < self.width() else x - width - 24, 26, width, 18 * len(rows) + 10)
        painter.setPen(QPen(self.grid, 1))
        painter.setBrush(self.surface)
        painter.drawRoundedRect(box, 4, 4)
        painter.setBrush(Qt.NoBrush)
        for n, (value, name, color) in enumerate(rows):
            middle = box.top() + 14 + n * 18
            if color:
                painter.setPen(QPen(QColor(color), 2))
                painter.drawLine(QPointF(box.left() + 8, middle), QPointF(box.left() + 18, middle))
            self._text(painter, box.left() + 24, middle, value, self.ink)
            self._text(painter, box.left() + first + 6, middle, name, self.quiet)
