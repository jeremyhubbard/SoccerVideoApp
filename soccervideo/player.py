"""Plays the videos of a game. Can turn them the right way up for a camera that hangs upside down, and undo
the squeezing that fits both lenses into one picture."""

from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, QSizeF, Qt, QUrl, Signal
from PySide6.QtGui import QPainter
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QStyle, QStyleOptionSlider, QVBoxLayout, QWidget,
)

_SKIP_MS = 10_000
# How much wider a recording has to be for normal proportions. The camera squeezes 4056 columns into 1920; stitching
# uses the same width. Checked on 2026-12-23: things that are round in reality are round with this.
_WIDER = 4056 / 1920


def clock(ms: int) -> str:
    minutes, seconds = divmod(max(0, ms) // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


class Picture(QWidget):
    """Shows the frames. A recording holds two pictures side by side: each is turned in its own place."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.sink = QVideoSink(self)
        self.sink.videoFrameChanged.connect(self.show_frame)
        self.image = None
        self.flip = False
        self.halves = 1
        self.wider = 1.0
        self.setMinimumSize(480, 200)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def show_frame(self, frame) -> None:
        if frame.isValid():
            self.image = frame.toImage()
            self.update()

    def shown_size(self) -> QSizeF:
        size = QSizeF(self.image.size())
        return QSizeF(size.width() * self.wider, size.height()).scaled(QSizeF(self.size()), Qt.KeepAspectRatio)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.black)
        if self.image is None or self.image.isNull():
            return
        size = self.shown_size()
        left, top = (self.width() - size.width()) / 2, (self.height() - size.height()) / 2
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        halves = self.halves if self.flip else 1
        wide, part = size.width() / halves, self.image.width() // halves
        for n in range(halves):
            painter.save()
            painter.translate(left + wide * (n + 0.5), top + size.height() / 2)
            if self.flip:
                painter.rotate(180)
            target = QRectF(-wide / 2, -size.height() / 2, wide, size.height())
            painter.drawImage(target, self.image, QRectF(QRect(part * n, 0, part, self.image.height())))
            painter.restore()


class Slider(QSlider):
    """Jumps to where it's clicked, instead of a step in that direction."""

    def mousePressEvent(self, event) -> None:
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        handle = self.style().subControlRect(QStyle.CC_Slider, option, QStyle.SC_SliderHandle, self)
        if event.button() == Qt.LeftButton and not handle.contains(event.position().toPoint()):
            room = self.width() - handle.width()
            place = int(event.position().x() - handle.width() / 2)
            value = QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), place, room)
            self.setValue(value)
            self.sliderMoved.emit(value)
        super().mousePressEvent(event)


class Player(QWidget):
    flipped = Signal(bool)
    widened = Signal(bool)

    def __init__(self, title: str, videos: list, flip: bool, widen: bool, parent=None):
        """videos: [(title, file)]"""
        super().__init__(parent, Qt.Window)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(title)
        self.resize(1100, 700)
        self.videos = videos
        self.picture = Picture()
        self.sound = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.sound)
        self.player.setVideoSink(self.picture.sink)

        self.choice = QComboBox()
        self.choice.addItems([name for name, _ in videos])
        self.choice.setVisible(len(videos) > 1)
        self.play_button = QPushButton("Pause")
        self.back_button, self.forward_button = QPushButton("- 10 s"), QPushButton("+ 10 s")
        self.slider = Slider(Qt.Horizontal)
        self.time = QLabel("0:00")
        self.flip = QCheckBox("Turn 180\N{DEGREE SIGN}")
        self.flip.setChecked(flip)
        self.widen = QCheckBox("Normal proportions")
        self.widen.setToolTip("The camera squeezes the picture of each lens to half its width. This undoes that.")
        self.widen.setChecked(widen)
        self.said = QLabel()
        self.said.setWordWrap(True)
        self.said.hide()
        row = QHBoxLayout()
        for widget in (self.play_button, self.back_button, self.forward_button):
            row.addWidget(widget)
        row.addWidget(self.slider, 1)
        for widget in (self.time, self.flip, self.widen, self.choice):
            row.addWidget(widget)
        layout = QVBoxLayout(self)
        layout.addWidget(self.picture, 1)
        layout.addWidget(self.said)
        layout.addLayout(row)

        self.play_button.clicked.connect(self.play_or_pause)
        self.back_button.clicked.connect(lambda: self.skip(-_SKIP_MS))
        self.forward_button.clicked.connect(lambda: self.skip(_SKIP_MS))
        self.slider.sliderMoved.connect(self.player.setPosition)
        self.choice.currentIndexChanged.connect(self.open)
        self.flip.toggled.connect(self.turn)
        self.widen.toggled.connect(self.stretch)
        self.player.positionChanged.connect(self.moved)
        self.player.durationChanged.connect(lambda ms: self.slider.setRange(0, ms))
        self.player.playbackStateChanged.connect(self.show_state)
        self.player.mediaStatusChanged.connect(self.next_part)
        self.player.errorOccurred.connect(self.failed)
        self.open(0)

    def open(self, number: int) -> None:
        name, file = self.videos[number]
        self.said.hide()
        # Stitched videos hold one picture, and the stitching has already turned and widened it.
        stitched = name.startswith("Stitched")
        self.picture.halves = 1 if stitched else 2
        self.picture.flip = self.flip.isChecked() and not stitched
        self.picture.wider = _WIDER if self.widen.isChecked() and not stitched else 1.0
        self.flip.setEnabled(not stitched)
        self.widen.setEnabled(not stitched)
        self.player.setSource(QUrl.fromLocalFile(str(file)))
        self.player.play()

    def turn(self, on: bool) -> None:
        self.picture.flip = on
        self.picture.update()
        self.flipped.emit(on)

    def stretch(self, on: bool) -> None:
        self.picture.wider = _WIDER if on else 1.0
        self.picture.update()
        self.widened.emit(on)

    def play_or_pause(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def skip(self, ms: int) -> None:
        self.player.setPosition(min(max(0, self.player.position() + ms), self.player.duration()))

    def moved(self, ms: int) -> None:
        if not self.slider.isSliderDown():
            self.slider.setValue(ms)
        self.time.setText(f"{clock(ms)} / {clock(self.player.duration())}")

    def show_state(self, state) -> None:
        self.play_button.setText("Pause" if state == QMediaPlayer.PlayingState else "Play")

    def next_part(self, status) -> None:
        """A recording in several parts plays on."""
        after = self.choice.currentIndex() + 1
        if status == QMediaPlayer.EndOfMedia and after < len(self.videos) and "part" in self.choice.currentText():
            self.choice.setCurrentIndex(after)

    def failed(self, error, text: str) -> None:
        self.said.setText(f"This video can't be played: {text}")
        self.said.show()

    def keyPressEvent(self, event) -> None:
        keys = {Qt.Key_Space: self.play_or_pause, Qt.Key_Left: self.back_button.click, Qt.Key_Right: self.forward_button.click}
        if event.key() in keys:
            keys[event.key()]()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        self.player.stop()
        self.player.setSource(QUrl())  # lets go of the file
        event.accept()
