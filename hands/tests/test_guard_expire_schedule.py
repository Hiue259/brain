"""Schedule and execution tests for daily stale outbound link-hold expiry (#3889)."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

from guard import support
from teeny_hands import hand
from teeny_hands.guard import holds

REPO = Path(__file__).resolve().parents[2]
CRON_TOML = REPO / "brain" / "cron.toml"
PINNED_TOML = REPO / "evals" / "cron.pinned.toml"
GUARD = REPO / "hands" / "guard"
GUARD_EXPIRE_BIN = REPO / "bin" / "guard-expire"


def _find_expire_jobs(cron_doc: dict) -> list[tuple[str, dict]]:
    jobs = cron_doc.get("jobs", {})
    matches: list[tuple[str, dict]] = []
    for name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        cmd = str(job.get("command", "")).strip()
        argv = shlex.split(cmd) if cmd else []
        if not argv:
            continue
        if argv[0] == "bin/guard-expire" or argv[:2] == ["hands/guard", "expire"]:
            matches.append((name, job))
    return matches


def _extract_expire_args(command: str) -> list[str]:
    argv = shlex.split(command)
    if argv[0] == "bin/guard-expire":
        return argv[1:]
    if argv[:2] == ["hands/guard", "expire"]:
        return argv[2:]
    raise AssertionError(f"unexpected expire command: {command!r}")


def _assert_single_daily_expire_job(cron_doc: dict) -> tuple[str, dict, list[str]]:
    matches = _find_expire_jobs(cron_doc)
    if len(matches) == 0:
        raise AssertionError("brain/cron.toml is missing the daily guard expire job")
    if len(matches) > 1:
        names = ", ".join(name for name, _ in matches)
        raise AssertionError(f"brain/cron.toml has duplicate guard expire jobs: {names}")
    name, job = matches[0]
    if job.get("enabled") is False:
        raise AssertionError(f"job {name!r} must be enabled")
    schedule = str(job.get("schedule", "")).strip()
    fields = schedule.split()
    if len(fields) != 5 or fields[2:] != ["*", "*", "*"] or not (fields[0].isdecimal() and fields[1].isdecimal()):
        raise AssertionError(f"job {name!r} must fire once daily, got schedule {schedule!r}")
    args = _extract_expire_args(str(job["command"]))
    if "--dry-run" in args:
        raise AssertionError(f"job {name!r} must not pass --dry-run")
    return name, job, args


class GuardExpireScheduleTest(support.Scratch):
    def _run_guard_expire(self, args: list[str]) -> tuple[int, dict]:
        done = subprocess.run(
            [sys.executable, "-I", "-B", str(GUARD), "expire", *args],
            input="",
            capture_output=True,
            text=True,
            env=os.environ,
            timeout=60,
        )
        lines = done.stdout.splitlines()
        self.assertEqual(len(lines), 1, f"expected one JSON line, got stdout={done.stdout!r} stderr={done.stderr!r}")
        return done.returncode, json.loads(lines[0])

    def _record_hold(
        self,
        age_days: float,
        *,
        direction: str = "outbound",
        kind: str = "link",
        category: str = "links",
        by: str = "links",
        now: int | None = None,
    ) -> dict:
        base_now = int(time.time()) if now is None else now
        os.environ["TEENY_NOW"] = str(base_now - int(age_days * 86400))
        held = holds.record(
            direction=direction,
            kind=kind,
            context={"surface": "github", "repo": "tiny-terminal/brain", "number": 3889},
            category=category,
            reason="test hold",
            by=by,
            text="see https://example.com",
            links=[{"link": "https://example.com", "reason": "not allowlisted"}] if kind == "link" else None,
        )
        os.environ["TEENY_NOW"] = str(base_now)
        return held

    def _scheduled_args(self) -> list[str]:
        doc = tomllib.loads(CRON_TOML.read_text(encoding="utf-8"))
        _name, _job, args = _assert_single_daily_expire_job(doc)
        return args

    def test_cron_toml_has_single_valid_daily_expire_job_and_wrapper(self):
        self.assertTrue(GUARD_EXPIRE_BIN.is_file(), "bin/guard-expire wrapper must exist")
        args = self._scheduled_args()
        self.assertIn("--category", args)
        self.assertEqual(args[args.index("--category") + 1], "links")
        self.assertIn("--direction", args)
        self.assertEqual(args[args.index("--direction") + 1], "outbound")
        self.assertIn("--older-than-days", args)
        self.assertEqual(args[args.index("--older-than-days") + 1], "7")
        self.assertNotIn("--dry-run", args)

        # Verify bin/lib/cron_policy.py accepts brain/cron.toml with the new job.
        policy = subprocess.run(
            [sys.executable, str(REPO / "bin" / "lib" / "cron_policy.py"), "--strict", str(CRON_TOML), str(PINNED_TOML)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(policy.returncode, 0, f"cron_policy.py failed: {policy.stderr}")

    def test_missing_or_duplicate_job_is_detected(self):
        with self.assertRaisesRegex(AssertionError, "missing"):
            _assert_single_daily_expire_job({"jobs": {"heartbeat": {"schedule": "*/5 * * * *", "command": "bin/heartbeat"}}})

        dup_doc = {
            "jobs": {
                "guard-expire-links": {
                    "schedule": "15 4 * * *",
                    "command": "bin/guard-expire --category links --direction outbound --older-than-days 7",
                },
                "guard-expire-links-2": {
                    "schedule": "30 4 * * *",
                    "command": "bin/guard-expire --category links --direction outbound --older-than-days 7",
                },
            }
        }
        with self.assertRaisesRegex(AssertionError, "duplicate"):
            _assert_single_daily_expire_job(dup_doc)

    def test_scheduled_args_expire_stale_links_and_keep_fresh_and_other_holds(self):
        args = self._scheduled_args()
        now = int(time.time())
        fresh_link = self._record_hold(2, now=now)
        stale_10 = self._record_hold(10, now=now)
        stale_38 = self._record_hold(38, now=now)
        judge_hold = self._record_hold(20, direction="outbound", kind="judge", category="rejection", by="judge", now=now)
        screen_hold = self._record_hold(20, direction="outbound", kind="screen", category="screen", by="screen", now=now)
        inbound_hold = self._record_hold(20, direction="inbound", kind="link", category="links", by="links", now=now)

        code, out = self._run_guard_expire(args)
        self.assertEqual(
            (code, out),
            (0, {"ok": True, "expired": 2, "kept": 1, "oldest_kept_days": 2.0, "dry_run": False}),
        )
        self.assertEqual(holds.get(stale_10["id"])["status"], "expired")
        self.assertEqual(holds.get(stale_38["id"])["status"], "expired")
        self.assertEqual(holds.get(fresh_link["id"])["status"], "pending")
        self.assertEqual(holds.get(judge_hold["id"])["status"], "pending")
        self.assertEqual(holds.get(screen_hold["id"])["status"], "pending")
        self.assertEqual(holds.get(inbound_hold["id"])["status"], "pending")

    def test_running_twice_in_a_row_is_idempotent(self):
        args = self._scheduled_args()
        now = int(time.time())
        self._record_hold(2, now=now)
        self._record_hold(12, now=now)

        code1, out1 = self._run_guard_expire(args)
        self.assertEqual((code1, out1["expired"], out1["kept"]), (0, 1, 1))

        code2, out2 = self._run_guard_expire(args)
        self.assertEqual((code2, out2["expired"], out2["kept"]), (0, 0, 1))

    def test_catches_up_after_spine_downtime_without_extra_runs(self):
        args = self._scheduled_args()
        now = int(time.time())
        # Holds that became stale across a multi-day outage all close on the next run.
        became_stale = [self._record_hold(age, now=now) for age in (8, 11, 15, 38)]
        still_fresh = self._record_hold(3, now=now)

        code, out = self._run_guard_expire(args)
        self.assertEqual((code, out["expired"], out["kept"]), (0, 4, 1))
        for item in became_stale:
            self.assertEqual(holds.get(item["id"])["status"], "expired")
        self.assertEqual(holds.get(still_fresh["id"])["status"], "pending")

    def test_invalid_or_renamed_arguments_are_refused(self):
        code, out = self._run_guard_expire(["--category", "links", "--direction", "outbound", "--max-age-days", "7"])
        self.assertEqual(code, 2)
        self.assertFalse(out["ok"])
        self.assertIn("refused", out)

        code2, out2 = self._run_guard_expire(["--category", "links", "--direction", "outbound", "--older-than-days", "2"])
        self.assertEqual(code2, 2)
        self.assertFalse(out2["ok"])
        self.assertIn("refused", out2)

    def test_locked_store_retries_and_succeeds_or_fails_cleanly_when_unwritable(self):
        args = self._scheduled_args()
        now = int(time.time())
        old = self._record_hold(12, now=now)

        # Transiently locked store: retries until lock releases, then expires cleanly.
        locker = hand.db()
        locker.isolation_level = None
        locker.execute("BEGIN IMMEDIATE")
        outcome: list = []

        def run():
            try:
                outcome.append(self._run_guard_expire(args))
            except Exception as exc:  # noqa: BLE001
                outcome.append(exc)

        worker = threading.Thread(target=run)
        worker.start()
        time.sleep(0.3)
        locker.execute("ROLLBACK")
        locker.close()
        worker.join(timeout=40)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(outcome), 1)
        code, out = outcome[0]
        self.assertEqual((code, out["expired"], out["kept"]), (0, 1, 0))
        self.assertEqual(holds.get(old["id"])["status"], "expired")

        # Unwritable store directory (state path blocked by a regular file) fails cleanly.
        bad_root = self.root / "blocked_root"
        bad_root.mkdir()
        (bad_root / "secrets").mkdir()
        (bad_root / "secrets" / "teeny.env").write_text("SAFETY_JUDGE=0\n")
        (bad_root / "state").write_text("not a directory")
        env = dict(os.environ, TEENY_ROOT=str(bad_root))
        done = subprocess.run(
            [sys.executable, "-I", "-B", str(GUARD), "expire", *args],
            input="",
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        self.assertNotEqual(done.returncode, 0)
