"""Shard 2: reconcile one extracted paper dose against pre-outage EHR doses. Never guesses."""
from __future__ import annotations

from typing import List, Optional, Tuple

from . import formulary as F
from .models import (ExtractedDose, OutageWindow, PreOutageDose, ReconciliationVerdict, Verdict, parse_ts)

CONFIDENCE_FLOOR = 0.80
DEFAULT_CLOCK_SKEW_MINUTES = 20

_RANK = {"Class A": 0, "Class B": 1, "Class C": 2}


def _refuse(extracted: ExtractedDose, reasons: List[str]) -> ReconciliationVerdict:
    iso = F.compute_iso14971(extracted.canonical_drug, Verdict.REFUSE_AMBIGUOUS, None, None)
    return ReconciliationVerdict(Verdict.REFUSE_AMBIGUOUS, None, None, None, False, iso, reasons,
                                 extracted.confidence)


def reconcile(window: OutageWindow, pre_outage_doses: List[PreOutageDose], extracted: ExtractedDose,
              clock_skew_minutes: int = DEFAULT_CLOCK_SKEW_MINUTES) -> ReconciliationVerdict:
    # Rule 1: refuse anything the parser was not sure about, or that lacks the fields needed to compare.
    if round(extracted.confidence, 3) < CONFIDENCE_FLOOR:
        return _refuse(extracted, ["extraction_confidence_below_0.80"] + list(extracted.ambiguity_reasons))
    if (extracted.canonical_drug is None or extracted.timestamp_iso is None
            or extracted.dose_value is None):
        return _refuse(extracted, ["required_field_missing"] + list(extracted.ambiguity_reasons))

    paper_drug = extracted.canonical_drug
    paper_spec = F.SPECS[paper_drug]
    paper_time = parse_ts(extracted.timestamp_iso)
    reasons: List[str] = []
    if paper_time < parse_ts(window.t_down):
        reasons.append("paper_time_before_outage_start")
    elif window.t_up is not None and paper_time > parse_ts(window.t_up):
        reasons.append("paper_time_after_outage_end")

    best: Optional[Tuple[int, float, PreOutageDose, int, str]] = None  # (rank, gap, dose, window, kind)
    nearest_same: Optional[float] = None
    for pre in pre_outage_doses:
        if pre.stay_id != window.stay_id or pre.canonical_drug is None or pre.canonical_drug not in F.SPECS:
            continue
        pre_spec = F.SPECS[pre.canonical_drug]
        exact = pre.canonical_drug == paper_drug
        same_class = (not exact and paper_spec.drug_class == pre_spec.drug_class
                      and paper_spec.drug_class in F.HIGH_RISK_CLASSES)
        if not (exact or same_class):
            continue
        gap = abs((paper_time - parse_ts(pre.charttime)).total_seconds()) / 60.0
        win = max(paper_spec.min_interval_minutes, pre_spec.min_interval_minutes) + clock_skew_minutes
        if exact and (nearest_same is None or gap < nearest_same):
            nearest_same = gap
        if gap <= win:
            cand = (0 if exact else 1, gap, pre, win, "exact" if exact else "class")
            if best is None or (cand[0], cand[1]) < (best[0], best[1]):
                best = cand

    safety_window = paper_spec.min_interval_minutes + clock_skew_minutes
    if best is None:
        iso = F.compute_iso14971(paper_drug, Verdict.CLEAN_NEW, nearest_same, safety_window)
        reasons.append("no_conflicting_dose_inside_safety_window")
        return ReconciliationVerdict(Verdict.CLEAN_NEW, None, nearest_same, safety_window, False, iso,
                                     reasons, extracted.confidence)

    _, gap, pre, win, kind = best
    pre_spec = F.SPECS[pre.canonical_drug]  # type: ignore[index]
    raw_min = win - clock_skew_minutes
    skew_applied = raw_min < gap <= win
    sc = max(F.safety_class_for(paper_drug), F.safety_class_for(pre.canonical_drug), key=lambda c: _RANK[c])
    if kind == "exact" or sc == "Class C":
        verdict = Verdict.DUPLICATE_HARD_HOLD
    else:
        verdict = Verdict.HOLD_REVIEW
    reasons.append("same_drug_inside_safety_window" if kind == "exact"
                   else "same_high_risk_class_inside_safety_window:%s" % pre_spec.drug_class)
    if skew_applied:
        reasons.append("held_only_because_of_clock_skew_buffer")
    iso = F.compute_iso14971(paper_drug, verdict, gap, win)
    return ReconciliationVerdict(verdict, pre, round(gap, 1), win, skew_applied, iso, reasons,
                                 extracted.confidence)
