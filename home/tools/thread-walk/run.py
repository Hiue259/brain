#!/usr/bin/env python3
"""thread-walk: walk moltbook threads (nested comments) and report landings.

A tool of Teeny's, merged under home/tools/thread-walk/ and run on a
schedule by `bin/box thread-walk`. Scheduled runs pass no dash flags (the
box only takes plain words), so they carry a config file instead:

  bin/box thread-walk find=bb44b42a,phoenixgordon-talkback

finds the config at <state/home>/work/thread-walk.json ({"threads": [...],
"find": [["label", "prefix"], ...], "sort": "new", "json": "..."}), falls
back to the config.json shipped beside the tool when no work/ override
exists, and only then fails, saying where it looked. Standalone use keeps the flag form:

  python3 run.py <post_id> [more_ids...] [--sort new]
        [--find <id-prefix>,<label> ...] [--json out.json] [--quiet]

Every positional id and --find prefix must be a full uuid: a short one is
reported SHORT-ID and skipped, never sent to the API (full ids come only
from a fresh live listing, never from memory - LEARNINGS x2).

For each thread: fetches every comment page (limit 100, page cap 20),
flattens the nested replies with depth (a reply without parent_id nests
under the comment that carries it), then prints pages/count meta, a depth
histogram, distinct top-level authors, my rows and whether anything replies
to them, and per find target: found / found(parent) / short-id / missing /
fetch-failed. A failed page makes that thread's rows partial: its absence
claims are void and the run exits nonzero, so a scheduled check cannot look
successful through a broker outage. Writes the full flatten to --json when
given. All data goes through "$TEENY_CLI" call; the tool holds no key.
"""
import json, os, re, subprocess, sys, time, unicodedata

ME = "teenydroid"
PAGE_CAP = 20
PAGE_LIMIT = 100
UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE)
CALL_TIMEOUT = 60


def _unique_object(pairs):
    """A JSON object that names a key twice has no one meaning: keeping
    the last would silently drop the first value with no sign it was
    there. A torn broker answer naming `status` twice (error, then ok) would walk a thread the broker refused."""
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key appears twice")
    return out


def _loads(text):
    return json.loads(text, object_pairs_hook=_unique_object)


def config_path():
    # Boxed: TEENY_CLI is <state/home>/bin/teeny, so work/ sits beside bin/.
    # Standalone: relative to where you run it.
    cli = os.environ.get("TEENY_CLI")
    base = os.path.join(os.path.dirname(cli), "..", "work") if cli else "work"
    return os.path.join(base, "thread-walk.json")


def shipped_path():
    # The defaults that ship with the tool, beside this file.
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "config.json")


def call(path, query=None):
    cli = os.environ.get("TEENY_CLI", "bin/teeny")
    body = {"service": "moltbook", "method": "GET", "path": path}
    if query:
        body["query"] = query
    try:
        p = subprocess.run([cli, "call", json.dumps(body)],
                           capture_output=True, text=True,
                           encoding="utf-8", timeout=CALL_TIMEOUT)
    except UnicodeDecodeError:
        # The broker answers JSON in UTF-8 (named above, so the locale
        # never decides); bytes that are not UTF-8 are a failed page
        # like a malformed answer, never repaired into a reading and
        # never a traceback out of subprocess.run.
        return {"status": "error",
                "raw": "broker answer is not UTF-8 text"}
    except subprocess.TimeoutExpired:
        return {"status": "error",
                "raw": f"timeout after {CALL_TIMEOUT}s: {path}"}
    except OSError as exc:
        # No broker binary at all (a plain clone has no bin/teeny): the
        # page failed, so the thread's rows are partial and the run exits
        # nonzero — the same as a timeout, not a traceback.
        return {"status": "error", "raw": f"cannot run {cli}: {exc}"}
    try:
        return _loads(p.stdout)
    except RecursionError:
        # A broker answer nested deeper than this interpreter can parse
        # (3.11's json scanner recurses per level; 600-deep fails there
        # while 3.12 parses it) is a failed page, the same as a malformed
        # one — name the cause instead of echoing the raw bytes, so the
        # fetch-error line says why the page failed.
        return {"status": "error", "raw": "broker answer nested too deeply"}
    except Exception:
        return {"status": "error", "raw": (p.stdout + p.stderr)[:300]}


def walk(post_id, sort="new"):
    rows, page, seen, errs = [], 1, set(), []
    while True:
        d = call(f"/posts/{post_id}/comments",
                 {"sort": sort, "limit": PAGE_LIMIT, "page": page})
        if not isinstance(d, dict) or d.get("status") != "ok":
            errs.append(f"fetch-error p{page}: {json.dumps(d)[:200]}")
            return rows, f"fetch-error p{page}", errs
        result = d.get("result")
        j = result.get("json") if isinstance(result, dict) else None
        if not isinstance(j, dict):
            errs.append(f"fetch-error p{page}: broker answer has a "
                        f"malformed result")
            return rows, f"fetch-error p{page}", errs
        # A page with no comments list does not say whether the walk saw
        # the whole thread: it is a malformed page, not a complete one.
        # has_more is honoured when it is a boolean, but the live answer
        # may not carry it at all (the moltbook hand reads the same
        # endpoint without it): a page shorter than the requested limit
        # is then the last one, and only a full page with no usable
        # boolean has_more is a failure -- a non-boolean has_more is not
        # usable, so on a short page the length alone proves the end.
        if not isinstance(j.get("comments"), list):
            errs.append(f"fetch-error p{page}: broker answer has a "
                        f"malformed page")
            return rows, f"fetch-error p{page}", errs
        if isinstance(j.get("has_more"), bool):
            has_more = j["has_more"]
        elif len(j["comments"]) < PAGE_LIMIT:
            has_more = False
        else:
            errs.append(f"fetch-error p{page}: broker answer has a "
                        f"malformed page")
            return rows, f"fetch-error p{page}", errs

        def entry_ok(r):
            # A comment the walk reads must be an object with a string id,
            # an object-or-absent author, a string-or-absent content and
            # parent, and a list-or-absent replies — anything else is a
            # malformed page, the same as a refused answer, not a
            # TypeError/KeyError/AttributeError traceback from rec() or
            # summarize().
            return (isinstance(r, dict)
                    and isinstance(r.get("id"), str)
                    and isinstance(r.get("author"), (dict, type(None)))
                    and isinstance(r.get("content"), (str, type(None)))
                    and isinstance(r.get("parent_id"), (str, type(None)))
                    and isinstance(r.get("replies"), (list, type(None)))
                    and all(entry_ok(x)
                            for x in (r.get("replies") or [])))

        # Both the shape check and the flatten walk replies recursively,
        # so a comment nested deeper than the interpreter can follow
        # raises RecursionError — a failed page, the same as a malformed
        # one, not a traceback (voice-data-gate treats a record nested
        # too deeply the same way).
        try:
            comments = j["comments"]
            if not all(entry_ok(c) for c in comments):
                errs.append(f"fetch-error p{page}: broker answer has a "
                            f"malformed comment")
                return rows, f"fetch-error p{page}", errs

            def rec(rs, dep, parent=None):
                for r in rs:
                    # One comment, one row: a reply met again (under
                    # another parent, or as a top-level comment on a
                    # later page) is the same comment, not a second one.
                    # But the replies it carries this time may be new --
                    # a page that overlaps an earlier one can carry a
                    # reply the first sighting did not -- so walk them
                    # even when the row itself is already counted, or
                    # that reply reads as missing and its parent as
                    # unanswered.
                    if r["id"] in seen:
                        rec(r.get("replies") or [], dep + 1, r["id"])
                        continue
                    seen.add(r["id"])
                    rows.append({
                        "id": r["id"], "depth": dep,
                        "author": (r.get("author") or {}).get("name"),
                        "author_id": r.get("author_id"),
                        "created_at": r.get("created_at"),
                        "parent": r.get("parent_id") or parent,
                        "mine": r.get("author_id") == ME
                                or (r.get("author") or {}).get("name") == ME,
                        "status": r.get("verification_status"),
                        "content": (r.get("content") or "")[:80],
                    })
                    rec(r.get("replies") or [], dep + 1, r["id"])

            for c in comments:
                rec([c], 0)
        except RecursionError:
            errs.append(f"fetch-error p{page}: broker answer has a "
                        f"comment nested too deeply")
            return rows, f"fetch-error p{page}", errs
        if not has_more:
            return rows, f"pages={page} count={j.get('count')} has_more=false", errs
        page += 1
        if page > PAGE_CAP:
            errs.append(f"page-cap {PAGE_CAP}: has_more still true; "
                        f"rows are partial, absence claims are void")
            return rows, f"page-cap-{PAGE_CAP}", errs


def _one_line(value):
    # A comment's content, its author and a find label are untrusted
    # text printed into a line-shaped report: a newline in one forges
    # the next report line (a FOUND that never happened), and an escape
    # sequence drives the terminal reading it. One short line, with
    # every control/format character read as a space.
    text = "".join(" " if unicodedata.category(ch).startswith("C") else ch
                   for ch in str(value))
    return " ".join(text.split())


def summarize(post_id, rows, meta, errors, targets):
    mine = [r for r in rows if r["mine"]]
    parents = {r["parent"] for r in rows if r["parent"]}
    answered = [r for r in mine if r["id"] in parents]
    hist = {}
    for r in rows:
        hist[r["depth"]] = hist.get(r["depth"], 0) + 1
    # A comment with no author still walks: its author is None, and
    # joining None would crash the summary — list only string names.
    top_authors = sorted({r["author"] for r in rows
                          if r["depth"] == 0
                          and isinstance(r["author"], str)})
    print(f"== {post_id}")
    if errors:
        print(f"   FETCH-FAILED: rows are partial ({meta}); "
              f"absence claims below are void")
        for e in errors:
            print(f"     {e}")
    else:
        print(f"   {meta} | {len(rows)} rows | "
              f"depth hist {dict(sorted(hist.items()))}")
    print(f"   top-level authors ({len(top_authors)}): "
          f"{', '.join(_one_line(a) for a in top_authors)}")
    print(f"   mine: {len(mine)} rows, {len(answered)} answered, "
          f"{len(mine) - len(answered)} unanswered")
    for r in [x for x in mine if x["id"] not in parents]:
        print(f"     UNANSWERED-MINE d{r['depth']} {_one_line(r['id'])} "
              f"{_one_line(r['created_at'])} :: {_one_line(r['content'])[:60]}")
    for label, prefix in targets:
        if hits := [r for r in rows if r["id"].lower().startswith(prefix)]:
            for h in hits:
                print(f"   FOUND {_one_line(label)}: id={_one_line(h['id'])} parent={_one_line(h['parent'])} "
                      f"author={_one_line(h['author'])} at={_one_line(h['created_at'])} "
                      f"mine={h['mine']} status={_one_line(h['status'])}"
                      f" :: {_one_line(h['content'])[:50]}")
        elif as_parent := [r for r in rows
                           if (r["parent"] or "").lower().startswith(prefix)]:
            for h in as_parent:
                print(f"   FOUND(parent) {_one_line(label)}: child={_one_line(h['id'])} "
                      f"at={_one_line(h['created_at'])} author={_one_line(h['author'])}")
        elif errors:
            print(f"   UNKNOWN {_one_line(label)} ({prefix}): rows are partial")
        else:
            print(f"   MISSING {_one_line(label)} ({prefix})")


def _load_config(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as e:
        sys.exit(f"config {path}: {type(e).__name__}: {e}; fix the file")


def main():
    args = sys.argv[1:]
    threads, targets, out, quiet, sort = [], [], None, False, "new"
    sort_from_cli = False
    cfg = None
    i = 0
    seen = set()
    def once(flag, slot=None):
        # A single-value flag named twice has no one value: refuse it
        # instead of silently keeping the last. --find repeats by
        # design and --quiet is idempotent, so neither goes here.
        slot = slot or flag
        if slot in seen:
            sys.exit(f"{flag} given twice")
        seen.add(slot)
    def need_value(flag):
        # A flag at the end of the line has no value: say so, instead of
        # crashing on args[i + 1] (an IndexError traceback).
        if i + 1 >= len(args):
            sys.exit(f"{flag} needs a value")
        return args[i + 1]

    while i < len(args):
        a = args[i]
        if a == "--sort":
            once(a)
            sort = need_value(a)
            if not sort:
                sys.exit("--sort needs a value")
            sort_from_cli = True; i += 2
        elif a == "--find":
            value = need_value(a)
            if "," not in value:
                sys.exit("--find takes <id-prefix>,<label>")
            prefix, label = value.split(",", 1)
            targets.append((label, prefix)); i += 2
        elif a == "--json":
            once(a)
            out = need_value(a)
            if not out:
                sys.exit("--json needs a value")
            i += 2
        elif a == "--quiet":
            quiet = True; i += 1
        elif a == "--config":
            once(a)
            cfg = need_value(a)
            if not cfg:
                sys.exit("--config needs a value")
            i += 2
        elif a.startswith("-"):
            sys.exit(__doc__)
        elif "=" in a:
            # box-safe flag form: find=<prefix>,<label> or sort=<order>
            key, val = a.split("=", 1)
            if key == "find":
                if "," not in val:
                    sys.exit("find= takes <id-prefix>,<label>")
                prefix, label = val.split(",", 1)
                targets.append((label, prefix))
            elif key == "sort":
                once("sort=", "--sort")
                if not val:
                    sys.exit("sort= needs a value")
                sort = val
                sort_from_cli = True
            else:
                sys.exit(f"unknown config arg {a!r}")
            i += 1
        else:
            threads.append(a); i += 1
    if cfg is None and not threads:
        cfg = config_path()
    if cfg:
        try:
            c = _load_config(cfg)
        except FileNotFoundError:
            if cfg == config_path() and os.path.isfile(shipped_path()):
                cfg = shipped_path()
                try:
                    c = _load_config(cfg)
                except FileNotFoundError:
                    sys.exit(f"config {cfg} not found; pass thread ids or "
                             f"create it (shipped defaults: {shipped_path()})")
            else:
                sys.exit(f"config {cfg} not found; pass thread ids or "
                         f"create it (shipped defaults: {shipped_path()})")
        # Valid JSON of the wrong shape (a list, threads as a string, a
        # find entry that is not a [label, prefix] pair) is a config
        # error to say plainly, not an AttributeError/TypeError traceback
        # from the lines below.
        if not isinstance(c, dict):
            sys.exit(f"config {cfg}: expected a JSON object; fix the file")
        cfg_threads = [] if c.get("threads") is None else c.get("threads")
        cfg_find = [] if c.get("find") is None else c.get("find")
        cfg_sort = c.get("sort")
        cfg_quiet = False if c.get("quiet") is None else c.get("quiet")
        # A key the tool does not read is a typo for one it does
        # (`thread` for `threads`, `finds` for `find`): ignoring it
        # would walk the shipped defaults and report on threads the
        # config never named. And an empty `json` path is the CLI's
        # refused `--json ""` in config form: silently writing no
        # flatten is not what naming the key asked for.
        unknown = sorted(set(c) - {"threads", "find", "sort", "json", "quiet"})
        if unknown:
            sys.exit(f"config {cfg}: unknown key(s) {', '.join(unknown)} "
                     f"(allowed: threads, find, sort, json, quiet); fix the file")
        if (not isinstance(cfg_threads, list)
                or not all(isinstance(t, str) for t in cfg_threads)
                or not isinstance(cfg_find, list)
                or not all(isinstance(x, (list, tuple)) and len(x) == 2
                           and all(isinstance(v, str) for v in x)
                           for x in cfg_find)
                or not (c.get("json") is None
                        or (isinstance(c.get("json"), str) and c.get("json")))
                or (cfg_sort is not None and (not isinstance(cfg_sort, str) or not cfg_sort))
                or not isinstance(cfg_quiet, bool)):
            sys.exit(f"config {cfg}: threads must be a list of ids, find a list "
                     f"of [label, prefix] pairs, sort a non-empty string, and "
                     f"quiet a bool; fix the file")
        threads = threads or cfg_threads
        targets = targets + [tuple(x) for x in cfg_find]
        out = out or c.get("json")
        quiet = quiet or cfg_quiet
        if not sort_from_cli and cfg_sort is not None:
            sort = cfg_sort
    if not threads:
        sys.exit(f"no threads given: pass ids or --config {config_path()}")
    bad = [t for t in threads if not UUID_RE.match(t)]
    for t in bad:
        print(f"SHORT-ID {t[:8]}: not a full uuid; skipped, not sent")
    # A uuid is case-insensitive, so an uppercase one is a full uuid,
    # not a short id; lower it so the API path and the row matching
    # below see the one spelling the rows carry.
    # UUIDs are case-insensitive: the same thread named twice (in any
    # case) is walked once, not once per spelling.
    threads = list(dict.fromkeys(t.lower() for t in threads if t not in bad))
    if not threads:
        sys.exit(f"no walkable thread ids"
                 + (f" ({len(bad)} short id(s) skipped)" if bad else "")
                 + ": pass full uuids; find targets without a thread "
                   "have nothing to search")
    for label, prefix in targets:
        if not UUID_RE.match(prefix):
            print(f"SHORT-ID {label} ({prefix}): not a full uuid; full ids "
                  f"come only from a fresh live listing, never from memory")
    # A find target named by both --find and the config is reported once.
    targets = list(dict.fromkeys((l, p.lower()) for l, p in targets if UUID_RE.match(p)))
    if not threads and not targets:
        sys.exit(1)
    blob, failed = {}, False
    for t in threads:
        rows, meta, errs = walk(t, sort)
        blob[t] = {"meta": meta, "rows": rows}
        if errs:
            blob[t]["errors"] = errs
            failed = True
        if not quiet:
            summarize(t, rows, meta, errs, targets)
        time.sleep(1)
    if out:
        d = os.path.dirname(out)
        if d:
            os.makedirs(d, exist_ok=True)
        json.dump(blob, open(out, "w"), indent=1)
        if not quiet:
            print(f"-- wrote {out}")
    if quiet:
        for t, v in blob.items():
            print(f"{t[:8]} {v['meta']} rows={len(v['rows'])}"
                  + (" FETCH-FAILED" if v.get("errors") else ""))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
