"""Entry point: the `astroweather` command, `python -m astroweather` and `python main.py` share one launcher."""
import importlib
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))  # shortcut: these tests run from a checkout; the installed-wheel check is separate


class EntryPointTests(unittest.TestCase):
    def test_console_script_reaches_the_launcher(self):
        scripts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
        module, _, attr = scripts["astroweather"].partition(":")
        entry = getattr(importlib.import_module(module), attr)
        from astroweather import app
        with mock.patch.object(app, "main", return_value=7) as launcher:
            self.assertEqual(entry(), 7)
        launcher.assert_called_once_with()

    def test_importing_the_package_does_not_load_qt(self):
        code = "import sys; sys.path.insert(0, sys.argv[1]); import astroweather; assert 'PySide6' not in sys.modules"
        subprocess.run([sys.executable, "-c", code, str(ROOT / "src")], check=True)

    def test_root_main_py_is_only_a_launcher(self):
        text = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("astroweather.app", text)
        self.assertNotIn("AstroApp", text)


if __name__ == "__main__":
    unittest.main()
