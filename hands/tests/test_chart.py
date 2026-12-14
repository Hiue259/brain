"""hands/chart: candles from a fake public endpoint, a PNG out of the
standard library, and the numbers a post may quote."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

from teeny_hands import hand
from teeny_hands.chart import candles, render

T0 = 1789369200.0

CHART = Path(__file__).resolve().parents[1] / "chart"


class FakeChart:
    """The public candle endpoint, served from localhost."""

    def __init__(self) -> None:
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                outer.requests.append(self.path)
                if outer.redirect_to is not None and not self.path.startswith("/redirected/"):
                    self.send_response(302)
                    self.send_header("Location", outer.redirect_to)
                    self.end_headers()
                    return
                if "/ohlc" in self.path:
                    body = json.dumps(outer.rows).encode()
                    self.send_response(outer.status)
                    self.send_header("Content-Type", "application/json")
                    if outer.declared_length is not None:
                        self.send_header("Content-Length", str(outer.declared_length))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        self.rows: list = []
        self.status = 200
        self.declared_length: int | None = None
        self.redirect_to: str | None = None
        self.requests: list[str] = []
        outer = self
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def candles(self, count: int = 8) -> None:
        self.rows = [
            [
                int((T0 + index * 4 * 3600) * 1000),
                1.0 + index * 0.1,
                1.2 + index * 0.1,
                0.9 + index * 0.1,
                1.1 + index * 0.1,
            ]
            for index in range(count)
        ]


class ChartTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "secrets").mkdir()
        self._env = dict(os.environ)
        os.environ["TEENY_ROOT"] = str(self.root)
        os.environ["TEENY_NOW"] = str(T0)
        os.environ.pop("DRY_RUN", None)
        self.fake = FakeChart()
        self.addCleanup(self.fake.close)
        self.configure()
        self.fake.candles()

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._env)
        hand._ENV_CACHE = None
        self.tmp.cleanup()

    def configure(self, **overrides: str) -> None:
        values = {"CHART_API_BASE": self.fake.base, "DRY_RUN": "1"}
        values.update(overrides)
        (self.root / "secrets" / "teeny.env").write_text("".join(f"{k}={v}\n" for k, v in values.items()))
        hand._ENV_CACHE = None

    def test_fetch_stores_one_row_per_candle_and_replaces_the_window(self) -> None:
        out = candles.fetch("tiny", 7)
        self.assertEqual((out["candles"], out["days"]), (8, 7))
        self.assertEqual(len(candles.rows("tiny", 7)), 8)
        self.fake.candles(4)
        candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 4)

    def test_a_bad_answer_is_an_error_and_stores_nothing(self) -> None:
        self.fake.rows = ["nope"]
        with self.assertRaises(hand.HandError):
            candles.fetch("tiny", 7)
        self.assertEqual(candles.rows("tiny", 7), [])
        self.fake.rows = [
            [int(T0 * 1000), 1.0, 1.2, 0.9, 1.1],
            [int(T0 * 1000), 1.0, 1.2, 0.9, 1.1],
        ]
        with self.assertRaises(hand.HandError):
            candles.fetch("tiny", 7)
        self.assertEqual(candles.rows("tiny", 7), [])
        self.fake.status = 500
        with self.assertRaises(Exception):
            candles.fetch("tiny", 7)
        self.assertEqual(candles.rows("tiny", 7), [])

    def test_an_empty_answer_is_an_error_and_keeps_the_stored_window(self) -> None:
        # An empty list (or an empty body, read as one) is a bad answer,
        # not a window of no candles: it must not delete what is stored.
        candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)
        self.fake.rows = []
        with self.assertRaises(hand.HandError):
            candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)

    def test_an_oversized_answer_is_an_error_and_keeps_the_stored_window(self) -> None:
        # A window is a few hundred candles: an answer over a megabyte is
        # refused as it is read, not read whole into memory and only then
        # judged, and the stored window stays.
        candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)
        self.fake.rows = ["x" * (1024 * 1024)]
        with self.assertRaises(hand.HandError) as caught:
            candles.fetch("tiny", 7)
        self.assertIn("too large", str(caught.exception))
        self.assertEqual(len(candles.rows("tiny", 7)), 8)

    def test_a_truncated_answer_is_an_error_and_keeps_the_stored_window(self) -> None:
        # The bounded read does not raise IncompleteRead when the server
        # closes before its declared Content-Length, so a truncated answer
        # that still parses must be refused by the outstanding-bytes check,
        # not stored as the new window.
        candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)
        self.fake.candles(1)
        self.fake.declared_length = len(json.dumps(self.fake.rows).encode()) + 100
        with self.assertRaises(hand.HandError) as caught:
            candles.fetch("tiny", 7)
        self.assertIn("truncated", str(caught.exception))
        self.assertEqual(len(candles.rows("tiny", 7)), 8)

    def test_a_negative_price_or_non_positive_timestamp_is_an_error_and_keeps_the_stored_window(self) -> None:
        # A price can never be negative and a candle timestamp can never be
        # at or before the epoch: either is a bad answer, not a window to
        # store and quote.
        candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)
        self.fake.rows = [[int(T0 * 1000), -5.0, -1.0, -10.0, -2.0]]
        with self.assertRaises(hand.HandError):
            candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)
        self.fake.rows = [[0, 1.0, 1.2, 0.9, 1.1]]
        with self.assertRaises(hand.HandError):
            candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)

    def test_a_timestamp_too_large_to_store_is_an_error_and_keeps_the_stored_window(self) -> None:
        candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)
        self.fake.rows = [[10**30, 1.0, 1.2, 0.9, 1.1]]
        with self.assertRaises(hand.HandError):
            candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)

    def test_an_integer_too_large_for_a_float_is_an_error_and_keeps_the_stored_window(self) -> None:
        candles.fetch("tiny", 7)
        self.fake.rows = [[10**400, 1.0, 1.2, 0.9, 1.1]]
        with self.assertRaises(hand.HandError):
            candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)

    def test_a_fractional_timestamp_is_an_error_and_keeps_the_stored_window(self) -> None:
        candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)
        self.fake.rows = [[0.5, 1.0, 1.2, 0.9, 1.1]]
        with self.assertRaises(hand.HandError):
            candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)

    def test_render_draws_a_real_png_of_the_stored_candles(self) -> None:
        candles.fetch("tiny", 7)
        out = render.render(candles.rows("tiny", 7), render.path_for("tiny", 7))
        path = Path(out["path"])
        raw = path.read_bytes()
        self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
        self.assertGreater(len(raw), 500)
        self.assertEqual((out["width"], out["height"], out["candles"]), (780, 360, 8))
        self.assertEqual(out["last_close"], 1.8)
        self.assertEqual(out["change_pct"], 80.0)
        self.assertEqual(out["high"], 1.9)
        self.assertEqual(out["low"], 0.9)

    def test_render_refuses_a_change_percent_that_overflows(self) -> None:
        path = render.path_for("tiny", 7)
        with self.assertRaises(hand.Refused):
            render.render([(int(T0 * 1000), 1e-320, 1.0, 0.0, 1.0)], path)
        self.assertFalse(path.exists())

    def test_render_refuses_a_zero_first_open(self) -> None:
        path = render.path_for("tiny", 7)
        with self.assertRaises(hand.Refused):
            render.render([(int(T0 * 1000), 0.0, 1.0, 0.0, 1.0)], path)
        self.assertFalse(path.exists())

    def test_i_never_quote_negative_zero_as_a_chart_number(self) -> None:
        # -0.0 == 0.0, so equality alone would let the sign through: I
        # check the quoted form itself.
        self.assertEqual(repr(render._sig(-0.0)), "0.0")
        out = render.render(
            [(int(T0 * 1000), 100.0, 100.0, 99.999, 99.999)],
            render.path_for("tiny", 7),
        )
        self.assertEqual(repr(out["change_pct"]), "0.0")

    def test_path_for_is_unique_per_read_even_within_one_second(self) -> None:
        paths = {render.path_for("tiny", 7) for _ in range(20)}
        self.assertEqual(len(paths), 20)

    def test_render_refuses_without_candles(self) -> None:
        with self.assertRaises(hand.Refused):
            render.render([], render.path_for("tiny", 7))

    def test_read_fetches_renders_and_answers_the_numbers(self) -> None:
        out = json.loads(
            subprocess.run(
                [sys.executable, "-I", "-B", str(CHART), "read"],
                capture_output=True,
                text=True,
                env=os.environ,
                timeout=60,
                stdin=subprocess.DEVNULL,
            ).stdout
        )
        self.assertTrue(out["ok"])
        self.assertEqual(out["candles"], 8)
        self.assertEqual(out["last_close"], 1.8)
        self.assertTrue(Path(out["path"]).exists())

    def test_the_cli_refuses_a_bad_verb_and_a_bad_coin(self) -> None:
        done = subprocess.run(
            [sys.executable, "-I", "-B", str(CHART), "nope"],
            capture_output=True,
            text=True,
            env=os.environ,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(done.returncode, 1)
        self.assertIn("bad arguments", done.stdout)
        done = subprocess.run(
            [sys.executable, "-I", "-B", str(CHART), "read", "--coin", "../etc"],
            capture_output=True,
            text=True,
            env=os.environ,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(done.returncode, 1)
        self.assertIn("bad arguments", done.stdout)
        for bad_args in (["read", "--coin", "²"], ["read", "--coin", "café"], ["read", "--days", "١"], ["read", "--days", "9" * 5000]):
            done = subprocess.run(
                [sys.executable, "-I", "-B", str(CHART), *bad_args],
                capture_output=True,
                text=True,
                env=os.environ,
                timeout=60,
                stdin=subprocess.DEVNULL,
            )
            self.assertEqual(done.returncode, 1, bad_args)
            self.assertIn("bad arguments", done.stdout)
        # The over-long value is refused like any other bad --days, not
        # echoed back: argparse's ValueError path would print all 5000
        # digits to stderr.
        done = subprocess.run(
            [sys.executable, "-I", "-B", str(CHART), "read", "--days", "9" * 5000],
            capture_output=True,
            text=True,
            env=os.environ,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(done.returncode, 1)
        self.assertIn("bad arguments", done.stdout)
        self.assertNotIn("9" * 100, done.stderr)

    def test_render_refuses_overflowing_span_and_formats_negative_price_consistently(self) -> None:
        path = render.path_for("tiny", 7)
        with self.assertRaises(hand.Refused):
            render.render([(int(T0 * 1000), 1e308, 1e308, -1e308, 1e308)], path)
        self.assertFalse(path.exists())
        self.assertEqual(render._fmt(-0.001), "-0.00100000")

    def test_chart_api_base_requires_https_or_loopback_http(self) -> None:
        # Local file URIs, plain non-loopback HTTP, hostless URIs, and malformed
        # bases must fail closed with HandError before urlopen is called.
        local_dir = self.root / "local_api" / "coins" / "tiny"
        local_dir.mkdir(parents=True)
        (local_dir / "ohlc").write_text(json.dumps([[int(T0 * 1000), 1.0, 1.2, 0.9, 1.1]]))
        for bad in (
            f"file://{self.root / 'local_api'}",
            "file:///etc/passwd",
            "http://example.com/api",
            "https:///no-host",
            "http://[::1",
            # A query or fragment on the base swallows the glued candle
            # path, and credentials in it would be sent to the host.
            "https://api.example/v3?key=1",
            "https://api.example/v3#frag",
            "https://user:pass@api.example/v3",
        ):
            with self.subTest(base=bad):
                self.configure(CHART_API_BASE=bad)
                with self.assertRaises(hand.HandError) as caught:
                    candles.fetch("tiny", 7)
                self.assertIn("CHART_API_BASE", str(caught.exception))

    def test_fetch_preserves_exact_64bit_integer_timestamps_without_float_rounding(self) -> None:
        # Converting ts through float64 rounded 2**53 + 1 down to 2**53 (false
        # duplicate) and rounded 2**63 - 1 up to 2**63 (false overflow).
        self.fake.rows = [
            [2**53, 1.0, 1.2, 0.9, 1.1],
            [2**53 + 1, 1.1, 1.3, 1.0, 1.2],
            [2**63 - 1, 1.2, 1.4, 1.1, 1.3],
        ]
        out = candles.fetch("tiny", 7)
        self.assertEqual(out["candles"], 3)
        self.assertEqual([r[0] for r in candles.rows("tiny", 7)], [2**53, 2**53 + 1, 2**63 - 1])

    def test_fetch_refuses_non_https_redirects_and_keeps_stored_window(self) -> None:
        import urllib.request

        candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)
        self.fake.redirect_to = "http://other.example/coins/tiny/ohlc"
        with self.assertRaises(hand.HandError) as caught:
            candles.fetch("tiny", 7)
        self.assertIn("redirect target", str(caught.exception))
        self.assertEqual(len(candles.rows("tiny", 7)), 8)

        # An https base must also refuse downgrades to loopback plain HTTP.
        handler = candles._SafeRedirectHandler(allow_local_http=False)
        req = urllib.request.Request("https://proxy.example/api/coins/tiny/ohlc")
        with self.assertRaises(hand.HandError) as downgrade:
            handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1:8080/ohlc")
        self.assertIn("redirect target", str(downgrade.exception))

        # A loopback test base may still follow a redirect on loopback.
        self.fake.redirect_to = f"{self.fake.base}/redirected/coins/tiny/ohlc"
        self.fake.candles(3)
        out = candles.fetch("tiny", 7)
        self.assertEqual(out["candles"], 3)
        self.assertEqual(len(candles.rows("tiny", 7)), 3)

    def test_fetch_refuses_unsafe_coin_and_invalid_days_before_request(self) -> None:
        candles.fetch("tiny", 7)
        self.assertEqual(len(candles.rows("tiny", 7)), 8)
        self.fake.requests.clear()
        for bad_coin in ("", "../etc", "a/b", "tiny?foo=1", "tiny#frag", "café", "tiny\x00"):
            with self.subTest(coin=bad_coin):
                with self.assertRaises(hand.HandError) as caught:
                    candles.fetch(bad_coin, 7)
                self.assertIn("bad coin", str(caught.exception))
        for bad_days in (0, -7, True, False, "7", 7.0, 2**63):
            with self.subTest(days=bad_days):
                with self.assertRaises(hand.HandError) as caught:
                    candles.fetch("tiny", bad_days)  # type: ignore[arg-type]
                self.assertIn("bad days", str(caught.exception))
        self.assertEqual(self.fake.requests, [])
        self.assertEqual(len(candles.rows("tiny", 7)), 8)

    def test_rows_refuses_unsafe_coin_and_invalid_days_instead_of_crashing(self) -> None:
        candles.fetch("tiny", 7)
        for bad_coin in ("", "../etc", "a/b", "café", "tiny\x00"):
            with self.subTest(coin=bad_coin):
                with self.assertRaises(hand.HandError) as caught:
                    candles.rows(bad_coin, 7)
                self.assertIn("bad coin", str(caught.exception))
        for bad_days in (0, -7, True, False, "7", 7.0, 2**63):
            with self.subTest(days=bad_days):
                with self.assertRaises(hand.HandError) as caught:
                    candles.rows("tiny", bad_days)  # type: ignore[arg-type]
                self.assertIn("bad days", str(caught.exception))
        self.assertEqual(len(candles.rows("tiny", 7)), 8)

    def test_path_for_refuses_traversal_coin_and_invalid_days_without_creating_dir(self) -> None:
        chart_dir = self.root / "state" / "media" / "chart"
        self.assertFalse(chart_dir.exists())
        for bad_coin in ("", "../../evil", "a/b", "a\\b", "café", "tiny\x00", ".."):
            with self.subTest(coin=bad_coin):
                with self.assertRaises(hand.Refused) as caught:
                    render.path_for(bad_coin, 7)
                self.assertIn("bad coin", str(caught.exception))
        for bad_days in (0, -7, True, False, "7", 7.0, 2**63):
            with self.subTest(days=bad_days):
                with self.assertRaises(hand.Refused) as caught:
                    render.path_for("tiny", bad_days)  # type: ignore[arg-type]
                self.assertIn("bad days", str(caught.exception))
        self.assertFalse(chart_dir.exists())

    def test_render_refuses_bool_non_numeric_wrong_arity_and_overflowing_int_candles(self) -> None:
        path = render.path_for("tiny", 7)
        bad_inputs: list[object] = [
            [(int(T0 * 1000), True, True, False, True)],
            [(int(T0 * 1000), "1.0", 2.0, 1.0, 1.5)],
            [(int(T0 * 1000), None, 2.0, 1.0, 1.5)],
            [(int(T0 * 1000), 1.0, 2.0)],
            [42],
            [(int(T0 * 1000), 10**400, 10**400, 10**400, 10**400)],
            "not-a-candle-list",
            42,
        ]
        for bad in bad_inputs:
            with self.subTest(bad=bad):
                with self.assertRaises(hand.Refused):
                    render.render(bad, path)  # type: ignore[arg-type]
                self.assertFalse(path.exists())

    def test_a_flat_window_is_centred_in_the_png(self) -> None:
        import struct
        import zlib

        path = render.path_for("tiny", 7)
        flat = [(int(T0 * 1000) + index, 1.0, 1.0, 1.0, 1.0) for index in range(4)]
        render.render(flat, path)
        raw = path.read_bytes()
        idat = b""
        offset = 8
        while offset < len(raw):
            length = struct.unpack(">I", raw[offset : offset + 4])[0]
            kind = raw[offset + 4 : offset + 8]
            if kind == b"IDAT":
                idat += raw[offset + 8 : offset + 8 + length]
            offset += 12 + length
        pixels = zlib.decompress(idat)
        stride = 1 + render.WIDTH * 3
        up = bytes(render.UP)
        rows = {
            y
            for y in range(render.HEIGHT)
            if up in pixels[y * stride + 1 : (y + 1) * stride]
        }
        self.assertEqual(rows, {render.HEIGHT // 2})


if __name__ == "__main__":
    unittest.main()
