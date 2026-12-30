"""AstroWeather launcher: the one place the GUI is started from.

The installed `astroweather` command, `python -m astroweather` and the repo's `python main.py` all call main().
"""
import sys
import traceback

MIN_PYTHON = (3, 12)  # the GUI code uses 3.12-only f-string syntax


def _say(text):
    if sys.stderr is not None:  # windowed (console=False) PyInstaller builds have no stderr
        sys.stderr.write(text + "\n")


def main():
    """Start the AstroWeather window and run the Qt event loop. Returns the process exit code."""
    if sys.version_info < MIN_PYTHON:
        _say("AstroWeather needs Python 3.12 or newer.")
        return 1
    try:
        from PySide6.QtWidgets import QApplication

        from config import log_error
        from gui.app import AstroApp
    except ImportError as exc:
        _say(f"AstroWeather could not import a required module: {exc}\n"
             "From a source checkout run:  python main.py   (an installed copy with this error is missing package files).")
        raise

    def excepthook(exc_type, exc, tb):  # Qt slot / callback errors end up here
        log_error("".join(traceback.format_exception(exc_type, exc, tb)))
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = excepthook
    try:
        app = QApplication.instance() or QApplication(sys.argv)
        window = AstroApp()
        window.show()
        return app.exec()
    except Exception:
        log_error(traceback.format_exc())
        raise
