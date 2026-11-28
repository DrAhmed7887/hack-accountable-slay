import copy

import pytest

from downtime_guard.models import ActionStatus as S, MARActionResult, PaperMARNote
from downtime_guard.shard3_actions import (InvalidTransition, OverrideRejected, ReconciliationEngine,
                                           RECONCILIATION_LOCKED, GENESIS_HASH)
from helpers import STAY, pre

REF = "2150-03-11"


def engine():
    e = ReconciliationEngine(clock=lambda: "2026-01-01T00:00:00")
    e.trigger_outage(STAY, "2150-03-11T14:10:00", "2150-03-11T18:00:00")
    return e


def send(e, text, doses=(), nid="n", stay=STAY):
    return e.process_paper_note(PaperMARNote(nid, stay, text, "rn", "tok-" + nid), list(doses), REF)


def test_outage_locks_stay_and_unknown_stay_is_refused():
    e = engine()
    assert e.stay_state[STAY] == RECONCILIATION_LOCKED
    r = send(e, "Zofran 4 mg IV 14:30", stay="NOPE")
    assert r.status == S.REFUSED_ESCALATED and r.audit_seq >= 1 and not r.undoable


def test_clean_note_autosyncs_and_is_undoable():
    e = engine()
    r = send(e, "Zofran 4 mg IV 14:30", [pre("Morphine")])
    assert r.status == S.AUTO_SYNCED and r.undoable and len(e.ledger) == 1


def test_idempotent_replay_is_blocked_and_audited():
    e = engine()
    first = send(e, "Zofran 4 mg IV 14:30", nid="a")
    again = send(e, "ondansetron 4mg iv 14:32", nid="b")      # same drug, dose, 15-minute bucket
    assert first.status == S.AUTO_SYNCED and again.status == S.BLOCKED_IDEMPOTENT_REPLAY
    assert again.idempotency_key == first.idempotency_key and len(e.ledger) == 1
    assert e.audit_log[-1].action_type == "REPLAY_BLOCKED"


def test_replay_of_pending_hold_does_not_create_second_hold():
    e = engine()
    a = send(e, "Morphine 4 mg IV 14:30", [pre("Morphine")], nid="a")
    b = send(e, "Morphine 4 mg IV 14:30", [pre("Morphine")], nid="b")
    assert a.status == S.HELD_FOR_HUMAN and b.status == S.BLOCKED_IDEMPOTENT_REPLAY


def test_duplicate_is_held_and_ambiguous_is_refused():
    e = engine()
    h = send(e, "Dilaudid 1 mg IV 14:30", [pre("Morphine")], nid="h")
    r = send(e, "morphine ?mg IV 14:30", [pre("Morphine")], nid="r")
    assert h.status == S.HELD_FOR_HUMAN and not h.undoable
    assert r.status == S.REFUSED_ESCALATED and not r.undoable and not e.ledger


@pytest.mark.parametrize("clinician,reason", [("", "valid reason here"), ("   ", "valid reason here"),
                                              ("rn_1", ""), ("rn_1", "  ok  "), ("rn_1", "abcd")])
def test_override_requires_clinician_and_reason(clinician, reason):
    e = engine()
    h = send(e, "Dilaudid 1 mg IV 14:30", [pre("Morphine")])
    with pytest.raises(OverrideRejected):
        e.approve_override(h.action_id, clinician, reason)
    assert h.status == S.HELD_FOR_HUMAN and not e.ledger


def test_override_approves_then_only_held_can_transition():
    e = engine()
    h = send(e, "Dilaudid 1 mg IV 14:30", [pre("Morphine")])
    r = e.approve_override(h.action_id, "rn_1", "pain 9/10, reviewed")
    assert r.status == S.OVERRIDDEN_APPROVED and r.undoable and len(e.ledger) == 1
    with pytest.raises(InvalidTransition):
        e.approve_override(h.action_id, "rn_1", "again please")
    with pytest.raises(InvalidTransition):
        e.reject_duplicate(h.action_id, "rn_1", "too late now")


def test_reject_duplicate_writes_nothing():
    e = engine()
    h = send(e, "Dilaudid 1 mg IV 14:30", [pre("Morphine")])
    r = e.reject_duplicate(h.action_id, "rn_1", "already given at 14:00")
    assert r.status == S.REJECTED_DUPLICATE and not e.ledger and not r.undoable
    with pytest.raises(OverrideRejected):
        e.reject_duplicate(h.action_id, "", "no clinician id")


def test_refused_cannot_be_overridden():
    e = engine()
    r = send(e, "morphine ?mg IV 14:30")
    with pytest.raises(InvalidTransition):
        e.approve_override(r.action_id, "rn_1", "just approve it")


def test_undo_rolls_back_frees_slot_and_extends_chain():
    e = engine()
    r = send(e, "Zofran 4 mg IV 14:30", nid="a")
    done = e.undo_action(r.action_id, "rn_2", "wrong patient chart")
    assert done.status == S.UNDONE_ROLLED_BACK and not e.ledger and not done.undoable
    assert e.undo_records[0].undone_action_type == S.AUTO_SYNCED and e.audit_log[-1].action_type == "UNDO"
    assert e.verify_audit_chain() == (True, len(e.audit_log))
    again = send(e, "Zofran 4 mg IV 14:30", nid="b")          # slot is free again
    assert again.status == S.AUTO_SYNCED
    with pytest.raises(InvalidTransition):
        e.undo_action(r.action_id, "rn_2", "double undo attempt")


def test_committed_dose_counts_as_history_for_later_notes():
    e = engine()
    assert send(e, "Morphine 4 mg IV 14:30", nid="a").status == S.AUTO_SYNCED
    assert send(e, "Morphine 4 mg IV 15:10", nid="b").status == S.HELD_FOR_HUMAN


def test_audit_chain_detects_tampering():
    e = engine()
    send(e, "Zofran 4 mg IV 14:30", nid="a")
    send(e, "Dilaudid 1 mg IV 14:30", [pre("Morphine")], nid="b")
    assert e.audit_log[0].prev_hash == GENESIS_HASH and e.verify_audit_chain() == (True, 3)
    t = copy.deepcopy(e)
    t.audit_log[1].reason = "edited later"
    assert t.verify_audit_chain() == (False, 2)
    u = copy.deepcopy(e)
    del u.audit_log[0]
    assert u.verify_audit_chain()[0] is False


def test_recorded_wrong_decision_is_undone_with_valid_chain():
    import run_benchmark as rb
    rec = rb.wrong_decision_record(42)
    statuses = [s["status"] for s in rec["steps"]]
    assert statuses == [S.HELD_FOR_HUMAN, S.OVERRIDDEN_APPROVED, S.AUTO_SYNCED, S.UNDONE_ROLLED_BACK, S.HELD_FOR_HUMAN]
    assert rec["audit_chain"]["verify_audit_chain"][0] is True
    assert rec["tamper_detection"]["verify_audit_chain_after_tamper"][0] is False
    assert rec["committed_mar_after_undo"] == ["ondansetron"] and rec["undo_records"]


def test_action_result_json_roundtrip():
    e = engine()
    r = send(e, "Dilaudid 1 mg IV 14:30", [pre("Morphine")])
    assert MARActionResult.from_dict(r.to_dict()) == r
