import importlib.util
import unittest
from pathlib import Path


class CloseMetricsImportTest(unittest.TestCase):
    def test_fallback_uses_hash_checked_daily_breadth_reader(self):
        path = Path(__file__).resolve().parents[1] / "orchestrator/src/finance/legacy/close_metrics.py"
        spec = importlib.util.spec_from_file_location("legacy_close_metrics", path)
        self.assertIsNotNone(spec)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(callable(module.read_record))
        self.assertEqual(module.read_record.__module__, "stock_market.daily_breadth")
        self.assertTrue(callable(module.collect))


if __name__ == "__main__":
    unittest.main()
