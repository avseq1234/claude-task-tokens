import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import web_ui  # noqa: E402


def row(spec, task, cost=1.0, total=100, **kw):
    r = {
        "spec": spec, "task": task, "phase": None, "requests": 1,
        "input_tokens": 10, "cache_write_tokens": 20, "cache_read_tokens": 30,
        "output_tokens": 40, "total_tokens": total, "cost_usd": cost,
        "unpriced_requests": 0, "active_seconds": 60, "span_seconds": 120,
        "gap_seconds": 60, "sessions": ["abcdef0123"], "agents": 0,
        "models": ["claude-opus-5-5"],
    }
    r.update(kw)
    return r


class BuildArgsTest(unittest.TestCase):
    def test_values_and_flags(self):
        q = {"tag": [" checkout/T3 "], "since": ["2026-11-01"], "idle": ["1h"],
             "by_phase": ["on"], "tagged_only": [""], "project": [""]}
        self.assertEqual(web_ui.build_args(q),
                         ["--tag=checkout/T3", "--since=2026-11-01", "--idle=1h", "--by-phase"])

    def test_dash_value_stays_a_value(self):
        self.assertEqual(web_ui.build_args({"tag": ["--format=csv"]}), ["--tag=--format=csv"])

    def test_unknown_fields_ignored(self):
        self.assertEqual(web_ui.build_args({"projects_dir": ["/etc"], "format": ["csv"]}), [])


class TextTimesTest(unittest.TestCase):
    TEXT = """spec  task  model  reqs  active  span  gap
--------
checkout  (overhead)  opus  2  1m10s  11m00s  9m50s
checkout  t3  opus  4  6m00s  10m00s  4m00s
          = checkout subtotal  opus  6  10m30s  14m00s  3m30s
(untagged)  1234 x  opus  1  12s  12s  0s
--------
TOTAL    opus  7  1h02m  2h00m  58m00s
Time: active = Claude working, span = first to last event.
"""

    def test_total_and_subtotals(self):
        rows = [row("checkout", "(overhead)"), row("checkout", "t3"), row("(untagged)", "1234 x")]
        total, subs = web_ui.parse_text_times(self.TEXT, rows)
        self.assertEqual(total, ("1h02m", "2h00m", "58m00s"))
        self.assertEqual(subs, {"checkout": ("10m30s", "14m00s", "3m30s")})

    def test_mismatch_gives_no_subtotals(self):
        rows = [row("checkout", "t3"), row("other", "t1")]
        _, subs = web_ui.parse_text_times(self.TEXT, rows)
        self.assertEqual(subs, {})


class RenderTest(unittest.TestCase):
    def test_escapes_task_names(self):
        out = web_ui.render_table([row("(untagged)", "<script>x</script>")], False, None, {})
        self.assertNotIn("<script>", out)
        self.assertIn("&lt;script&gt;", out)

    def test_subtotal_only_for_tagged_specs(self):
        rows = [row("checkout", "t3"), row("checkout", "t4"), row("(untagged)", "abc")]
        out = web_ui.render_table(rows, False, None, {"checkout": ("1m00s", "2m00s", "1m00s")})
        self.assertEqual(out.count('class="sub"'), 1)
        self.assertIn("= checkout subtotal", out)
        self.assertIn("TOTAL", out)

    def test_phase_column_only_by_phase(self):
        rows = [row("checkout", "t3")]
        self.assertNotIn("<th>phase</th>", web_ui.render_table(rows, False, None, {}))
        self.assertIn("<th>phase</th>", web_ui.render_table(rows, True, None, {}))

    def test_empty(self):
        self.assertIn("No matching usage found", web_ui.render_table([], False, None, {}))

    def test_fill_is_single_pass(self):
        self.assertEqual(web_ui.fill("%%a%%|%%b%%", {"a": "%%b%%", "b": "B"}), "%%b%%|B")

    def test_compact(self):
        self.assertEqual(web_ui.fmt_compact(999), "999")
        self.assertEqual(web_ui.fmt_compact(1_500), "1.5K")
        self.assertEqual(web_ui.fmt_compact(83_617_037), "83.6M")


class HostTest(unittest.TestCase):
    def test_local_bind_checks_host(self):
        self.assertTrue(web_ui.host_allowed("127.0.0.1:8765", "127.0.0.1", 8765))
        self.assertTrue(web_ui.host_allowed("localhost:8765", "127.0.0.1", 8765))
        self.assertFalse(web_ui.host_allowed("evil.example:8765", "127.0.0.1", 8765))
        self.assertFalse(web_ui.host_allowed(None, "127.0.0.1", 8765))

    def test_public_bind_allows_any(self):
        self.assertTrue(web_ui.host_allowed("my-mac.lan:8765", "0.0.0.0", 8765))


if __name__ == "__main__":
    unittest.main()
