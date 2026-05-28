#!/usr/bin/env python3
"""
iCloud Download Dashboard — live-refresh web UI
================================================
Serves the same charts and tables as report.py from a local HTTP server.
The page auto-refreshes every 60 seconds so you can watch download
progress in real time without regenerating HTML files manually.

Usage:
    python dashboard.py --db C:\\DownloadFromICloud\\icloud_download_state.db
    python dashboard.py --db C:\\DownloadFromICloud\\icloud_download_state.db --port 9090
"""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

# Re-use all data-loading, stats and chart logic from report.py
from report import (
    load,
    compute_summary,
    build_html,
    chart_status_donut,
    chart_by_year,
    chart_by_month,
    chart_file_types,
    chart_size_distribution,
    chart_errors,
    chart_download_timeline,
)

REFRESH_SECS = 60

# Matplotlib is not thread-safe; serialise chart generation
_render_lock = threading.Lock()


# ── Live HTML wrapper ─────────────────────────────────────────────────────────

_REFRESH_SNIPPET = f"""
  <!-- ── auto-refresh bar ── -->
  <div style="
      position:fixed;bottom:0;left:0;right:0;
      background:#1e293b;border-top:1px solid #334155;
      padding:.55rem 1.5rem;display:flex;align-items:center;gap:1rem;
      font-size:.82rem;color:#94a3b8;z-index:9999">
    <span>Auto-refresh in
      <strong id="cd" style="color:#e2e8f0;min-width:2.5ch;display:inline-block">
        {REFRESH_SECS}s
      </strong>
    </span>
    <div style="flex:1;background:#0f172a;border-radius:9999px;height:4px;overflow:hidden">
      <div id="bar"
           style="height:100%;background:#6366f1;border-radius:9999px;
                  width:100%;transition:width 1s linear"></div>
    </div>
    <button onclick="location.reload()"
            style="background:#6366f1;color:#fff;border:none;
                   border-radius:.4rem;padding:.3rem .85rem;
                   cursor:pointer;font-size:.8rem">
      Refresh now
    </button>
  </div>
  <!-- bottom padding so last content isn't hidden behind the bar -->
  <div style="height:3rem"></div>
  <script>
    (function() {{
      const TOTAL = {REFRESH_SECS};
      let secs = TOTAL;
      const cd  = document.getElementById('cd');
      const bar = document.getElementById('bar');
      setInterval(function() {{
        secs--;
        cd.textContent  = secs + 's';
        bar.style.width = (secs / TOTAL * 100) + '%';
        if (secs <= 0) location.reload();
      }}, 1000);
    }})();
  </script>
"""


def _build_live_html(db_path: Path) -> str:
    """Load DB, render charts, and return full HTML with the refresh bar."""
    rows   = load(db_path)
    s      = compute_summary(rows)
    charts = {
        "donut":    chart_status_donut(rows),
        "year":     chart_by_year(rows),
        "month":    chart_by_month(rows),
        "types":    chart_file_types(rows),
        "sizes":    chart_size_distribution(rows),
        "timeline": chart_download_timeline(rows),
        "errors":   chart_errors(rows),
    }
    base = build_html(db_path, rows, s, charts)
    # Inject the refresh bar just before </body>
    return base.replace("</body>", _REFRESH_SNIPPET + "\n</body>", 1)


# ── HTTP handler ──────────────────────────────────────────────────────────────

class _Handler(BaseHTTPRequestHandler):
    """Single-file HTTP handler — every GET to / regenerates the dashboard."""

    db_path: Path  # assigned on the class before the server starts

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        if self.path != "/":
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not found")
            return

        try:
            with _render_lock:
                html = _build_live_html(self.db_path)
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type",   "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control",  "no-store")
            self.end_headers()
            self.wfile.write(body)

        except Exception as exc:  # noqa: BLE001
            msg = f"<pre style='color:red'>Error generating report:\n{exc}</pre>".encode()
            self.send_response(500)
            self.send_header("Content-Type",   "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)

    def log_message(self, fmt: str, *args: object) -> None:  # suppress default access log
        pass


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    p = argparse.ArgumentParser(
        description="Live-refresh iCloud download dashboard",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--db",   required=True, help="Path to icloud_download_state.db")
    p.add_argument("--port", type=int, default=8080, help="Local HTTP port (default: 8080)")
    args = p.parse_args()

    db_path = Path(args.db).expanduser().resolve()
    if not db_path.exists():
        print(f"Database not found: {db_path}", file=sys.stderr)
        sys.exit(1)

    _Handler.db_path = db_path

    server = HTTPServer(("127.0.0.1", args.port), _Handler)
    url    = f"http://127.0.0.1:{args.port}"

    print(f"Dashboard  →  {url}")
    print(f"Database   →  {db_path}")
    print(f"Refreshes every {REFRESH_SECS}s automatically.")
    print("Press Ctrl+C to stop.\n")

    threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
