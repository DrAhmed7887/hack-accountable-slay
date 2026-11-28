"""Thin FastAPI wrapper around the Python engine. Serves web/ at / plus a small JSON API.

Run: PYTHONPATH=src uvicorn api.app:app --port 8000
Research prototype; all clinical rules are pending_physician_signoff. State is in memory only.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from downtime_guard import formulary as F
from downtime_guard.models import PaperMARNote, PreOutageDose
from downtime_guard.shard3_actions import GuardError, ReconciliationEngine

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
BENCHMARK = ROOT / "eval" / "results" / "benchmark_v1.json"
OUTAGE_MINUTES = 45

app = FastAPI(title="DowntimeMAR Guard", description="Research prototype; rules pending_physician_signoff.")
_lock = threading.Lock()
_state: Dict[str, Any] = {"engine": ReconciliationEngine()}


def _stays() -> Dict[str, Dict[str, Any]]:
    doc = json.loads((WEB / "data" / "showcase.json").read_text())
    return {s["stay_id"]: s for s in doc["stays"]}


class ReconcileIn(BaseModel):
    stay_id: str
    note: str
    client_retry_token: str = ""
    simulate_outage: bool = True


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
    doc = json.loads((WEB / "data" / "showcase.json").read_text())
    return {"dataset": doc["dataset"], "sign_off_status": F.SIGN_OFF_STATUS, "stays": doc["stays"]}


@app.get("/api/benchmark")
def benchmark() -> Dict[str, Any]:
    return json.loads(BENCHMARK.read_text())


@app.post("/api/reconcile")
def reconcile(body: ReconcileIn) -> Dict[str, Any]:
    stay = _stays().get(body.stay_id)
    if stay is None:
        raise HTTPException(status_code=404, detail="unknown stay_id")
    from datetime import datetime, timedelta
    with _lock:
        eng: ReconciliationEngine = _state["engine"]
        if body.simulate_outage and body.stay_id not in eng.windows:
            t_down = stay["outage"]["t_down"]
            t_up = (datetime.strptime(t_down, "%Y-%m-%dT%H:%M:%S") + timedelta(minutes=OUTAGE_MINUTES)).strftime(
                "%Y-%m-%dT%H:%M:%S")
            eng.trigger_outage(body.stay_id, t_down, t_up)
        pre: List[PreOutageDose] = [PreOutageDose(**d) for d in stay["pre_outage_doses"]]
        note = PaperMARNote("API", body.stay_id, body.note, "api_user", body.client_retry_token)
        return eng.process_paper_note(note, pre, stay["outage"]["reference_date"]).to_dict()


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


app.mount("/", StaticFiles(directory=str(WEB), html=True), name="web")
