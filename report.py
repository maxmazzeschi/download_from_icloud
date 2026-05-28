#!/usr/bin/env python3
"""
iCloud Download Report Generator
==================================
Reads the icloud_download_state.db SQLite database and produces a
self-contained HTML report with charts and tables.

Requirements:
    pip install matplotlib

Usage:
    python report.py --db C:\\DownloadFromICloud\\icloud_download_state.db
    python report.py --db C:\\DownloadFromICloud\\icloud_download_state.db --output report.html
"""

from __future__ import annotations

import argparse
import base64
import io
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

# ── Dependency check ──────────────────────────────────────────────────────────

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.patches as mpatches
    from matplotlib.ticker import MaxNLocator
except ImportError:
    print("matplotlib is required. Run: pip install matplotlib")
    sys.exit(1)

# ── Colour palette ────────────────────────────────────────────────────────────

PALETTE = {
    "pending":     "#94a3b8",
    "downloading": "#60a5fa",
    "downloaded":  "#34d399",
    "verified":    "#10b981",
    "deleted":     "#6366f1",
    "failed":      "#f87171",
}
ACCENT   = "#6366f1"
BG_CHART = "#1e293b"
FG_CHART = "#e2e8f0"
GRID_CLR = "#334155"

plt.rcParams.update({
    "figure.facecolor":  BG_CHART,
    "axes.facecolor":    BG_CHART,
    "axes.edgecolor":    GRID_CLR,
    "axes.labelcolor":   FG_CHART,
    "axes.titlecolor":   FG_CHART,
    "text.color":        FG_CHART,
    "xtick.color":       FG_CHART,
    "ytick.color":       FG_CHART,
    "grid.color":        GRID_CLR,
    "grid.linewidth":    0.6,
    "font.family":       "sans-serif",
    "font.size":         10,
})

# ── Data loading ──────────────────────────────────────────────────────────────

def load(db_path: Path) -> list[dict[str, Any]]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM photos").fetchall()
    conn.close()
    return [dict(r) for r in rows]

# ── Chart helpers ─────────────────────────────────────────────────────────────

def _fig_to_b64(fig: plt.Figure) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", dpi=130)
    plt.close(fig)
    buf.seek(0)
    return base64.b64encode(buf.read()).decode()


def _img(b64: str, alt: str = "") -> str:
    return f'<img src="data:image/png;base64,{b64}" alt="{alt}" class="chart">'


# ── Individual charts ─────────────────────────────────────────────────────────

def chart_status_donut(rows: list[dict]) -> str:
    counts = Counter(r["status"] for r in rows)
    labels = list(counts.keys())
    values = [counts[l] for l in labels]
    colors = [PALETTE.get(l, "#94a3b8") for l in labels]

    fig, ax = plt.subplots(figsize=(5, 4))
    wedges, _ = ax.pie(
        values, colors=colors, startangle=140,
        wedgeprops={"width": 0.55, "edgecolor": BG_CHART, "linewidth": 2},
    )
    total = sum(values)
    ax.text(0, 0, f"{total:,}\ntotal", ha="center", va="center",
            fontsize=13, fontweight="bold", color=FG_CHART)
    ax.legend(
        wedges,
        [f"{l}  {counts[l]:,}" for l in labels],
        loc="lower center", bbox_to_anchor=(0.5, -0.18),
        ncol=2, frameon=False, fontsize=8.5,
    )
    ax.set_title("Status Distribution", pad=10)
    fig.tight_layout()
    return _fig_to_b64(fig)


def chart_by_year(rows: list[dict]) -> str:
    year_counts: Counter = Counter()
    for r in rows:
        raw = r.get("asset_date") or ""
        if raw and raw[:4].isdigit():
            year_counts[raw[:4]] += 1

    if not year_counts:
        return ""

    years  = sorted(year_counts)
    values = [year_counts[y] for y in years]

    fig, ax = plt.subplots(figsize=(max(6, len(years) * 0.55), 3.8))
    bars = ax.bar(years, values, color=ACCENT, width=0.6, zorder=3)
    ax.bar_label(bars, fmt="%d", padding=3, fontsize=8, color=FG_CHART)
    ax.set_xlabel("Year")
    ax.set_ylabel("Photos / Videos")
    ax.set_title("Items by Shooting Year")
    ax.yaxis.set_major_locator(MaxNLocator(integer=True))
    ax.grid(axis="y", zorder=0)
    fig.tight_layout()
    return _fig_to_b64(fig)


def chart_by_month(rows: list[dict]) -> str:
    month_counts: Counter = Counter()
    for r in rows:
        raw = r.get("asset_date") or ""
        if raw and len(raw) >= 7 and raw[:4].isdigit():
            month_counts[raw[:7]] += 1

    if not month_counts:
        return ""

    months = sorted(month_counts)
    values = [month_counts[m] for m in months]

    fig, ax = plt.subplots(figsize=(max(8, len(months) * 0.35), 3.8))
    ax.fill_between(range(len(months)), values, alpha=0.35, color=ACCENT)
    ax.plot(range(len(months)), values, color=ACCENT, linewidth=1.8, zorder=3)
    step = max(1, len(months) // 18)
    ax.set_xticks(range(0, len(months), step))
    ax.set_xticklabels([months[i] for i in range(0, len(months), step)],
                       rotation=45, ha="right", fontsize=7.5)
    ax.set_ylabel("Items")
    ax.set_title("Items by Shooting Month")
    ax.grid(axis="y", zorder=0)
    fig.tight_layout()
    return _fig_to_b64(fig)


def chart_file_types(rows: list[dict]) -> str:
    ext_counts: Counter = Counter()
    for r in rows:
        name = r.get("filename") or ""
        ext  = Path(name).suffix.upper() if name else "?"
        if not ext:
            ext = "(none)"
        ext_counts[ext] += 1

    top = ext_counts.most_common(15)
    labels = [t[0] for t in top]
    values = [t[1] for t in top]

    fig, ax = plt.subplots(figsize=(5.5, max(3.5, len(top) * 0.38)))
    bars = ax.barh(labels[::-1], values[::-1], color=ACCENT, height=0.65, zorder=3)
    ax.bar_label(bars, fmt="%d", padding=4, fontsize=8.5, color=FG_CHART)
    ax.set_xlabel("Count")
    ax.set_title("File Types (top 15)")
    ax.grid(axis="x", zorder=0)
    fig.tight_layout()
    return _fig_to_b64(fig)


def chart_size_distribution(rows: list[dict]) -> str:
    sizes_mb = [
        r["icloud_size"] / (1024 * 1024)
        for r in rows
        if r.get("icloud_size") and r["icloud_size"] > 0
    ]
    if not sizes_mb:
        return ""

    fig, ax = plt.subplots(figsize=(5.5, 3.5))
    ax.hist(sizes_mb, bins=50, color=ACCENT, edgecolor=BG_CHART, linewidth=0.4, zorder=3)
    ax.set_xlabel("File size (MB)")
    ax.set_ylabel("Count")
    ax.set_title("File Size Distribution")
    ax.grid(axis="y", zorder=0)
    fig.tight_layout()
    return _fig_to_b64(fig)


def chart_errors(rows: list[dict]) -> str:
    failed = [r for r in rows if r["status"] == "failed" and r.get("last_error")]
    if not failed:
        return ""

    # Bucket errors by first meaningful word/phrase
    bucket: Counter = Counter()
    for r in failed:
        err = (r["last_error"] or "").strip()
        # Take up to 60 chars as the key
        key = err[:60] + ("…" if len(err) > 60 else "")
        bucket[key] += 1

    top = bucket.most_common(10)
    labels = [t[0] for t in top]
    values = [t[1] for t in top]

    fig, ax = plt.subplots(figsize=(7, max(3, len(top) * 0.45)))
    bars = ax.barh(
        [f"{l[:55]}…" if len(l) > 55 else l for l in labels[::-1]],
        values[::-1],
        color="#f87171", height=0.6, zorder=3,
    )
    ax.bar_label(bars, fmt="%d", padding=4, fontsize=8.5, color=FG_CHART)
    ax.set_xlabel("Count")
    ax.set_title("Top Error Messages (failed files)")
    ax.grid(axis="x", zorder=0)
    fig.tight_layout()
    return _fig_to_b64(fig)


def chart_download_timeline(rows: list[dict]) -> str:
    """Downloads completed per day (using updated_at for verified/deleted rows)."""
    day_counts: Counter = Counter()
    for r in rows:
        if r["status"] in ("verified", "deleted"):
            ts = r.get("updated_at") or ""
            if ts and len(ts) >= 10:
                day_counts[ts[:10]] += 1

    if not day_counts:
        return ""

    days   = sorted(day_counts)
    values = [day_counts[d] for d in days]

    fig, ax = plt.subplots(figsize=(max(6, len(days) * 0.6), 3.5))
    ax.bar(days, values, color="#34d399", width=0.6, zorder=3)
    ax.set_ylabel("Files verified")
    ax.set_title("Downloads Completed per Day")
    ax.set_xticklabels(days, rotation=45, ha="right", fontsize=8)
    ax.grid(axis="y", zorder=0)
    fig.tight_layout()
    return _fig_to_b64(fig)


# ── Summary stats ─────────────────────────────────────────────────────────────

def compute_summary(rows: list[dict]) -> dict:
    total        = len(rows)
    by_status    = Counter(r["status"] for r in rows)
    done         = by_status.get("verified", 0) + by_status.get("deleted", 0)
    failed       = by_status.get("failed", 0)
    pending      = total - done - failed - by_status.get("downloading", 0)

    total_bytes  = sum(r["icloud_size"] or 0 for r in rows)
    done_bytes   = sum(r["local_size"]  or 0 for r in rows
                       if r["status"] in ("verified", "deleted"))

    ext_counts   = Counter(
        Path(r["filename"]).suffix.upper() for r in rows if r.get("filename")
    )

    oldest = newest = None
    for r in rows:
        d = (r.get("asset_date") or "")[:10]
        if d and len(d) == 10:
            if oldest is None or d < oldest:
                oldest = d
            if newest is None or d > newest:
                newest = d

    return dict(
        total=total, done=done, failed=failed, pending=pending,
        by_status=dict(by_status),
        total_gb=total_bytes / (1024 ** 3),
        done_gb=done_bytes   / (1024 ** 3),
        ext_counts=ext_counts,
        oldest=oldest or "—",
        newest=newest or "—",
        pct_done=round(done / total * 100, 1) if total else 0,
    )


# ── HTML helpers ──────────────────────────────────────────────────────────────

def _card(label: str, value: str, sub: str = "", color: str = ACCENT) -> str:
    return f"""
    <div class="card">
      <div class="card-value" style="color:{color}">{value}</div>
      <div class="card-label">{label}</div>
      {'<div class="card-sub">' + sub + '</div>' if sub else ''}
    </div>"""


def _table_failed(rows: list[dict], limit: int = 100) -> str:
    failed = [r for r in rows if r["status"] == "failed"]
    if not failed:
        return "<p style='color:#94a3b8'>No failed files.</p>"

    failed.sort(key=lambda r: r.get("error_count") or 0, reverse=True)
    header = "<tr><th>#</th><th>Filename</th><th>Errors</th><th>Last Error</th></tr>"
    body = ""
    for i, r in enumerate(failed[:limit], 1):
        err = (r.get("last_error") or "").replace("<", "&lt;")[:120]
        body += (
            f"<tr><td>{i}</td>"
            f"<td class='mono'>{r['filename']}</td>"
            f"<td class='num'>{r.get('error_count', 0)}</td>"
            f"<td class='err'>{err}</td></tr>"
        )
    note = f"<p class='note'>Showing {min(len(failed), limit)} of {len(failed)} failed files.</p>"
    return note + f"<table>{header}{body}</table>"


def _table_status_breakdown(by_status: dict) -> str:
    rows_html = ""
    for status in ("deleted", "verified", "downloaded", "downloading", "failed", "pending"):
        cnt = by_status.get(status, 0)
        if cnt == 0:
            continue
        color = PALETTE.get(status, "#94a3b8")
        rows_html += (
            f"<tr>"
            f"<td><span class='badge' style='background:{color}'>{status}</span></td>"
            f"<td class='num'>{cnt:,}</td>"
            f"</tr>"
        )
    return f"<table><tr><th>Status</th><th>Count</th></tr>{rows_html}</table>"


# ── HTML template ─────────────────────────────────────────────────────────────

CSS = """
*, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
body   { font-family: system-ui, sans-serif; background: #0f172a; color: #e2e8f0; padding: 2rem 1.5rem; }
h1     { font-size: 1.75rem; font-weight: 700; margin-bottom: .25rem; }
h2     { font-size: 1.1rem; font-weight: 600; color: #94a3b8; margin: 2rem 0 1rem; border-bottom: 1px solid #1e293b; padding-bottom: .4rem; }
.meta  { color: #64748b; font-size: .85rem; margin-bottom: 2rem; }
.cards { display: flex; flex-wrap: wrap; gap: 1rem; margin-bottom: 2rem; }
.card  { background: #1e293b; border-radius: .75rem; padding: 1.25rem 1.5rem; min-width: 160px; flex: 1; }
.card-value { font-size: 2rem; font-weight: 800; line-height: 1; }
.card-label { font-size: .8rem; color: #94a3b8; margin-top: .4rem; text-transform: uppercase; letter-spacing: .05em; }
.card-sub   { font-size: .78rem; color: #64748b; margin-top: .25rem; }
.progress-bar { background: #1e293b; border-radius: 9999px; height: 10px; overflow: hidden; margin: 1rem 0 2rem; }
.progress-fill { height: 100%; background: linear-gradient(90deg, #10b981, #6366f1); border-radius: 9999px; transition: width .4s; }
.chart-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 1.25rem; }
.chart-box  { background: #1e293b; border-radius: .75rem; padding: 1rem; display: flex; flex-direction: column; align-items: center; }
.chart-box h3 { font-size: .85rem; color: #94a3b8; margin-bottom: .5rem; text-transform: uppercase; letter-spacing: .06em; }
.chart      { max-width: 100%; border-radius: .5rem; }
table  { width: 100%; border-collapse: collapse; font-size: .85rem; background: #1e293b; border-radius: .5rem; overflow: hidden; }
th     { background: #0f172a; color: #94a3b8; font-weight: 600; text-align: left; padding: .6rem .9rem; font-size: .78rem; text-transform: uppercase; letter-spacing: .05em; }
td     { padding: .55rem .9rem; border-top: 1px solid #0f172a; vertical-align: top; }
tr:hover td { background: #263049; }
.num   { text-align: right; font-variant-numeric: tabular-nums; }
.mono  { font-family: monospace; font-size: .82rem; }
.err   { color: #fca5a5; font-size: .78rem; }
.badge { display: inline-block; padding: .15rem .6rem; border-radius: 9999px; font-size: .75rem; font-weight: 600; color: #0f172a; }
.note  { color: #64748b; font-size: .8rem; margin-bottom: .5rem; }
.section { margin-bottom: 2rem; }
"""


def build_html(db_path: Path, rows: list[dict], s: dict, charts: dict) -> str:
    gen_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Summary cards
    cards = (
        _card("Total items",    f"{s['total']:,}",  color="#e2e8f0")
        + _card("Completed",    f"{s['done']:,}",   f"{s['pct_done']}% done", color="#10b981")
        + _card("Failed",       f"{s['failed']:,}", color="#f87171" if s["failed"] else "#94a3b8")
        + _card("Pending",      f"{s['pending']:,}", color="#60a5fa")
        + _card("Downloaded",   f"{s['done_gb']:.2f} GB", "verified locally", color="#34d399")
        + _card("Library size", f"{s['total_gb']:.2f} GB", "iCloud reported", color="#94a3b8")
        + _card("Date range",   s["oldest"], f"→ {s['newest']}", color="#a78bfa")
    )

    # Progress bar
    pct = min(s["pct_done"], 100)
    progress = f"""
    <div class="progress-bar">
      <div class="progress-fill" style="width:{pct}%"></div>
    </div>"""

    def _box(title: str, b64: str) -> str:
        if not b64:
            return ""
        return f'<div class="chart-box"><h3>{title}</h3>{_img(b64)}</div>'

    chart_section = f"""
    <div class="chart-grid">
      {_box("Status overview",          charts.get("donut",    ""))}
      {_box("Items by year",            charts.get("year",     ""))}
      {_box("Items by month",           charts.get("month",    ""))}
      {_box("File types",               charts.get("types",    ""))}
      {_box("File size distribution",   charts.get("sizes",    ""))}
      {_box("Downloads completed/day",  charts.get("timeline", ""))}
      {_box("Top error messages",       charts.get("errors",   ""))}
    </div>"""

    failed_table = _table_failed(rows)
    status_table = _table_status_breakdown(s["by_status"])

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>iCloud Download Report</title>
  <style>{CSS}</style>
</head>
<body>
  <h1>📷 iCloud Download Report</h1>
  <p class="meta">Database: <code>{db_path}</code> &nbsp;·&nbsp; Generated: {gen_time}</p>

  <div class="cards">{cards}</div>
  {progress}

  <h2>Charts</h2>
  {chart_section}

  <h2>Status Breakdown</h2>
  <div class="section">{status_table}</div>

  <h2>Failed Files</h2>
  <div class="section">{failed_table}</div>
</body>
</html>"""


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    p = argparse.ArgumentParser(description="Generate an HTML report from the iCloud download DB")
    p.add_argument("--db",     required=True, help="Path to icloud_download_state.db")
    p.add_argument("--output", default=None,  help="Output HTML file (default: report_<timestamp>.html next to db)")
    args = p.parse_args()

    db_path = Path(args.db).expanduser().resolve()
    if not db_path.exists():
        print(f"Database not found: {db_path}")
        sys.exit(1)

    out_path = (
        Path(args.output).expanduser().resolve()
        if args.output
        else db_path.parent / f"report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.html"
    )

    print("Loading database …")
    rows = load(db_path)
    print(f"  {len(rows):,} records loaded.")

    print("Computing statistics …")
    s = compute_summary(rows)

    print("Rendering charts …")
    charts = {
        "donut":    chart_status_donut(rows),
        "year":     chart_by_year(rows),
        "month":    chart_by_month(rows),
        "types":    chart_file_types(rows),
        "sizes":    chart_size_distribution(rows),
        "timeline": chart_download_timeline(rows),
        "errors":   chart_errors(rows),
    }

    print("Building HTML …")
    html = build_html(db_path, rows, s, charts)
    out_path.write_text(html, encoding="utf-8")

    print(f"\n✓ Report saved to: {out_path}")
    print(f"  Open in browser: start \"{out_path}\"")


if __name__ == "__main__":
    main()
