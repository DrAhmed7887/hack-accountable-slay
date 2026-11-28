import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from api.app import app  # noqa: E402

STAY = "30225689"


@pytest.fixture()
def client():
    c = TestClient(app)
    c.post("/api/reset")
    return c


def test_health_and_signoff(client):
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["sign_off_status"] == "pending_physician_signoff"


def test_stays_and_benchmark(client):
    s = client.get("/api/stays").json()
    assert len(s["stays"]) == 8 and "ODbL-1.0" in s["dataset"]
    b = client.get("/api/benchmark").json()
    assert b["guard"]["duplicate_catch_counts"] == "100/100"
    assert b["naive_exact_reentry_baseline"]["duplicate_catch_counts"] == "15/100"


def test_serves_web_root(client):
    r = client.get("/")
    assert r.status_code == 200 and "DowntimeMAR Guard" in r.text


def test_reconcile_hold_reject_and_audit(client):
    r = client.post("/api/reconcile", json={"stay_id": STAY, "note": "Duramorph 4 mg IV 14:58"})
    assert r.status_code == 200 and r.json()["status"] == "HELD_FOR_HUMAN"
    aid = r.json()["action_id"]
    bad = client.post("/api/reject", json={"action_id": aid, "clinician_id": "", "reason": "dup"})
    assert bad.status_code == 422 and bad.json()["detail"]["error"] == "OverrideRejected"
    ok = client.post("/api/reject", json={"action_id": aid, "clinician_id": "rn_a", "reason": "charted earlier"})
    assert ok.json()["status"] == "REJECTED_DUPLICATE"
    a = client.get("/api/audit").json()
    assert a["chain_ok"] and a["entries"] == 3


def test_override_undo_and_replay(client):
    r = client.post("/api/reconcile", json={"stay_id": STAY, "note": "Zofran 4 mg IV 14:58", "client_retry_token": "t"})
    assert r.json()["status"] == "AUTO_SYNCED"
    replay = client.post("/api/reconcile", json={"stay_id": STAY, "note": "Zofran 4 mg IV 14:58", "client_retry_token": "t"})
    assert replay.json()["status"] == "BLOCKED_IDEMPOTENT_REPLAY"
    u = client.post("/api/undo", json={"action_id": r.json()["action_id"], "clinician_id": "pharm_b", "reason": "wrong stay"})
    assert u.json()["status"] == "UNDONE_ROLLED_BACK"
    held = client.post("/api/reconcile", json={"stay_id": STAY, "note": "Dilaudid 1 mg IV 14:20"}).json()
    o = client.post("/api/override", json={"action_id": held["action_id"], "clinician_id": "rn_a", "reason": "ok"})
    assert o.status_code == 422
    assert client.get("/api/audit").json()["chain_ok"]


def test_refusal_and_unknown_stay(client):
    r = client.post("/api/reconcile", json={"stay_id": STAY, "note": "morphine ?mg IV"})
    assert r.json()["status"] == "REFUSED_ESCALATED"
    assert client.post("/api/reconcile", json={"stay_id": "nope", "note": "x"}).status_code == 404
    assert client.post("/api/undo", json={"action_id": "ACT-99999", "clinician_id": "a", "reason": "unknown"}).status_code == 422
