"""The pulse carries the X credit-pause state and event history."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "bin" / "lib"))

import pulse  # noqa: E402

T0 = 1_795_996_800.0  # 2026-11-30T00:00:00Z


class XCreditPulse(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "state").mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"TEENY_ROOT": str(self.root), "TEENY_NOW": str(T0)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_pulse_carries_x_credit_block(self):
        out = pulse.pulse(1)
        self.assertIn("x_credit", out)
        block = out["x_credit"]
        self.assertIn("paused", block)
        self.assertIn("since", block)
        self.assertIn("until", block)
        self.assertIn("strikes", block)
        self.assertIn("events", block)
        self.assertIn("dead_lifts_7d", block)
        self.assertIsInstance(block["events"], list)
        self.assertIsInstance(block["dead_lifts_7d"], int)

    def test_no_pause_means_not_paused(self):
        out = pulse.pulse(1)
        block = out["x_credit"]
        self.assertFalse(block["paused"])
        self.assertIsNone(block["since"])
        self.assertIsNone(block["until"])
        self.assertEqual(block["strikes"], 0)
        self.assertEqual(block["events"], [])
        self.assertEqual(block["dead_lifts_7d"], 0)


if __name__ == "__main__":
    unittest.main()
