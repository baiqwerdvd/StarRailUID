from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.check_dependency_sync import ROOT, check_dependency_sync
from tests.support import load_module, stub_module


class DependencySyncTests(unittest.TestCase):
    def test_missing_package_warns_without_blocking_registration(self):
        logger, plugins = Mock(), Mock()
        stubs = {
            "gsuid_core.logger": stub_module("logger", logger=logger),
            "gsuid_core.sv": stub_module("sv", Plugins=plugins),
        }
        with patch.dict(sys.modules), patch("importlib.util.find_spec", return_value=None):
            sys.modules.pop("starrail_damage_cal", None)
            load_module("StarRailUID/__init__.py", stubs)
        self.assertIn("starrail-damage-cal", logger.warning.call_args.args[0])
        self.assertIn(sys.executable, logger.warning.call_args.args[0])
        plugins.assert_called_once()
        logger.reset_mock()
        stubs["starrail_damage_cal"] = stub_module("starrail_damage_cal")
        load_module("StarRailUID/__init__.py", stubs)
        logger.warning.assert_not_called()

    def test_runtime_pins_match(self):
        self.assertEqual(check_dependency_sync(ROOT), [])

    def test_stale_pip_pin_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("pyproject.toml", "uv.lock", "pdm.lock", "poetry.lock", "requirements.txt"):
                (root / name).write_bytes((ROOT / name).read_bytes())
            path = root / "requirements.txt"
            path.write_text(
                re.sub(r"starrail-damage-cal==[^\s;]+", "starrail-damage-cal==0.0.0", path.read_text())
            )
            errors = check_dependency_sync(root)
            self.assertTrue(any("starrail-damage-cal: requirements.txt=0.0.0" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
