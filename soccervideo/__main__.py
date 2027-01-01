"""Start the app: python -m soccervideo"""

import sys

from PySide6.QtWidgets import QApplication

from soccervideo.settings import Settings
from soccervideo.window import Window


def main() -> int:
    app = QApplication(sys.argv)
    window = Window(Settings.start())
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
