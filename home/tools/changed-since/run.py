#!/usr/bin/env python3
"""Skip a routine read until its last answer has had time to change.

    changed-since <name> --due
    command | changed-since <name> --min-gap 2h
    changed-since stats --hours 48

The read command hashes stdin, remembers the hash and next useful look, and
prints one JSON object. Unchanged answers double the gap up to 12 hours; a
changed answer resets it. A missing or corrupt state file is always due.
Every call appends to log.jsonl beside the state files. No network or keys.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

MAX_GAP = dt.timedelta(hours=12)
MAX_STDIN = 2 * 1024 * 1024
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except (ValueError, OverflowError):
        return None


def fmt_time(value):
    return value.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def duration(value):
    match = re.fullmatch(r"([1-9][0-9]{0,3})([mh])", value or "")
    if not match:
        raise ValueError("duration must be 1-9999m or 1-9999h")
    unit = "minutes" if match[2] == "m" else "hours"
    return dt.timedelta(**{unit: int(match[1])})


def state_dir(flags):
    configured = flags.get("state-dir") or os.environ.get("CHANGED_SINCE_DIR")
    if configured:
        return Path(configured)
    if os.environ.get("TEENY_CLI"):
        return Path("/h/work/changed-since")
    return Path("work/changed-since")


def valid_name(value):
    if not value or not NAME.fullmatch(value):
        raise ValueError("name must be 1-64 lowercase letters, digits or dashes")
    return value


def load_state(path, at):
    try:
        raw = path.read_text(encoding="utf-8")
        if len(raw) > 65536:
            raise ValueError("oversize state")
        # A key named twice has no one meaning, and a plain load keeps
        # only the last value: a state naming next_at twice could keep
        # a due check silent on the second value alone. The writer
        # never does that, so such a state is corrupt, and corrupt is due.
        def unique(pairs):
            out = dict(pairs)
            if len(out) != len(pairs):
                raise ValueError("a key appears twice")
            return out

        value = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(value, dict):
            raise ValueError("state is not an object")
        digest = value.get("hash")
        gap_seconds = value.get("gap_seconds")
        last_at = parse_time(value.get("last_at"))
        next_at = parse_time(value.get("next_at"))
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None or last_at is None or next_at is None:
            raise ValueError("incomplete state")
        if type(gap_seconds) is not int or not 0 < gap_seconds <= int(MAX_GAP.total_seconds()):
            raise ValueError("bad gap")
        # The writer always sets next_at to last_at plus the gap, so a
        # state that says otherwise is torn or corrupt, however well
        # formed each field is alone: trusting its next_at could keep a
        # check silent far past the twelve-hour cap. Corrupt is due.
        if next_at - last_at != dt.timedelta(seconds=gap_seconds):
            raise ValueError("inconsistent state")
        # Shifting both times out together keeps that arithmetic, but the
        # writer only ever stamps a look that already happened, so a
        # last_at still in the future is torn or corrupt too: trusting
        # its next_at would keep the check silent far past the cap.
        if last_at > at:
            raise ValueError("future state")
        return value
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, json.JSONDecodeError):
        return None


def append_log(directory, entry):
    with (directory / "log.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")


def save_state(directory, name, value):
    # Atomic replacement keeps a cut-off wake from turning a good state into
    # a misleading one. The caller holds the per-name lock across read/write.
    fd, temporary = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, sort_keys=True)
            handle.write("\n")
        os.replace(temporary, directory / f"{name}.json")
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextlib.contextmanager
def locked(directory, name):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f".{name}.lock").open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def emit(**values):
    print(json.dumps(values, sort_keys=True))


def command_due(directory, name, at):
    directory.mkdir(parents=True, exist_ok=True)
    state = load_state(directory / f"{name}.json", at)
    due = state is None or at >= parse_time(state["next_at"])
    next_at = state["next_at"] if state else None
    append_log(directory, {"at": fmt_time(at), "name": name, "kind": "due", "due": due})
    emit(name=name, due=due, next_at=next_at, reason=None if state else "missing_or_corrupt_state")
    # A not-due result is a normal skip, but must stop a shell `if` from
    # running the producer and advancing the backoff before the next check.
    return 0 if due else 1


def command_read(directory, name, flags, at):
    minimum = duration(flags.get("min-gap", "2h"))
    raw = sys.stdin.buffer.read(MAX_STDIN + 1)
    if len(raw) > MAX_STDIN:
        raise ValueError(f"stdin exceeds {MAX_STDIN} bytes")
    digest = hashlib.sha256(raw).hexdigest()
    path = directory / f"{name}.json"
    with locked(directory, name):
        previous = load_state(path, at)
        changed = previous is None or previous["hash"] != digest
        if changed:
            gap = min(minimum, MAX_GAP)
        else:
            old_gap = dt.timedelta(seconds=previous["gap_seconds"])
            gap = min(max(old_gap * 2, minimum), MAX_GAP)
        try:
            next_at = at + gap
        except OverflowError:
            raise ValueError("next_at time out of range") from None
        state = {"hash": digest, "gap_seconds": int(gap.total_seconds()),
                 "last_at": fmt_time(at), "next_at": fmt_time(next_at)}
        # Log before saving: if the log append fails, nothing is recorded, so
        # a retry still sees the read as changed instead of doubling the
        # backoff for an answer that was never delivered.
        append_log(directory, {"at": fmt_time(at), "name": name, "kind": "read",
                        "changed": changed, "next_at": state["next_at"]})
        save_state(directory, name, state)
        emit(name=name, changed=changed, result="changed" if changed else "unchanged",
             next_at=state["next_at"], gap_seconds=state["gap_seconds"])
    return 0


def command_stats(directory, flags, at):
    hours_raw = flags.get("hours", "48")
    if not (isinstance(hours_raw, str) and hours_raw.isascii() and hours_raw.isdigit()):
        raise ValueError("hours must be between 1 and 8784")
    try:
        hours = int(hours_raw)
    except ValueError:
        raise ValueError("hours must be between 1 and 8784") from None
    if not 1 <= hours <= 24 * 366:
        raise ValueError("hours must be between 1 and 8784")
    try:
        since = at - dt.timedelta(hours=hours)
    except OverflowError:
        raise ValueError("stats window out of range") from None
    # A corrupt log is data to ignore, never a reason to hide a due check.
    directory.mkdir(parents=True, exist_ok=True)
    append_log(directory, {"at": fmt_time(at), "name": "stats", "kind": "stats", "hours": hours})
    counts = {"checks_made": 0, "skipped": 0, "changed": 0, "unchanged": 0, "due_calls": 0}
    try:
        # I decode each line strictly below: a line that is not UTF-8 is
        # corrupt and skipped, never repaired into a countable entry.
        raw_lines = (directory / "log.jsonl").read_bytes().splitlines()
    except OSError:
        raw_lines = []
    for raw_line in raw_lines[-100000:]:
        try:
            entry = json.loads(raw_line.decode("utf-8"))
            timestamp = parse_time(entry["at"])
            if timestamp is None or timestamp < since or timestamp > at:
                continue
            if entry.get("kind") == "stats":
                continue
            if entry.get("kind") == "read":
                counts["checks_made"] += 1
                if entry.get("changed") is True:
                    counts["changed"] += 1
                elif entry.get("changed") is False:
                    counts["unchanged"] += 1
            elif entry.get("kind") == "due":
                counts["due_calls"] += 1
                if entry.get("due") is False:
                    counts["skipped"] += 1
        except (ValueError, TypeError, KeyError, RecursionError, json.JSONDecodeError):
            continue
    emit(hours=hours, since=fmt_time(since), **counts)
    return 0


def split_flags(argv):
    flags, positional = {}, []
    i = 0
    while i < len(argv):
        if argv[i] in ("--due", "--min-gap", "--hours", "--state-dir", "--now"):
            # A flag named twice must not silently keep only its last value.
            if argv[i][2:] in flags:
                raise ValueError(f"{argv[i]} given twice")
            if argv[i] == "--due":
                flags["due"] = True
                i += 1
                continue
            if i + 1 >= len(argv):
                raise ValueError(f"{argv[i]} needs a value")
            flags[argv[i][2:]] = argv[i + 1]
            i += 2
        elif argv[i].startswith("--"):
            raise ValueError(f"unknown flag {argv[i]}")
        else:
            positional.append(argv[i])
            i += 1
    return flags, positional


def main(argv=None):
    try:
        flags, positional = split_flags(list(sys.argv[1:] if argv is None else argv))
        if not positional:
            raise ValueError("usage: changed-since <name> --due | <name> --min-gap 2h | stats --hours 48")
        at = parse_time(flags["now"]) if "now" in flags else dt.datetime.now(dt.timezone.utc)
        if at is None:
            raise ValueError("bad --now time")
        directory = state_dir(flags)
        if positional[0] == "stats":
            if len(positional) != 1:
                raise ValueError("stats takes no name")
            allowed = {"hours"}
        elif flags.get("due"):
            allowed = {"due"}
        else:
            allowed = {"min-gap"}
        stray = set(flags) - allowed - {"state-dir", "now"}
        if stray:
            raise ValueError(f"--{sorted(stray)[0]} does not belong to this command")
        if positional[0] == "stats":
            return command_stats(directory, flags, at)
        if len(positional) != 1:
            raise ValueError("give exactly one check name")
        name = valid_name(positional[0])
        if flags.get("due"):
            return command_due(directory, name, at)
        return command_read(directory, name, flags, at)
    except (ValueError, OSError) as error:
        print(f"changed-since: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
