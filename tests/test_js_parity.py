"""Python vs JavaScript parity: web/engine.js must reproduce the Python engine exactly."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from downtime_guard import formulary as F
from downtime_guard.models import PaperMARNote, PreOutageDose
from downtime_guard.shard1_extract import extract_dose
from downtime_guard.shard3_actions import GuardError, ReconciliationEngine, idempotency_key

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node") or "/opt/homebrew/bin/node"
REF = "2150-03-11"
STAY = "S1"
OUTAGE = [{"stay": STAY, "t_down": "2150-03-11T14:10:00", "t_up": "2150-03-11T18:00:00"}]

pytestmark = pytest.mark.skipif(not Path(NODE).exists(), reason="node not installed")


def pre(label, charttime):
    c = F.normalize_drug(label)
    return {"stay_id": STAY, "charttime": charttime, "raw_name": label, "canonical_drug": c,
            "drug_class": F.drug_class(c), "gsn": "000000", "dose_text": "", "route": ""}


def note(text, token="", stay=None):
    d = {"op": "note", "text": text, "token": token}
    if stay:
        d["stay"] = stay
    return d


def sc(name, pres, steps, outages=None):
    return {"name": name, "stay": STAY, "reference_date": REF, "pre": pres, "steps": steps,
            "outages": OUTAGE if outages is None else outages}


MORPH = pre("Morphine Sulfat 4mg/1mL 1mL VIAL", "2150-03-11 13:41:00")
SCENARIOS = [
    sc("brand_duplicate_hold_reject", [MORPH],
       [note("Duramorph 4 mg IV 14:06", "t1"), {"op": "reject", "id": "ACT-00001", "who": "", "reason": "duplicate"},
        {"op": "reject", "id": "ACT-00001", "who": "rn_a", "reason": "abc"},
        {"op": "reject", "id": "ACT-00001", "who": "rn_a", "reason": "charted 25 min earlier"},
        note("Duramorph 4 mg IV 14:06", "t2"), {"op": "verify"}]),
    sc("clean_new_replay_undo_resubmit", [MORPH],
       [note("Zofran 4 mg IV 14:20", "a"), note("Zofran 4 mg IV 14:20", "b"),
        {"op": "undo", "id": "ACT-00001", "who": "pharm_b", "reason": "entered on wrong stay"},
        {"op": "undo", "id": "ACT-00001", "who": "pharm_b", "reason": "entered on wrong stay"},
        note("Zofran 4 mg IV 14:20", "c")]),
    sc("pyxis_truncation_heparin", [pre("Hepari 25000UNIT/250mL 250mL BAG", "2150-03-11 13:00:00")],
       [note("heparin 5000 units SQ 15:00")]),
    sc("skew_inside_buffer", [pre("Lovenox 40mg/0.4mL SYR", "2150-03-11 02:05:00")],
       [note("lovenox 40 mg SQ 14:20")]),
    sc("skew_exact_boundary", [pre("Lovenox 40mg/0.4mL SYR", "2150-03-11 02:05:00")],
       [note("lovenox 40 mg SQ 14:25")]),
    sc("skew_just_outside", [pre("Lovenox 40mg/0.4mL SYR", "2150-03-11 02:05:00")],
       [note("lovenox 40 mg SQ 14:30")]),
    sc("dextrose_50_variants", [pre("Dextrose 50% 25g/50mL SYR", "2150-03-11 14:00:00")],
       [note("dextrose 50 g IV 14:30"), note("D50 25 g IV 14:30", "x"), note("dextrose 50% 25 g IV 14:30", "y")]),
    sc("ambiguous_12h_time", [MORPH],
       [note("morphine 4 mg IV 2:10"), note("morphine 4 mg IV 2:10 pm"), note("morphine 4 mg IV 02:10")]),
    sc("missing_dose", [MORPH],
       [note("morphine ?mg IV 14:30"), note("morphine IV 14:30"), note("morphine unclear dose 14:30")]),
    sc("out_of_bounds", [],
       [note("morphine 400 mg IV 14:30"), note("heparin 100000 units SQ 14:30"), note("morphine -4 mg IV 14:30"),
        note("heparin 5 mg SQ 14:30"), note("fentanyl 2 mg IV 14:30"),
        note("morphine 25 mg IV 14:30"), note("hydromorphone 6 mg IV 14:30"),
        note("fentanyl 300 mcg IV 14:30"), note("vancomycin 2800 mg IV 14:30")]),
    sc("contradictory", [MORPH],
       [note("morphine 4 mg or hydromorphone 1 mg IV 14:30"), note("morphine 4 mg 6 mg IV 14:30"),
        note("morphine 4 mg 60 IV 14:30")]),
    sc("override_undo_audit_chain", [MORPH],
       [note("Dilaudid 1 mg IV 14:06", "n1"), {"op": "override", "id": "ACT-00001", "who": "rn_a", "reason": "ok"},
        {"op": "override", "id": "ACT-00001", "who": "  ", "reason": "pt reports 9/10 pain"},
        {"op": "override", "id": "ACT-00001", "who": "rn_a", "reason": "pt reports 9/10 pain, approving"},
        note("Zofran 4 mg IV 14:06", "n2"),
        {"op": "undo", "id": "ACT-00001", "who": "pharmacist_b", "reason": "override was premature"},
        {"op": "override", "id": "ACT-00001", "who": "rn_a", "reason": "second try again"},
        {"op": "override", "id": "ACT-00099", "who": "rn_a", "reason": "unknown action"},
        note("Dilaudid 1 mg IV 14:06", "n3"), {"op": "verify"}, {"op": "tamper", "seq": 3}]),
    sc("unknown_stay_refused", [MORPH], [note("morphine 4 mg IV 14:30", "", "NOPE")]),
    sc("unicode_reason_hash", [MORPH],
       [note("Duramorph 4 mg IV 14:06"),
        {"op": "reject", "id": "ACT-00001", "who": "Dr. Müller", "reason": "doppelt gegeben, bitte prüfen ✓ \U0001F600"}]),
    sc("class_overlap_benzo_and_opioid", [pre("LORazepam 2mg/1mL 1mL VIAL", "2150-03-11 14:00:00"), MORPH],
       [note("Valium 5 mg IV 14:30"), note("Dilaudid 1 mg IV 14:30"), note("fentanyl 50 mcg IV 14:30")]),
    sc("typos_and_abbreviations", [MORPH],
       [note("morphin 4 mg IV 14:30"), note("MSO4 4 mg IV 14:30", "z"), note("heprin 5000 units SQ 14:30"),
        note("nitroglyc 0.4 mg SL 14:30")]),
    sc("time_formats", [],
       [note("ketorolac 15 mg IV 2150-03-11 14:30"), note("ketorolac 15 mg IV 2:30 pm", "k2"),
        note("ketorolac 15 mg IV 1430", "k3"), note("0830 ketorolac 15 mg", "k4"), note("ketorolac 15 mg IV 25:70"),
        note("ketorolac 15 mg IV 0:30 am")]),
    sc("no_outage_no_stay", [], [note("morphine 4 mg IV 14:30")], outages=[]),
    sc("prototype_keys_unknown_stay", [MORPH],
       [note("morphine 4 mg IV 14:30", "", "constructor"),
        note("morphine 4 mg IV 14:30", "", "toString"),
        note("morphine 4 mg IV 14:30", "", "__proto__")]),
    sc("bankers_rounding_quarter_min", [pre("Morphine Sulfat 4mg/1mL 1mL VIAL", "2150-03-11 14:19:45")],
       [note("morphine 4 mg IV 14:30")]),
]

EXTRACT_TEXTS = [
    "Lovenox 40mg SQ 14:15", "Duramorph 4 mg IV 14:06", "MSO4 4mg IV 14:06", "morphine ?mg IV", "pt given insulin earlier",
    "dextrose 50 25 g IV 14:30", "D50 25 g 14:30", "morphine 4 mg IV 2:10", "morphine 4 mg IV 2:10 pm",
    "heparin 5000 units SQ 3pm", "zofran 4 IV 14:58", "Tylenol 650 mg PO 14:58", "xqzvtl 5 mg 14:30", "??? 14:30",
    "", "morphine", "morphine 4", "morphine 4 6 mg 14:30", "morphine 400 mg IV 14:30", "morphine -4 mg 14:30",
    "heparin 5 mg SQ 14:30", "morphine 4 mg or hydromorphone 1 mg 14:30", "morphin 4 mg IV 14:30",
    "magnesium sulf 2 g IV 14:30", "pip/tazo 3375 mg IV 14:30", "KCl 20 meq PO 14:30", "insulin regular 6 units SQ 08:15",
    "NTG 0.4 mg SL 14:30", "fentanyl 50 mcg IV 14:30", "fentanyl 0.05 mg IV 14:30", "fentanyl 50 IV 14:30",
    "vancomyci 1 g IV 14:30", "morphine 4 mg IV 2150-03-11 14:30", "morphine 4 mg IV 2150-02-30 14:30",
    "morphine 4 mg IV 13:00 ~ approx", "morphine 4 mg @ 14:30 sq", "ketorolac 15 mg IV 0830", "ketorolac 15 mg 9999",
    "hydromorphone 1 mg IV 14:06, unclear", "lorazepam 1 mg IV 12 pm", "lorazepam 1 mg IV 12:30 am", "enoxaparin 40 mg 13:00 PM",
    "acetaminophen 1 g PO 14:30", "ibuprofen 400mg po 14:30", "heparin flush 100 units IV 14:30",
    "Dilaudid 1 mg IV 14:06 cc", "lactulose 30 cc PO 14:30", "albuterol 2.5 mg neb 14:30", "diazepam .5 mg IV 14:30",
    "morphine 25 mg IV 14:30", "hydromorphone 6 mg IV 14:30", "fentanyl 300 mcg IV 14:30", "vancomycin 2800 mg IV 14:30",
]
NORMALIZE_TEXTS = ["Morphine Sulfat 4mg/1mL 1mL VIAL", "HYDROmorphone (D 1mg/1mL 1mL SYR", "Hepari 25000UNIT/250mL 250mL BAG",
                   "Zofran", "Lovenox", "xyzzy", "", "morphine and heparin", "Magnesium Sulfat 2g", "D50",
                   "Dextrose 50% 25g/50mL SYR", "klor-con", "Nitroglyce 0.4mg"]
SHA_TEXTS = ["", "abc", "a" * 55, "a" * 56, "a" * 63, "a" * 64, "a" * 119, "b" * 1000, "grüße ✓ \U0001F600"]
KEY_ARGS = [[STAY, "morphine", "2150-03-11T14:06:00", 4.0, "mg"], [STAY, "heparin", "2150-03-11T14:14:00", 5000.0, "units"],
            [STAY, "heparin", "2150-03-11T14:15:00", 5000.0, "units"], [STAY, "nitroglycerin", "2150-03-11T14:30:00", 0.4, "SL"],
            ["S2", "fentanyl", "2150-03-11T14:30:00", 2500000.0, None], ["S2", "fentanyl", "2150-03-11T14:30:00", 0.00001, "mg"]]
ISO_ARGS = [[d, v, i, w] for d in ("morphine", "ondansetron", "lorazepam", None, "insulin")
            for v in ("CLEAN_NEW", "HOLD_REVIEW", "DUPLICATE_HARD_HOLD", "REFUSE_AMBIGUOUS")
            for i, w in ((None, None), (10.0, 140), (100.0, 140))]


def py_scenario(c):
    n = {"i": 0}

    def clock():
        n["i"] += 1
        return "2026-01-01T00:%02d:%02d" % (n["i"] // 60 % 60, n["i"] % 60)

    eng = ReconciliationEngine(clock=clock)
    pres = [PreOutageDose(**d) for d in c["pre"]]
    for o in c["outages"]:
        eng.trigger_outage(o["stay"], o["t_down"], o["t_up"])
    trace = []
    for st in c["steps"]:
        try:
            op = st["op"]
            if op == "note":
                r = eng.process_paper_note(PaperMARNote("N", st.get("stay") or c["stay"], st["text"], "rn", st.get("token", "")),
                                           pres, c["reference_date"])
                trace.append({"ok": r.to_dict()})
            elif op == "override":
                trace.append({"ok": eng.approve_override(st["id"], st["who"], st["reason"]).to_dict()})
            elif op == "reject":
                trace.append({"ok": eng.reject_duplicate(st["id"], st["who"], st["reason"]).to_dict()})
            elif op == "undo":
                trace.append({"ok": eng.undo_action(st["id"], st["who"], st["reason"]).to_dict()})
            elif op == "tamper":
                eng.audit_log[st["seq"] - 1].reason = "edited after the fact"
                trace.append({"verify": list(eng.verify_audit_chain())})
            elif op == "verify":
                trace.append({"verify": list(eng.verify_audit_chain())})
        except GuardError as e:
            trace.append({"error": [type(e).__name__, str(e)]})
    return {"trace": trace, "audit_log": [e.to_dict() for e in eng.audit_log], "verify": list(eng.verify_audit_chain()),
            "mar": eng.committed_mar(), "undo_records": [u.to_dict() for u in eng.undo_records]}


@pytest.fixture(scope="module")
def js():
    from api.app import _naive_eval_batch
    naive_notes = ["Morphine Sulfat 4mg/1mL 1mL VIAL 13:41", "Duramorph 4 mg IV 14:06", "Zofran 4 mg IV 14:06",
                   "morphine ?mg IV", "Zofran 4 mg IV 14:06"]
    naive_pre_dicts = [MORPH]
    naive_pre = [PreOutageDose(**d) for d in naive_pre_dicts]
    naive_guard = py_scenario(sc("naive_probe", naive_pre_dicts, [note(t, f"t{idx // 3}") for idx, t in enumerate(naive_notes)]))
    guard_res = [t["ok"] for t in naive_guard["trace"]]
    naive_py = _naive_eval_batch(naive_pre, REF, naive_notes, guard_res)
    payload = {"extract": [{"text": t, "ref": REF} for t in EXTRACT_TEXTS], "normalize": NORMALIZE_TEXTS, "sha": SHA_TEXTS,
               "keys": KEY_ARGS, "iso": ISO_ARGS, "scenarios": SCENARIOS,
               "naive_batch": {"pre": naive_pre_dicts, "ref": REF, "notes": naive_notes, "guard_results": guard_res,
                               "py_expected": naive_py}}
    p = subprocess.run([NODE, str(ROOT / "tests" / "js_parity_runner.js")], input=json.dumps(payload),
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    out["_naive_py_expected"] = naive_py
    return out


def same(a, b):
    """Deep equality after a JSON round trip (so 4.0 == 4)."""
    return json.loads(json.dumps(a)) == json.loads(json.dumps(b))


@pytest.mark.parametrize("i", range(len(EXTRACT_TEXTS)))
def test_extract_parity(js, i):
    assert same(extract_dose(EXTRACT_TEXTS[i], REF).to_dict(), js["extract"][i]), EXTRACT_TEXTS[i]


def test_normalize_parity(js):
    assert [F.normalize_drug(t) for t in NORMALIZE_TEXTS] == js["normalize"]


def test_sha256_matches_hashlib(js):
    assert js["sha"] == [hashlib.sha256(t.encode("utf-8")).hexdigest() for t in SHA_TEXTS]


def test_idempotency_key_parity(js):
    assert js["keys"] == [idempotency_key(*a) for a in KEY_ARGS]


def test_iso14971_parity(js):
    assert same([F.compute_iso14971(*a).to_dict() for a in ISO_ARGS], js["iso"])


@pytest.mark.parametrize("i", range(len(SCENARIOS)), ids=[s["name"] for s in SCENARIOS])
def test_scenario_parity(js, i):
    py = py_scenario(SCENARIOS[i])
    assert same(py["trace"], js["scenarios"][i]["trace"])
    assert same(py["audit_log"], js["scenarios"][i]["audit_log"])  # includes every SHA-256 hash
    assert same(py["verify"], js["scenarios"][i]["verify"])
    assert same(py["mar"], js["scenarios"][i]["mar"])
    assert same(py["undo_records"], js["scenarios"][i]["undo_records"])


def test_case_volume_and_coverage(js):
    total = len(EXTRACT_TEXTS) + len(SCENARIOS) + len(NORMALIZE_TEXTS)
    assert total >= 25
    verdicts = {s["reconciliation"]["verdict"] for sc_ in js["scenarios"] for t in sc_["trace"]
                for s in [t.get("ok", {})] if s.get("reconciliation")}
    assert verdicts == set(F.Verdict.ALL)
    statuses = {t["ok"]["status"] for sc_ in js["scenarios"] for t in sc_["trace"] if "ok" in t}
    assert {"BLOCKED_IDEMPOTENT_REPLAY", "OVERRIDDEN_APPROVED", "UNDONE_ROLLED_BACK", "REJECTED_DUPLICATE"} <= statuses
    errors = {t["error"][0] for sc_ in js["scenarios"] for t in sc_["trace"] if "error" in t}
    assert errors == {"OverrideRejected", "InvalidTransition"}


def test_naive_batch_parity(js):
    assert same(js["_naive_py_expected"], js["naive_batch"])


@pytest.mark.parametrize("text", [
    "morphine 25 mg IV 14:30",
    "hydromorphone 6 mg IV 14:30",
    "fentanyl 300 mcg IV 14:30",
    "vancomycin 2800 mg IV 14:30",
])
def test_tightened_dose_cap_boundary_parity(js, text):
    idx = EXTRACT_TEXTS.index(text)
    py_ex = extract_dose(text, REF).to_dict()
    js_ex = js["extract"][idx]
    assert "implausible_dose_out_of_bounds" in py_ex["ambiguity_reasons"]
    assert py_ex["confidence"] <= 0.30
    assert same(py_ex, js_ex)
