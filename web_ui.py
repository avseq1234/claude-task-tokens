#!/usr/bin/env python3
"""web_ui.py: a small web page that runs task_tokens.py and shows the result.

task_tokens.py is run unchanged, as a subprocess, with the options taken from
the form. The page shows the same numbers as the command line.

    python3 web_ui.py                 # http://127.0.0.1:8765
    python3 web_ui.py --port 9000
    python3 web_ui.py --host 0.0.0.0  # reachable from other machines (no login!)

Standard library only. Python 3.9+.
"""

from __future__ import annotations

import argparse
import html
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlparse

from task_tokens import PRICES

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "task_tokens.py")
TIMEOUT_SECONDS = 600

UNTAGGED = "(untagged)"  # same labels as task_tokens.py
TEXT_FIELDS = (("--tag", "tag"), ("--project", "project"), ("--model", "model"),
               ("--since", "since"),
               ("--until", "until"), ("--idle", "idle"))
FLAG_FIELDS = (("--by-phase", "by_phase"), ("--allocate-overhead", "allocate_overhead"),
               ("--tagged-only", "tagged_only"))
FORM_FIELDS = [name for _, name in TEXT_FIELDS + FLAG_FIELDS] + ["range"]
# Rolling windows that end now: value -> (button label, length).
RANGES = {
    "1h": ("Last hour", timedelta(hours=1)),
    "6h": ("Last 6 hours", timedelta(hours=6)),
    "12h": ("Last 12 hours", timedelta(hours=12)),
    "1d": ("Last day", timedelta(days=1)),
    "1w": ("Last week", timedelta(weeks=1)),
    "2w": ("Last 2 weeks", timedelta(weeks=2)),
    "30d": ("Last 30 days", timedelta(days=30)),
}
SUM_KEYS = ("requests", "input_tokens", "cache_write_tokens", "cache_read_tokens",
            "output_tokens", "total_tokens", "cost_usd", "unpriced_requests")
TOKEN_KEYS = ("requests", "input_tokens", "cache_write_tokens", "cache_read_tokens",
              "output_tokens", "total_tokens")
TIME_KEYS = ("active_seconds", "span_seconds", "gap_seconds")
DURATION_RE = re.compile(r"\d+s|\d+m\d\ds|\d+h\d\dm")

Times = Tuple[str, str, str]  # active, span, gap as task_tokens.py prints them


# ---------- running task_tokens.py ----------

def field(q: dict, name: str) -> str:
    return (q.get(name, [""])[0] or "").strip()


def build_args(q: dict, now: Optional[datetime] = None) -> List[str]:
    """Turn form values into task_tokens.py arguments.

    Values are passed as `--flag=value` so that text starting with "-" can not
    be read as another option. No shell is used.

    A known `range` replaces since/until. It is turned into a start time on each
    run, so reloading the page moves the window forward.
    """
    args = []
    window = RANGES.get(field(q, "range"))
    for flag, name in TEXT_FIELDS:
        value = field(q, name)
        if window and name in ("since", "until"):
            value = ""
            if name == "since":
                # No "Z": task_tokens.py compares timestamps as text.
                start = (now or datetime.now(timezone.utc)) - window[1]
                value = start.strftime("%Y-%m-%dT%H:%M:%S")
        if value:
            args.append(f"{flag}={value}")
    for flag, name in FLAG_FIELDS:
        if field(q, name) == "on":
            args.append(flag)
    return args


def run_script(extra: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, SCRIPT, *extra], capture_output=True,
                          text=True, timeout=TIMEOUT_SECONDS, cwd=HERE)


def run_report(extra: List[str]):
    """Run the JSON and the text report at the same time."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        js = pool.submit(run_script, [*extra, "--format", "json"])
        txt = pool.submit(run_script, extra)
        return js.result(), txt.result()


def error_message(proc: subprocess.CompletedProcess) -> str:
    """The script's own error line, without the argparse usage block."""
    text = (proc.stderr or proc.stdout or "").strip()
    for line in reversed(text.splitlines()):
        m = re.match(r"\S*task_tokens\.py: error: (.*)", line)
        if m:
            return m.group(1)
    return text or f"task_tokens.py exited with code {proc.returncode}"


def _times(line: str) -> Optional[Times]:
    parts = line.split()[-3:]
    if len(parts) == 3 and all(DURATION_RE.fullmatch(p) for p in parts):
        return parts[0], parts[1], parts[2]
    return None


def parse_text_times(text: str, rows: List[dict]) -> Tuple[Optional[Times], Dict[str, Times]]:
    """Read TOTAL and spec-subtotal times from the text table.

    These are real elapsed times (parallel work counted once), which the JSON
    rows can not give by adding up, so they are taken from the text output.
    """
    total: Optional[Times] = None
    subs: List[Optional[Times]] = []
    for line in text.splitlines():
        if line.startswith("TOTAL"):
            total = _times(line)
        elif line.lstrip().startswith("= "):
            subs.append(_times(line))
    specs: List[str] = []
    for r in rows:
        if r["spec"] != UNTAGGED and r["spec"] not in specs:
            specs.append(r["spec"])
    by_spec: Dict[str, Times] = {}
    if len(specs) == len(subs):  # same order as the JSON rows
        by_spec = {s: t for s, t in zip(specs, subs) if t}
    return total, by_spec


# ---------- formatting ----------

def esc(s) -> str:
    return html.escape(str(s), quote=True)


def fmt_int(n) -> str:
    return f"{int(n):,}"


def fmt_compact(n) -> str:
    n = int(n)
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= size:
            return f"{n / size:.1f}{unit}"
    return str(n)


def fmt_cost(d: dict) -> str:
    return f"${d['cost_usd']:,.2f}" + (" *" if d["unpriced_requests"] else "")


def fmt_duration(sec) -> str:  # same output as task_tokens.fmt_duration
    s = int(round(sec))
    if s < 60:
        return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m}m{s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m"


def add_up(rows: List[dict]) -> dict:
    return {k: sum(r[k] for r in rows) for k in SUM_KEYS}


def project_names() -> List[str]:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    folder = os.path.join(base, "projects")
    try:
        return sorted(n for n in os.listdir(folder) if os.path.isdir(os.path.join(folder, n)))
    except OSError:
        return []


def tag_names(rows: List[dict]) -> List[str]:
    tags = set()
    for r in rows:
        if r["spec"] == UNTAGGED:
            continue
        tags.add(r["spec"])
        if not str(r["task"]).startswith("("):
            tags.add(f"{r['spec']}/{r['task']}")
    return sorted(tags)


# ---------- rendering ----------

def _td(content: str, sort=None, cls: str = "", title: str = "", style: str = "") -> str:
    attrs = ""
    if cls:
        attrs += f' class="{cls}"'
    if sort is not None:
        attrs += f' data-v="{esc(sort)}"'
    if title:
        attrs += f' title="{esc(title)}"'
    if style:
        attrs += f' style="{style}"'
    return f"<td{attrs}>{content}</td>"


def _number_cells(d: dict, max_cost: float, times: List[Tuple[str, Optional[float]]]) -> List[str]:
    cells = [_td(fmt_int(d[k]), d[k], "n") for k in TOKEN_KEYS]
    style = ""
    if max_cost:
        style = f"--p:{100 * d['cost_usd'] / max_cost:.1f}%"
    cells.append(_td(esc(fmt_cost(d)), d["cost_usd"], "n cost" if style else "n", style=style))
    cells += [_td(esc(text), sort, "n") for text, sort in times]
    return cells


def _data_row(r: dict, by_phase: bool, max_cost: float, i: int) -> str:
    task = str(r["task"])
    tip = task + "\nsessions: " + ", ".join(s[:8] for s in r["sessions"])
    if r["agents"]:
        tip += f"\nsub-agents: {r['agents']}"
    cells = [_td(esc(r["spec"]), r["spec"]), _td(esc(task), task, "task", tip),
             _td(esc(r["project"]), r["project"])]
    if by_phase:
        cells.append(_td(esc(r["phase"] or ""), r["phase"] or ""))
    models = ", ".join(m.replace("claude-", "") for m in r["models"])
    cells.append(_td(esc(models), models, "models", ", ".join(r["models"])))
    cells += _number_cells(r, max_cost, [(fmt_duration(r[k]), r[k]) for k in TIME_KEYS])
    return f'<tr class="data" data-i="{i}">{"".join(cells)}</tr>'


def _sum_row(spec: str, task: str, d: dict, times: Optional[Times], by_phase: bool,
             cls: str, i: int = 0) -> str:
    cells = [_td(esc(spec)), _td(esc(task), cls="task"), _td("")]
    if by_phase:
        cells.append(_td(""))
    cells.append(_td(""))
    cells += _number_cells(d, 0, [(t, None) for t in (times or ("—", "—", "—"))])
    return f'<tr class="{cls}" data-i="{i}">{"".join(cells)}</tr>'


def model_names() -> List[str]:
    return sorted(m.replace("claude-", "") for m in PRICES)


def render_table(rows: List[dict], by_phase: bool, total_times: Optional[Times],
                 sub_times: Dict[str, Times]) -> str:
    if not rows:
        return '<p class="empty">No matching usage found.</p>'
    heads = [("spec", False), ("task", False), ("project", False)]
    if by_phase:
        heads.append(("phase", False))
    heads += [("models", False), ("reqs", True), ("input", True), ("cache write", True),
              ("cache read", True), ("output", True), ("total", True), ("cost", True),
              ("active", True), ("span", True), ("gap", True)]
    head = "".join(f'<th{" class=n data-num=1" if num else ""}>{h}</th>' for h, num in heads)

    max_cost = max(r["cost_usd"] for r in rows)
    body, i = [], 0
    for spec, group in itertools.groupby(rows, key=lambda r: r["spec"]):
        items = list(group)
        for r in items:
            body.append(_data_row(r, by_phase, max_cost, i))
            i += 1
        if spec != UNTAGGED:
            body.append(_sum_row("", f"= {spec} subtotal", add_up(items),
                                 sub_times.get(spec), by_phase, "sub", i))
            i += 1
    foot = _sum_row("TOTAL", "", add_up(rows), total_times, by_phase, "total")
    return (f'<table class="report"><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody><tfoot>{foot}</tfoot></table>')


def render_cards(rows: List[dict], total_times: Optional[Times]) -> str:
    if not rows:
        return ""
    d = add_up(rows)
    active, span, gap = total_times or ("—", "—", "—")
    cards = [
        ("Cost (USD)", fmt_cost(d), "API-equivalent price"),
        ("Total tokens", fmt_compact(d["total_tokens"]),
         f"output {fmt_compact(d['output_tokens'])} · cache read {fmt_compact(d['cache_read_tokens'])}"),
        ("Requests", fmt_int(d["requests"]), f"{len(rows)} row{'s' if len(rows) != 1 else ''}"),
        ("Active time", active, "Claude working, overlap counted once"),
        ("Span", span, f"first to last event · gap {gap}"),
    ]
    return '<div class="cards">' + "".join(
        f'<div class="card"><div class="k">{esc(k)}</div><div class="v">{esc(v)}</div>'
        f'<div class="s">{esc(s)}</div></div>' for k, v, s in cards) + "</div>"


def query_string(q: dict, **extra) -> str:
    pairs = [(name, field(q, name)) for name in FORM_FIELDS if field(q, name)]
    pairs += list(extra.items())
    return urlencode(pairs)


def render_result(q: dict, extra: List[str]) -> Tuple[str, List[dict]]:
    started = time.monotonic()
    try:
        js, txt = run_report(extra)
    except subprocess.TimeoutExpired:
        return f'<div class="error">Timed out after {TIMEOUT_SECONDS} seconds.</div>', []
    if js.returncode != 0:
        return f'<div class="error">{esc(error_message(js))}</div>', []
    try:
        data = json.loads(js.stdout)
        rows = data["rows"]
    except (json.JSONDecodeError, KeyError) as e:
        return f'<div class="error">Could not read script output: {esc(e)}</div>', []

    text_out = txt.stdout if txt.returncode == 0 else error_message(txt)
    total_times, sub_times = parse_text_times(text_out, rows)
    by_phase = field(q, "by_phase") == "on"
    unpriced = add_up(rows)["unpriced_requests"] if rows else 0
    note = ""
    if field(q, "model"):
        note = ('<p class="note">Model filter: tokens and cost count only that model; '
                "time still covers all models in each row.</p>")
    if unpriced:
        note += (f'<p class="note">* {unpriced} request(s) use a model with no price; '
                "their tokens are counted but their cost is not.</p>")
    elapsed = time.monotonic() - started
    meta = (
        f'<div class="meta"><span>Prices as of {esc(data.get("prices_as_of", "?"))}. '
        f"Cost is the API-equivalent; Pro/Max plans are not billed per token. "
        f"Ran in {elapsed:.1f}s.</span>"
        f'<span class="dl">Download <a href="/download?{esc(query_string(q, format="csv"))}">CSV</a>'
        f' · <a href="/download?{esc(query_string(q, format="json"))}">JSON</a></span></div>'
    )
    sort_bar = ('<p class="sortbar">Click a column header to sort. '
                '<button type="button" id="reset-sort" hidden>Back to grouped order</button></p>'
                if rows else "")
    html_out = (
        meta + render_cards(rows, total_times) + sort_bar
        + f'<div class="table-wrap">{render_table(rows, by_phase, total_times, sub_times)}</div>'
        + note
        + '<details><summary>Text output (same as the command line)</summary>'
        + f"<pre>{esc(text_out)}</pre></details>"
    )
    return html_out, rows


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Claude task tokens</title>
<style>
  :root { color-scheme: light dark; --accent: #d97757; --muted: #8a8a8a; --line: #8883; }
  * { box-sizing: border-box; }
  body { font: 14px/1.5 -apple-system, system-ui, sans-serif; margin: 0 auto; padding: 24px;
         max-width: 1600px; }
  h1 { font-size: 20px; margin: 0 0 4px; }
  .lede { color: var(--muted); margin: 0 0 16px; }
  form { border: 1px solid var(--line); border-radius: 10px; padding: 14px; margin-bottom: 16px; }
  .fields { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 12px 16px; }
  .fields label { display: flex; flex-direction: column; gap: 3px; font-weight: 600; font-size: 12px; }
  .hint { font-weight: 400; color: var(--muted); font-size: 11px; }
  input[type=text], input[type=date] { padding: 6px 8px; font: inherit; font-weight: 400;
         border: 1px solid #8886; border-radius: 6px; background: Field; color: FieldText; }
  .row2 { display: flex; flex-wrap: wrap; gap: 10px 20px; align-items: center; margin-top: 12px; }
  .checks { display: flex; flex-wrap: wrap; gap: 4px 16px; }
  .checks label { display: flex; align-items: center; gap: 5px; }
  .ranges { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; color: var(--muted); font-size: 12px; }
  .ranges button, #reset-sort, .copy { font: inherit; font-size: 12px; padding: 3px 9px; border-radius: 999px;
         border: 1px solid var(--line); background: transparent; color: inherit; cursor: pointer; }
  .ranges button:hover, #reset-sort:hover, .copy:hover { border-color: var(--accent); }
  .ranges button[aria-pressed=true] { background: var(--accent); border-color: var(--accent); color: #fff; }
  .actions { margin-left: auto; display: flex; gap: 10px; align-items: center; }
  .run { padding: 7px 18px; font: inherit; font-weight: 600; border-radius: 6px; border: 0;
         background: var(--accent); color: #fff; cursor: pointer; }
  .run:disabled { opacity: .6; cursor: progress; }
  .actions a { color: var(--muted); font-size: 12px; }
  #result.loading { opacity: .45; pointer-events: none; transition: opacity .2s; }
  .meta { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 6px; color: var(--muted); font-size: 12px; }
  .meta a { color: inherit; }
  .cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 10px; margin: 10px 0 14px; }
  .card { border: 1px solid var(--line); border-radius: 10px; padding: 10px 12px; }
  .card .k { font-size: 12px; color: var(--muted); }
  .card .v { font-size: 22px; font-weight: 650; font-variant-numeric: tabular-nums; }
  .card .s { font-size: 11px; color: var(--muted); }
  .sortbar { color: var(--muted); font-size: 12px; margin: 0 0 6px; }
  .table-wrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 10px; }
  table { border-collapse: collapse; width: 100%; }
  th, td { padding: 6px 9px; border-bottom: 1px solid var(--line); text-align: left; white-space: nowrap; }
  th { font-size: 12px; color: var(--muted); font-weight: 600; cursor: pointer; user-select: none; }
  th:hover { color: CanvasText; }
  th[aria-sort=ascending]::after { content: " ▲"; }
  th[aria-sort=descending]::after { content: " ▼"; }
  tbody tr.data:hover { background: #8881; }
  td.task { max-width: 340px; overflow: hidden; text-overflow: ellipsis; }
  td.models { font-size: 12px; color: var(--muted); }
  td.cost { background: linear-gradient(var(--accent), var(--accent)) no-repeat right bottom / var(--p) 3px; }
  tr.sub td { font-weight: 600; color: var(--muted); background: #8881; }
  tfoot td { font-weight: 700; border-bottom: 0; border-top: 2px solid var(--line); }
  .n { text-align: right; font-variant-numeric: tabular-nums; }
  .empty { color: var(--muted); padding: 24px; text-align: center; border: 1px dashed var(--line); border-radius: 10px; }
  .note { color: var(--muted); font-size: 12px; }
  .error { color: #c0392b; white-space: pre-wrap; border: 1px solid #c0392b66; border-radius: 10px; padding: 10px 12px; }
  details { margin-top: 16px; }
  summary { cursor: pointer; color: var(--muted); }
  pre { background: #8881; padding: 12px; border-radius: 8px; overflow-x: auto; font-size: 12px; }
  footer { margin-top: 20px; color: var(--muted); font-size: 12px; display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  code { font-size: 12px; background: #8881; padding: 2px 6px; border-radius: 4px; }
</style></head>
<body>
<h1>Claude task tokens</h1>
<p class="lede">Token use, cost and time per <code>[spec/task/phase]</code> tag, from your local Claude Code transcripts.</p>
<form method="get" action="/" id="query">
  <div class="fields">
    <label>Tag
      <input type="text" name="tag" value="%%tag%%" placeholder="checkout or checkout/T3" list="tags">
      <span class="hint">spec, spec/task or spec/task/phase</span></label>
    <label>Project
      <input type="text" name="project" value="%%project%%" placeholder="my-site" list="projects">
      <span class="hint">part of the project folder or cwd</span></label>
    <label>Model
      <input type="text" name="model" value="%%model%%" placeholder="opus-5-6 or opus" list="models">
      <span class="hint">tokens and cost of this model only</span></label>
    <label>Since
      <input type="date" name="since" value="%%since%%">
      <span class="hint">UTC, inclusive</span></label>
    <label>Until
      <input type="date" name="until" value="%%until%%">
      <span class="hint">UTC, exclusive</span></label>
    <label>Idle threshold
      <input type="text" name="idle" value="%%idle%%" placeholder="30m">
      <span class="hint">pauses longer than this are breaks, not work time (30m, 1h, 90s)</span></label>
  </div>
  <div class="row2">
    <div class="checks">
      <label title="Split each task into impl / review / fix rows"><input type="checkbox" name="by_phase" %%by_phase%%> By phase</label>
      <label title="Spread each spec's coordination cost over its tasks, by cost"><input type="checkbox" name="allocate_overhead" %%allocate_overhead%%> Allocate overhead</label>
      <label title="Hide sessions without a tag"><input type="checkbox" name="tagged_only" %%tagged_only%%> Tagged only</label>
    </div>
    <div class="ranges">Range:
      <input type="hidden" name="range" value="%%range%%">
      %%range_buttons%%
      <button type="button" data-range="today">Today</button>
      <button type="button" data-range="month">This month</button>
      <button type="button" data-range="all">All</button>
    </div>
    <div class="actions"><a href="/">Reset</a><button class="run" type="submit">Run</button></div>
  </div>
  <datalist id="projects">%%project_options%%</datalist>
  <datalist id="tags">%%tag_options%%</datalist>
  <datalist id="models">%%model_options%%</datalist>
</form>
<div id="result">%%result%%</div>
<footer>Same as: <code id="cmd">%%cmd%%</code><button type="button" class="copy" data-copy="cmd">Copy</button></footer>
<script>
(function () {
  var form = document.getElementById('query');
  var byPhase = form.elements.by_phase, alloc = form.elements.allocate_overhead;
  // task_tokens.py does not allow both at once.
  byPhase.addEventListener('change', function () { if (byPhase.checked) alloc.checked = false; });
  alloc.addEventListener('change', function () { if (alloc.checked) byPhase.checked = false; });

  form.addEventListener('submit', function () {
    // Leave empty fields out of the URL.
    Array.prototype.forEach.call(form.elements, function (el) {
      if (el.name && el.type !== 'checkbox' && !el.value) el.disabled = true;
    });
    var btn = form.querySelector('.run');
    setTimeout(function () { btn.disabled = true; btn.textContent = 'Running…'; }, 0);
    document.getElementById('result').classList.add('loading');
  });
  window.addEventListener('pageshow', function () {  // back button: re-enable the form
    Array.prototype.forEach.call(form.elements, function (el) { el.disabled = false; });
    form.querySelector('.run').textContent = 'Run';
    document.getElementById('result').classList.remove('loading');
  });

  function iso(d) { return d.toISOString().slice(0, 10); }
  function days(d, n) { var x = new Date(d); x.setUTCDate(x.getUTCDate() + n); return x; }
  document.querySelectorAll('[data-range]').forEach(function (b) {
    b.addEventListener('click', function () {
      var now = new Date();
      var today = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()));
      var r = b.dataset.range, since = '', until = '';
      if (r === 'today') { since = iso(today); until = iso(days(today, 1)); }
      else if (r === 'month') { since = iso(new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), 1))); }
      form.elements.range.value = '';
      form.elements.since.value = since;
      form.elements.until.value = until;
      form.requestSubmit();
    });
  });
  document.querySelectorAll('[data-window]').forEach(function (b) {
    b.addEventListener('click', function () {
      form.elements.range.value = b.dataset.window;
      form.elements.since.value = '';
      form.elements.until.value = '';
      form.requestSubmit();
    });
  });
  // Typing a date replaces the rolling window.
  [form.elements.since, form.elements.until].forEach(function (el) {
    el.addEventListener('input', function () {
      form.elements.range.value = '';
      document.querySelectorAll('[data-window]').forEach(function (b) { b.setAttribute('aria-pressed', 'false'); });
    });
  });

  document.querySelectorAll('[data-copy]').forEach(function (b) {
    b.addEventListener('click', function () {
      navigator.clipboard.writeText(document.getElementById(b.dataset.copy).textContent).then(function () {
        b.textContent = 'Copied'; setTimeout(function () { b.textContent = 'Copy'; }, 1200);
      });
    });
  });

  var table = document.querySelector('table.report');
  if (!table) return;
  var tbody = table.tBodies[0], ths = table.tHead.rows[0].cells;
  var reset = document.getElementById('reset-sort'), col = -1, dir = 1;
  function val(tr, c, num) {
    var td = tr.cells[c], v = td.dataset.v !== undefined ? td.dataset.v : td.textContent;
    return num ? (parseFloat(v) || 0) : v.toLowerCase();
  }
  Array.prototype.forEach.call(ths, function (th, c) {
    th.addEventListener('click', function () {
      var num = th.dataset.num === '1';
      dir = col === c ? -dir : (num ? -1 : 1);
      col = c;
      var rows = Array.prototype.slice.call(tbody.querySelectorAll('tr.data'));
      rows.sort(function (a, b) {
        var x = val(a, c, num), y = val(b, c, num);
        return (x < y ? -1 : x > y ? 1 : 0) * dir;
      });
      tbody.querySelectorAll('tr.sub').forEach(function (r) { r.hidden = true; });
      rows.forEach(function (r) { tbody.appendChild(r); });
      Array.prototype.forEach.call(ths, function (h) { h.removeAttribute('aria-sort'); });
      th.setAttribute('aria-sort', dir > 0 ? 'ascending' : 'descending');
      reset.hidden = false;
    });
  });
  reset.addEventListener('click', function () {
    var rows = Array.prototype.slice.call(tbody.rows);
    rows.sort(function (a, b) { return a.dataset.i - b.dataset.i; });
    rows.forEach(function (r) { r.hidden = false; tbody.appendChild(r); });
    Array.prototype.forEach.call(ths, function (h) { h.removeAttribute('aria-sort'); });
    col = -1; reset.hidden = true;
  });
})();
</script>
</body></html>
"""


def fill(template: str, values: Dict[str, str]) -> str:
    # One pass, so a value that happens to contain %%name%% is left as is.
    return re.sub(r"%%(\w+)%%", lambda m: values[m.group(1)], template)


def render_page(q: dict) -> str:
    extra = build_args(q)
    result, rows = render_result(q, extra)
    values = {name: esc(field(q, name)) for _, name in TEXT_FIELDS}
    values["idle"] = esc(field(q, "idle") or "30m")
    selected = field(q, "range") if field(q, "range") in RANGES else ""
    values["range"] = selected
    if selected:  # the window wins, so do not show dates that were not used
        values["since"] = values["until"] = ""
    values["range_buttons"] = "".join(
        f'<button type="button" data-window="{key}" aria-pressed="{str(key == selected).lower()}">'
        f"{label}</button>" for key, (label, _) in RANGES.items())
    for _, name in FLAG_FIELDS:
        values[name] = "checked" if field(q, name) == "on" else ""
    values["project_options"] = "".join(f'<option value="{esc(p)}">' for p in project_names())
    values["tag_options"] = "".join(f'<option value="{esc(t)}">' for t in tag_names(rows))
    values["model_options"] = "".join(f'<option value="{esc(m)}">' for m in model_names())
    values["cmd"] = esc(shlex.join(["python3", "task_tokens.py", *extra]))
    values["result"] = result
    return fill(PAGE, values)


# ---------- HTTP ----------

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def host_allowed(host_header: Optional[str], bind_host: str, port: int) -> bool:
    """When serving on localhost, refuse requests for other host names.

    This blocks DNS-rebinding pages from reading the report through the browser.
    """
    if bind_host not in LOCAL_HOSTS:
        return True
    host = (host_header or "").lower()
    return host in {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str, extra_headers=()) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in extra_headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 (name required by http.server)
        host, port = self.server.server_address[:2]
        if not host_allowed(self.headers.get("Host"), self.server.bind_host, port):
            self.send_error(403, "Forbidden host")
            return
        url = urlparse(self.path)
        q = parse_qs(url.query, keep_blank_values=True)
        if url.path in ("/", "/index.html"):
            self._send(200, render_page(q).encode("utf-8"), "text/html; charset=utf-8")
        elif url.path == "/download":
            self.download(q)
        elif url.path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        else:
            self.send_error(404, "Not found")

    def download(self, q: dict) -> None:
        fmt = field(q, "format")
        if fmt not in ("csv", "json"):
            self.send_error(400, "format must be csv or json")
            return
        try:
            proc = run_script([*build_args(q), "--format", fmt])
        except subprocess.TimeoutExpired:
            self.send_error(504, "task_tokens.py timed out")
            return
        if proc.returncode != 0:
            self._send(400, error_message(proc).encode("utf-8"), "text/plain; charset=utf-8")
            return
        ctype = "text/csv" if fmt == "csv" else "application/json"
        self._send(200, proc.stdout.encode("utf-8"), f"{ctype}; charset=utf-8",
                   [("Content-Disposition", f'attachment; filename="task_tokens.{fmt}"')])

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Web UI for task_tokens.py")
    ap.add_argument("--host", default="127.0.0.1",
                    help="address to listen on (default 127.0.0.1, local only)")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)
    if not os.path.isfile(SCRIPT):
        print(f"Cannot find {SCRIPT}", file=sys.stderr)
        return 1
    try:
        server = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as e:
        print(f"Cannot listen on {args.host}:{args.port}: {e.strerror}. "
              "Try another --port.", file=sys.stderr)
        return 1
    server.bind_host = args.host
    shown = "localhost" if args.host in LOCAL_HOSTS else args.host
    print(f"Serving on http://{shown}:{args.port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
