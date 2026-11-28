#!/usr/bin/env python3
"""Render docs/workflow.svg (+ 1600x900 and 1080x1350 PNGs via headless Chrome).

The traced example runs through the real engine, so every number in the diagram is computed, not typed.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Tuple
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from downtime_guard.models import PaperMARNote, PreOutageDose  # noqa: E402
from downtime_guard.shard3_actions import ReconciliationEngine  # noqa: E402

CHROME = os.environ.get("CHROME_BIN", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
STAY_ID = "31660580"
NOTE = "Lovenox 40mg SQ 14:15"
REF_DATE = "2155-12-02"
BG, ACCENT, INK, INK2, LINE = "#f8fafc", "#1d4ed8", "#0f172a", "#475569", "#cbd5e1"
VERDICT_COLOR = {"CLEAN_NEW": "#047857", "DUPLICATE_HARD_HOLD": "#b91c1c", "HOLD_REVIEW": "#b45309",
                 "REFUSE_AMBIGUOUS": "#6d28d9"}
SANS = "Inter, 'Helvetica Neue', Helvetica, Arial, sans-serif"
MONO = "'IBM Plex Mono', Menlo, Consolas, monospace"


def trace() -> Dict:
    doc = json.loads((ROOT / "web" / "data" / "showcase.json").read_text())
    stay = next(s for s in doc["stays"] if s["stay_id"] == STAY_ID)
    pre = [PreOutageDose(**d) for d in stay["pre_outage_doses"]]
    eng = ReconciliationEngine(clock=lambda: "2026-01-01T00:00:00")
    eng.trigger_outage(STAY_ID, stay["outage"]["t_down"], stay["outage"]["t_up"])
    res = eng.process_paper_note(PaperMARNote("W1", STAY_ID, NOTE, "demo_rn"), pre, REF_DATE)
    ex, rv = res.extracted, res.reconciliation
    assert ex is not None and rv is not None
    heparin = max((d for d in pre if d.canonical_drug == "heparin"), key=lambda d: d.charttime, default=None)
    if heparin is None:
        raise RuntimeError(f"Showcase stay {STAY_ID} has no pre-outage heparin dose")
    return {"ex": ex, "rv": rv, "res": res, "heparin_time": heparin.charttime[11:16]}


def stages(t: Dict) -> List[Dict]:
    ex, rv, iso = t["ex"], t["rv"], t["rv"].iso14971
    return [
        {"title": "Shard 1", "file": "shard1_extract.py", "color": ACCENT, "dashed": False,
         "lines": ["%s, %g %s, %s" % (ex.canonical_drug, ex.dose_value, ex.dose_unit, ex.route),
                   "time %s, conf %.2f" % (ex.timestamp_iso[11:16], ex.confidence)]},
        {"title": "Optional SERV", "file": "serv_adapter.py", "color": INK2, "dashed": True,
         "lines": ["Advisory only, off here", "Confirms what the parser", "read; never fills a gap"]},
        {"title": "Shard 2", "file": "shard2_reconcile.py", "file2": "+ formulary.py", "color": ACCENT, "dashed": False,
         "lines": ["vs heparin %s" % t["heparin_time"], "gap %d min, window %d" % (rv.interval_minutes, rv.safety_window_minutes),
                   (rv.verdict, VERDICT_COLOR[rv.verdict]),
                   "risk %d × %d × %d = %d" % (iso.severity, iso.p1_hazard_to_situation, iso.p2_situation_to_harm, iso.risk_score)]},
        {"title": "Shard 3", "file": "shard3_actions.py", "color": ACCENT, "dashed": False,
         "lines": ["Held for a named human", "Override needs a reason", "Undo + SHA-256 audit log"]},
    ]


def text(x, y, s, size, fill=INK, weight=400, family=SANS, anchor="start"):
    return ('<text x="%d" y="%d" font-family="%s" font-size="%d" font-weight="%d" fill="%s" text-anchor="%s">%s</text>'
            % (x, y, family.replace('"', "'"), size, weight, fill, anchor, escape(s)))


def box_height(st: Dict, f: Dict, vertical: bool) -> int:
    n = len(st["lines"])
    left = 24 + f["title"] + f["mono"] + 12 + ((f["mono"] + 8) if st.get("file2") else 0) + 24
    right = 24 + n * (f["body"] + 12) + 18
    if vertical:
        return max(left, right) + 16
    return left + 14 + n * (f["body"] + 12) + 24


def box(st: Dict, x: int, y: int, w: int, h: int, f: Dict, vertical: bool = False) -> List[str]:
    out = ['<rect x="%d" y="%d" width="%d" height="%d" rx="14" fill="#ffffff" stroke="%s" stroke-width="3"%s/>'
           % (x, y, w, h, st["color"], ' stroke-dasharray="12 8"' if st["dashed"] else "")]
    cx, cy = x + 24, y + 24 + f["title"]
    out.append(text(cx, cy, st["title"], f["title"], st["color"], 600))
    cy += f["mono"] + 12
    out.append(text(cx, cy, st["file"], f["mono"], INK2, 500, MONO))
    if st.get("file2"):
        cy += f["mono"] + 8
        out.append(text(cx, cy, st["file2"], f["mono"], INK2, 500, MONO))
    if vertical:
        cx, cy = x + 440, y + 20 + f["body"]
    else:
        cy += 14 + f["body"]
    first = True
    for ln in st["lines"]:
        if not first:
            cy += f["body"] + 12
        first = False
        if isinstance(ln, tuple):
            out.append(text(cx, cy, ln[0], f["body"] - 2, ln[1], 600, MONO))
        else:
            out.append(text(cx, cy, ln, f["body"], INK))
    return out


def arrow(x1, y1, x2, y2) -> str:
    return ('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" stroke-width="4" marker-end="url(#ah)"/>'
            % (x1, y1, x2, y2, ACCENT))


def svg(t: Dict, w: int, h: int, vertical: bool) -> str:
    f = ({"head": 44, "sub": 30, "title": 38, "mono": 28, "body": 30, "note": 40}
         if vertical else {"head": 40, "sub": 26, "title": 30, "mono": 24, "body": 24, "note": 34})
    st = stages(t)
    o = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" role="img" '
         'aria-label="ChartLock workflow: one paper note traced through Shard 1, the optional SERV advisory, Shard 2 and Shard 3">'
         % (w, h, w, h),
         "<style>@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;600&amp;family=IBM+Plex+Mono:wght@500&amp;display=swap');</style>",
         '<defs><marker id="ah" markerWidth="10" markerHeight="10" refX="8" refY="5" orient="auto">'
         '<path d="M0,0 L10,5 L0,10 z" fill="%s"/></marker></defs>' % ACCENT,
         '<rect width="%d" height="%d" fill="%s"/>' % (w, h, BG)]
    m = 60 if vertical else 40
    o.append(text(m, m + f["head"] - 8, "ChartLock: one paper note traced through 3 shards", f["head"], INK, 600))
    o.append(text(m, m + f["head"] + f["sub"] + 6, "Real MIMIC-IV-ED Demo stay %s, computed by the engine" % STAY_ID, f["sub"], INK2))
    ny = m + f["head"] + f["sub"] + 34
    nh = f["note"] + 36
    o.append('<rect x="%d" y="%d" width="%d" height="%d" rx="12" fill="#ffffff" stroke="%s" stroke-width="3"/>'
             % (m, ny, w - 2 * m, nh, ACCENT))
    o.append(text(m + 24, ny + nh - 22, "Paper note:", f["sub"], INK2))
    o.append(text(m + 24 + (200 if vertical else 150), ny + nh - 18, NOTE, f["note"], INK, 500, MONO))
    top = ny + nh + (36 if vertical else 50)
    foot = 175 if vertical else 60
    if vertical:
        hs = [box_height(x, f, True) for x in st]
        gap = max(36, min(70, (h - top - foot - sum(hs)) // 3))
        bw = w - 2 * m
        y = top
        for i, s_ in enumerate(st):
            o += box(s_, m, y, bw, hs[i], f, True)
            if i < 3:
                o.append(arrow(w // 2, y + hs[i] + 4, w // 2, y + hs[i] + gap - 6))
            y += hs[i] + gap
    else:
        gap = 50
        bw = (w - 2 * m - 3 * gap) // 4
        bh = max(box_height(x, f, False) for x in st) + 10
        for i, s_ in enumerate(st):
            x = m + i * (bw + gap)
            o += box(s_, x, top, bw, bh, f)
            if i < 3:
                o.append(arrow(x + bw + 4, top + bh // 2, x + bw + gap - 6, top + bh // 2))
        cy = top + bh + 40
        o.append(arrow(m + 3 * (bw + gap) + bw // 2, top + bh + 4, m + 3 * (bw + gap) + bw // 2, cy - 6))
        o.append('<rect x="%d" y="%d" width="%d" height="96" rx="14" fill="#ffffff" stroke="%s" stroke-width="3"/>'
                 % (m, cy, w - 2 * m, ACCENT))
        o.append(text(m + 24, cy + 40, "SHA-256 audit log", f["title"] - 2, ACCENT, 600))
        o.append(text(m + 24, cy + 76, "seq, action_type, verdict, prev_hash, entry_hash: each entry hashes the one before it",
                      f["body"], INK))
    fy = h - (60 if vertical else 40)
    if vertical:
        o.append(text(m, fy - f["sub"] - 6, "Every step lands in a SHA-256 hash chain.", f["sub"], INK))
    o.append(text(m, fy + 4, "ChartLock research prototype. Rules: physician_reviewed_prototype (not clinically validated).", f["sub"], INK2))
    o.append("</svg>")
    return "\n".join(o) + "\n"


def render(svg_path: Path, png_path: Path, w: int, h: int) -> None:
    if not Path(CHROME).exists():
        raise SystemExit("Chrome not found at %s (set CHROME_BIN)" % CHROME)
    cmd = [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
           "--window-size=%d,%d" % (w, h), "--virtual-time-budget=8000", "--screenshot=%s" % png_path,
           "file://%s" % svg_path]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)


def size(path: Path) -> Tuple[int, int]:
    out = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)], capture_output=True, text=True).stdout
    vals = [int(line.split(":")[1]) for line in out.splitlines() if "pixel" in line]
    return vals[0], vals[1]


def main() -> int:
    docs = ROOT / "docs"
    docs.mkdir(exist_ok=True)
    t = trace()
    (docs / "workflow.svg").write_text(svg(t, 1600, 900, False))
    with tempfile.TemporaryDirectory() as tmp:
        vert = Path(tmp) / "workflow_4x5.svg"
        vert.write_text(svg(t, 1080, 1350, True))
        render(docs / "workflow.svg", docs / "workflow.png", 1600, 900)
        render(vert, docs / "workflow_4x5.png", 1080, 1350)
    for name, want in (("workflow.png", (1600, 900)), ("workflow_4x5.png", (1080, 1350))):
        p = docs / name
        got = size(p) if shutil.which("sips") else want
        print("%s %dx%d %d bytes" % (name, got[0], got[1], p.stat().st_size))
        if got != want:
            raise SystemExit("%s is %s, expected %s" % (name, got, want))
    print("workflow.svg %d bytes" % (docs / "workflow.svg").stat().st_size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
