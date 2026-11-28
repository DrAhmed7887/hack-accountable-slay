"""Thin FastAPI wrapper around the Python engine. Serves web/ at / plus a small JSON API.

Run: PYTHONPATH=src uvicorn api.app:app --port 8000
Research prototype; all clinical rules are physician_reviewed_prototype. State is in memory only.
"""
from __future__ import annotations

import functools
import json
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from downtime_guard import formulary as F
from downtime_guard.models import ActionStatus, PaperMARNote, PreOutageDose
from downtime_guard.shard3_actions import GuardError, ReconciliationEngine

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
BENCHMARK = ROOT / "eval" / "results" / "benchmark_v1.json"
RECORDED_UNDO = ROOT / "eval" / "results" / "recorded_wrong_decision_undo.json"
OUTAGE_MINUTES = 45
MAX_BATCH_NOTES = 50
MAX_NOTE_CHARS = 500

app = FastAPI(title="ChartLock", description="Research prototype; rules are physician_reviewed_prototype.")
_lock = threading.Lock()
_state: Dict[str, Any] = {"engine": ReconciliationEngine()}


@functools.lru_cache(maxsize=1)
def _showcase_doc() -> Dict[str, Any]:
    return json.loads((WEB / "data" / "showcase.json").read_text())


def _stays() -> Dict[str, Dict[str, Any]]:
    return {s["stay_id"]: s for s in _showcase_doc()["stays"]}


class ReconcileIn(BaseModel):
    stay_id: str
    note: str
    client_retry_token: str = ""
    simulate_outage: bool = True


class OutageIn(BaseModel):
    stay_id: str
    outage_minutes: int = OUTAGE_MINUTES
    reset_first: bool = False


class BatchReconcileIn(BaseModel):
    stay_id: str
    notes: List[str]
    outage_minutes: int = OUTAGE_MINUTES
    reset_stay: bool = True


class HumanIn(BaseModel):
    action_id: str
    clinician_id: str = ""
    reason: str = ""


def _guarded(fn, *args):
    try:
        return fn(*args).to_dict()
    except GuardError as exc:
        raise HTTPException(status_code=422, detail={"error": type(exc).__name__, "message": str(exc)})


@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {"status": "ok", "sign_off_status": F.SIGN_OFF_STATUS, "research_prototype": True}


@app.get("/api/stays")
def stays() -> Dict[str, Any]:
    doc = _showcase_doc()
    return {"dataset": doc["dataset"], "sign_off_status": F.SIGN_OFF_STATUS, "stays": doc["stays"]}


@app.get("/api/benchmark")
def benchmark() -> Dict[str, Any]:
    return json.loads(BENCHMARK.read_text())


@app.get("/api/recorded-undo")
def recorded_undo() -> Dict[str, Any]:
    return json.loads(RECORDED_UNDO.read_text())


def _trigger_for_stay(eng: ReconciliationEngine, stay: Dict[str, Any], outage_minutes: int) -> Dict[str, Any]:
    t_down = stay["outage"]["t_down"]
    mins = max(1, min(720, int(outage_minutes)))
    t_up = (datetime.strptime(t_down, "%Y-%m-%dT%H:%M:%S") + timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M:%S")
    w = eng.trigger_outage(stay["stay_id"], t_down, t_up)
    return w.to_dict()


def _naive_eval_batch(pre_doses: List[PreOutageDose], reference_date: str, notes: List[str],
                      guard_results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Naive exact-string + exact-minute EHR re-entry baseline without brand mapping, skew, idempotency, or refusal."""
    seen = {(d.raw_name.strip().lower(), d.charttime[:16].replace("T", " ")) for d in pre_doses}
    out: List[Dict[str, Any]] = []
    for raw_text, g_res in zip(notes, guard_results):
        low = raw_text.lower()
        tm = re.search(r"(?<!\d)(\d{2}:\d{2})(?!\d)", raw_text)
        ts_key = f"{reference_date[:10]} {tm.group(1)}" if tm else ""
        exact_hit = bool(ts_key) and any(name and name in low and t == ts_key for name, t in seen)
        g_status = g_res["status"]
        if g_status == ActionStatus.BLOCKED_IDEMPOTENT_REPLAY:
            status = "DOUBLE_WRITE"
            risk = "Double-write charted: no idempotency lock when reconnect retry sent the same dose twice."
            safe = False
        elif exact_hit:
            status = "DUPLICATE_FLAGGED"
            risk = "Flagged only because raw EHR label and exact minute matched verbatim."
            safe = True
        elif g_status == ActionStatus.HELD_FOR_HUMAN:
            status = "UNSAFE_DUPLICATE_CHARTED"
            risk = "Duplicate charted unchecked: brand, class overlap, or clock skew missed by exact match."
            safe = False
        elif g_status == ActionStatus.REFUSED_ESCALATED:
            status = "UNSAFE_AMBIGUOUS_CHARTED"
            risk = "Ambiguous note keyed into eMAR without dose or time verification."
            safe = False
        else:
            status = "CLEAN_CHARTED"
            risk = "Clean new order charted after manual nurse cross-check."
            safe = True
        out.append({"raw_text": raw_text, "naive_status": status, "safe": safe, "nurse_risk_note": risk})
    return out


@app.post("/api/outage")
def trigger_outage(body: OutageIn) -> Dict[str, Any]:
    stay = _stays().get(body.stay_id)
    if stay is None:
        raise HTTPException(status_code=404, detail="unknown stay_id")
    with _lock:
        if body.reset_first:
            _state["engine"] = ReconciliationEngine()
        eng: ReconciliationEngine = _state["engine"]
        win = _trigger_for_stay(eng, stay, body.outage_minutes)
        ok, n = eng.verify_audit_chain()
        return {"stay_id": body.stay_id, "window": win, "state": "RECONCILIATION_LOCKED",
                "audit_chain_ok": ok, "audit_entries": n, "audit_log": [e.to_dict() for e in eng.audit_log]}


@app.post("/api/reconcile-batch")
def reconcile_batch(body: BatchReconcileIn) -> Dict[str, Any]:
    stay = _stays().get(body.stay_id)
    if stay is None:
        raise HTTPException(status_code=404, detail="unknown stay_id")
    if not body.notes or len(body.notes) > MAX_BATCH_NOTES:
        raise HTTPException(status_code=422, detail=f"notes must contain 1..{MAX_BATCH_NOTES} entries")
    if any(len(n) > MAX_NOTE_CHARS for n in body.notes):
        raise HTTPException(status_code=422, detail=f"each note must be <= {MAX_NOTE_CHARS} characters")
    with _lock:
        if body.reset_stay:
            _state["engine"] = ReconciliationEngine()
        eng: ReconciliationEngine = _state["engine"]
        win = eng.windows[body.stay_id].to_dict() if (body.stay_id in eng.windows and not body.reset_stay) else _trigger_for_stay(
            eng, stay, body.outage_minutes)
        pre: List[PreOutageDose] = [PreOutageDose(**d) for d in stay["pre_outage_doses"]]
        guard_results: List[Dict[str, Any]] = []
        for idx, text in enumerate(body.notes, start=1):
            note = PaperMARNote(f"BATCH-{idx}", body.stay_id, text, "er_nurse", f"batch-{idx}")
            res = eng.process_paper_note(note, pre, stay["outage"]["reference_date"])
            guard_results.append(res.to_dict())
        naive_results = _naive_eval_batch(pre, stay["outage"]["reference_date"], body.notes, guard_results)
        ok, n = eng.verify_audit_chain()
        summary = {
            "total_notes": len(body.notes),
            "guard_duplicates_held": sum(1 for r in guard_results if r["status"] == ActionStatus.HELD_FOR_HUMAN),
            "guard_ambiguous_refused": sum(1 for r in guard_results if r["status"] == ActionStatus.REFUSED_ESCALATED),
            "guard_clean_synced": sum(1 for r in guard_results if r["status"] == ActionStatus.AUTO_SYNCED),
            "guard_replays_blocked": sum(1 for r in guard_results if r["status"] == ActionStatus.BLOCKED_IDEMPOTENT_REPLAY),
            "naive_duplicates_missed": sum(1 for r in naive_results if r["naive_status"] == "UNSAFE_DUPLICATE_CHARTED"),
            "naive_ambiguous_auto_charted": sum(1 for r in naive_results if r["naive_status"] == "UNSAFE_AMBIGUOUS_CHARTED"),
            "naive_double_writes": sum(1 for r in naive_results if r["naive_status"] == "DOUBLE_WRITE"),
        }
        return {"stay_id": body.stay_id, "outage": win, "guard_results": guard_results, "naive_results": naive_results,
                "summary": summary, "audit_chain_ok": ok, "audit_entries": n,
                "audit_log": [e.to_dict() for e in eng.audit_log], "sign_off_status": F.SIGN_OFF_STATUS}


@app.post("/api/reconcile")
def reconcile(body: ReconcileIn) -> Dict[str, Any]:
    stay = _stays().get(body.stay_id)
    if stay is None:
        raise HTTPException(status_code=404, detail="unknown stay_id")
    with _lock:
        eng: ReconciliationEngine = _state["engine"]
        if body.simulate_outage and body.stay_id not in eng.windows:
            _trigger_for_stay(eng, stay, OUTAGE_MINUTES)
        pre: List[PreOutageDose] = [PreOutageDose(**d) for d in stay["pre_outage_doses"]]
        note = PaperMARNote("API", body.stay_id, body.note, "api_user", body.client_retry_token)
        return _guarded(eng.process_paper_note, note, pre, stay["outage"]["reference_date"])


@app.post("/api/override")
def override(body: HumanIn) -> Dict[str, Any]:
    with _lock:
        return _guarded(_state["engine"].approve_override, body.action_id, body.clinician_id, body.reason)


@app.post("/api/reject")
def reject(body: HumanIn) -> Dict[str, Any]:
    with _lock:
        return _guarded(_state["engine"].reject_duplicate, body.action_id, body.clinician_id, body.reason)


@app.post("/api/undo")
def undo(body: HumanIn) -> Dict[str, Any]:
    with _lock:
        return _guarded(_state["engine"].undo_action, body.action_id, body.clinician_id, body.reason)


@app.get("/api/audit")
def audit() -> Dict[str, Any]:
    with _lock:
        eng: ReconciliationEngine = _state["engine"]
        ok, n = eng.verify_audit_chain()
        return {"chain_ok": ok, "entries": n, "audit_log": [e.to_dict() for e in eng.audit_log],
                "committed_mar": eng.committed_mar(), "sign_off_status": F.SIGN_OFF_STATUS}


@app.post("/api/reset")
def reset() -> Dict[str, str]:
    with _lock:
        _state["engine"] = ReconciliationEngine()
    return {"status": "reset"}


if (ROOT / "docs").exists():
    app.mount("/docs", StaticFiles(directory=str(ROOT / "docs")), name="docs")
app.mount("/", StaticFiles(directory=str(WEB), html=True), name="web")
