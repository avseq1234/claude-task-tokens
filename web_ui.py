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
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "task_tokens.py")
TIMEOUT_SECONDS = 600


# ---------- build the command line from the form ----------

def build_args(q: dict) -> list:
    """Turn form values into task_tokens.py arguments.

    Values are passed as `--flag=value` so that text starting with "-" can not
    be read as another option. No shell is used.
    """
    def get(name: str) -> str:
        return (q.get(name, [""])[0] or "").strip()

    args = []
    for flag, name in (("--tag", "tag"), ("--project", "project"),
                       ("--since", "since"), ("--until", "until"),
                       ("--idle", "idle")):
        value = get(name)
        if value:
            args.append(f"{flag}={value}")
    for flag, name in (("--by-phase", "by_phase"),
                       ("--allocate-overhead", "allocate_overhead"),
                       ("--tagged-only", "tagged_only")):
        if get(name) == "on":
            args.append(flag)
    return args


def run_script(extra: list) -> subprocess.CompletedProcess:
    cmd = [sys.executable, SCRIPT, *extra]
    return subprocess.run(cmd, capture_output=True, text=True,
                          timeout=TIMEOUT_SECONDS, cwd=HERE)


# ---------- rendering ----------

def fmt_int(n) -> str:
    return f"{int(n):,}"


def fmt_cost(x) -> str:
    return f"${x:,.4f}"


def fmt_duration(sec) -> str:
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def render_rows(rows: list) -> str:
    if not rows:
        return '<p class="muted">No matching usage found.</p>'
    head = (
        "<tr><th>spec</th><th>task</th><th>phase</th><th>models</th>"
        "<th class=n>reqs</th><th class=n>input</th><th class=n>cache write</th>"
        "<th class=n>cache read</th><th class=n>output</th><th class=n>total</th>"
        "<th class=n>cost USD</th><th class=n>active</th><th class=n>span</th>"
        "<th class=n>gap</th></tr>"
    )
    body = []
    for r in rows:
        cost_cell = fmt_cost(r["cost_usd"])
        if r["unpriced_requests"]:
            cost_cell += " *"
        body.append(
            "<tr>"
            f"<td>{html.escape(r['spec'])}</td>"
            f"<td>{html.escape(str(r['task']))}</td>"
            f"<td>{html.escape(r['phase'] or '')}</td>"
            f"<td class=models>{html.escape(', '.join(r['models']))}</td>"
            f"<td class=n>{fmt_int(r['requests'])}</td>"
            f"<td class=n>{fmt_int(r['input_tokens'])}</td>"
            f"<td class=n>{fmt_int(r['cache_write_tokens'])}</td>"
            f"<td class=n>{fmt_int(r['cache_read_tokens'])}</td>"
            f"<td class=n>{fmt_int(r['output_tokens'])}</td>"
            f"<td class=n>{fmt_int(r['total_tokens'])}</td>"
            f"<td class=n>{cost_cell}</td>"
            f"<td class=n>{fmt_duration(r['active_seconds'])}</td>"
            f"<td class=n>{fmt_duration(r['span_seconds'])}</td>"
            f"<td class=n>{fmt_duration(r['gap_seconds'])}</td>"
            "</tr>"
        )
    return f"<table><thead>{head}</thead><tbody>{''.join(body)}</tbody></table>"


def render_totals(rows: list) -> str:
    # Tokens, requests and cost add up across rows. Time does not (tasks run in
    # parallel and overlap), so time totals are left to the text table below.
    if not rows:
        return ""
    reqs = sum(r["requests"] for r in rows)
    total = sum(r["total_tokens"] for r in rows)
    cost = sum(r["cost_usd"] for r in rows)
    cards = [
        ("Tasks / rows", fmt_int(len(rows))),
        ("Requests", fmt_int(reqs)),
        ("Total tokens", fmt_int(total)),
        ("Cost (USD, API equivalent)", fmt_cost(cost)),
    ]
    items = "".join(
        f'<div class=card><div class=k>{html.escape(k)}</div>'
        f'<div class=v>{html.escape(v)}</div></div>' for k, v in cards)
    return f'<div class=cards>{items}</div>'


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Claude task tokens</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ font: 14px/1.5 -apple-system, system-ui, sans-serif; margin: 24px; }}
  h1 {{ font-size: 20px; margin: 0 0 12px; }}
  form {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
         gap: 10px 16px; align-items: end; padding: 12px; border: 1px solid #8884;
         border-radius: 8px; margin-bottom: 16px; }}
  label {{ display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #888; }}
  input[type=text] {{ padding: 6px 8px; font: inherit; border: 1px solid #8886; border-radius: 6px; }}
  .checks {{ display: flex; flex-wrap: wrap; gap: 12px; align-items: center; }}
  .checks label {{ flex-direction: row; align-items: center; color: inherit; font-size: 14px; }}
  button {{ padding: 7px 16px; font: inherit; border-radius: 6px; border: 0;
           background: #d97757; color: #fff; cursor: pointer; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
           gap: 10px; margin: 12px 0 16px; }}
  .card {{ border: 1px solid #8884; border-radius: 8px; padding: 10px 12px; }}
  .card .k {{ font-size: 12px; color: #888; }}
  .card .v {{ font-size: 20px; font-weight: 600; }}
  .table-wrap {{ overflow-x: auto; }}
  table {{ border-collapse: collapse; width: 100%; }}
  th, td {{ padding: 6px 8px; border-bottom: 1px solid #8883; text-align: left; white-space: nowrap; }}
  th {{ font-size: 12px; color: #888; font-weight: 600; }}
  td.models {{ white-space: normal; font-size: 12px; color: #888; }}
  .n {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .muted {{ color: #888; }}
  .error {{ color: #c0392b; white-space: pre-wrap; border: 1px solid #c0392b66;
           border-radius: 8px; padding: 10px; }}
  pre {{ background: #8881; padding: 12px; border-radius: 8px; overflow-x: auto; font-size: 12px; }}
  code {{ font-size: 12px; }}
  footer {{ margin-top: 16px; color: #888; font-size: 12px; }}
</style></head>
<body>
<h1>Claude task tokens</h1>
<form method="get" action="/">
  <label>Tag (spec or spec/task)
    <input type="text" name="tag" value="{tag}" placeholder="e.g. checkout or checkout/T3"></label>
  <label>Project (folder or cwd contains)
    <input type="text" name="project" value="{project}" placeholder="e.g. my-site"></label>
  <label>Since (UTC, inclusive)
    <input type="text" name="since" value="{since}" placeholder="2026-11-01"></label>
  <label>Until (UTC, exclusive)
    <input type="text" name="until" value="{until}" placeholder="2026-12-01"></label>
  <label>Idle threshold
    <input type="text" name="idle" value="{idle}" placeholder="30m"></label>
  <div class="checks">
    <label><input type="checkbox" name="by_phase" {c_by_phase}> by phase</label>
    <label><input type="checkbox" name="allocate_overhead" {c_alloc}> allocate overhead</label>
    <label><input type="checkbox" name="tagged_only" {c_tagged}> tagged only</label>
  </div>
  <div><button type="submit">Run</button></div>
</form>
{result}
<footer>Runs <code>task_tokens.py</code> unchanged. Equivalent command:
<code>{cmd}</code></footer>
</body></html>
"""


def render_page(q: dict) -> str:
    def get(name: str) -> str:
        return (q.get(name, [""])[0] or "").strip()

    submitted = "tag" in q or "since" in q or "until" in q or "idle" in q \
        or "project" in q or "by_phase" in q or "allocate_overhead" in q \
        or "tagged_only" in q
    extra = build_args(q)
    cmd_text = "python3 task_tokens.py " + " ".join(extra)

    result = ""
    if submitted:
        try:
            js = run_script([*extra, "--format", "json"])
            if js.returncode != 0:
                result = f'<div class=error>{html.escape(js.stderr or js.stdout)}</div>'
            else:
                data = json.loads(js.stdout)
                rows = data["rows"]
                txt = run_script(extra)
                text_out = txt.stdout if txt.returncode == 0 else txt.stderr
                result = (
                    f"<p class=muted>Prices as of {html.escape(data['prices_as_of'])}. "
                    "Cost is an API-equivalent estimate; Pro/Max plans are not billed per token.</p>"
                    + render_totals(rows)
                    + f'<div class=table-wrap>{render_rows(rows)}</div>'
                    + "<details style='margin-top:16px'><summary>Text output "
                      "(includes spec subtotals and TOTAL with real elapsed time)</summary>"
                    + f"<pre>{html.escape(text_out)}</pre></details>"
                )
        except subprocess.TimeoutExpired:
            result = f'<div class=error>Timed out after {TIMEOUT_SECONDS} seconds.</div>'
        except (json.JSONDecodeError, KeyError) as e:
            result = f'<div class=error>Could not read script output: {html.escape(str(e))}</div>'

    return PAGE.format(
        tag=html.escape(get("tag"), quote=True),
        project=html.escape(get("project"), quote=True),
        since=html.escape(get("since"), quote=True),
        until=html.escape(get("until"), quote=True),
        idle=html.escape(get("idle") or "30m", quote=True),
        c_by_phase="checked" if get("by_phase") == "on" else "",
        c_alloc="checked" if get("allocate_overhead") == "on" else "",
        c_tagged="checked" if get("tagged_only") == "on" else "",
        result=result,
        cmd=html.escape(cmd_text),
    )


# ---------- HTTP ----------

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (name required by http.server)
        url = urlparse(self.path)
        if url.path not in ("/", "/index.html"):
            self.send_error(404, "Not found")
            return
        q = parse_qs(url.query, keep_blank_values=True)
        body = render_page(q).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Serving on http://{args.host}:{args.port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
