#!/usr/bin/env python3
"""originals-count: how many original X posts I made on each UTC day.

An original is a post I wrote that is not a reply, not a retweet and not a
quote of my own post. A quote of someone else's post counts, and is counted
again under `quotes`. The rest of a thread (every tweet after the first) is a
reply to myself, so it does not count.

Where the posts come from: my public receipts in tiny-terminal/diary
(bin/lib/receipts.py). Every X post a hand recorded as sent is a line there,
with its id, its kind (x.post, x.quote, x.reply, x.thread) and its UTC time.
No key and no private ledger is needed. Boxed, each file is read through
"$TEENY_CLI" fetch, so it works with the box's network closed. Run by hand,
it reads raw.githubusercontent.com directly, or a local copy of the diary
(`--source DIR`, e.g. the mind's state/home/diary).

The receipts are published twice a day (bin/receipts, 09:00 and 21:00 UTC),
and a run can stall. So each day says whether it is `complete`: true only if
the newest published receipt is from after that day ended. A day that is not
complete gets `originals: null` and `so_far: N`, never a zero that looks
real. `total` and `zero_days` count complete days only.

    run.py [--days N] [--until DATE|yesterday] [--json] [--log] [--source DIR]

The box passes plain words only, so each flag also has a word form:
`days=N`, `until=yesterday`, `json`, `log`, `source=DIR`. N is 1 to 30
(default 7). The window is the N UTC days that end on `until` (default
today), oldest first. `--log` appends the same JSON line to
<state/home>/work/originals-count.jsonl, the one folder of the mind's that a
tool may write. The daily job counts the last 7 days each time, so a day the
receipts caught up on late is counted again: for each date, the newest line
where it is complete holds its count.

Only lines up to the published head (head.json) count. A quote of a post
older than the days read is checked against the receipts of that post's own
day, which its X id gives (X ids carry their time).

Exit 0: counted. Exit 2: bad arguments (usage on stderr). Exit 3: a read
failed, timed out (30 s) or gave malformed data; it prints
{"source_ok": false, "error": ...} and no counts.

It reads and prints. It writes nothing to X.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

_ASCII_DIGITS = re.compile(r"[0-9]+")
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

RAW = "https://raw.githubusercontent.com/tiny-terminal/diary/main/"
TIMEOUT = 30
MIN_DAYS, MAX_DAYS, DEFAULT_DAYS = 1, 30, 7
#: How many days before the window are also read, so a quote of one of my own
#: older posts is known to be a self-quote. A quote of anything older is
#: looked up by its id's own date (X ids carry their time), see quoted_days.
LOOKBACK_DAYS = 14
#: How many push days after a post its receipt may land in.
PUSH_SLACK_DAYS = 3
#: X's snowflake epoch, in ms: an id >> 22 is ms since then.
X_EPOCH_MS = 1288834974657
LOG_NAME = "originals-count.jsonl"
USAGE = ("usage: run.py [--days N] [--until YYYY-MM-DD|yesterday] [--json] [--log] [--source DIR]\n"
         "       (or the words days=N until=... json log source=DIR); N is 1 to 30")


class Usage(Exception):
    pass


class SourceError(Exception):
    pass


def _unique_object(pairs):
    """A JSON object that names a key twice has no one meaning: keeping
    the last would let a torn head or receipt line publish a seq (or a
    kind, or a post id) its first value never said."""
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key appears twice")
    return out


def _loads(text):
    return json.loads(text, object_pairs_hook=_unique_object)


# --- arguments -------------------------------------------------------------------------------------------


def parse_args(argv: list[str], today: dt.date) -> dict:
    opts = {"days": str(DEFAULT_DAYS), "until": None, "log": False, "source": None}
    seen: set[str] = set()
    args = list(argv)
    while args:
        arg = args.pop(0)
        name, eq, value = arg.lstrip("-").partition("=")
        if name in ("json",) and not eq:
            continue  # the output is always JSON; kept so the documented call works
        if name == "log" and not eq:
            opts["log"] = True
            continue
        if name not in ("days", "until", "source"):
            raise Usage(f"unknown argument {arg!r}")
        if name in seen:
            # Named twice, the flag has no one value: taking the last one
            # silently discards the first, so a call that named two
            # windows (or two sources) would count one of them and say
            # nothing. Refuse it, in either spelling.
            raise Usage(f"{name} named twice")
        seen.add(name)
        if not eq:
            if not arg.startswith("--") or not args:
                raise Usage(f"{arg} needs a value")
            value = args.pop(0)
        opts[name] = value
    if not _ASCII_DIGITS.fullmatch(opts["days"]):
        raise Usage(f"days must be a whole number, not {opts['days']!r}")
    try:
        days = int(opts["days"])
    except ValueError:
        raise Usage(f"days must be a whole number, not {opts['days']!r}") from None
    if not MIN_DAYS <= days <= MAX_DAYS:
        raise Usage(f"days must be {MIN_DAYS} to {MAX_DAYS}, not {days}")
    until = opts["until"]
    if until is None:
        end = today
    elif until == "yesterday":
        try:
            end = today - dt.timedelta(days=1)
        except OverflowError:
            raise Usage(f"until must leave room for the window, not {today.isoformat()}") from None
    else:
        if not _ISO_DATE.fullmatch(until):
            raise Usage(f"until must be YYYY-MM-DD or yesterday, not {until!r}")
        try:
            end = dt.date.fromisoformat(until)
        except ValueError:
            raise Usage(f"until must be YYYY-MM-DD or yesterday, not {until!r}") from None
    try:
        # The window, its lookback, and the day after it must all be
        # representable dates; an extreme --until is a usage error,
        # not an OverflowError traceback in main/count.
        end - dt.timedelta(days=days - 1 + LOOKBACK_DAYS)
        end + dt.timedelta(days=1)
    except OverflowError:
        raise Usage(f"until must leave room for the window, not {end.isoformat()}") from None
    return {"days": days, "end": end, "log": opts["log"], "source": opts["source"]}


# --- reading the receipts --------------------------------------------------------------------------------


def read_local(base: str, rel: str) -> str | None:
    path = os.path.join(base, rel)
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise SourceError(f"{rel}: {exc}") from None


def read_cli(cli: str, rel: str) -> str | None:
    try:
        p = subprocess.run([cli, "fetch", json.dumps({"url": RAW + rel})],
                           capture_output=True, text=True, encoding="utf-8",
                           timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise SourceError(f"{rel}: timed out after {TIMEOUT} s") from None
    except UnicodeDecodeError:
        # The broker answers UTF-8 JSON; an answer that is not UTF-8 is a
        # failed read (exit 3), never repaired into a count.
        raise SourceError(f"{rel}: the broker's answer is not UTF-8 text") from None
    except OSError as exc:
        raise SourceError(f"{rel}: {exc}") from None
    try:
        got = _loads(p.stdout)
    except RecursionError:
        # A broker answer nested deeper than this interpreter can parse
        # (3.11's json scanner recurses per level; 600-deep fails there)
        # is a source error, the same as an answer that is not JSON -
        # name the cause instead of crashing with a traceback.
        raise SourceError(f"{rel}: the broker's answer is nested too deeply") from None
    except ValueError:
        raise SourceError(f"{rel}: the broker's answer is not JSON (exit {p.returncode})") from None
    if not isinstance(got, dict) or got.get("status") != "ok":
        why = got.get("error") or got.get("reason") or got.get("status") if isinstance(got, dict) else got
        raise SourceError(f"{rel}: fetch refused or failed: {str(why)[:200]}")
    if got.get("http") == 404:
        return None
    if got.get("http") != 200:
        raise SourceError(f"{rel}: HTTP {got.get('http')}")
    if got.get("truncated"):
        raise SourceError(f"{rel}: the page was cut short")
    text = got.get("text")
    if text is not None and not isinstance(text, str):
        raise SourceError(f"{rel}: the broker's text field is not a string")
    return text or ""


def read_url(rel: str) -> str | None:
    try:
        with urllib.request.urlopen(RAW + rel, timeout=TIMEOUT) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise SourceError(f"{rel}: HTTP {exc.code}") from None
    except TimeoutError:
        raise SourceError(f"{rel}: timed out after {TIMEOUT} s") from None
    except (OSError, ValueError) as exc:
        raise SourceError(f"{rel}: {exc}") from None


def reader(source: str | None):
    """A function rel -> text, or None when the file does not exist."""
    if source:
        return lambda rel: read_local(source, rel)
    cli = os.environ.get("TEENY_CLI")
    if cli:
        return lambda rel: read_cli(cli, rel)
    return read_url


def receipt_files(first: dt.date, last: dt.date) -> list[str]:
    """Each day's receipts file is named for the day it was pushed, which can
    be later than the day of the post, so every file up to LAST is read."""
    out, day = [], first
    while day <= last:
        out.append(f"receipts/{day:%Y}/{day:%m}/{day.isoformat()}.jsonl")
        if day == last:
            break
        day += dt.timedelta(days=1)
    return out


def parse_time(value) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        when = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if when.tzinfo is None:
            return None
        return when.astimezone(dt.timezone.utc)
    except (ValueError, OverflowError):
        return None


def read_head(read) -> int:
    head_text = read("head.json")
    if head_text is None:
        raise SourceError("head.json is missing: the receipts are not published")
    try:
        seq = _loads(head_text)["seq"]
    except RecursionError:
        raise SourceError("head.json is nested too deeply") from None
    except (ValueError, TypeError, KeyError):
        raise SourceError("head.json is malformed") from None
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
        raise SourceError("head.json is malformed")
    return seq


def load(read, first: dt.date, last: dt.date, skip: set[str] = frozenset()) -> list[dict]:
    """Every receipt line in the files from FIRST to LAST, but those in SKIP.
    A line that is not a JSON object is malformed data."""
    lines: list[dict] = []
    for rel in receipt_files(first, last):
        if rel in skip:
            continue
        text = read(rel)
        if text is None:
            continue
        for n, raw in enumerate(text.splitlines(), 1):
            if not raw.strip():
                continue
            try:
                row = _loads(raw)
            except RecursionError:
                raise SourceError(f"{rel} line {n} is nested too deeply") from None
            except ValueError:
                raise SourceError(f"{rel} line {n} is not JSON") from None
            if not isinstance(row, dict):
                raise SourceError(f"{rel} line {n} is not a JSON object")
            lines.append(row)
    return lines


def x_id_date(post_id) -> dt.date | None:
    """The UTC day an X id was made on: ids are snowflakes with their time in them."""
    if isinstance(post_id, bool) or not isinstance(post_id, (str, int)):
        return None
    text = str(post_id).strip()
    if not _ASCII_DIGITS.fullmatch(text):
        return None
    try:
        ms = (int(text) >> 22) + X_EPOCH_MS
        return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).date()
    except (ValueError, OverflowError, OSError):
        return None


def quoted_days(lines: list[dict], start: dt.date, end: dt.date, first: dt.date) -> set[dt.date]:
    """The days, before FIRST, of the posts quoted by quotes in the window:
    their receipts must be read too, to know whether each quoted post is mine."""
    out = set()
    for row in lines:
        ref = row.get("ref") if isinstance(row.get("ref"), dict) else {}
        when = parse_time(row.get("at"))
        if row.get("kind") != "x.quote" or when is None or not start <= when.date() <= end:
            continue
        day = x_id_date(ref.get("quote_of"))
        if day is not None and day < first:
            out.add(day)
    return out


# --- counting --------------------------------------------------------------------------------------------


def count(head_seq: int, lines: list[dict], start: dt.date, end: dt.date) -> dict:
    skipped = 0
    seen: set[str] = set()
    seen_seqs: set[int] = set()  # one receipt per seq: a seq read twice is one receipt
    mine: set[str] = set()  # every X post id of mine, any kind, to spot self-quotes
    posts: list[tuple[dt.datetime, str, str, str | None]] = []  # (when, id, kind, quote_of)
    newest: dt.datetime | None = None
    for row in lines:
        when = parse_time(row.get("at"))
        kind = row.get("kind")
        seq = row.get("seq")
        if when is None or not isinstance(kind, str) or not kind or isinstance(seq, bool) \
                or not isinstance(seq, int) or seq < 1:
            skipped += 1
            continue
        if seq > head_seq:
            continue  # written but not yet published: neither counted nor coverage
        if seq in seen_seqs:
            # The chain gives each receipt one seq, so a second line with
            # a seq already read is that receipt again, whatever post id
            # it names: it neither counts a second original nor extends
            # coverage past the day it claims. Its id is still one of
            # mine, though, so a later quote of it stays a self-quote.
            ref = row.get("ref") if isinstance(row.get("ref"), dict) else {}
            post_id = ref.get("id")
            if kind in ("x.post", "x.quote", "x.reply", "x.thread") \
                    and not isinstance(post_id, bool) \
                    and isinstance(post_id, (str, int)) and str(post_id).strip():
                mine.add(str(post_id).strip())
            continue
        if newest is None or when > newest:
            newest = when
        if kind not in ("x.post", "x.quote", "x.reply", "x.thread"):
            # Only those four kinds are posts of mine. Another x.* receipt
            # (x.like carries the liked post's id in ref.id) is coverage
            # like any other kind: it must not claim that id in `seen`,
            # or liking my own post, read before the post's own receipt,
            # would swallow the original.
            seen_seqs.add(seq)
            continue
        ref = row.get("ref") if isinstance(row.get("ref"), dict) else {}
        post_id = ref.get("id")
        if isinstance(post_id, bool) or not isinstance(post_id, (str, int)) \
                or not str(post_id).strip():
            skipped += 1
            continue
        # Normalize like quote_of below, so a padded local id and a
        # padded quote_of still recognize each other as a self-quote.
        post_id = str(post_id).strip()
        if kind in ("x.post", "x.quote", "x.reply", "x.thread"):
            mine.add(post_id)
        quote_of = ref.get("quote_of")
        if kind == "x.quote" and (isinstance(quote_of, bool)
                                   or not isinstance(quote_of, (str, int))
                                   or not str(quote_of).strip()):
            # Whether a quote is an original turns on whose post it
            # quotes, and quote_of is the only evidence: a missing or
            # wrong-shaped one (true, a list) is a malformed receipt,
            # skipped like a bool id, not a quote of someone else. The
            # post itself is still mine above, so a later quote of it
            # is still a self-quote.
            # Not marked seen either: a usable receipt with this id
            # later in the log must still count.
            skipped += 1
            continue
        # Only a usable receipt claims its seq, like the post id below:
        # a malformed line above must not block a usable one with its seq.
        seen_seqs.add(seq)
        if post_id in seen:
            continue
        seen.add(post_id)
        posts.append((when, post_id, kind, None if quote_of is None else str(quote_of).strip()))

    days = {}
    day = start
    while day <= end:
        days[day] = {"originals": 0, "quotes": 0, "ids": []}
        day += dt.timedelta(days=1)
    for when, post_id, kind, quote_of in sorted(posts):
        bucket = days.get(when.date())
        if bucket is None:
            continue
        if kind == "x.post" or (kind == "x.quote" and quote_of not in mine):
            bucket["originals"] += 1
            bucket["ids"].append(post_id)
            if kind == "x.quote":
                bucket["quotes"] += 1

    rows, total, zero_days, incomplete = [], 0, 0, 0
    for day, got in days.items():
        ends = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), dt.timezone.utc)
        complete = newest is not None and newest >= ends
        row = {"date": day.isoformat(), "complete": complete}
        if complete:
            row.update(got)
            total += got["originals"]
            zero_days += got["originals"] == 0
        else:
            row.update({"originals": None, "so_far": got["originals"], "quotes": got["quotes"], "ids": got["ids"]})
            incomplete += 1
        rows.append(row)
    return {"days": rows, "total": total, "zero_days": zero_days, "incomplete_days": incomplete,
            "skipped": skipped, "receipts_through": newest.strftime("%Y-%m-%dT%H:%M:%SZ") if newest else None,
            "source_ok": True}


# --- main ------------------------------------------------------------------------------------------------


def log_path() -> str:
    # Boxed: TEENY_CLI is <state/home>/bin/teeny, so work/ sits beside bin/.
    cli = os.environ.get("TEENY_CLI")
    base = os.path.join(os.path.dirname(cli), "..", "work") if cli else "work"
    return os.path.join(base, LOG_NAME)


def append_log(out: dict) -> None:
    path = log_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(out, sort_keys=True) + "\n")


def main(argv: list[str], now: dt.datetime | None = None, read=None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.astimezone(dt.timezone.utc).date()
    try:
        opts = parse_args(argv, today)
    except Usage as exc:
        print(f"originals-count: {exc}\n{USAGE}", file=sys.stderr)
        return 2
    end = opts["end"]
    start = end - dt.timedelta(days=opts["days"] - 1)
    read = read or reader(opts["source"])
    first = start - dt.timedelta(days=LOOKBACK_DAYS)
    try:
        head_seq = read_head(read)
        upper = max(end, today)
        fetch_last = upper if upper == dt.date.max else upper + dt.timedelta(days=1)
        files = receipt_files(first, fetch_last)
        lines = load(read, first, fetch_last)
        for day in sorted(quoted_days(lines, start, end, first)):
            slack_end = (
                dt.date.max
                if (dt.date.max - day).days < PUSH_SLACK_DAYS
                else day + dt.timedelta(days=PUSH_SLACK_DAYS)
            )
            lines += load(read, day, slack_end, skip=set(files))
            files += receipt_files(day, slack_end)
        out = count(head_seq, lines, start, end)
        code = 0
    except SourceError as exc:
        out = {"source_ok": False, "error": str(exc)}
        code = 3
    out = {"at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), **out}
    print(json.dumps(out, sort_keys=True))
    if opts["log"]:
        try:
            append_log(out)
        except (OSError, ValueError) as exc:
            print(f"originals-count: could not append to {log_path()}: {exc}", file=sys.stderr)
            return code or 1
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
