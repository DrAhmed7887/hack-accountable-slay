"""Command line: demo | reconcile | benchmark | export-web-data."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import formulary as F
from .mimic_loader import REPO_ROOT, default_outage, load_stays, showcase_stays
from .models import PaperMARNote
from .shard3_actions import ReconciliationEngine


def _engine_for(stay, out) -> ReconciliationEngine:
    counter = {"n": 0}

    def clock() -> str:
        counter["n"] += 1
        return "2026-01-01T00:%02d:%02d" % (counter["n"] // 60 % 60, counter["n"] % 60)

    eng = ReconciliationEngine(clock=clock)
    eng.trigger_outage(stay.stay_id, out["t_down"], out["t_up"])
    return eng


def run_notes(stay, notes: List[str], data_dir=None) -> dict:
    out = default_outage(stay)
    eng = _engine_for(stay, out)
    results = []
    for i, text in enumerate(notes, start=1):
        r = eng.process_paper_note(PaperMARNote("N%d" % i, stay.stay_id, text, "demo_rn"),
                                   stay.doses, out["reference_date"])
        results.append(r.to_dict())
    ok, n = eng.verify_audit_chain()
    return {"stay_id": stay.stay_id, "outage": out, "results": results, "audit_chain_ok": ok, "audit_entries": n}


def cmd_demo(args) -> int:
    stays = load_stays(args.data_dir)
    stay = showcase_stays(stays)[0]
    out = default_outage(stay)
    pre = next(d for d in stay.doses if d.canonical_drug)
    hhmm = out["t_down"][11:16]
    notes = ["%s 4 mg IV %s" % ("MSO4" if pre.canonical_drug == "morphine" else pre.canonical_drug, hhmm),
             "Zofran 4 IV %s" % hhmm, "morphine ?mg IV", "pt given insulin earlier"]
    print(json.dumps(run_notes(stay, notes), indent=2))
    print("\nChartLock research prototype; all clinical rules are %s." % F.SIGN_OFF_STATUS, file=sys.stderr)
    return 0


def cmd_reconcile(args) -> int:
    stays = load_stays(args.data_dir)
    stay = stays.get(args.stay_id)
    if stay is None:
        print("unknown stay_id", file=sys.stderr)
        return 2
    print(json.dumps(run_notes(stay, args.note), indent=2))
    return 0


def _load_benchmark():
    path = REPO_ROOT / "eval" / "run_benchmark.py"
    spec = importlib.util.spec_from_file_location("run_benchmark", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["run_benchmark"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def cmd_benchmark(args) -> int:
    argv = ["--seed", str(args.seed)] + (["--check"] if args.check else [])
    return _load_benchmark().main(argv)


def cmd_export(args) -> int:
    stays = load_stays(args.data_dir)
    payload = []
    for stay in showcase_stays(stays):
        out = default_outage(stay)
        hhmm = out["t_down"][11:16]
        pre = [d for d in stay.doses if d.canonical_drug]
        focus = pre[0]
        spec = F.SPECS[focus.canonical_drug]
        brand = (spec.brands or spec.abbreviations or (spec.canonical,))[0]
        dose, unit, route = F.typical_dose(focus.canonical_drug)
        notes = ["%s %g %s %s %s" % (brand, dose, unit, route, hhmm),
                 "%s ?mg %s" % (focus.canonical_drug, route),
                 "Zofran 4 mg IV %s" % hhmm if focus.canonical_drug != "ondansetron" else "Tylenol 650 mg PO %s" % hhmm]
        run = run_notes(stay, notes)
        payload.append({"stay_id": stay.stay_id, "acuity": stay.acuity, "pre_outage_doses": [d.to_dict() for d in pre],
                        "outage": run["outage"], "paper_notes": notes, "results": run["results"],
                        "audit_chain_ok": run["audit_chain_ok"]})
    doc = {"dataset": "MIMIC-IV-ED Demo v2.2 (ODbL-1.0)", "sign_off_status": F.SIGN_OFF_STATUS,
           "research_prototype": True, "stays": payload}
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    print("wrote %s (%d stays)" % (out_path, len(payload)))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="downtime-guard", description="ChartLock: fail-closed paper MAR reconciliation after an EHR outage.")
    p.add_argument("--data-dir", default=None)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo").set_defaults(fn=cmd_demo)
    r = sub.add_parser("reconcile")
    r.add_argument("--stay-id", required=True)
    r.add_argument("--note", action="append", required=True)
    r.set_defaults(fn=cmd_reconcile)
    b = sub.add_parser("benchmark")
    b.add_argument("--seed", type=int, default=42)
    b.add_argument("--check", action="store_true")
    b.set_defaults(fn=cmd_benchmark)
    e = sub.add_parser("export-web-data")
    e.add_argument("--out", default=str(REPO_ROOT / "web" / "data" / "showcase.json"))
    e.set_defaults(fn=cmd_export)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
