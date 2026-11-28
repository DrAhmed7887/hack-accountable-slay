"""Strict typed dataclasses shared by all shards. JSON round-trip via to_dict/from_dict."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import typing
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Union

SIGNOFF_PENDING = "physician_reviewed_prototype"


class OutageStatus:
    ONLINE = "ONLINE"
    OFFLINE = "OFFLINE"
    RECOVERING = "RECOVERING"
    ALL = (ONLINE, OFFLINE, RECOVERING)


class Verdict:
    CLEAN_NEW = "CLEAN_NEW"
    DUPLICATE_HARD_HOLD = "DUPLICATE_HARD_HOLD"
    HOLD_REVIEW = "HOLD_REVIEW"
    REFUSE_AMBIGUOUS = "REFUSE_AMBIGUOUS"
    ALL = (CLEAN_NEW, DUPLICATE_HARD_HOLD, HOLD_REVIEW, REFUSE_AMBIGUOUS)


class ActionStatus:
    AUTO_SYNCED = "AUTO_SYNCED"
    HELD_FOR_HUMAN = "HELD_FOR_HUMAN"
    REFUSED_ESCALATED = "REFUSED_ESCALATED"
    OVERRIDDEN_APPROVED = "OVERRIDDEN_APPROVED"
    REJECTED_DUPLICATE = "REJECTED_DUPLICATE"
    UNDONE_ROLLED_BACK = "UNDONE_ROLLED_BACK"
    BLOCKED_IDEMPOTENT_REPLAY = "BLOCKED_IDEMPOTENT_REPLAY"
    ALL = (AUTO_SYNCED, HELD_FOR_HUMAN, REFUSED_ESCALATED, OVERRIDDEN_APPROVED,
           REJECTED_DUPLICATE, UNDONE_ROLLED_BACK, BLOCKED_IDEMPOTENT_REPLAY)


# ---------------------------------------------------------------- time helpers
def parse_ts(value: str) -> datetime:
    """Parse 'YYYY-MM-DD HH:MM[:SS]' or ISO 'T' form into a naive datetime."""
    if not isinstance(value, str):
        raise TypeError("timestamp must be a string")
    v = value.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(v, fmt)
        except ValueError:
            continue
    raise ValueError("unparseable timestamp: %r" % value)


def fmt_ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- strict typing
def _matches(tp: Any, value: Any) -> bool:
    if tp is Any:
        return True
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin is Union:
        return any(_matches(a, value) for a in args)
    if tp is type(None):
        return value is None
    if origin in (list, List):
        return isinstance(value, list) and all(_matches(args[0], v) for v in value)
    if origin in (dict, Dict):
        return isinstance(value, dict)
    if tp is float:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if tp is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if tp is bool:
        return isinstance(value, bool)
    if isinstance(tp, type):
        return isinstance(value, tp)
    return True


def _convert(tp: Any, value: Any) -> Any:
    if value is None:
        return None
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin is Union:
        inner = [a for a in args if a is not type(None)]
        return _convert(inner[0], value) if len(inner) == 1 else value
    if origin in (list, List):
        return [_convert(args[0], v) for v in value]
    if isinstance(tp, type) and dataclasses.is_dataclass(tp):
        return tp.from_dict(value)
    return value


class _Serializable:
    def __post_init__(self) -> None:
        hints = typing.get_type_hints(type(self))
        for f in dataclasses.fields(self):  # type: ignore[arg-type]
            if not _matches(hints[f.name], getattr(self, f.name)):
                raise TypeError("%s.%s has wrong type: %r" % (type(self).__name__, f.name, getattr(self, f.name)))

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)  # type: ignore[arg-type]

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]):
        hints = typing.get_type_hints(cls)
        names = {f.name for f in dataclasses.fields(cls)}  # type: ignore[arg-type]
        unknown = set(data) - names
        if unknown:
            raise ValueError("%s: unknown fields %s" % (cls.__name__, sorted(unknown)))
        return cls(**{k: _convert(hints[k], v) for k, v in data.items()})


# ---------------------------------------------------------------- dataclasses
@dataclass
class OutageWindow(_Serializable):
    stay_id: str
    t_down: str
    t_up: Optional[str]
    status: str

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.status not in OutageStatus.ALL:
            raise ValueError("bad outage status %r" % self.status)
        parse_ts(self.t_down)
        if self.t_up is not None:
            parse_ts(self.t_up)


@dataclass
class PreOutageDose(_Serializable):
    stay_id: str
    charttime: str
    raw_name: str
    canonical_drug: Optional[str]
    drug_class: Optional[str]
    gsn: str
    dose_text: str
    route: str


@dataclass
class PaperMARNote(_Serializable):
    note_id: str
    stay_id: str
    raw_text: str
    entered_by: str
    client_retry_token: str = ""


@dataclass
class ExtractedDose(_Serializable):
    raw_text: str
    raw_drug: str
    canonical_drug: Optional[str]
    drug_class: Optional[str]
    dose_value: Optional[float]
    dose_unit: Optional[str]
    route: Optional[str]
    timestamp_iso: Optional[str]
    confidence: float
    ambiguity_reasons: List[str] = field(default_factory=list)
    extraction_source: str = "deterministic_parser"

    def __post_init__(self) -> None:
        super().__post_init__()
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence out of range")


@dataclass
class ISO14971Assessment(_Serializable):
    severity: int
    p1_hazard_to_situation: int
    p2_situation_to_harm: int
    risk_score: int
    safety_class: str
    control_tier: str
    rationale: str
    signoff_status: str = SIGNOFF_PENDING

    def __post_init__(self) -> None:
        super().__post_init__()
        for v in (self.severity, self.p1_hazard_to_situation, self.p2_situation_to_harm):
            if not 1 <= v <= 5:
                raise ValueError("ISO 14971 scale values must be 1..5")


@dataclass
class ReconciliationVerdict(_Serializable):
    verdict: str
    matched_pre_outage: Optional[PreOutageDose]
    interval_minutes: Optional[float]
    safety_window_minutes: Optional[int]
    clock_skew_applied: bool
    iso14971: ISO14971Assessment
    reasons: List[str]
    confidence: float

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.verdict not in Verdict.ALL:
            raise ValueError("bad verdict %r" % self.verdict)


@dataclass
class AuditLogEntry(_Serializable):
    seq: int
    timestamp_iso: str
    stay_id: str
    action_type: str
    verdict: str
    idempotency_key: str
    actor: str
    reason: str
    prev_hash: str
    entry_hash: str

    def compute_hash(self) -> str:
        payload = self.to_dict()
        payload.pop("entry_hash")
        blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass
class UndoRecord(_Serializable):
    undo_id: str
    target_seq: int
    undone_action_type: str
    restored_status: str
    actor: str
    reason: str
    timestamp_iso: str


@dataclass
class MARActionResult(_Serializable):
    action_id: str
    stay_id: str
    idempotency_key: str
    status: str
    extracted: Optional[ExtractedDose]
    reconciliation: Optional[ReconciliationVerdict]
    audit_seq: int
    undoable: bool
    message: str

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.status not in ActionStatus.ALL:
            raise ValueError("bad action status %r" % self.status)
