"""voice-data-gate: is enough of a voice dataset my own voice to train on?

    python3 -I run.py --data work/tinker/v4/train.jsonl --manifest work/v4-labels.json

--data      JSON Lines, one record per line, each with a unique string "id".
--manifest  one JSON object, {"<record id>": "own" | "synthetic" | "other"}.
--min-own   the smallest share of "own" records that passes (default 0.70).
--holdout-data / --holdout-manifest
            optionally check the held-out split too. Supply both or neither.
--log       where the report is appended (default work/voice-data-gate.jsonl,
            from my home folder).

Prints one JSON report and appends the same line to the log. Exit 0: pass.
1: fail. 2: the input or the log could not be used. It reads only the labels
it is given: it cannot tell whether a label is true. It calls no hand and
starts nothing.
"""
import argparse
import datetime
import hashlib
import json
import sys
import unicodedata
from pathlib import Path

LABELS = ("own", "synthetic", "other")
MIN_OWN = 0.70
MAX_DUPLICATE_PERCENT = 5


class Unreadable(Exception):
    pass


def unique(pairs):
    """A JSON object that names a key twice has no one meaning."""
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key appears twice")
    return out


def parse(raw, where):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except (ValueError, RecursionError) as exc:
        raise Unreadable(f"{where} is not usable JSON ({type(exc).__name__})") from None


def read(path, where):
    try:
        return Path(path).read_bytes()
    except (OSError, ValueError) as exc:
        raise Unreadable(f"cannot read the {where} ({type(exc).__name__})") from None


def squeeze(value):
    if isinstance(value, str):
        # NFC first: composed and decomposed forms of the same text must
        # compare equal, or a duplicate written with combining marks
        # slips past the duplicate and holdout-overlap checks.
        return " ".join(unicodedata.normalize("NFC", value).split())
    if isinstance(value, list):
        return [squeeze(v) for v in value]
    if isinstance(value, dict):
        return {k: squeeze(v) for k, v in value.items()}
    if isinstance(value, float) and value.is_integer():
        # 1 and 1.0 are the same number: a copy that only respells it
        # must compare equal, or it slips past the duplicate and
        # holdout-overlap checks the way a combining mark used to.
        return int(value)
    return value


def check(data, manifest, min_own, train=None):
    labels = parse(manifest, "the manifest")
    if not isinstance(labels, dict):
        raise Unreadable("the manifest is not an object of id to label")
    counts = dict.fromkeys(LABELS, 0)
    missing = unknown = total = overlap = 0
    ids, contents = set(), set()
    # Lines are split as hands/tinker splits them.
    for number, line in enumerate(data.splitlines(), 1):
        if not line.strip():
            continue
        record = parse(line, f"line {number}")
        if not isinstance(record, dict):
            raise Unreadable(f"line {number} is not an object")
        total += 1
        key = record.pop("id", None)
        if isinstance(key, str):
            if key in ids:
                raise Unreadable(f"line {number} repeats an id")
            ids.add(key)
        label = labels.get(key) if isinstance(key, str) else None
        if label is None:
            missing += 1
        elif isinstance(label, str) and label in counts:
            counts[label] += 1
        else:
            unknown += 1
        try:
            content = json.dumps(squeeze(record.get("messages", record)), sort_keys=True)
        except RecursionError:
            raise Unreadable(f"line {number} is nested too deeply") from None
        contents.add(content)
        if train is not None and ((isinstance(key, str) and key in train[0]) or content in train[1]):
            overlap += 1
    if not total:
        raise Unreadable("the dataset has no records")
    # I count a duplicate by its messages, as the holdout overlap check
    # does: a fresh id or an extra field beside the same messages is the
    # same training example again, not a new one.
    duplicates = total - len(contents)
    reasons = []
    if counts["own"] / total < min_own:
        reasons.append("too little own voice")
    if missing:
        reasons.append("records with no label")
    if unknown:
        reasons.append("records with an unknown label")
    if duplicates * 100 > MAX_DUPLICATE_PERCENT * total:
        reasons.append("too many exact duplicates")
    if overlap:
        reasons.append("holdout overlaps the training data")
    return {"pass": not reasons, "reasons": reasons, "total": total, "counts": counts,
            "shares": {k: round(n / total, 4) for k, n in counts.items()},
            "no_label": missing, "unknown_label": unknown, "duplicates": duplicates,
            "overlap": overlap, "_seen": (ids, contents)}


def share(text):
    value = float(text)
    if not 0 <= value <= 1:  # NaN fails this too
        raise argparse.ArgumentTypeError("a share is 0 to 1")
    return value


def main():
    ask = argparse.ArgumentParser(description="Check a voice dataset before a training run.")
    ask.add_argument("--data", required=True)
    ask.add_argument("--manifest", required=True)
    ask.add_argument("--min-own", type=share, default=MIN_OWN)
    ask.add_argument("--holdout-data")
    ask.add_argument("--holdout-manifest")
    ask.add_argument("--log", default="work/voice-data-gate.jsonl")
    args = ask.parse_args()
    if (args.holdout_data is None) != (args.holdout_manifest is None):
        ask.error("--holdout-data and --holdout-manifest must be supplied together")

    report = {"at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "data": args.data, "min_own": args.min_own, "digest": None, "pass": False}
    code = 2
    try:
        data = read(args.data, "dataset")
        report["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
        train = check(data, read(args.manifest, "manifest"), args.min_own)
        seen = train.pop("_seen")
        report.update(train)
        if args.holdout_data is not None:
            holdout_data = read(args.holdout_data, "holdout dataset")
            holdout = check(holdout_data, read(args.holdout_manifest, "holdout manifest"), args.min_own, seen)
            holdout.pop("_seen")
            holdout["digest"] = "sha256:" + hashlib.sha256(holdout_data).hexdigest()
            holdout["data"] = args.holdout_data
            report["holdout"] = holdout
            report["pass"] = report["pass"] and holdout["pass"]
        code = 0 if report["pass"] else 1
    except Unreadable as exc:
        report.update({"pass": False, "error": str(exc)})
    # The log comes first: a pass that left no row is not a pass.
    try:
        with open(args.log, "a", encoding="utf-8") as log:
            log.write(json.dumps(report) + "\n")
    except (OSError, ValueError) as exc:
        report.update({"pass": False, "error": f"cannot write the log ({type(exc).__name__})"})
        code = 2
    print(json.dumps(report))
    return code


if __name__ == "__main__":
    sys.exit(main())
