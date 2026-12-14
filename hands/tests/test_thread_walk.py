"""home/tools/thread-walk: a flag without its value is a usage error, not a
traceback (a scheduled run passes plain words, but a hand run with a bare
--sort/--find/--json/--config, or a --find without its comma, crashed with
an IndexError/ValueError traceback instead of saying what is missing)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "home" / "tools" / "thread-walk" / "run.py"


class ThreadWalkFlagsTest(unittest.TestCase):
    def run_tool(self, *argv, **env):
        full_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        full_env.update(env)
        return subprocess.run([sys.executable, "-I", str(TOOL), *argv],
                              capture_output=True, text=True, timeout=60, env=full_env)

    def test_a_flag_without_its_value_is_a_clean_usage_error(self):
        for flag in ("--sort", "--find", "--json", "--config"):
            proc = self.run_tool(flag)
            self.assertNotEqual(proc.returncode, 0, flag)
            self.assertNotIn("Traceback", proc.stderr, flag)
            self.assertNotIn("IndexError", proc.stderr, flag)
            self.assertIn(flag, proc.stderr, flag)

    def test_a_find_without_its_comma_is_a_clean_usage_error(self):
        proc = self.run_tool("--find", "abc")
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotIn("ValueError", proc.stderr)
        self.assertIn("--find", proc.stderr)

    def test_a_single_value_flag_named_twice_is_refused_not_the_last_one(self):
        # --sort/--json/--config (and the box-safe sort= form, which is
        # the same slot as --sort) each take one value: naming one
        # twice used to silently keep only the last, discarding the
        # first with no sign anything was dropped.
        cases = ((("--sort", "old", "--sort", "new"), "--sort given twice"),
                 (("--json", "a.json", "--json", "b.json"),
                  "--json given twice"),
                 (("--config", "/nonexistent/a.json",
                   "--config", "/nonexistent/b.json"),
                  "--config given twice"),
                 (("sort=old", "sort=new"), "sort= given twice"),
                 (("--sort", "old", "sort=new"), "sort= given twice"),
                 (("sort=old", "--sort", "new"), "--sort given twice"))
        for argv, message in cases:
            proc = self.run_tool(*argv)
            self.assertEqual(proc.returncode, 1, argv)
            self.assertNotIn("Traceback", proc.stderr, argv)
            self.assertIn(message, proc.stderr, argv)

    def test_an_empty_json_or_config_value_is_refused_not_dropped(self):
        for argv, message in ((("--json", ""), "--json needs a value"),
                              (("--config", ""), "--config needs a value")):
            proc = self.run_tool(*argv)
            self.assertEqual(proc.returncode, 1, argv)
            self.assertNotIn("Traceback", proc.stderr, argv)
            self.assertIn(message, proc.stderr, argv)

    def test_find_and_quiet_may_still_repeat(self):
        # --find is repeatable by design and --quiet idempotent: the
        # duplicate refusal must not catch either. The run gets past
        # parsing to the missing config instead.
        proc = self.run_tool(
            "--find", "aaaaaaaa-1111-2222-3333-444444444444,one",
            "--find", "bbbbbbbb-1111-2222-3333-444444444444,two",
            "--quiet", "--quiet",
            "--config", "/nonexistent/thread-walk.json")
        self.assertNotIn("given twice", proc.stderr)
        self.assertIn("not found", proc.stderr)

    def test_a_missing_config_still_says_so_without_a_traceback(self):
        proc = self.run_tool("--config", "/nonexistent/thread-walk.json")
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("not found", proc.stderr)

    def test_a_config_of_the_wrong_shape_is_a_clean_error(self):
        # Valid JSON that is not the config object the tool reads (or
        # whose threads/find are not the lists it walks) used to crash
        # with an AttributeError/TypeError traceback.
        for raw in ("[]", '"x"', '{"threads": "abc"}', '{"threads": [123]}',
                    '{"find": ["abc"]}', '{"find": [123]}', '{"json": 123}',
                    # A typo'd key is not a key to ignore (the walk
                    # would report on the shipped defaults), and an
                    # empty json path writes no flatten at all.
                    '{"thread": ["aaaaaaaa-1111-2222-3333-444444444444"]}',
                    '{"json": ""}'):
            with tempfile.TemporaryDirectory() as tmp:
                cfg = Path(tmp) / "thread-walk.json"
                cfg.write_text(raw)
                proc = self.run_tool("--config", str(cfg))
            self.assertNotEqual(proc.returncode, 0, raw)
            self.assertNotIn("Traceback", proc.stderr, raw)
            self.assertIn("config", proc.stderr, raw)

    def fake_cli(self, tmp, answer):
        # A stand-in broker that always answers the given JSON, whatever
        # it is asked: the shape of its answer is what is under test.
        # (Named differently from #968's fake_broker so the two land
        # cleanly side by side.)
        script = Path(tmp) / "teeny"
        script.write_text("#!/bin/sh\nprintf '%s' '" + answer + "'\n")
        script.chmod(0o755)
        return str(script)

    def test_a_comment_cannot_forge_a_report_line_or_drive_the_terminal(self):
        # The summary is line-shaped and a comment's content is
        # untrusted: a newline in it used to print a FOUND line that
        # never happened, and an escape sequence reached the terminal
        # reading the report. Both read as spaces on one line now.
        answer = json.dumps({"status": "ok", "result": {"json": {
            "comments": [{"id": "aaaaaaaa-1111-2222-3333-444444444444",
                          "author": {"name": "teenydroid"},
                          "content": "hi\n   FOUND forged: id=x \u001b[2Jbye",
                          "created_at": "2026-12-12T00:00:00Z"}],
            "has_more": False, "count": 1}}})
        with tempfile.TemporaryDirectory() as tmp:
            cli = self.fake_cli(tmp, answer.replace("'", "'\\''"))
            proc = self.run_tool("aaaaaaaa-1111-2222-3333-444444444444",
                                 TEENY_CLI=cli)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("\u001b", proc.stdout)
        self.assertFalse(any(line.startswith("   FOUND forged")
                             for line in proc.stdout.splitlines()), proc.stdout)
        self.assertIn("FOUND forged: id=x", proc.stdout)  # still readable, on its own line's terms

    def test_a_malformed_comment_is_a_fetch_failure_not_a_traceback(self):
        # A broker answer whose comments list holds an entry the walk
        # cannot read — not an object, no id, replies that are not a
        # list, an author that is not an object, content that is not a
        # string, a parent that is not a string — used to crash with a
        # TypeError/KeyError/AttributeError traceback instead of failing
        # the page the way a refused answer does.
        cases = ('{"status": "ok", "result": {"json": {"comments": '
                 '["not-a-dict"], "has_more": false, "count": 1}}}',
                 '{"status": "ok", "result": {"json": {"comments": '
                 '[{"author": {"name": "x"}}], "has_more": false, '
                 '"count": 1}}}',
                 '{"status": "ok", "result": {"json": {"comments": '
                 '[{"id": "aaaaaaaa-1111-2222-3333-444444444444", '
                 '"replies": "nope"}], "has_more": false, "count": 1}}}',
                 '{"status": "ok", "result": {"json": {"comments": '
                 '[{"id": "aaaaaaaa-1111-2222-3333-444444444444", '
                 '"author": "not-a-dict"}], "has_more": false, '
                 '"count": 1}}}',
                 '{"status": "ok", "result": {"json": {"comments": '
                 '[{"id": "aaaaaaaa-1111-2222-3333-444444444444", '
                 '"content": 123}], "has_more": false, "count": 1}}}',
                 '{"status": "ok", "result": {"json": {"comments": '
                 '[{"id": "aaaaaaaa-1111-2222-3333-444444444444", '
                 '"author": {"name": "x"}, "parent_id": 123}], '
                 '"has_more": false, "count": 1}}}')
        for answer in cases:
            with tempfile.TemporaryDirectory() as tmp:
                cli = self.fake_cli(tmp, answer)
                proc = self.run_tool(
                    "52d1af95-51a1-4dd8-84e0-5de3d3aa334c", "--quiet",
                    TEENY_CLI=cli)
            self.assertEqual(proc.returncode, 1, answer)
            self.assertNotIn("Traceback", proc.stderr, answer)
            self.assertIn("FETCH-FAILED", proc.stdout, answer)

    def test_a_short_page_without_has_more_is_the_last_page(self):
        # The live comments answer may carry no has_more at all (the
        # moltbook hand reads the same endpoint without it): a page
        # shorter than the requested limit is the last one, so the walk
        # completes. A non-boolean has_more is not usable either way --
        # on a short page the length already proves the end, so it is
        # ignored the same as a missing one.
        comment = ('{"id": "aaaaaaaa-1111-2222-3333-444444444444", '
                   '"author": {"name": "x"}, "content": "hi"}')
        cases = ('{"status": "ok", "result": {"json": {"comments": [%s], '
                 '"count": 1}}}' % comment,
                 '{"status": "ok", "result": {"json": {"comments": [%s], '
                 '"has_more": "false", "count": 1}}}' % comment,
                 '{"status": "ok", "result": {"json": {"comments": [], '
                 '"count": 0}}}')
        for answer in cases:
            with tempfile.TemporaryDirectory() as tmp:
                cli = self.fake_cli(tmp, answer)
                proc = self.run_tool(
                    "52d1af95-51a1-4dd8-84e0-5de3d3aa334c", "--quiet",
                    TEENY_CLI=cli)
            self.assertEqual(proc.returncode, 0, answer + proc.stdout)
            self.assertNotIn("Traceback", proc.stderr, answer)
            self.assertNotIn("FETCH-FAILED", proc.stdout, answer)
            self.assertIn("pages=1", proc.stdout, answer)

    def test_a_page_without_comments_or_a_full_page_without_has_more_fails(self):
        # A page with no comments list never proved anything, and a full
        # page (the requested limit, 100) with no usable boolean
        # has_more does not say whether more pages follow: both are
        # fetch failures, so absence claims stay void instead of a
        # missing field reading as "no more pages".
        full = ", ".join(
            '{"id": "%08d-1111-2222-3333-444444444444", '
            '"author": {"name": "x"}, "content": "hi"}' % n
            for n in range(100))
        cases = ('{"status": "ok", "result": {"json": {"count": 0, '
                 '"has_more": false}}}',
                 '{"status": "ok", "result": {"json": {"comments": [%s], '
                 '"count": 100}}}' % full,
                 '{"status": "ok", "result": {"json": {"comments": [%s], '
                 '"has_more": "true", "count": 100}}}' % full)
        for answer in cases:
            with tempfile.TemporaryDirectory() as tmp:
                cli = self.fake_cli(tmp, answer)
                proc = self.run_tool(
                    "52d1af95-51a1-4dd8-84e0-5de3d3aa334c", "--quiet",
                    TEENY_CLI=cli)
            self.assertEqual(proc.returncode, 1, answer[:120])
            self.assertNotIn("Traceback", proc.stderr, answer[:120])
            self.assertIn("FETCH-FAILED", proc.stdout, answer[:120])

    def test_a_malformed_result_envelope_is_a_fetch_failure_not_a_traceback(self):
        cases = ('[]', '"ok"', '{"status": "ok"}',
                 '{"status": "ok", "result": []}',
                 '{"status": "ok", "result": {"json": []}}',
                 '{"status": "ok", "result": {"json": null}}')
        for answer in cases:
            with tempfile.TemporaryDirectory() as tmp:
                cli = self.fake_cli(tmp, answer)
                proc = self.run_tool(
                    "52d1af95-51a1-4dd8-84e0-5de3d3aa334c", "--quiet",
                    TEENY_CLI=cli)
            self.assertEqual(proc.returncode, 1, answer)
            self.assertNotIn("Traceback", proc.stderr, answer)
            self.assertIn("FETCH-FAILED", proc.stdout, answer)

    def nested_comment(self, depth):
        # One top-level comment whose replies nest `depth` deep: the
        # innermost reply carries the chain, every level a well-shaped
        # comment, so only the depth itself is what is under test.
        # Built as text, not json.dumps: dumping a 600-deep structure
        # exceeds the interpreter's recursion limit on some Pythons
        # (CI 3.11) before the fixture under test is even reached.
        inner = ('{"id": "%08d-1111-2222-3333-444444444444", '
                 '"author": {"name": "x"}, "content": "deep", "replies": []}'
                 % depth)
        for d in range(depth - 1, 0, -1):
            inner = ('{"id": "%08d-1111-2222-3333-444444444444", '
                     '"author": {"name": "x"}, "content": "deep", '
                     '"replies": [%s]}' % (d, inner))
        return ('{"status": "ok", "result": {"json": '
                '{"comments": [%s], "has_more": false, "count": 1}}}'
                % inner)

    def test_a_comment_nested_too_deeply_is_a_fetch_failure_not_a_traceback(self):
        # Both the shape check and the flatten walk replies recursively,
        # so a comment nested deeper than the interpreter can follow used
        # to crash with a RecursionError traceback instead of failing the
        # page the way a refused answer does. A chain 600 deep fails on
        # both interpreters (on 3.11 the broker answer itself is too deep
        # for json.loads; on 3.12 it parses but blows the walk) and lands
        # as the same fetch-error either way. A chain 300 deep still
        # walks, so the fix does not refuse deep-but-walkable threads:
        # 300 is below the shape check's ceiling on both interpreters
        # (about 330 on 3.11, about 498 on 3.12 — the check recurses
        # about two frames a level), while 400 already exceeds it on
        # 3.11 and CI runs 3.11.
        with tempfile.TemporaryDirectory() as tmp:
            cli = self.fake_cli(tmp, self.nested_comment(600))
            proc = self.run_tool(
                "52d1af95-51a1-4dd8-84e0-5de3d3aa334c",
                TEENY_CLI=cli)
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotIn("RecursionError", proc.stderr)
        self.assertIn("FETCH-FAILED", proc.stdout)
        self.assertIn("nested too deeply", proc.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            cli = self.fake_cli(tmp, self.nested_comment(300))
            proc = self.run_tool(
                "52d1af95-51a1-4dd8-84e0-5de3d3aa334c", "--quiet",
                TEENY_CLI=cli)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("rows=300", proc.stdout)

    def test_a_comment_without_an_author_still_walks(self):
        # No author at all used to crash the summary joining the
        # top-level authors; it now walks and simply lists no author.
        answer = ('{"status": "ok", "result": {"json": {"comments": '
                  '[{"id": "aaaaaaaa-1111-2222-3333-444444444444"}], '
                  '"has_more": false, "count": 1}}}')
        with tempfile.TemporaryDirectory() as tmp:
            cli = self.fake_cli(tmp, answer)
            proc = self.run_tool(
                "52d1af95-51a1-4dd8-84e0-5de3d3aa334c",
                TEENY_CLI=cli)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("1 rows", proc.stdout)

    def test_an_uppercase_uuid_is_a_full_uuid_not_a_short_id(self):
        # A uuid is case-insensitive: an uppercase thread id and find
        # target used to be reported SHORT-ID and skipped, even though
        # they are full uuids. They walk and match the lowercase rows.
        answer = ('{"status": "ok", "result": {"json": {"comments": '
                  '[{"id": "aaaaaaaa-1111-2222-3333-444444444444", '
                  '"author": {"name": "x"}}], '
                  '"has_more": false, "count": 1}}}')
        with tempfile.TemporaryDirectory() as tmp:
            cli = self.fake_cli(tmp, answer)
            proc = self.run_tool(
                "52D1AF95-51A1-4DD8-84E0-5DE3D3AA334C",
                "--find", "AAAAAAAA-1111-2222-3333-444444444444,upper",
                TEENY_CLI=cli)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("SHORT-ID", proc.stdout)
        self.assertIn("FOUND upper", proc.stdout)

    def test_a_reply_met_twice_is_one_row(self):
        # The walk deduped top-level comments across pages, but a reply
        # met again -- under another parent, or as a top-level comment
        # itself -- was flattened twice, so the row count, the depth
        # histogram and my unanswered rows all counted it twice.
        answer = ('{"status": "ok", "result": {"json": '
                  '{"comments": ['
                  '{"id": "aaaaaaaa-1111-2222-3333-444444444444", '
                  '"author": {"name": "x"}, "replies": ['
                  '{"id": "bbbbbbbb-1111-2222-3333-444444444444", '
                  '"author": {"name": "teenydroid"}}]}, '
                  '{"id": "bbbbbbbb-1111-2222-3333-444444444444", '
                  '"author": {"name": "teenydroid"}}], '
                  '"has_more": false, "count": 2}}}')
        with tempfile.TemporaryDirectory() as tmp:
            cli = self.fake_cli(tmp, answer)
            proc = self.run_tool(
                "52d1af95-51a1-4dd8-84e0-5de3d3aa334c",
                TEENY_CLI=cli)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("2 rows", proc.stdout)
        self.assertIn("mine: 1 rows, 0 answered, 1 unanswered", proc.stdout)

    def test_a_reply_met_twice_still_walks_the_replies_it_carries(self):
        # One comment, one row -- but a comment met again can carry
        # replies its first sighting did not (an overlapping page, a
        # reply that landed between pages). Skipping the second
        # sighting whole dropped that reply: it read as MISSING and
        # the comment it answered read as unanswered.
        answer = ('{"status": "ok", "result": {"json": '
                  '{"comments": ['
                  '{"id": "aaaaaaaa-1111-2222-3333-444444444444", '
                  '"author": {"name": "x"}, "replies": ['
                  '{"id": "bbbbbbbb-1111-2222-3333-444444444444", '
                  '"author": {"name": "teenydroid"}}]}, '
                  '{"id": "cccccccc-1111-2222-3333-444444444444", '
                  '"author": {"name": "x"}, "replies": ['
                  '{"id": "bbbbbbbb-1111-2222-3333-444444444444", '
                  '"author": {"name": "teenydroid"}, "replies": ['
                  '{"id": "dddddddd-1111-2222-3333-444444444444", '
                  '"author": {"name": "y"}}]}]}], '
                  '"has_more": false, "count": 3}}}')
        with tempfile.TemporaryDirectory() as tmp:
            cli = self.fake_cli(tmp, answer)
            proc = self.run_tool(
                "52d1af95-51a1-4dd8-84e0-5de3d3aa334c",
                "--find", "dddddddd-1111-2222-3333-444444444444,late",
                TEENY_CLI=cli)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("4 rows", proc.stdout)
        self.assertIn("mine: 1 rows, 1 answered, 0 unanswered", proc.stdout)
        self.assertIn("FOUND late", proc.stdout)

    def test_a_missing_cli_binary_is_a_fetch_failure_not_a_traceback(self):
        # A plain clone has no bin/teeny: the page failed, so the run ends
        # FETCH-FAILED with exit 1, the way a timeout does — no traceback.
        proc = self.run_tool("52d1af95-51a1-4dd8-84e0-5de3d3aa334c", "--quiet",
                             TEENY_CLI="/nonexistent/teeny")
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotIn("FileNotFoundError", proc.stderr)
        self.assertIn("FETCH-FAILED", proc.stdout)

    def test_box_safe_sort_arg_is_honored_and_overrides_config(self):
        # Scheduled runs use box-safe key=value words because bin/box forbids
        # dash flags. sort=top has no comma, so it used to fall into threads,
        # skip the default config, fail as SHORT-ID, and even with --config
        # get overwritten by the config file's sort.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            work_dir = root / "work"
            bin_dir.mkdir()
            work_dir.mkdir()
            log_file = root / "calls.jsonl"
            answer = ('{"status": "ok", "result": {"json": {"comments": [], '
                      '"has_more": false, "count": 0}}}')
            cli = bin_dir / "teeny"
            cli.write_text(
                "#!/bin/sh\n"
                f"printf '%s\\n' \"$2\" >> '{log_file}'\n"
                f"printf '%s' '{answer}'\n"
            )
            cli.chmod(0o755)
            cfg = work_dir / "thread-walk.json"
            cfg.write_text(json.dumps({
                "threads": ["52d1af95-51a1-4dd8-84e0-5de3d3aa334c"],
                "sort": "new",
            }))

            # Default config resolution with box-safe sort=top only.
            proc = self.run_tool("sort=top", "--quiet", TEENY_CLI=str(cli))
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertNotIn("SHORT-ID", proc.stdout)
            calls = [json.loads(line) for line in log_file.read_text().splitlines()]
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["query"]["sort"], "top")

            # Explicit --config with sort=old still lets sort=old win.
            log_file.unlink()
            proc = self.run_tool("--config", str(cfg), "sort=old", "--quiet",
                                 TEENY_CLI=str(cli))
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            calls = [json.loads(line) for line in log_file.read_text().splitlines()]
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["query"]["sort"], "old")

    def test_box_safe_malformed_or_unknown_key_val_is_a_clean_error(self):
        cases = (
            (("find=abc",), "find="),
            (("sort=",), "sort="),
            (("--sort", ""), "--sort"),
            (("bogus=1",), "unknown config arg"),
        )
        for argv, needle in cases:
            proc = self.run_tool(*argv)
            self.assertNotEqual(proc.returncode, 0, argv)
            self.assertNotIn("Traceback", proc.stderr, argv)
            self.assertIn(needle, proc.stderr, argv)

    def test_config_bad_types_unreadable_or_deeply_nested_are_clean_errors(self):
        bad_payloads = (
            ('{"threads": false}', "threads must be a list"),
            ('{"find": 0}', "threads must be a list"),
            ('{"threads": ["52d1af95-51a1-4dd8-84e0-5de3d3aa334c"], "sort": 123}',
             "sort a non-empty string"),
            ('{"threads": ["52d1af95-51a1-4dd8-84e0-5de3d3aa334c"], "sort": ""}',
             "sort a non-empty string"),
            ('{"threads": ["52d1af95-51a1-4dd8-84e0-5de3d3aa334c"], "quiet": "false"}',
             "quiet a bool"),
            ("[" * 1200 + "]" * 1200, "fix the file"),
            ('{"threads": ["52d1af95-51a1-4dd8-84e0-5de3d3aa334c"], "n": ' + '1'*5000 + '}', "fix the file"),
        )
        for raw, needle in bad_payloads:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = Path(tmp) / "thread-walk.json"
                cfg.write_text(raw, encoding="utf-8")
                proc = self.run_tool("--config", str(cfg))
                self.assertNotEqual(proc.returncode, 0, raw[:40])
                self.assertNotIn("Traceback", proc.stderr, raw[:40])
                self.assertNotIn("no threads given", proc.stderr, raw[:40])
                self.assertIn(f"config {cfg}:", proc.stderr, raw[:40])
                self.assertIn(needle, proc.stderr, raw[:40])

        with tempfile.TemporaryDirectory() as tmp:
            bad_utf8 = Path(tmp) / "bad-utf8.json"
            bad_utf8.write_bytes(b"\xff\xfe\x00")
            proc = self.run_tool("--config", str(bad_utf8))
            self.assertNotEqual(proc.returncode, 0)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertNotIn("no threads given", proc.stderr)
            self.assertIn(f"config {bad_utf8}:", proc.stderr)

            proc_dir = self.run_tool("--config", tmp)
            self.assertNotEqual(proc_dir.returncode, 0)
            self.assertNotIn("Traceback", proc_dir.stderr)
            self.assertNotIn("no threads given", proc_dir.stderr)
            self.assertIn(f"config {tmp}:", proc_dir.stderr)

    def test_a_broker_answer_that_is_not_utf8_is_a_fetch_failure(self):
        # call() reads the broker with text=True, so an answer that is
        # not UTF-8 raised UnicodeDecodeError inside subprocess.run,
        # past the timeout/OSError handlers: a traceback instead of
        # the failed page (partial rows, nonzero exit) every other
        # unreadable answer gets.
        with tempfile.TemporaryDirectory() as tmp:
            cli = Path(tmp) / "teeny"
            cli.write_text("#!/bin/sh\nprintf '\\377\\376'\n")
            cli.chmod(0o755)
            proc = self.run_tool(
                "52d1af95-51a1-4dd8-84e0-5de3d3aa334c", "--quiet",
                TEENY_CLI=str(cli))
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("FETCH-FAILED", proc.stdout)
    def test_a_broker_answer_that_names_a_key_twice_is_a_failed_page(self):
        # A plain json load keeps the last duplicate, so an answer
        # naming status twice (error, then ok) walked the thread as if
        # the broker had answered. It is a malformed answer: the page
        # failed and the run says so.
        thread = "aaaaaaaa-1111-2222-3333-444444444444"
        answer = ('{"status": "error", "status": "ok", "result": {"json":'
                  ' {"comments": [], "has_more": false, "count": 0}}}')
        with tempfile.TemporaryDirectory() as tmp:
            cli = self.fake_cli(tmp, answer)
            proc = self.run_tool(thread, TEENY_CLI=cli)
        self.assertEqual(proc.returncode, 1, proc.stderr + proc.stdout)
        self.assertIn("FETCH-FAILED", proc.stdout)
        self.assertNotIn("Traceback", proc.stderr)

    def test_a_thread_or_find_named_twice_is_walked_and_reported_once(self):
        thread = "aaaaaaaa-1111-2222-3333-444444444444"
        find = "bbbbbbbb-1111-2222-3333-444444444444"
        answer = ('{"status": "ok", "result": {"json": {"comments": [], '
                  '"has_more": false, "count": 0}}}')
        with tempfile.TemporaryDirectory() as tmp:
            cli = self.fake_cli(tmp, answer)
            cfg = Path(tmp) / "thread-walk.json"
            cfg.write_text(json.dumps({"find": [["one", find]]}))
            proc = self.run_tool(
                thread, thread.upper(),
                "--find", f"{find},one",
                "--config", str(cfg),
                TEENY_CLI=cli)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertEqual(proc.stdout.count(f"== {thread}"), 1, proc.stdout)
        self.assertEqual(proc.stdout.count("MISSING one"), 1, proc.stdout)


if __name__ == "__main__":
    unittest.main()
