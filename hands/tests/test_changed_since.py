"""Deterministic contract tests for home/tools/changed-since (issue #883)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "home" / "tools" / "changed-since" / "run.py"
SPEC = importlib.util.spec_from_file_location("changed_since", TOOL)
changed_since = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(changed_since)

T0 = "2026-12-03T06:00:00Z"
T1 = "2026-12-03T08:00:00Z"
T2 = "2026-12-03T12:00:00Z"


class ChangedSinceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = str(Path(self.temp.name) / "state")

    def tearDown(self):
        self.temp.cleanup()

    def call(self, *args, stdin=b"answer\n"):
        output = io.StringIO()
        errors = io.StringIO()
        with mock.patch("sys.stdin", mock.Mock(buffer=io.BytesIO(stdin))):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                code = changed_since.main(["--state-dir", self.directory, *args])
        payload = json.loads(output.getvalue()) if output.getvalue() else None
        return code, payload, errors.getvalue()

    def read(self, at, text=b"answer\n", gap="2h"):
        code, result, error = self.call("queue", "--min-gap", gap, "--now", at, stdin=text)
        self.assertEqual((code, error), (0, ""))
        return result

    def due(self, at):
        code, result, error = self.call("queue", "--due", "--now", at)
        self.assertEqual(error, "")
        self.assertEqual(code, 0 if result["due"] else 1)
        return result

    def test_identical_output_backs_off_to_twelve_hours(self):
        first = self.read(T0)
        self.assertEqual(first["result"], "changed")
        self.assertEqual(first["next_at"], T1)
        second = self.read(T1)
        self.assertEqual(second["result"], "unchanged")
        self.assertEqual(second["next_at"], T2)
        result = self.read(T2)
        self.assertEqual(result["gap_seconds"], 8 * 3600)
        result = self.read("2026-12-03T20:00:00Z")
        self.assertEqual(result["gap_seconds"], 12 * 3600)
        result = self.read("2026-12-04T08:00:00Z")
        self.assertEqual(result["gap_seconds"], 12 * 3600)

    def test_new_output_resets_the_gap(self):
        self.read(T0)
        self.read(T1)
        result = self.read(T2, b"different answer\n")
        self.assertTrue(result["changed"])
        self.assertEqual(result["gap_seconds"], 2 * 3600)
        self.assertEqual(result["next_at"], "2026-12-03T14:00:00Z")

    def test_due_is_no_before_the_gap_and_yes_after_it(self):
        self.read(T0)
        self.assertFalse(self.due("2026-12-03T07:59:59Z")["due"])
        self.assertTrue(self.due(T1)["due"])

    def test_not_due_exit_status_prevents_a_shell_dispatch_read(self):
        self.call("dispatches", "--min-gap", "2h", "--now", T0)
        environment = dict(os.environ, CHANGED_SINCE_DIR=self.directory)
        script = (
            f'if {sys.executable} {TOOL} dispatches --due --now 2026-12-03T07:00:00Z; '
            'then printf dispatch-read; fi'
        )
        result = subprocess.run(["sh", "-c", script], capture_output=True, env=environment, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(b"dispatch-read", result.stdout)
        self.assertIn(b'"due": false', result.stdout)
        script = (
            f'if {sys.executable} {TOOL} dispatches --due --now {T1}; '
            'then printf dispatch-read; fi'
        )
        result = subprocess.run(["sh", "-c", script], capture_output=True, env=environment, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"dispatch-read", result.stdout)

    def test_missing_and_corrupt_state_are_due(self):
        self.assertTrue(self.due(T0)["due"])
        self.read(T0)
        Path(self.directory, "queue.json").write_text("{cut off", encoding="utf-8")
        result = self.due("2026-12-03T06:01:00Z")
        self.assertTrue(result["due"])
        self.assertEqual(result["reason"], "missing_or_corrupt_state")
        # A corrupt state must not be treated as an unchanged answer either.
        self.assertTrue(self.read(T0)["changed"])

    def test_overflowing_gap_seconds_is_corrupt_state(self):
        self.read(T0)
        path = Path(self.directory, "queue.json")
        state = json.loads(path.read_text())
        for bad in (1e100, 1e309, 10**30):
            state["gap_seconds"] = bad
            path.write_text(json.dumps(state), encoding="utf-8")
            result = self.due("2026-12-03T06:01:00Z")
            self.assertTrue(result["due"])
            self.assertEqual(result["reason"], "missing_or_corrupt_state")
            self.assertTrue(self.read(T0)["changed"])

    def test_malformed_hash_or_gap_type_is_corrupt_state(self):
        self.read(T0)
        path = Path(self.directory, "queue.json")
        original = json.loads(path.read_text())
        for changes in ({"hash": "x"}, {"gap_seconds": True}, {"gap_seconds": 3600.5}):
            path.write_text(json.dumps(dict(original, **changes)), encoding="utf-8")
            result = self.due("2026-12-03T06:01:00Z")
            self.assertTrue(result["due"])
            self.assertEqual(result["reason"], "missing_or_corrupt_state")
            self.assertTrue(self.read(T0)["changed"])

    def test_state_whose_next_at_is_not_last_at_plus_its_gap_is_corrupt(self):
        # The writer sets next_at to last_at plus the gap. A state that
        # says otherwise -- a next look a year out on a two-hour gap, a
        # last look that is not a time, a next look before the last --
        # is corrupt, and corrupt is due: trusting its next_at would
        # keep the check silent far past the twelve-hour cap.
        self.read(T0)
        path = Path(self.directory, "queue.json")
        original = json.loads(path.read_text())
        for changes in ({"next_at": "2027-12-03T08:00:00Z"}, {"last_at": "whenever"},
                        {"next_at": "2026-12-03T05:00:00Z"}):
            path.write_text(json.dumps(dict(original, **changes)), encoding="utf-8")
            result = self.due("2026-12-03T06:01:00Z")
            self.assertTrue(result["due"])
            self.assertEqual(result["reason"], "missing_or_corrupt_state")
            self.assertTrue(self.read(T0)["changed"])

    def test_state_whose_last_look_is_in_the_future_is_corrupt(self):
        # Shifting both times a year out keeps next_at at last_at plus
        # the gap, but the writer only ever stamps a look that already
        # happened: trusting it would keep the check silent for a year,
        # far past the twelve-hour cap. Corrupt is due.
        self.read(T0)
        path = Path(self.directory, "queue.json")
        original = json.loads(path.read_text())
        path.write_text(json.dumps(dict(
            original, last_at="2027-12-03T06:00:00Z", next_at="2027-12-03T08:00:00Z",
        )), encoding="utf-8")
        result = self.due("2026-12-03T06:01:00Z")
        self.assertTrue(result["due"])
        self.assertEqual(result["reason"], "missing_or_corrupt_state")
        self.assertTrue(self.read(T0)["changed"])

    def test_state_that_names_a_key_twice_is_corrupt(self):
        # JSON lets a key appear twice and a plain load keeps only the
        # last value, so a state naming next_at twice -- first the look
        # already due, then a later one -- was trusted as not due. The
        # writer never names a key twice: such a state is corrupt, and
        # corrupt is due.
        self.read(T0)
        path = Path(self.directory, "queue.json")
        original = json.loads(path.read_text())
        raw = json.dumps(original)
        path.write_text(
            raw[:-1] + f', "next_at": "{original["next_at"]}"}}',
            encoding="utf-8")
        result = self.due("2026-12-03T06:01:00Z")
        self.assertTrue(result["due"])
        self.assertEqual(result["reason"], "missing_or_corrupt_state")
        self.assertTrue(self.read(T0)["changed"])

    def test_out_of_range_offset_time_is_unusable_not_a_crash(self):
        for bad in ("9999-12-31T23:59:59-14:00", "0001-01-01T00:00:00+14:00"):
            self.assertIsNone(changed_since.parse_time(bad))
            code, payload, error = self.call("queue", "--due", "--now", bad)
            self.assertEqual((code, payload), (2, None))
            self.assertIn("bad --now time", error)

    def test_boundary_now_overflow_in_read_and_stats_exits_cleanly(self):
        code, payload, error = self.call("queue", "--min-gap", "2h", "--now", "9999-12-31T23:00:00Z")
        self.assertEqual((code, payload), (2, None))
        self.assertIn("out of range", error)
        self.assertFalse(Path(self.directory, "queue.json").exists())
        self.assertFalse(Path(self.directory, "log.jsonl").exists())

        code, payload, error = self.call("stats", "--hours", "48", "--now", "0001-01-01T00:00:00Z")
        self.assertEqual((code, payload), (2, None))
        self.assertIn("out of range", error)
        self.assertFalse(Path(self.directory, "log.jsonl").exists())

    def test_stats_hours_requires_ascii_digits(self):
        for bad in ("1_0", "+24", "١٠", "²", "9" * 5000):
            with self.subTest(hours=bad):
                code, payload, error = self.call("stats", "--hours", bad, "--now", T1)
                self.assertEqual((code, payload), (2, None))
                self.assertIn("hours must be between 1 and 8784", error)

    def test_a_read_that_cannot_be_logged_does_not_advance_the_backoff(self):
        # If the log append fails, the read delivers no result, so it must
        # record nothing either: saving first would make the retry report
        # the same answer unchanged and double the gap for it.
        os.makedirs(Path(self.directory, "log.jsonl"))
        code, result, error = self.call("queue", "--min-gap", "2h", "--now", T0)
        self.assertEqual((code, result), (2, None))
        self.assertIn("changed-since:", error)
        self.assertFalse(Path(self.directory, "queue.json").exists())
        Path(self.directory, "log.jsonl").rmdir()
        result = self.read("2026-12-03T06:05:00Z")
        self.assertTrue(result["changed"])
        self.assertEqual(result["gap_seconds"], 7200)
        self.assertEqual(result["next_at"], "2026-12-03T08:05:00Z")

    def test_stats_calls_are_logged(self):
        self.read(T0)
        self.call("stats", "--hours", "48", "--now", T1)
        lines = Path(self.directory, "log.jsonl").read_text().splitlines()
        kinds = [json.loads(line)["kind"] for line in lines]
        self.assertIn("stats", kinds)
        # Stats entries must not be counted as checks themselves.
        _, result, _ = self.call("stats", "--hours", "48", "--now", T2)
        self.assertEqual(result["checks_made"], 1)
        self.assertEqual(result["due_calls"], 0)

    def test_stats_counts_reads_skips_and_changes(self):
        self.read(T0)
        self.due("2026-12-03T07:00:00Z")
        self.read(T1)
        self.read("2026-12-03T12:30:00Z", text=b"new answer\n")
        self.due("2026-12-03T13:00:00Z")
        code, result, _ = self.call("stats", "--hours", "48", "--now", "2026-12-03T14:00:00Z")
        self.assertEqual(code, 0)
        self.assertEqual(result["checks_made"], 3)
        self.assertEqual(result["skipped"], 2)
        self.assertEqual(result["changed"], 2)
        self.assertEqual(result["unchanged"], 1)
        self.assertEqual(result["due_calls"], 2)

    def test_every_call_is_logged_and_bad_log_lines_do_not_hide_stats(self):
        self.read(T0)
        self.due(T1)
        with Path(self.directory, "log.jsonl").open("a", encoding="utf-8") as handle:
            handle.write("not json\n")
        _, result, _ = self.call("stats", "--hours", "48", "--now", T2)
        self.assertEqual(result["checks_made"], 1)
        self.assertEqual(result["due_calls"], 1)

    def test_a_state_file_nested_too_deeply_reads_as_missing_not_a_traceback(self):
        # A state file nested deeper than this interpreter can parse (json
        # recurses per level) is corrupt state, the same as any other bad
        # state file: due, with the reason named, instead of a RecursionError
        # traceback. The file is built as text: json.dumps itself recurses
        # and would fail before the tool ever saw it. At 40,000 bytes it is
        # inside the 65,536-byte state cap, so the parse is what fails.
        deep = "[" * 20000 + "]" * 20000
        os.makedirs(self.directory, exist_ok=True)
        Path(self.directory, "probe.json").write_text(deep, encoding="utf-8")
        code, result, error = self.call("probe", "--due", "--now", T0)
        self.assertEqual((code, error), (0, ""))
        self.assertTrue(result["due"])
        self.assertEqual(result["reason"], "missing_or_corrupt_state")

    def test_a_log_line_nested_too_deeply_is_skipped_not_a_traceback(self):
        # A log line nested deeper than this interpreter can parse is corrupt
        # data to ignore, the same as a line that is not JSON: stats still
        # counts the good lines instead of crashing with a traceback.
        self.read(T0)
        self.due(T1)
        deep = "[" * 20000 + "]" * 20000
        with Path(self.directory, "log.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(deep + "\n")
        code, result, error = self.call("stats", "--hours", "48", "--now", T2)
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(result["checks_made"], 1)
        self.assertEqual(result["due_calls"], 1)

    def test_a_log_line_that_is_not_utf8_is_skipped_not_a_failure(self):
        # A corrupt log is data to ignore: bytes that are not UTF-8 at all
        # must not hide the stats, the same as a line that is not JSON.
        self.read(T0)
        self.due(T1)
        with Path(self.directory, "log.jsonl").open("ab") as handle:
            handle.write(b"\xff\xfe not utf-8\n")
        code, result, error = self.call("stats", "--hours", "48", "--now", T2)
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(result["checks_made"], 1)
        self.assertEqual(result["due_calls"], 1)

    def test_duration_parser_uses_real_units_and_rejects_ambiguous_values(self):
        self.assertEqual(changed_since.duration("2h").total_seconds(), 7200)
        self.assertEqual(changed_since.duration("30m").total_seconds(), 1800)
        for value in ("2", "0h", "2d", "-1h"):
            with self.assertRaises(ValueError):
                changed_since.duration(value)

    def test_a_flag_named_twice_or_for_another_command_is_refused(self):
        # Silently keeping the last --min-gap, or ignoring --hours on a read
        # and --min-gap on stats, records a different check than the one
        # named. Refuse before any state or log file is written.
        cases = (
            ("queue", "--min-gap", "2h", "--min-gap", "12h", "--now", T0),
            ("queue", "--due", "--due", "--now", T0),
            ("queue", "--hours", "48", "--now", T0),
            ("queue", "--due", "--min-gap", "2h", "--now", T0),
            ("stats", "--due", "--now", T0),
            ("stats", "--min-gap", "bogus", "--now", T0),
        )
        for args in cases:
            with self.subTest(args=args):
                code, result, error = self.call(*args)
                self.assertEqual(code, 2)
                self.assertIsNone(result)
                self.assertIn("changed-since:", error)
        self.assertFalse(Path(self.directory).exists())

    def test_default_state_is_in_the_box_work_folder(self):
        with mock.patch.dict(os.environ, {"TEENY_CLI": "/h/bin/teeny"}, clear=False):
            self.assertEqual(changed_since.state_dir({}), Path("/h/work/changed-since"))

    def test_real_stdin_pipeline_and_concurrent_writers(self):
        environment = dict(os.environ, CHANGED_SINCE_DIR=self.directory)
        first = subprocess.run([sys.executable, str(TOOL), "queue", "--min-gap", "2h", "--now", T0],
                               input=b"same\n", capture_output=True, env=environment, timeout=10)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertTrue(json.loads(first.stdout)["changed"])
        processes = [subprocess.Popen([sys.executable, str(TOOL), "queue", "--now", T1],
                                      stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE, env=environment)
                     for _ in range(8)]
        for process in processes:
            _, error = process.communicate(b"same\n", timeout=10)
            self.assertEqual(process.returncode, 0, error)
        state = json.loads(Path(self.directory, "queue.json").read_text())
        self.assertEqual(state["gap_seconds"], 12 * 3600)
        lines = Path(self.directory, "log.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 9)
        for line in lines:
            self.assertIsInstance(json.loads(line), dict)

    def test_mind_prompt_gates_the_dispatch_read(self):
        text = (REPO / "brain" / "agents" / "mind.md").read_text(encoding="utf-8")
        self.assertIn("$C dispatches --due", text)
        self.assertIn("if python3 -I $C dispatches --due; then", text)
        self.assertIn("dispatches > work/d.json &&", text)
        self.assertNotIn("bin/teeny dispatches |", text)
        self.assertLess(len(text), 9_400)

    def test_mind_prompt_shows_a_failed_dispatch_response(self):
        text = (REPO / "brain" / "agents" / "mind.md").read_text(encoding="utf-8")
        pipeline = next(line for line in text.splitlines() if "dispatches > work/d.json" in line)
        self.assertIn("|| cat work/d.json", pipeline)
        self.assertIn('grep -q \'"ok"\' work/d.json && tee', pipeline)
        self.assertLess(len(text), 9_400)


if __name__ == "__main__":
    unittest.main()
