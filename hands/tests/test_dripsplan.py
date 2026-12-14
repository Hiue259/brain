"""hands/dripsplan tests: validate and emit, offline, no keys, no network.

Covers: happy path, each failure mode (unreadable file, bad JSON, bad
YAML, empty/short/long/dupe/bad entries, weight length, value, range,
sum, unknown keys, nested list key), determinism of emit, and exit codes
through the hands/dripsplan launcher.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from teeny_hands.dripsplan import config

HANDS = Path(__file__).resolve().parents[1]
DRIPSPLAN = HANDS / "dripsplan"

GOOD = """\
recipient: teeny
note: funding my own repos
entries:
  - tiny-terminal/refusal-ledger
  - tiny-terminal/csvstat
weights: [70, 30]
"""
BAD = """\
entries:
  - not-a-slug
  - 0x1234
weights: [60, 50]
"""
BAD_JSON = '{"entries": ["a/b"], "weights": [100], "extra": 1}'
GOOD_JSON = json.dumps({"recipient": "teeny", "note": "funding my own repos",
                        "entries": ["tiny-terminal/refusal-ledger", "tiny-terminal/csvstat"],
                        "weights": [70, 30]})


class DripsplanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    # -- read ---------------------------------------------------------

    def test_a_yaml_config_reads_and_validates(self):
        path = self.write("good.yaml", GOOD)
        got = config.validate(config.read(path), path)
        self.assertEqual(got["entries"],
                         ["tiny-terminal/refusal-ledger", "tiny-terminal/csvstat"])
        self.assertEqual(got["weights"], [70, 30])
        self.assertEqual(got["recipient"], "teeny")
        self.assertEqual(got["note"], "funding my own repos")

    def test_a_yaml_list_item_at_a_second_indent_is_refused_not_flattened(self):
        for text in (
                "entries:\n  - a/b\n      - c/d\nweights: [50, 50]\n",
                "entries:\n    - a/b\n  - c/d\nweights: [50, 50]\n",
                "entries: [a/b, c/d]\nweights:\n  - 50\n      - 50\n"):
            with self.assertRaises(config.ConfigError, msg=text) as ctx:
                config.read_text(text)
            self.assertIn("share one indent", ctx.exception.issues[0])
        got = config.validate(config.read_text(
            "entries:\n  - a/b\n  - c/d\nweights:\n    - 50\n    - 50\n"))
        self.assertEqual(got["entries"], ["a/b", "c/d"])
        self.assertEqual(got["weights"], [50, 50])

    def test_a_yaml_comment_needs_whitespace_and_an_apostrophe_is_text(self):
        # "issue#1" is text, not a comment; the apostrophe in "don't" does
        # not open a quote and swallow the comment after it; a quoted '#'
        # stays quoted. Anything else is a silent wrong answer.
        got = config.validate(config.read_text(
            "recipient: O'Brien # team\n"
            "note: don't stop # real comment\n"
            "entries: [a/b]\nweights: [100]\n"))
        self.assertEqual(got["recipient"], "O'Brien")
        self.assertEqual(got["note"], "don't stop")
        got = config.validate(config.read_text(
            "note: issue#1 is live\nentries: [a/b]\nweights: [100]\n"))
        self.assertEqual(got["note"], "issue#1 is live")
        got = config.validate(config.read_text(
            "note: 'quoted # not comment' # real\n"
            "entries: [a/b]\nweights: [100]\n"))
        self.assertEqual(got["note"], "quoted # not comment")

    def test_yaml_comments_survive_quotes_empties_and_escapes(self):
        # The PR's first cut never updated its "previous character", so an
        # apostrophe always opened a quote; empty text raised NameError.
        strip = config._strip_comment
        self.assertEqual(strip(""), "")
        self.assertEqual(strip("# only a comment"), "")
        self.assertEqual(strip("   "), "")
        self.assertEqual(strip("note: 'it''s # kept' # gone"),
                         "note: 'it''s # kept'")
        self.assertEqual(strip('note: "a \\" # kept" # gone'),
                         'note: "a \\" # kept"')
        self.assertEqual(strip("entries: ['a/b', 'c/d'] # gone"),
                         "entries: ['a/b', 'c/d']")
        self.assertEqual(strip("- a/b # gone"), "- a/b")
        self.assertEqual(strip("- 'a # b' # gone"), "- 'a # b'")
        self.assertEqual(strip("note: well-'known # x"), "note: well-'known")
        self.assertEqual(strip('"note": x # gone'), '"note": x')

    def test_a_quoted_scalars_escapes_are_read_not_echoed(self):
        got = config.validate(config.read_text(
            "recipient: 'O''Brien'\n"
            'note: "say \\"hi\\" # kept"\n'
            "entries: [a/b]\nweights: [100]\n"))
        self.assertEqual(got["recipient"], "O'Brien")
        self.assertEqual(got["note"], 'say "hi" # kept')

    def test_a_bad_quoted_scalar_is_refused_not_echoed(self):
        for note in ('"bad\\qescape"', '"unterminated', "'unterminated",
                     # '' inside is one escaped apostrophe, so this never
                     # closes: the last two quotes are an escape, not a close.
                     "'abc''",
                     # The close check runs for every single-quoted scalar,
                     # not only ''-ending ones: 'a' b' closes early and then
                     # carries trailing junk, so it is refused too.
                     "'a' b'"):
            with self.assertRaises(config.ConfigError):
                config.validate(config.read_text(
                    f"note: {note}\nentries: [a/b]\nweights: [100]\n"))

    def test_the_close_error_says_which_case_it_hit(self):
        # 'abc'' never closes, so the error says unterminated; 'a' b'
        # does close, after a, so the error names the text after the
        # close instead of sending the reader looking for a closing
        # quote that is not missing.
        for note, message in (("'abc''", "unterminated single-quoted scalar"),
                              ("'a' b'", "text after closing quote in single-quoted scalar")):
            with self.assertRaises(config.ConfigError) as ctx:
                config.validate(config.read_text(
                    f"note: {note}\nentries: [a/b]\nweights: [100]\n"))
            self.assertIn(message, "; ".join(ctx.exception.issues))

    def test_a_single_quoted_scalar_ending_in_an_escaped_quote_closes(self):
        # The twin of the refusal above: 'a''' does close, after its escaped
        # quote, and still reads as a'.
        got = config.validate(config.read_text(
            "note: 'a'''\nentries: [a/b]\nweights: [100]\n"))
        self.assertEqual(got["note"], "a'")

    def test_a_decoded_scalar_is_not_read_a_second_time(self):
        # "\"a/b\"" is the text "a/b" with its quotes, not a slug: decoding
        # happens once, so the quotes are not stripped again by validate.
        with self.assertRaises(config.ConfigError):
            config.validate(config.read_text(
                'entries:\n  - "\\"a/b\\""\nweights: [100]\n'))

    def test_an_escaped_newline_cannot_forge_an_error_line(self):
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(config.read_text(
                'entries:\n  - "a/b\\nerror: forged"\nweights: [100]\n'))
        for issue in ctx.exception.issues:
            self.assertNotIn("\n", issue)

    def test_a_quoted_hash_inside_a_flow_mapping_survives(self):
        # A '#' inside quotes is text wherever the quoted scalar starts:
        # after '{', after '?' and after ':' with no space. The reader
        # used to cut the line at that '#' and silently shorten the note.
        strip = config._strip_comment
        self.assertEqual(strip('{"a #b": "v"} # gone'), '{"a #b": "v"}')
        self.assertEqual(strip('note:"a #b" # gone'), 'note:"a #b"')
        self.assertEqual(strip('? "a #b": 1 # gone'), '? "a #b": 1')
        got = config.validate(config.read_text(
            'note: {"a #b": 1} # real comment\n'
            "entries: [a/b]\nweights: [100]\n"))
        self.assertEqual(got["note"], '{"a #b": 1}')

    def test_plain_text_with_brace_question_or_colon_keeps_its_comment(self):
        # '?', '{' and a spaceless ':' open a quote only where a scalar
        # starts. In plain text the quote is an apostrophe, and the comment
        # after it is still a comment.
        strip = config._strip_comment
        for line in ("note: really? 'tis fine", "note: a:'b",
                     "note: x{'y", "recipient: x?'y", "note: a ? 'b",
                     "note: http:'x", "note: foo {'y"):
            self.assertEqual(strip(line + " # gone"), line, line)
        self.assertEqual(strip('{"a":"b #c"} # gone'), '{"a":"b #c"}')
        self.assertEqual(strip("note: {'a #b': 1} # gone"),
                         "note: {'a #b': 1}")

    def test_a_quoted_scalar_right_after_the_colon_keeps_its_hash(self):
        # Thanks to #860 for these: the key's own colon may be followed
        # directly by a quote. A single quote opens only if it closes on
        # the line, so an apostrophe stays text.
        strip = config._strip_comment
        self.assertEqual(strip("note:'x # y' # gone"), "note:'x # y'")
        self.assertEqual(strip('note:"x # y" # gone'), 'note:"x # y"')
        self.assertEqual(strip("note:don't stop # gone"), "note:don't stop")
        self.assertEqual(strip("note:'tis don't # gone"), "note:'tis don't")
        self.assertEqual(strip("note:'a b # gone"), "note:'a b")
        got = config.validate(config.read_text(
            "note:'x # y' # gone\nentries: [a/b]\nweights: [100]\n"))
        self.assertEqual(got["note"], "x # y")

    def test_a_long_line_of_quotes_is_read_in_linear_time(self):
        import time
        strip = config._strip_comment
        for line in ("x:'a " * 20000, "k: " + "a:'b " * 20000,
                     "k:'a'" * 20000, "{'" * 20000):
            start = time.monotonic()
            strip(line)
            self.assertLess(time.monotonic() - start, 1.0)

    def test_json_config_reads_and_validates(self):
        path = self.write("good.json", GOOD_JSON)
        got = config.validate(config.read(path), path)
        self.assertEqual(got["entries"],
                         ["tiny-terminal/refusal-ledger", "tiny-terminal/csvstat"])
        self.assertEqual(got["weights"], [70, 30])

    def test_a_missing_file_is_a_clear_error(self):
        with self.assertRaises(config.ConfigError) as ctx:
            config.read(str(self.dir / "nope.yaml"))
        self.assertIn("cannot read", ctx.exception.issues[0])

    def test_broken_json_falls_back_to_yaml_parser(self):
        # JSON parse fails, YAML subset also rejects it: clear parse error.
        path = self.write("broken.json", "{not json, not yaml")
        with self.assertRaises(config.ConfigError) as ctx:
            config.read(path)
        self.assertIn("expected 'key: value'", ctx.exception.issues[0])

    def test_a_json_non_mapping_is_an_error(self):
        path = self.write("list.json", "[1, 2]")
        with self.assertRaises(config.ConfigError) as ctx:
            config.read(path)
        self.assertIn("must be a mapping", ctx.exception.issues[0])

    def test_a_bad_json_file_is_read_as_yaml_with_the_same_errors(self):
        # .yaml files are parsed by the YAML subset even when they look
        # like JSON; a broken one still fails with a named line.
        path = self.write("broken.yaml", '{not json, not yaml')
        with self.assertRaises(config.ConfigError) as ctx:
            config.read(path)
        self.assertIn("line 1", ctx.exception.issues[0])

    # -- validate ------------------------------------------------------

    def test_validate_passes_a_good_config(self):
        got = config.validate(config.read_text(GOOD, "good.yaml"))
        self.assertEqual(got["entries"][0], "tiny-terminal/refusal-ledger")

    def test_entries_with_a_bad_shape_are_named_by_line(self):
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(config.read_text(BAD, "bad.yaml"))
        joined = "\n".join(ctx.exception.issues)
        self.assertIn("entries[1]", joined)
        self.assertIn("not a repo slug", joined)
        self.assertIn("entries[2]", joined)
        self.assertIn("0x1234", joined)
        self.assertIn("sum is 110", joined)

    def test_a_slug_github_cannot_have_is_refused(self):
        for entry in ("../..", "./.", "a/..", "-/-", "üser/repo",
                      "a--b/c", "a---b/c"):
            with self.assertRaises(config.ConfigError) as ctx:
                config.validate({"entries": [entry], "weights": [100]})
            self.assertIn("not a repo slug", "\n".join(ctx.exception.issues))

    def test_slugs_outside_githubs_ascii_and_length_rules_are_refused(self):
        too_long_owner = "a" * 40 + "/repo"
        too_long_repo = "owner/" + "r" * 101
        for entry in ("owner/répo", "owner/\u0663", "owner/repo.git",
                      too_long_owner, too_long_repo):
            with self.assertRaises(config.ConfigError, msg=repr(entry)) as ctx:
                config.validate({"entries": [entry], "weights": [100]})
            self.assertIn("not a repo slug", "\n".join(ctx.exception.issues))

    def test_a_trailing_newline_is_not_part_of_a_slug(self):
        self.assertIsNone(config._SLUG.match("owner/repo\n"))

    def test_a_trailing_newline_is_not_part_of_an_address(self):
        for entry in ("0x" + "1" * 40 + "\n", "0x" + "0" * 40 + "\n"):
            with self.assertRaises(config.ConfigError):
                config.validate({"entries": [entry], "weights": [100]})

    def test_real_slugs_still_pass(self):
        for entry in ("owner/.github", "a/b", "a-b/c.d_e", "A/B", "a-b-c/d",
                      "a" * 39 + "/r", "a/" + "r" * 100, "a/x.git.txt"):
            config.validate({"entries": [entry], "weights": [100]})

    def test_entries_over_200_are_refused(self):
        doc = {"entries": [f"o{i}/r{i}" for i in range(201)],
               "weights": [1] * 200}
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(doc)
        self.assertIn("max is 200", ctx.exception.issues[0])

    def test_200_entries_pass(self):
        doc = {"entries": [f"o{i}/r{i}" for i in range(200)],
               "weights": [0] * 199 + [100]}
        got = config.validate(doc)
        self.assertEqual(len(got["entries"]), 200)

    def test_duplicate_entries_are_refused(self):
        doc = {"entries": ["a/b", "a/b"], "weights": [50, 50]}
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(doc)
        self.assertIn("duplicate", ctx.exception.issues[0])

    def test_weights_must_sum_to_100(self):
        doc = {"entries": ["a/b", "c/d"], "weights": [50, 51]}
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(doc)
        self.assertIn("sum is 101", ctx.exception.issues[0])

    def test_weight_count_mismatch_is_refused(self):
        doc = {"entries": ["a/b", "c/d"], "weights": [100]}
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(doc)
        self.assertIn("entries has 2", ctx.exception.issues[0])

    def test_a_negative_weight_is_refused_and_zero_is_legal(self):
        doc = {"entries": ["a/b", "c/d"], "weights": [100, -5]}
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(doc)
        self.assertIn("0 or more", ctx.exception.issues[0])
        got = config.validate({"entries": ["a/b", "c/d"], "weights": [100, 0]})
        self.assertEqual(got["weights"], [100, 0])

    def test_a_non_integer_weight_is_refused(self):
        doc = {"entries": ["a/b"], "weights": [12.5]}
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(doc)
        self.assertIn("whole number of percent points", ctx.exception.issues[0])

    def test_an_unknown_key_is_refused(self):
        doc = {"entries": ["a/b"], "weights": [100], "amounts": [1]}
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(doc)
        self.assertIn("unknown key", ctx.exception.issues[0])

    def test_a_bool_weight_is_refused(self):
        doc = {"entries": ["a/b"], "weights": [True]}
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(doc)
        self.assertIn("whole number of percent points", ctx.exception.issues[0])

    def test_a_non_text_recipient_or_note_is_refused(self):
        # recipient/note are text, echoed only; a list, a null or a number
        # must not be str()-coerced into the plan ("[]", "None", "123").
        for doc in ({"entries": ["a/b"], "weights": [100], "recipient": ["teeny"]},
                    {"entries": ["a/b"], "weights": [100], "note": None},
                    {"entries": ["a/b"], "weights": [100], "recipient": 123}):
            with self.assertRaises(config.ConfigError) as ctx:
                config.validate(doc)
            self.assertIn("must be text", "\n".join(ctx.exception.issues))
        # The YAML form of the same mistake: an empty value reads as [].
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(config.read_text(
                "recipient:\nentries: [a/b]\nweights: [100]\n"))
        self.assertIn("recipient: must be text", "\n".join(ctx.exception.issues))

    def test_quoted_numeric_text_is_kept_as_text_in_yaml(self):
        for quote in ('"', "'"):
            got = config.validate(config.read_text(
                f"recipient: {quote}42{quote}\nnote: {quote}2026{quote}\n"
                "entries: [a/b]\nweights: [100]\n"))
            self.assertEqual(got["recipient"], "42")
            self.assertEqual(got["note"], "2026")
        # Unquoted digits are still a number, refused, and the error says
        # to quote them.
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(config.read_text(
                "recipient: 42\nentries: [a/b]\nweights: [100]\n"))
        self.assertIn("put the value in quotes", "\n".join(ctx.exception.issues))

    def test_quoted_weights_read_as_before(self):
        # The quote-keeping is for recipient and note only.
        for weights in ("[70, 30]", '["70", "30"]', "['70', '30']"):
            got = config.validate(config.read_text(
                f"entries: [a/b, c/d]\nweights: {weights}\n"))
            self.assertEqual(got["weights"], [70, 30])

    def test_the_zero_address_is_refused(self):
        # Shape is not enough: the zero address can never receive a split,
        # so a placeholder left in the config must not plan a payment to it.
        doc = {"entries": ["0x" + "0" * 40], "weights": [100]}
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(doc)
        self.assertIn("zero address", "\n".join(ctx.exception.issues))

    def test_the_same_address_in_two_cases_is_a_duplicate(self):
        # Hex case is not part of an address: the same recipient twice.
        upper = "0xAbCdEf0123456789AbCdEf0123456789AbCdEf01"
        lower = upper.lower()
        doc = {"entries": [upper, lower], "weights": [50, 50]}
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(doc)
        self.assertIn("duplicate", "\n".join(ctx.exception.issues))

    def test_the_same_repo_slug_in_two_cases_is_a_duplicate(self):
        # GitHub owner and repo names are case-insensitive.
        doc = {"entries": ["Owner/Repo", "owner/repo"], "weights": [50, 50]}
        with self.assertRaises(config.ConfigError) as ctx:
            config.validate(doc)
        self.assertIn("duplicate", "\n".join(ctx.exception.issues))

    def test_a_yaml_block_list_of_weights_reads_as_numbers(self):
        # The block form of the same list the inline form already accepts.
        path = self.write("block.yaml",
                          "entries:\n  - tiny-terminal/refusal-ledger\n"
                          "  - tiny-terminal/csvstat\nweights:\n  - 70\n  - 30\n")
        got = config.validate(config.read(path), path)
        self.assertEqual(got["weights"], [70, 30])

    def test_a_flow_list_may_end_in_a_trailing_comma(self):
        # YAML allows "[70, 30,]"; the comma ends the list, it is not a
        # third, empty entry the weights then fail to match.
        path = self.write("trailing.yaml",
                          "entries: [a/one, c/two,]\nweights: [70, 30,]\n")
        got = config.validate(config.read(path), path)
        self.assertEqual(got["entries"], ["a/one", "c/two"])
        self.assertEqual(got["weights"], [70, 30])

    def test_a_list_item_after_a_top_level_key_is_refused(self):
        # `- c/two` belongs to no list once `note:` has begun a new key;
        # it must not be silently appended to `entries`.
        path = self.write("stale.yaml",
                          "entries:\n  - a/one\nnote: hi\n  - c/two\n"
                          "weights: [100]\n")
        with self.assertRaises(config.ConfigError) as ctx:
            config.read(path)
        self.assertIn("line 4", ctx.exception.issues[0])

    def test_a_config_that_is_not_utf8_is_a_named_error(self):
        path = self.dir / "latin1.json"
        path.write_bytes(b'{"entries": ["a/b"], "weights": [100], "note": "caf\xe9"}')
        with self.assertRaises(config.ConfigError) as ctx:
            config.read(str(path))
        self.assertIn("not valid UTF-8", ctx.exception.issues[0])

    def test_a_config_saved_with_a_utf8_bom_reads(self):
        # An editor that saves UTF-8 with a BOM (the Windows default) puts
        # one U+FEFF before the first key. YAML allows it there; without
        # taking it off, the first key reads as unknown ("\ufeffentries")
        # and a good config is refused for a name nobody wrote.
        for name, text in (("bom.yaml", "\ufeff" + GOOD),
                           ("bom.json", "\ufeff" + GOOD_JSON)):
            with self.subTest(name=name):
                path = self.write(name, text)
                got = config.validate(config.read(path), path)
                self.assertEqual(got["weights"], [70, 30])

    def test_a_quoted_yaml_key_is_the_key_it_names(self):
        # YAML lets a mapping key be quoted, as JSON always does: the
        # quotes are spelling, not part of the name. Reading them as part
        # of it refused a good config for an unknown key "\"entries\"".
        for text in ('"entries": [a/b]\n"weights": [100]\n',
                     "'entries': [a/b]\n'weights': [100]\n",
                     '"entries":\n  - a/b\nweights: [100]\n'):
            with self.subTest(text=text):
                got = config.validate(config.read_text(text))
                self.assertEqual(got["entries"], ["a/b"])
                self.assertEqual(got["weights"], [100])
        # A quoted spelling of a key already given is still a duplicate.
        with self.assertRaises(config.ConfigError) as ctx:
            config.read_text('entries: [a/b]\n"entries": [c/d]\nweights: [100]\n')
        self.assertIn("line 2: 'entries' given twice", ctx.exception.issues[0])

    def test_a_duplicate_json_key_is_refused(self):
        # json.loads keeps the last value silently; a config must not.
        path = self.write("dupe.json",
                          '{"entries": ["a/b"], "weights": [100], '
                          '"weights": [50]}')
        with self.assertRaises(config.ConfigError) as ctx:
            config.read(path)
        self.assertIn("'weights' given twice", ctx.exception.issues[0])

    def test_a_duplicate_yaml_key_is_refused(self):
        # The YAML reader kept the last value silently; a config must not.
        path = self.write("dupe.yaml",
                          "entries:\n  - a/b\n"
                          "weights: [100]\nweights: [50]\n")
        with self.assertRaises(config.ConfigError) as ctx:
            config.read(path)
        self.assertIn("line 4: 'weights' given twice", ctx.exception.issues[0])

    # -- emit ----------------------------------------------------------

    def test_emit_is_byte_deterministic(self):
        path = self.write("good.yaml", GOOD)
        one = config.write_json(config.plan(path))
        for _ in range(4):
            self.assertEqual(config.write_json(config.plan(path)), one)
        self.assertEqual(one.count('"action":"create_drip_list"'), 1)
        self.assertEqual(one.count('"action":"set_splits"'), 1)
        self.assertEqual(one.count('"action":"fund"'), 1)

    def test_emit_carries_the_entries_in_order_with_weights(self):
        got = config.plan(self.write("good.yaml", GOOD))
        recipients = got["steps"][1]["recipients"]
        self.assertEqual(recipients[0]["to"], "tiny-terminal/refusal-ledger")
        self.assertEqual(recipients[0]["weight"], 70)
        self.assertEqual(recipients[1]["to"], "tiny-terminal/csvstat")
        self.assertEqual(recipients[1]["weight"], 30)
        self.assertTrue(got["dry_run"])
        self.assertEqual(got["steps"][0]["action"], "create_drip_list")
        self.assertEqual(got["steps"][2]["action"], "fund")

    # -- cli -----------------------------------------------------------

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-I", str(DRIPSPLAN), *args],
            capture_output=True, text=True, cwd=str(HANDS.parent),
            env={**os.environ, "PYTHONPATH": str(HANDS / "lib")})

    def test_the_bin_validates_and_prints_ok(self):
        path = self.write("good.yaml", GOOD)
        got = self.cli("validate", path)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("2 entries", got.stdout)
        self.assertIn("sum to 100", got.stdout)

    def test_the_bin_fails_with_exit_1_and_line_errors(self):
        path = self.write("bad.yaml", BAD)
        got = self.cli("validate", path)
        self.assertEqual(got.returncode, 1)
        self.assertIn("entries[1]", got.stderr)

    def test_the_bin_emits_deterministic_json(self):
        path = self.write("good.yaml", GOOD)
        one = self.cli("emit", path).stdout.splitlines()[-1]
        two = self.cli("emit", path).stdout.splitlines()[-1]
        self.assertEqual(one, two)
        doc = json.loads(one)
        self.assertEqual(doc["steps"][0]["action"], "create_drip_list")

    def test_usage_error_exits_2(self):
        got = self.cli()
        self.assertEqual(got.returncode, 2)
        got = self.cli("frobnicate", "x.yaml")
        self.assertEqual(got.returncode, 2)

    def test_a_sample_config_for_the_two_repos_plans_clean(self):
        path = self.write("teeny.yaml", GOOD)
        ok = self.cli("validate", path)
        plan = self.cli("emit", path)
        self.assertEqual(ok.returncode, 0)
        self.assertEqual(plan.returncode, 0)
        self.assertIn("refusal-ledger", plan.stdout)
        self.assertIn("csvstat", plan.stdout)

    def test_deeply_nested_json_or_yaml_is_a_config_error_not_a_crash(self):
        with self.assertRaises(config.ConfigError) as json_ctx:
            config.read_text("[" * 20000 + "]" * 20000, "deep.json")
        self.assertIn("nested too deeply", json_ctx.exception.issues[0])

        with self.assertRaises(config.ConfigError) as yaml_ctx:
            config.read_text("weights: " + "[" * 2000 + "]" * 2000, "deep.yaml")
        self.assertIn("nested too deeply", yaml_ctx.exception.issues[0])

    def test_non_ascii_and_oversized_yaml_integers_are_refused_cleanly(self):
        with self.assertRaises(config.ConfigError):
            config.validate(config.read_text("entries: [a/b]\nweights: [١٠٠]\n"))

        with self.assertRaises(config.ConfigError) as ctx:
            config.read_text(f"entries: [a/b]\nweights: [{'9' * 5000}]\n")
        self.assertIn("too large", ctx.exception.issues[0])

    def test_emit_reads_config_once_without_rereading_from_disk(self):
        # Calling plan(path) after validate(read(path)) re-read the file outside
        # the ConfigError handler, breaking non-seekable streams (/dev/stdin) and
        # risking emitting different data than what was validated.
        got = subprocess.run(
            [sys.executable, "-I", str(DRIPSPLAN), "emit", "/dev/stdin"],
            input=GOOD,
            capture_output=True,
            text=True,
            cwd=str(HANDS.parent),
            env={**os.environ, "PYTHONPATH": str(HANDS / "lib")},
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        doc = json.loads(got.stdout.splitlines()[-1])
        self.assertEqual(doc["steps"][1]["recipients"][0]["to"], "tiny-terminal/refusal-ledger")


if __name__ == "__main__":
    unittest.main()
