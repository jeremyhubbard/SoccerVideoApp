"""The window for the colors of the camera's LEDs. A color shows on the LED itself while it's chosen."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QVBoxLayout,
)

from soccervideo.work import Job

# As the camera calls them: what they mean, and which LED shows them.
NAMES = {
    "BOOTING": ("Starting", 1),
    "IDLE": ("Ready, not recording", 1),
    "RECORDING": ("Recording", 1),
    "RECORDING_BACKUP": ("Recording on the backup drive", 1),
    "RECOVERING": ("Problem, trying again by itself", 1),
    "ERROR": ("Error", 1),
    "UPDATING": ("Updating", 1),
    "TEMP_WARNING": ("Getting hot", 2),
    "TEMP_DANGER": ("Too hot, recording paused", 1),
}
_ALIKE = 5.0
_SETTLE_MS = 250  # while the mouse is moving, not every color in between is sent
_RENEW_MS = 60_000  # the camera stops showing a color after two minutes


def on_the_led(color: tuple) -> QColor:
    """Roughly how an LED looks with this color. Its small values are much brighter than a screen's."""
    parts = [part / 255 for part in color]
    return QColor.fromRgbF(*(12.92 * p if p <= 0.0031308 else 1.055 * p ** (1 / 2.4) - 0.055 for p in parts))


def difference(one: tuple, other: tuple) -> float:
    """How different two LED colors look, whatever their brightness (in OKLab, 100 times). 0: the same."""

    def lab(color: tuple) -> tuple:
        r, g, b = (part / (max(color) or 1) for part in color)
        x = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
        y = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
        z = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
        return (
            0.2104542553 * x + 0.7936177850 * y - 0.0040720468 * z,
            1.9779984951 * x - 2.4285922050 * y + 0.4505937099 * z,
            0.0259040371 * x + 0.7827717662 * y - 0.8086757660 * z,
        )

    return 100 * sum((a - b) ** 2 for a, b in zip(lab(one), lab(other))) ** 0.5


class _Picker(QColorDialog):
    """Qt's color dialog as a part of another window, so it never closes by itself."""

    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.Widget)
        self.setOptions(QColorDialog.NoButtons | QColorDialog.DontUseNativeDialog | QColorDialog.NoEyeDropperButton)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            return
        event.ignore()  # Escape is for the window around it

    def done(self, result: int) -> None:
        pass


class ColorsDialog(QDialog):
    def __init__(self, camera, answer: dict, parent=None):
        """camera: a pi.Pi. answer: what its colors() said."""
        super().__init__(parent)
        self.setWindowTitle("LED colors")
        self.camera = camera
        self.job: Job | None = None
        self.has_leds = answer["enabled"]
        self.colors = {
            name: tuple(answer["colors"][name]) for name, (_, led) in NAMES.items() if name in answer["colors"] and led <= answer["leds"]
        }
        self.before = dict(self.colors)  # when this window opened
        self.saved = dict(self.colors)
        # What the camera has to do next, see _next(). One thing at a time.
        self._wanted: tuple | None = None  # (name, color) to show on the LED
        self._shown: tuple | None = None
        self._save = False
        self._closing: int | None = None

        self.list = QListWidget()
        self.list.setIconSize(QSize(22, 22))
        for name in self.colors:
            item = QListWidgetItem(NAMES[name][0])
            item.setData(Qt.UserRole, name)
            self.list.addItem(item)
        self.list.setMinimumWidth(260)
        self.picker = _Picker()
        self.alike = QLabel(" ")
        self.said = QLabel(" ")
        for label in (self.alike, self.said):
            label.setWordWrap(True)
        self.live = QCheckBox("Show the color on the camera while I choose")
        self.live.setChecked(self.has_leds)
        self.live.setEnabled(self.has_leds)
        if not self.has_leds:
            self.said.setText("The LEDs are turned off in the camera's settings. You can choose colors, but not see them on the camera.")
        text = QLabel(
            "Choose what you want to change, then its color. The squares show roughly what the LED looks like, but the LED itself is "
            "what counts. All three at 0 is off."
        )
        text.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.save_button = buttons.addButton("Save on the camera", QDialogButtonBox.ApplyRole)
        self.undo_button = buttons.addButton("Undo changes", QDialogButtonBox.ResetRole)
        for button in buttons.buttons():
            button.setAutoDefault(False)  # Enter in a number field must not save or close
        sides = QHBoxLayout()
        sides.addWidget(self.list)
        sides.addWidget(self.picker, 1)
        layout = QVBoxLayout(self)
        layout.addWidget(text)
        layout.addLayout(sides, 1)
        for widget in (self.alike, self.live, self.said, buttons):
            layout.addWidget(widget)

        self._settle = QTimer(self, singleShot=True, interval=_SETTLE_MS)
        self._settle.timeout.connect(self._show_color)
        self._renew = QTimer(self, interval=_RENEW_MS)
        self._renew.timeout.connect(self._show_again)
        self._renew.start()
        self.list.currentRowChanged.connect(self._chosen)
        self.picker.currentColorChanged.connect(self._picked)
        self.live.toggled.connect(self._live_changed)
        self.save_button.clicked.connect(self.save)
        self.undo_button.clicked.connect(self.undo)
        buttons.rejected.connect(self.reject)
        self._refresh()
        self.list.setCurrentRow(0)
        self.list.setMinimumHeight(self.list.sizeHintForRow(0) * self.list.count() + 12)

    def name(self) -> str:
        return self.list.currentItem().data(Qt.UserRole)

    # -- choosing

    def _chosen(self) -> None:
        self.picker.blockSignals(True)
        self.picker.setCurrentColor(QColor(*self.colors[self.name()]))
        self.picker.blockSignals(False)
        self._refresh()
        self._settle.start()

    def _picked(self, color: QColor) -> None:
        self.colors[self.name()] = (color.red(), color.green(), color.blue())
        self._refresh()
        self._settle.start()

    def undo(self) -> None:
        self.colors = dict(self.before)
        self._chosen()

    def _refresh(self) -> None:
        for row in range(self.list.count()):
            item = self.list.item(row)
            item.setIcon(self._square(self.colors[item.data(Qt.UserRole)]))
        self.save_button.setEnabled(self.colors != self.saved)
        self.undo_button.setEnabled(self.colors != self.before)
        if self.list.currentItem():
            others = self.too_much_like(self.name())
            text = f"This looks a lot like: {', '.join(others)}. Can you tell them apart from a few meters away?" if others else " "
            self.alike.setText(text)

    def too_much_like(self, name: str) -> list:
        """The names, for the user, of the same LED's colors that are hard to tell from this one."""
        return [
            NAMES[other][0] for other, color in self.colors.items()
            if other != name and NAMES[other][1] == NAMES[name][1] and any(color) == any(self.colors[name])
            and difference(color, self.colors[name]) < _ALIKE
        ]

    @staticmethod
    def _square(color: tuple) -> QIcon:
        picture = QPixmap(22, 22)
        picture.fill(Qt.transparent)
        painter = QPainter(picture)
        painter.setPen(QColor(128, 128, 128))
        painter.setBrush(on_the_led(color))
        painter.drawRect(1, 1, 19, 19)
        painter.end()
        icon = QIcon(picture)
        icon.addPixmap(picture, QIcon.Selected)  # otherwise it's tinted in the selected row
        return icon

    # -- the camera

    def _show_color(self) -> None:
        if self.live.isChecked():
            self._wanted = (self.name(), self.colors[self.name()])
            self._next()

    def _show_again(self) -> None:
        if self._shown and self._wanted:
            self._shown = None
            self._next()

    def _live_changed(self, on: bool) -> None:
        self._wanted = None
        self._show_color() if on else self._next()

    def save(self) -> None:
        self._settle.stop()
        self._save = True
        self._next()

    def _next(self) -> None:
        if self.job is not None:
            return  # it comes back here when it's done
        if self._save:
            new = {name: color for name, color in self.colors.items() if color != self.saved[name]}
            self._enable(False)
            self._ask(lambda: self.camera.set_colors(new), self._saved, "Saving...")
        elif self._closing is not None and not self._shown:
            super().done(self._closing)
        elif self._closing is not None or (self._shown and not self._wanted):
            self._ask(self.camera.end_show_color, self._ended)
        elif self._wanted and self._wanted != self._shown:
            wanted = self._wanted
            self._ask(lambda: self.camera.show_color(*wanted), lambda well: self._now_shown(wanted, well))

    def _ask(self, command, then, text: str = "") -> None:
        self.job = job = Job(lambda job: command() or " ", self)
        if text:
            self.said.setText(text)

        def ended(well: bool, said: str) -> None:
            job.wait()
            self.job = None
            self.said.setText(said)
            then(well)
            self._next()

        job.ended.connect(ended)
        job.start()

    def _now_shown(self, wanted: tuple, well: bool) -> None:
        self._shown = wanted
        if not well:  # not again and again: only with the next color
            self._shown = self._wanted = None

    def _ended(self, well: bool) -> None:
        self._shown = None  # if it went wrong, the camera ends it by itself

    def _saved(self, well: bool) -> None:
        self._save = False
        self._enable(True)
        if well:
            self.saved = dict(self.colors)
            self._shown = self._wanted = None  # the camera goes back to what it normally shows
            self.said.setText("Saved. The camera uses these colors now.")
        self._refresh()

    def _enable(self, on: bool) -> None:
        for widget in (self.list, self.picker, self.live, self.save_button, self.undo_button):
            widget.setEnabled(on)
        self.live.setEnabled(on and self.has_leds)

    def done(self, result: int) -> None:
        """Every way of closing comes through here."""
        if self._save or self._closing is not None:
            return
        if self.colors != self.saved:
            question = "Close without saving the new colors on the camera?"
            if QMessageBox.question(self, "LED colors", question) != QMessageBox.Yes:
                return
        self._settle.stop()
        self._renew.stop()
        self._wanted, self._closing = None, result
        self._enable(False)
        self._next()
