"""Shard 3: per-stay reconciliation engine with idempotency, human gates, undo and a hash-chained audit log."""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from .models import (ActionStatus as S, AuditLogEntry, MARActionResult, OutageStatus, OutageWindow,
                     PaperMARNote, PreOutageDose, UndoRecord, Verdict, fmt_ts, parse_ts)
from .shard1_extract import extract_dose
from .shard2_reconcile import DEFAULT_CLOCK_SKEW_MINUTES, reconcile

GENESIS_HASH = "0" * 64
RECONCILIATION_LOCKED = "RECONCILIATION_LOCKED"
MIN_REASON_CHARS = 5
GUARD_ACTOR = "guard_engine"


class GuardError(Exception):
    pass


class OverrideRejected(GuardError, ValueError):
    """Missing clinician id or too-short reason."""


class InvalidTransition(GuardError):
    pass


def _fixed_clock() -> str:
    return fmt_ts(datetime.utcnow().replace(microsecond=0))


def idempotency_key(stay_id: str, canonical_drug: str, timestamp_iso: str, dose_value: float,
                    dose_unit: Optional[str]) -> str:
    epoch_min = int((parse_ts(timestamp_iso) - datetime(1970, 1, 1)).total_seconds() // 60)
    bucket = epoch_min // 15
    dose_key = "%g%s" % (dose_value, dose_unit or "")
    return hashlib.sha256(("%s|%s|%d|%s" % (stay_id, canonical_drug, bucket, dose_key)).encode()).hexdigest()


class ReconciliationEngine:
    def __init__(self, clock: Optional[Callable[[], str]] = None):
        self._clock = clock or _fixed_clock
        self.windows: Dict[str, OutageWindow] = {}
        self.stay_state: Dict[str, str] = {}
        self.audit_log: List[AuditLogEntry] = []
        self.undo_records: List[UndoRecord] = []
        self.actions: Dict[str, MARActionResult] = {}
        self.ledger: Dict[str, str] = {}      # committed idempotency_key -> action_id (the "MAR")
        self._pending: Dict[str, str] = {}    # held idempotency_key -> action_id
        self._committed_doses: Dict[str, PreOutageDose] = {}  # action_id -> dose

    # ------------------------------------------------------------------ audit
    def _audit(self, stay_id: str, action_type: str, verdict: str, key: str, actor: str, reason: str) -> int:
        prev = self.audit_log[-1].entry_hash if self.audit_log else GENESIS_HASH
        entry = AuditLogEntry(len(self.audit_log) + 1, self._clock(), stay_id, action_type, verdict, key,
                              actor, reason, prev, "")
        entry.entry_hash = entry.compute_hash()
        self.audit_log.append(entry)
        return entry.seq

    def verify_audit_chain(self) -> Tuple[bool, int]:
        prev = GENESIS_HASH
        for i, e in enumerate(self.audit_log, start=1):
            if e.seq != i or e.prev_hash != prev or e.compute_hash() != e.entry_hash:
                return False, e.seq if e.seq == i else i
            prev = e.entry_hash
        return True, len(self.audit_log)

    # ------------------------------------------------------------------ outage
    def trigger_outage(self, stay_id: str, t_down: str, t_up: Optional[str] = None) -> OutageWindow:
        status = OutageStatus.OFFLINE if t_up is None else OutageStatus.RECOVERING
        w = OutageWindow(stay_id, t_down, t_up, status)
        self.windows[stay_id] = w
        self.stay_state[stay_id] = RECONCILIATION_LOCKED
        self._audit(stay_id, "OUTAGE_TRIGGERED", "", "", GUARD_ACTOR,
                    "auto re-entry locked; t_down=%s t_up=%s" % (t_down, t_up))
        return w

    # ------------------------------------------------------------------ results
    def _new_action(self, stay_id: str, key: str, status: str, extracted, recon, audit_seq: int,
                    undoable: bool, message: str) -> MARActionResult:
        action_id = "ACT-%05d" % (len(self.actions) + 1)
        res = MARActionResult(action_id, stay_id, key, status, extracted, recon, audit_seq, undoable, message)
        self.actions[action_id] = res
        return res

    def _history(self, stay_id: str, pre: List[PreOutageDose]) -> List[PreOutageDose]:
        return list(pre) + [d for d in self._committed_doses.values() if d.stay_id == stay_id]

    def process_paper_note(self, note: PaperMARNote, pre_outage_doses: List[PreOutageDose], reference_date: Any,
                           clock_skew_minutes: int = DEFAULT_CLOCK_SKEW_MINUTES) -> MARActionResult:
        stay = note.stay_id
        if stay not in self.windows:
            key = hashlib.sha256(("NOSTAY|%s|%s" % (stay, note.raw_text)).encode()).hexdigest()
            seq = self._audit(stay, "REFUSE", Verdict.REFUSE_AMBIGUOUS, key, GUARD_ACTOR,
                              "stay has no recorded outage lock; paper note refused")
            return self._new_action(stay, key, S.REFUSED_ESCALATED, None, None, seq, False,
                                    "Refused: stay is not in a reconciliation lock (unknown stay).")
        ex = extract_dose(note.raw_text, reference_date)
        if ex.canonical_drug and ex.timestamp_iso and ex.dose_value is not None:
            key = idempotency_key(stay, ex.canonical_drug, ex.timestamp_iso, ex.dose_value, ex.dose_unit)
        else:
            key = hashlib.sha256(("UNRESOLVED|%s|%s" % (stay, note.raw_text)).encode()).hexdigest()

        if key in self.ledger or key in self._pending:
            prior = self.ledger.get(key) or self._pending[key]
            seq = self._audit(stay, "REPLAY_BLOCKED", "", key, GUARD_ACTOR,
                              "retry of %s (retry_token=%s) blocked" % (prior, note.client_retry_token or "-"))
            return self._new_action(stay, key, S.BLOCKED_IDEMPOTENT_REPLAY, ex, None, seq, False,
                                    "Blocked: identical dose already recorded or pending as %s." % prior)

        window = self.windows[stay]
        rv = reconcile(window, self._history(stay, pre_outage_doses), ex, clock_skew_minutes)
        if rv.verdict == Verdict.CLEAN_NEW:
            seq = self._audit(stay, "AUTO_SYNC", rv.verdict, key, GUARD_ACTOR, "; ".join(rv.reasons))
            res = self._new_action(stay, key, S.AUTO_SYNCED, ex, rv, seq, True, "Synced to MAR; undo available.")
            self._commit(res)
        elif rv.verdict == Verdict.REFUSE_AMBIGUOUS:
            seq = self._audit(stay, "REFUSE", rv.verdict, key, GUARD_ACTOR, "; ".join(rv.reasons))
            res = self._new_action(stay, key, S.REFUSED_ESCALATED, ex, rv, seq, False,
                                   "Refused and escalated: note is too ambiguous to reconcile.")
        else:
            seq = self._audit(stay, "HOLD", rv.verdict, key, GUARD_ACTOR, "; ".join(rv.reasons))
            res = self._new_action(stay, key, S.HELD_FOR_HUMAN, ex, rv, seq, False,
                                   "Held: possible duplicate; clinician decision required.")
            self._pending[key] = res.action_id
        return res

    def _commit(self, res: MARActionResult) -> None:
        ex = res.extracted
        assert ex is not None and ex.timestamp_iso is not None
        self.ledger[res.idempotency_key] = res.action_id
        self._committed_doses[res.action_id] = PreOutageDose(
            res.stay_id, ex.timestamp_iso, ex.raw_drug, ex.canonical_drug, ex.drug_class, "",
            "%g %s" % (ex.dose_value or 0, ex.dose_unit or ""), ex.route or "")

    # ------------------------------------------------------------------ human actions
    @staticmethod
    def _check_human(clinician_id: str, reason: str) -> None:
        if not isinstance(clinician_id, str) or not clinician_id.strip():
            raise OverrideRejected("clinician_id is required")
        if not isinstance(reason, str) or len(reason.strip()) < MIN_REASON_CHARS:
            raise OverrideRejected("reason must be at least %d characters" % MIN_REASON_CHARS)

    def _get(self, action_id: str) -> MARActionResult:
        if action_id not in self.actions:
            raise InvalidTransition("unknown action %s" % action_id)
        return self.actions[action_id]

    def approve_override(self, action_id: str, clinician_id: str, reason: str) -> MARActionResult:
        self._check_human(clinician_id, reason)
        res = self._get(action_id)
        if res.status != S.HELD_FOR_HUMAN:
            raise InvalidTransition("only HELD_FOR_HUMAN can be overridden (is %s)" % res.status)
        if res.idempotency_key in self.ledger:
            raise InvalidTransition("identical dose already committed")
        self._pending.pop(res.idempotency_key, None)
        res.status, res.undoable = S.OVERRIDDEN_APPROVED, True
        res.audit_seq = self._audit(res.stay_id, "OVERRIDE_APPROVED", res.reconciliation.verdict if res.reconciliation else "",
                                    res.idempotency_key, clinician_id.strip(), reason.strip())
        res.message = "Override approved by clinician; synced to MAR; undo available."
        self._commit(res)
        return res

    def reject_duplicate(self, action_id: str, clinician_id: str, reason: str) -> MARActionResult:
        self._check_human(clinician_id, reason)
        res = self._get(action_id)
        if res.status != S.HELD_FOR_HUMAN:
            raise InvalidTransition("only HELD_FOR_HUMAN can be rejected (is %s)" % res.status)
        self._pending.pop(res.idempotency_key, None)
        res.status, res.undoable = S.REJECTED_DUPLICATE, False
        res.audit_seq = self._audit(res.stay_id, "REJECT_DUPLICATE", res.reconciliation.verdict if res.reconciliation else "",
                                    res.idempotency_key, clinician_id.strip(), reason.strip())
        res.message = "Rejected as duplicate; nothing written to MAR."
        return res

    def undo_action(self, action_id: str, actor: str, reason: str) -> MARActionResult:
        self._check_human(actor, reason)
        res = self._get(action_id)
        if res.status not in (S.AUTO_SYNCED, S.OVERRIDDEN_APPROVED) or not res.undoable:
            raise InvalidTransition("cannot undo action in status %s" % res.status)
        prev_status, target_seq = res.status, res.audit_seq
        self.ledger.pop(res.idempotency_key, None)
        self._committed_doses.pop(res.action_id, None)
        res.status, res.undoable = S.UNDONE_ROLLED_BACK, False
        seq = self._audit(res.stay_id, "UNDO", res.reconciliation.verdict if res.reconciliation else "",
                          res.idempotency_key, actor.strip(), reason.strip())
        self.undo_records.append(UndoRecord("UNDO-%04d" % (len(self.undo_records) + 1), target_seq, prev_status,
                                            "NOT_COMMITTED_TO_MAR", actor.strip(), reason.strip(), self._clock()))
        res.audit_seq = seq
        res.message = "Rolled back from MAR; idempotency slot freed."
        return res

    # ------------------------------------------------------------------ views
    def committed_mar(self) -> List[Dict[str, Any]]:
        return [dict(self._committed_doses[a].to_dict(), action_id=a) for a in self.ledger.values()]
