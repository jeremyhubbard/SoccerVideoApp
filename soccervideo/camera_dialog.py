"""The window for the camera: find it, start and stop recording, look after it, or go on to copying."""

from __future__ import annotations

import shlex
import time
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QMessageBox, QPushButton,
)

from soccervideo import find, pi
from soccervideo.colors_dialog import ColorsDialog
from soccervideo.work import Job


class CameraDialog(QDialog):
    def __init__(self, address: str, user: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Camera")
        self.job: Job | None = None
        self.can_stop = True  # what the job is doing may be broken off
        self.worked: tuple | None = None  # the address and user name the camera last answered with
        self.tried: tuple | None = None  # the last ones used in a terminal: only the user sees if that worked
        self.address = QComboBox(editable=True)
        self.address.setCurrentText(address)
        self.user = QLineEdit(user)
        self.find_button = QPushButton("Find camera")
        self.find_button.setAutoDefault(False)
        self.find_button.clicked.connect(self.find)
        self.said = QLabel(" ")
        self.said.setWordWrap(True)
        text = QLabel(
            "Connect the camera to your router with the network cable, switch it on and wait a minute. "
            "While it's connected, it only records when you start it here. Without the cable it records by itself."
        )
        text.setWordWrap(True)
        where = QHBoxLayout()
        where.addWidget(self.address, 1)
        where.addWidget(self.find_button)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.close_button = buttons.button(QDialogButtonBox.Close)
        self.show_button = buttons.addButton("Copy recordings...", QDialogButtonBox.AcceptRole)
        self.show_button.setDefault(True)
        self.setup_button = buttons.addButton("Set up connection (once)...", QDialogButtonBox.ActionRole)
        self.setup_button.clicked.connect(self.set_up)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form = QFormLayout(self)
        form.addRow(text)
        form.addRow("Camera's address", where)
        form.addRow("User name on the camera", self.user)
        self.start_button = QPushButton("Start recording")
        self.stop_button = QPushButton("Stop recording")
        self.start_button.clicked.connect(self.start_recording)
        self.stop_button.clicked.connect(self.stop_recording)
        self.check_button = QPushButton("Check camera")
        self.check_button.clicked.connect(self.check)
        self.update_button = QPushButton("Update now")
        self.update_button.clicked.connect(self.update_camera)
        self.more_button = QPushButton("More")
        self.more = QMenu(self)
        self.more.addAction("Show the live view passwords...", self.show_passwords)
        self.more.addAction("LED colors...", self.choose_colors)
        self.more.addAction("Save the camera's logs...", self.save_logs)
        self.more.addAction("Open a terminal on the camera (SSH)...", self.open_terminal)
        self.more.addSeparator()
        self.more.addAction("Restart the camera", self.restart)
        self.more.addAction("Switch the camera off", self.switch_off)
        self.more_button.setMenu(self.more)
        for title, some in (
            ("Recording", (self.start_button, self.stop_button)),
            ("Camera", (self.check_button, self.update_button, self.more_button)),
        ):
            row = QHBoxLayout()
            for button in some:
                button.setAutoDefault(False)
                row.addWidget(button)
            row.addStretch()
            form.addRow(title, row)
        form.addRow(self.said)
        form.addRow(buttons)
        self.resize(560, self.sizeHint().height())

    def camera(self) -> pi.Pi:
        return pi.Pi(*self.login())

    def login(self) -> tuple:
        return self.chosen_address(), self.user.text().strip()

    def chosen_address(self) -> str:
        """What's typed, or the address behind an entry of the list."""
        at = self.address.findText(self.address.currentText())
        data = self.address.itemData(at) if at >= 0 else None
        return (data or self.address.currentText()).strip()

    def find(self) -> None:
        user = self.user.text().strip()

        def work(job: Job) -> str:
            job.result = find.find_cameras(user, lambda part: job.say(part, f"Searching your network: {part:.0%}"), job.stopped)
            return ""

        self.begin(work, "Searching your network...", self.found)

    def begin(self, work, text: str, then=None, can_stop: bool = True) -> None:
        """Run work(job) in the background, then then(result) if it went well."""
        self.job = job = Job(work, self)
        self.can_stop = can_stop

        def ended(well: bool, said: str) -> None:
            job.wait()
            self.job = None
            self.enable(True)
            self.said.setText(said)
            if well and then:
                then(job.result)
            # Room for an answer of several lines.
            self.resize(self.width(), max(self.height(), self.layout().totalHeightForWidth(self.width())))

        job.progress.connect(lambda _, said: self.said.setText(said))
        job.ended.connect(ended)
        self.enable(False)
        self.close_button.setEnabled(can_stop)
        self.said.setText(text)
        job.start()

    def enable(self, on: bool) -> None:
        for widget in (
            self.find_button, self.show_button, self.setup_button, self.start_button, self.stop_button,
            self.check_button, self.update_button, self.more_button, self.close_button, self.address, self.user,
        ):
            widget.setEnabled(on)

    def tell(self, text: str, command, then=None) -> None:
        """Send the camera a command. command(camera) returns what to say, or what to give to then()."""
        login = self.login()
        try:
            camera = pi.Pi(*login)
        except pi.PiError as exc:
            self.said.setText(str(exc))
            return

        def work(job: Job) -> str:
            job.result = command(camera)
            return " " if then else job.result

        def answered(result) -> None:
            self.worked = login
            if then:
                then(result)

        self.begin(work, text, answered, can_stop=False)

    def start_recording(self) -> None:
        self.tell(
            "Starting. This can take a minute...",
            lambda camera: camera.start_recording() or "The camera is recording. You can close this window.",
        )

    def stop_recording(self) -> None:
        self.tell(
            "Stopping, and waiting until everything is saved...",
            lambda camera: camera.stop_recording() or "The recording has stopped and is saved.",
        )

    def check(self) -> None:
        self.tell("Asking the camera...", lambda camera: camera.info())

    def update_camera(self) -> None:
        self.tell("Updating the camera. This usually takes about a minute...", lambda camera: camera.update())

    def restart(self) -> None:
        self.tell(
            "Restarting...",
            lambda camera: camera.restart() or "The camera is restarting. It can be used again in about a minute.",
        )

    def switch_off(self) -> None:
        question = "Switch the camera off? You can only switch it on again at the camera itself."
        if QMessageBox.question(self, "Switch off", question) == QMessageBox.Yes:
            self.tell(
                "Switching off...",
                lambda camera: camera.switch_off() or "The camera is switching off. Wait until its LEDs are off before "
                "you unplug anything.",
            )

    def show_passwords(self) -> None:
        def show(them: dict) -> None:
            box = QMessageBox(QMessageBox.NoIcon, "Live view", "On your phone:", parent=self)
            box.setInformativeText(
                f"1. Join the Wi-Fi network {them['network']}\n    Password: {them['wifi_password']}\n\n"
                f"2. Open {them['page']}\n    Password: {them['page_password']}"
            )
            box.setTextInteractionFlags(Qt.TextSelectableByMouse)
            box.exec()

        self.tell("Asking the camera...", lambda camera: camera.passwords(), show)

    def choose_colors(self) -> None:
        def choose(answer: dict) -> None:
            ColorsDialog(camera, answer, self).exec()

        try:
            camera = self.camera()
        except pi.PiError as exc:
            self.said.setText(str(exc))
            return
        self.tell("Asking the camera...", lambda _: camera.colors(), choose)

    def save_logs(self) -> None:
        def save(text: str) -> None:
            name = str(Path.home() / f"camera-logs-{time.strftime('%Y%m%d-%H%M')}.txt")
            file, _ = QFileDialog.getSaveFileName(self, "Save the camera's logs", name, "Text (*.txt)")
            if not file:
                return
            try:
                Path(file).write_text(text, encoding="utf-8")
                self.said.setText(f"Saved as {file}")
            except OSError as exc:
                self.said.setText(f"Can't save the logs: {exc.strerror or exc}")

        self.tell("Getting the logs...", lambda camera: camera.logs(), save)

    def open_terminal(self) -> None:
        try:
            camera = self.camera()
            opened = pi.open_terminal(camera)
        except (pi.PiError, OSError) as exc:
            self.said.setText(str(exc))
            return
        self.tried = self.login()
        if opened:
            self.said.setText("Log in with the camera's password in the new window. Type exit to close it.")
        else:
            self.said.setText(f"Run this in a terminal: {shlex.join(pi.terminal_command(camera))}")

    def found(self, some: list) -> None:
        if not some:
            self.said.setText(
                "No camera found. Is it switched on, and connected to the same router as this computer? "
                "It needs about a minute after switching on."
            )
            return
        self.address.clear()
        for one in some:
            self.address.addItem(one.title, one.address)
        self.address.setCurrentIndex(0)
        if some[0].camera:
            self.said.setText("Found the camera." if len(some) == 1 else "Found several cameras. Choose one from the list.")
        elif some[0].raspberry:
            first = "Found a Raspberry Pi." if len(some) == 1 else "Found several Raspberry Pis. Choose the camera from the list."
            self.said.setText(first + ' If you haven\'t done it yet, "Set up connection" comes next.')
        else:
            self.said.setText("No Raspberry Pi found for certain. These devices might be the camera; choose one from the list.")

    def set_up(self) -> None:
        try:
            camera = self.camera()
            if not pi.open_setup(camera):
                box = QMessageBox(QMessageBox.Information, "Set up connection", "Run this once in a terminal:", parent=self)
                box.setDetailedText(shlex.join(pi.setup_command(camera)))
                box.exec()
            self.tried = self.login()
            self.said.setText('Once that worked, click "Check camera". The app then remembers this address and user name.')
        except pi.PiError as exc:
            QMessageBox.warning(self, "Set up connection", str(exc))

    def done(self, result: int) -> None:
        """Every way of closing comes through here."""
        if self.job is not None:
            if not self.can_stop:
                return  # the camera is about to answer, and the answer matters
            self.job.ended.disconnect()
            self.job.stop()
            self.job.wait()
            self.job = None
        super().done(result)
