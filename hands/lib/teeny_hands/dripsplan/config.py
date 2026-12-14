"""Read, validate and plan a Drips funding config. Offline by design.

A config is a mapping:

    recipient: name            # optional, echoed only
    entries:                   # 1..200, in priority order
      - tiny-terminal/refusal-ledger    # a GitHub repo slug ...
      - 0x0000...fe18              # ... or an ETH address
    weights: [70, 30]          # percent points, same length as entries,
                               # sum 100; 0 is legal (200 entries x min 1
                               # could never sum to 100)
    note: optional text        # echoed only, never sent anywhere

Facts this file does not guess: the Drips npm package name and the
split-weight unit are unverified (no network here), so `emit` outputs
percent points as written and names no SDK call. The sequence is the
shape a signer would run: create the Drip List, set its splits, fund it.
"""
from __future__ import annotations

import json
import re
import sys

MAX_ENTRIES = 200
TOTAL_WEIGHT = 100
# GitHub's shapes: an owner is 1-39 ASCII letters, digits and single inner
# hyphens (never two in a row); a repo name is 1-100 ASCII letters, digits,
# `.`, `_` and `-`, never `.`, `..` or ending in `.git`. `\Z`, not `$`, so a
# trailing newline does not slip by.
_SLUG = re.compile(
    r"(?=[^/]{1,39}/)[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9]))*"
    r"/(?!\.{1,2}\Z)(?![^\n]*\.git\Z)[A-Za-z0-9._-]{1,100}\Z")
_ADDR = re.compile(r"^0x[0-9a-fA-F]{40}\Z")
_INT = re.compile(r"^[+-]?[0-9]+\Z")
_MAX_YAML_DEPTH = 32


class ConfigError(Exception):
    """The config is wrong. `issues` holds one line per problem."""

    def __init__(self, issues):
        self.issues = issues
        super().__init__("; ".join(issues))


def _single_closed(text):
    """How a single-quoted scalar ends: "closed" if it ends on a real
    closing quote, "unterminated" if no closing quote exists, "trailing"
    if the quote closes early and text follows it.

    `''` inside is one escaped apostrophe, so a scalar ending in `''` may
    never close at all: `'abc''` is `abc` plus an escaped quote and no
    close, while `'a'''` closes after its escaped quote. Scan past the
    escapes and check the last quote really closes.
    """
    i = 1
    while i < len(text):
        if text[i] == "'":
            if i + 1 < len(text) and text[i + 1] == "'":
                i += 2
                continue
            return "closed" if i == len(text) - 1 else "trailing"
        i += 1
    return "unterminated"


def _scalar(raw):
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        if text[0] == "'":
            closed = _single_closed(text)
            if closed == "unterminated":
                raise ConfigError(
                    [f"unterminated single-quoted scalar: {text!r}"])
            if closed == "trailing":
                raise ConfigError(
                    [f"text after closing quote in single-quoted scalar: {text!r}"])
            return text[1:-1].replace("''", "'")
        try:
            decoded = json.loads(text)
        except ValueError:
            raise ConfigError([f"bad double-quoted scalar: {text!r}"]) from None
        return decoded if isinstance(decoded, str) else text[1:-1]
    if text.startswith(("'", '"')):
        raise ConfigError([f"unterminated quoted scalar: {text!r}"])
    return text


def _value(text, _depth=0):
    """A scalar, or an inline list like [70, 30]. Ints stay ints."""
    if _depth > _MAX_YAML_DEPTH:
        raise ConfigError(["config is nested too deeply"])
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        parts = inner.split(",")
        if len(parts) > 1 and not parts[-1].strip():
            # A trailing comma ends a YAML flow list ("[70, 30,]"); it does
            # not add an empty entry after the last one.
            parts.pop()
        return [_value(part, _depth + 1) for part in parts]
    scalar = _scalar(text)
    if _INT.match(scalar):
        try:
            return int(scalar)
        except ValueError:
            raise ConfigError([f"integer scalar is too large: {scalar[:32]!r}..."]) from None
    return scalar


_TEXT_KEYS = ("recipient", "note")


def _text(text):
    """A quoted scalar stays text, so "42" is the string 42. Only the
    echoed text keys use this; weights and entries read as before."""
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return _scalar(text)
    return _value(text)


def _opens_quote(out, ch, text, i, colons):
    """A quote opens a quoted scalar only where a scalar starts: at the
    line's start, after "key:" (with or without a space), after "- ", or
    inside a flow collection after "{", "[" or ",". An apostrophe inside a
    word ("don't", "O'Brien") is text. `text[i:]` is the line after the quote
    and `colons` how many colons came before it outside quotes."""
    spaced = bool(out) and out[-1] in " \t"
    j = len(out)
    while j and out[j - 1] in " \t":
        j -= 1
    if not j:
        return True
    last = out[j - 1]
    if last in "[,":
        return True
    k = j - 1  # the character before `last`, past any spaces
    while k and out[k - 1] in " \t":
        k -= 1
    prev = out[k - 1] if k else ""
    if last == "{":  # a flow mapping starts a scalar, "x{'y" is text
        return not prev or prev in ":[,{-"
    if last == "?":  # an explicit key, only at the start of an entry
        return spaced and (not prev or (prev == "-" and k == 1))
    if last == ":":
        if spaced:
            return True
        if prev in "\"'":  # JSON's {"k":"v"}: a quoted key, then its value
            return True
        # "key:'v # w'" (the key's own colon, never "a:'b" in plain text);
        # a single quote must close later, so "key:'tis" stays text.
        if colons != 1:
            return False
        return ch == '"' or any(
            text[n] == "'" and (n + 1 == len(text) or text[n + 1] in " \t")
            for n in range(i, len(text)))
    return spaced and last == "-" and j == 1


def _strip_comment(text):
    # A '#' starts a comment only after whitespace (or at the line's start),
    # and a quote only opens a quoted scalar at a scalar's start: the
    # apostrophe in "don't" must not swallow the comment after it, and
    # "issue#1" is text, not a comment.
    out, quote = [], None
    colons = 0
    i = 0
    while i < len(text):
        ch = text[i]
        i += 1
        if quote:
            out.append(ch)
            if quote == '"' and ch == "\\" and i < len(text):
                out.append(text[i])
                i += 1
            elif ch == quote:
                if quote == "'" and text[i:i + 1] == "'":
                    out.append("'")  # '' is an escaped apostrophe
                    i += 1
                else:
                    quote = None
        elif ch in "\"'" and _opens_quote(out, ch, text, i, colons):
            quote = ch
            out.append(ch)
        elif ch == "#" and (not out or out[-1] in " \t"):
            break
        elif ch == ":":
            colons += 1
            out.append(ch)
        else:
            out.append(ch)
    return "".join(out).rstrip()


def _split_key(body, lineno):
    """A mapping line's key and the rest after its colon. A quoted key is
    the name it quotes (`"entries":` and `'entries':` are `entries`, as
    in JSON), so the closing quote is found first and the colon after
    it is the separator -- a colon inside the quotes is part of the name
    being quoted, never the separator."""
    if body[:1] in ("'", '"'):
        quote, i = body[0], 1
        while i < len(body):
            ch = body[i]
            if quote == '"' and ch == "\\":
                i += 2
                continue
            if ch == quote:
                if quote == "'" and body[i + 1:i + 2] == "'":
                    i += 2  # '' inside is one escaped apostrophe
                    continue
                rest = body[i + 1:].lstrip(" \t")
                if not rest.startswith(":"):
                    raise ConfigError(
                        [f"line {lineno}: expected 'key: value', got: {body!r}"])
                try:
                    return _scalar(body[:i + 1]), rest[1:].strip()
                except ConfigError as err:
                    raise ConfigError(
                        [f"line {lineno}: {err.issues[0]}"]) from None
            i += 1
        raise ConfigError([f"line {lineno}: unterminated quoted key: {body!r}"])
    if ":" not in body:
        raise ConfigError(
            [f"line {lineno}: expected 'key: value', got: {body!r}"])
    key, _, rest = body.partition(":")
    return key.strip(), rest.strip()


def _read_yaml(text):
    """The subset of YAML this tool accepts: mappings, lists, scalars.

    Enough for a Drips config, nothing more. Anything else is a clear
    parse error with a line number, not a silent wrong answer.
    """
    doc, current = {}, None
    list_key, list_indent = None, None
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = _strip_comment(raw)
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        body = line.strip()
        if body.startswith("- "):
            if current is None:
                raise ConfigError([f"line {lineno}: list item before any key"])
            if indent == 0:
                raise ConfigError([f"line {lineno}: list item at top level"])
            if list_indent is None:
                list_indent = indent
            elif indent != list_indent:
                # A block sequence's items share one indent: an item at a
                # second indent folds into the previous item (or fails to
                # parse) in real YAML, never another entry to flatten
                # into this list.
                raise ConfigError(
                    [f"line {lineno}: list items under '{list_key}' must "
                     f"share one indent (the first is at {list_indent})"])
            current.append(_value(body[2:]))
            continue
        key, rest = _split_key(body, lineno)
        if indent == 0:
            if key in doc:
                raise ConfigError([f"line {lineno}: '{key}' given twice"])
            if rest:
                doc[key] = (_text(rest) if key in _TEXT_KEYS
                            else _value(rest))
                current, list_key, list_indent = None, None, None
            else:
                doc[key] = []
                current, list_key, list_indent = doc[key], key, None
        elif list_key is not None and current is not None:
            raise ConfigError(
                [f"line {lineno}: unexpected nested key under '{list_key}'"])
        else:
            raise ConfigError([f"line {lineno}: key '{key}' must be at column 0"])
    return doc


def read(path):
    """Read a config file. JSON first, then the YAML subset."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except OSError as err:
        raise ConfigError([f"cannot read {path}: {err.strerror or err}"]) from err
    except UnicodeDecodeError as err:
        raise ConfigError([f"cannot read {path}: not valid UTF-8 text"]) from err
    return read_text(text, path)


def read_text(text, source="<config>"):
    """Parse JSON config text, or fall back to the YAML subset."""
    # A UTF-8 BOM is how some editors save the file, not part of its first
    # key: left on, JSON will not parse and YAML names the key "\ufeffentries".
    text = text.removeprefix("\ufeff")

    def no_repeats(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ConfigError([f"{source}: '{key}' given twice"])
            out[key] = value
        return out

    try:
        doc = json.loads(text, object_pairs_hook=no_repeats)
    except RecursionError:
        raise ConfigError([f"{source}: JSON is nested too deeply"]) from None
    except ValueError:
        try:
            return _read_yaml(text)
        except ConfigError:
            raise
    if not isinstance(doc, dict):
        raise ConfigError([f"{source}: top level must be a mapping, "
                           f"got {type(doc).__name__}"])
    return doc


def _check_entries(entries):
    if not isinstance(entries, list) or not entries:
        return ["entries: must be a non-empty list"]
    issues = []
    if len(entries) > MAX_ENTRIES:
        issues.append(f"entries: {len(entries)} listed, max is {MAX_ENTRIES}")
    seen = set()
    for i, item in enumerate(entries, start=1):
        label = item if isinstance(item, str) else ""
        if not label:
            issues.append(f"entries[{i}]: must be a slug or address, got {item!r}")
        elif label.lower() in seen:
            issues.append(f"entries[{i}]: duplicate entry {label!r}")
        elif label.lower() == "0x" + "0" * 40:
            issues.append(f"entries[{i}]: the zero address cannot receive a split")
        elif not (_SLUG.match(label) or _ADDR.match(label)):
            issues.append(
                f"entries[{i}]: {label!r} is not a repo slug (owner/name) "
                f"or a 0x address")
        seen.add(label.lower())
    return issues


def _check_weights(weights, count):
    if not isinstance(weights, list):
        return ["weights: must be a list of percent-point integers"]
    issues = []
    if len(weights) != count:
        issues.append(f"weights: {len(weights)} given, entries has {count}")
        return issues
    cleaned = []
    for i, item in enumerate(weights, start=1):
        if isinstance(item, bool) or not isinstance(item, int):
            issues.append(f"weights[{i}]: must be a whole number of percent "
                          f"points, got {item!r}")
            return issues
        if item < 0:
            issues.append(f"weights[{i}]: must be 0 or more percent points, "
                          f"got {item}")
            return issues
        cleaned.append(item)
    total = sum(cleaned)
    if total != TOTAL_WEIGHT:
        issues.append(f"weights: sum is {total}, must be {TOTAL_WEIGHT} "
                      f"percent points")
    return issues


def validate(doc, source="<config>"):
    """Validate a config document. Returns it normalised, or raises.

    Normalised: recipient (str, optional), entries (list of str),
    weights (list of int), note (str, optional).
    """
    if not isinstance(doc, dict):
        raise ConfigError([f"{source}: top level must be a mapping"])
    issues = []
    entries = doc.get("entries")
    issues.extend(_check_entries(entries))
    count = len(entries) if isinstance(entries, list) else 0
    issues.extend(_check_weights(doc.get("weights"), count))
    for key in doc:
        if key not in ("recipient", "entries", "weights", "note"):
            issues.append(f"{key}: unknown key (allowed: recipient, entries, "
                          f"weights, note)")
    for key in ("recipient", "note"):
        if key in doc and not isinstance(doc[key], str):
            issues.append(f"{key}: must be text, got "
                          f"{doc[key]!r} (put the value in quotes)")
    if issues:
        raise ConfigError([f"{source}: {issue}" for issue in issues])
    return {
        "recipient": doc.get("recipient", ""),
        "entries": list(entries),
        "weights": list(doc.get("weights")),
        "note": doc.get("note", ""),
    }


def emit(config, source="<config>"):
    """The ordered call plan a signer would run, as plain dicts.

    Byte-deterministic: keys sorted, no timestamps, no randomness, no
    ids beyond config content. Steps are the protocol shape only; no
    SDK call names, addresses beyond the config, or amounts are guessed.
    """
    entries = [{"index": i, "to": slug_or_addr, "weight": weight}
               for i, (slug_or_addr, weight)
               in enumerate(zip(config["entries"], config["weights"]), start=1)]
    return {
        "config": source,
        "dry_run": True,
        "note": config["note"],
        "recipient": config["recipient"],
        "steps": [
            {"action": "create_drip_list", "order": 1},
            {"action": "set_splits",
             "order": 2,
             "recipients": entries,
             "total_weight_points": TOTAL_WEIGHT},
            {"action": "fund", "order": 3, "currency": "from signer wallet"},
        ],
    }


def plan(path, source=None):
    """Read and validate a config file, then emit its call plan."""
    doc = read(path)
    return emit(validate(doc, source or path), source or path)


def write_json(value):
    """Deterministic JSON: sorted keys, fixed separators, newline at end."""
    return json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"


def main(argv):
    """The CLI: `dripsplan validate <config>` | `dripsplan emit <config>`."""
    if len(argv) != 2 or argv[0] not in ("validate", "emit"):
        print("usage: dripsplan validate <config.yaml|json> | "
              "dripsplan emit <config.yaml|json>", file=sys.stderr)
        return 2
    verb, path = argv
    source = path
    try:
        validated = validate(read(path), source)
    except ConfigError as err:
        for issue in err.issues:
            print(f"error: {issue}", file=sys.stderr)
        return 1
    if verb == "validate":
        print(f"ok: {source}: {len(validated['entries'])} entries, "
              f"weights sum to {sum(validated['weights'])}")
        return 0
    print(f"call plan for {source} (dry run, nothing signed, nothing sent):")
    print(write_json(emit(validated, source)), end="")
    return 0
