"""Tests for scripts/langfuse/lf.py: SQL builder safety and CLI numeric validation."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "langfuse" / "lf.py"

_spec = importlib.util.spec_from_file_location("langfuse_lf", SCRIPT)
lf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lf)


class LangfuseLfTest(unittest.TestCase):
    def test_agent_names_with_braces_do_not_crash_sql_formatting(self) -> None:
        # runs_cte(agent).format(w=...) previously fed user-controlled agent names
        # through str.format(), raising KeyError/IndexError on braces like {bar} or {0}.
        captured: list[str] = []

        def fake_run_sql(sql: str, fmt: str) -> str:
            captured.append(sql)
            return ""

        with mock.patch.object(lf, "run_sql", side_effect=fake_run_sql):
            for cmd in ("prompts", "runs", "tools"):
                for agent in ("bot{bar}", "bot{0}", "bot'quoted{1}"):
                    with self.subTest(cmd=cmd, agent=agent):
                        lf.main([cmd, "--agent", agent])
                        self.assertIn(lf.quote(agent), captured[-1])

    def test_non_finite_or_non_positive_hours_limit_width_are_rejected_cleanly(self) -> None:
        bad_invocations = [
            ["cost", "--hours", "nan"],
            ["cost", "--hours", "inf"],
            ["cost", "--hours", "-inf"],
            ["cost", "--hours", "0"],
            ["cost", "--hours", "-1"],
            ["cost", "--hours", "1e309"],
            ["runs", "--limit", "0"],
            ["runs", "--limit", "-5"],
            ["runs", "--limit", "٥"],
            ["runs", "--limit", "1_0"],
            ["runs", "--limit", "9" * 5000],
            ["prompts", "--width", "0"],
            ["prompts", "--width", "-10"],
            ["prompts", "--width", "٥"],
            ["runs", "--width", "0"],
        ]
        with mock.patch.object(lf, "run_sql", side_effect=AssertionError("run_sql must not be called")):
            for argv in bad_invocations:
                with self.subTest(argv=argv):
                    err = io.StringIO()
                    with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
                        lf.main(argv)
                    self.assertEqual(caught.exception.code, 2)
                    self.assertNotIn("Traceback", err.getvalue())

    def test_a_fraction_of_an_hour_still_asks_for_a_second(self) -> None:
        # --hours 0.0001 is 0.36 seconds: rounded to a whole INTERVAL it was
        # 0, and the query asked for charges from now on, so none at all.
        class Args:
            hours = 0.0001

        self.assertIn("INTERVAL 1 SECOND", lf.since(Args()))

    def test_cmd_prices_skips_blank_lines_in_tsv_output(self) -> None:
        tsv = "\nmodel-a\t1000\t0\t500\t0.015\n\nmodel-a\t2000\t1000\t1000\t0.032\n   \n"
        out = io.StringIO()
        with mock.patch.object(lf, "run_sql", return_value=tsv), contextlib.redirect_stdout(out):
            lf.main(["prices"])
        lines = out.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].startswith("model-a\t2\t"))

    def test_cmd_prices_skips_torn_or_non_finite_rows_in_tsv_output(self) -> None:
        # A \N null crashed the fit, and one nan/inf charge turned every
        # fitted price for the model into nan.
        tsv = ("model-a\t1000\t0\t500\t0.015\n"
               "model-a\t2000\t1000\t1000\t\\N\n"
               "model-a\tnan\t0\t500\t0.015\n"
               "model-a\t1000\t0\t500\tinf\n"
               "model-a\t-1000\t0\t500\t0.015\n"
               "model-a\t1000\t0\t500\t-0.015\n"
               "model-a\t2000\t1000\t1000\t0.032\n")
        out = io.StringIO()
        with mock.patch.object(lf, "run_sql", return_value=tsv), contextlib.redirect_stdout(out):
            lf.main(["prices"])
        lines = out.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].startswith("model-a\t2\t"), lines[1])
        self.assertNotIn("nan", lines[1])


if __name__ == "__main__":
    unittest.main()
