"""Shard 1: deterministic extraction of messy paper-MAR strings, with honest failure rules."""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, List, Optional, Tuple

from . import formulary as F
from .models import ExtractedDose, fmt_ts

R_ILLEGIBLE = "illegible_or_unknown_drug"
R_DOSE = "missing_or_ambiguous_dose"
R_BOUNDS = "implausible_dose_out_of_bounds"
R_TIME = "missing_administration_timestamp"
R_CONTRA = "contradictory_note_content"
R_12H = "ambiguous_12h_time"
R_UNIT_MISMATCH = "unit_mismatch_for_drug"
R_UNIT_ASSUMED = "unit_assumed_from_formulary"
R_NO_ROUTE = "route_not_stated"
R_FUZZY = "fuzzy_drug_match"

# Reasons that an advisory model is never allowed to resolve.
BLOCKING_REASONS = frozenset({R_ILLEGIBLE, R_DOSE, R_BOUNDS, R_TIME, R_CONTRA, R_12H, R_UNIT_MISMATCH})

_ROUTES = {"iv": "IV", "ivp": "IV", "ivpb": "IV", "im": "IM", "sq": "SQ", "subq": "SQ", "sc": "SQ",
           "subcut": "SQ", "po": "PO", "sl": "SL", "pr": "PR", "inh": "INH", "neb": "INH", "top": "TOP"}
_UNITS = {"mcg": "mcg", "ug": "mcg", "mg": "mg", "g": "g", "gm": "g", "unit": "units", "units": "units",
          "u": "units", "iu": "units", "meq": "meq", "ml": "ml", "cc": "ml"}
_STOP = {"pt", "patient", "given", "gave", "dose", "iv", "im", "po", "sq", "sc", "mg", "mcg", "units", "unit",
         "ml", "at", "per", "rn", "nurse", "earlier", "prior", "the", "was", "given", "and", "or", "vs", "x",
         "stat", "prn", "tab", "vial", "bag", "approx", "about", "around"}

_T_FULL = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})[ t]+(\d{1,2}):(\d{2})(?!\d)")
_T_AMPM = re.compile(r"(?<![\d:])(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?(?![a-z])")
_T_COLON = re.compile(r"(?<![\d:])(\d{1,2}):(\d{2})(?![\d:])")
_NUM = re.compile(r"(?<![\w.:/])(-?)(\d+(?:\.\d+)?|\.\d+)\s*(mcg|mg|gm|g|ug|units|unit|iu|u|meq|ml|cc)?(?![\w])")


def _anchor(reference_date: Any) -> date:
    if isinstance(reference_date, datetime):
        return reference_date.date()
    if isinstance(reference_date, date):
        return reference_date
    return datetime.strptime(str(reference_date)[:10], "%Y-%m-%d").date()


def _blank(s: str, m: "re.Match[str]") -> str:
    return s[:m.start()] + " " * (m.end() - m.start()) + s[m.end():]


def _extract_time(work: str, ref: date) -> Tuple[str, Optional[datetime], List[str]]:
    """Explicit time forms. Returns (work_with_time_blanked, datetime|None, reasons)."""
    reasons: List[str] = []
    m = _T_FULL.search(work)
    if m:
        y, mo, d, hh, mm = (int(x) for x in m.groups())
        try:
            return _blank(work, m), datetime(y, mo, d, hh, mm), reasons
        except ValueError:
            return _blank(work, m), None, [R_TIME]
    m = _T_AMPM.search(work)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2) or 0)
        if not (1 <= hh <= 12 and 0 <= mm <= 59):
            return _blank(work, m), None, [R_TIME]
        hh = hh % 12 + (12 if m.group(3) == "p" else 0)
        return _blank(work, m), datetime(ref.year, ref.month, ref.day, hh, mm), reasons
    m = _T_COLON.search(work)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        if hh > 23 or mm > 59:
            return _blank(work, m), None, [R_TIME]
        if len(m.group(1)) == 1:
            reasons.append(R_12H)
        return _blank(work, m), datetime(ref.year, ref.month, ref.day, hh, mm), reasons
    return work, None, reasons


def extract_dose(raw_text: str, reference_date: Any) -> ExtractedDose:
    """Parse one paper-MAR note. Never guesses: every failed field lowers confidence and is named."""
    ref = _anchor(reference_date)
    work = raw_text.lower()
    reasons: List[str] = []
    caps: List[float] = []
    penalty = 0.0

    work, when, t_reasons = _extract_time(work, ref)
    reasons += t_reasons
    if R_12H in t_reasons:
        caps.append(0.70)
    work = work.replace("~", " ").replace("@", " ")

    # --- drug
    matches = F.find_drugs(work)
    canon_set = {m.canonical for m in matches}
    canonical = matches[0].canonical if matches else None
    raw_drug = ""
    if matches:
        raw_drug = raw_text[matches[0].start:matches[0].end]
        if all(m.kind == "fuzzy" for m in matches if m.canonical == canonical):
            dist = max(m.distance for m in matches if m.canonical == canonical)
            penalty += 0.05 * dist
            reasons.append(R_FUZZY)
    else:
        for w in re.findall(r"[a-z][a-z\-']{2,}", work):
            if w not in _STOP:
                raw_drug = raw_text[work.find(w):work.find(w) + len(w)]
                break
        if not raw_drug:
            raw_drug = "???" if "?" in raw_text else ""
        reasons.append(R_ILLEGIBLE)
        caps.append(0.35)
    if len(canon_set) > 1:
        reasons.append(R_CONTRA)
        caps.append(0.45)

    # --- numbers: dose candidates vs bare HHMM time (drug names such as "dextrose 50" hide their digits)
    num_work = work
    for m in matches:
        num_work = num_work[:m.start] + " " * (m.end - m.start) + num_work[m.end:]
    toks = [(m, (-1 if m.group(1) else 1) * float(m.group(2)),
             _UNITS.get(m.group(3)) if m.group(3) else None) for m in _NUM.finditer(num_work)]
    unit_toks = [t for t in toks if t[2] is not None]
    bare = [t for t in toks if t[2] is None]

    def hhmm(t) -> Optional[Tuple[int, int]]:
        m = t[0]
        s = m.group(2)
        if m.group(1) or not re.fullmatch(r"\d{4}", s):
            return None
        h, mi = int(s[:2]), int(s[2:])
        return (h, mi) if h <= 23 and mi <= 59 else None

    dose_tok = None
    extras: List[Any] = []
    if when is None and bare and (unit_toks or len(bare) >= 2):
        times = [t for t in bare if hhmm(t)]
        if times:
            t = times[-1]
            h, mi = hhmm(t)  # type: ignore[misc]
            when = datetime(ref.year, ref.month, ref.day, h, mi)
            bare = [b for b in bare if b is not t]
    if unit_toks:
        distinct = {(t[1], t[2]) for t in unit_toks}
        dose_tok = unit_toks[0]
        if len(distinct) > 1:
            extras.append("multi_dose")
        if bare:
            extras.append("extra_bare_numbers")
    elif bare:
        dose_tok = bare[0]
        if len(bare) > 1:
            extras.append("multi_dose")
    if extras:
        reasons.append(R_CONTRA)
        caps.append(0.45)

    dose_value: Optional[float] = None
    dose_unit: Optional[str] = None
    uncertain = bool(re.search(r"\b(unclear|illegible|unknown|unsure|uncertain)\b", work))
    if dose_tok is not None:
        dose_value, dose_unit = dose_tok[1], dose_tok[2]
        s, e = dose_tok[0].start(), dose_tok[0].end()
        if re.search(r"\?\s*$", work[max(0, s - 3):s]) or re.match(r"\s{0,2}\?", work[e:e + 3]):
            uncertain = True
    if dose_tok is None or uncertain:
        reasons.append(R_DOSE)
        caps.append(0.40)
        if uncertain and dose_tok is not None:
            dose_value = None
            dose_unit = None

    # --- unit + bounds
    if canonical and dose_value is not None:
        spec = F.SPECS[canonical]
        if dose_unit is None:
            dose_unit = spec.dose_unit
            reasons.append(R_UNIT_ASSUMED)
            penalty += 0.05
        ok, why = F.dose_in_bounds(canonical, dose_value, dose_unit)
        if not ok:
            if why == "unit_mismatch_for_drug":
                reasons.append(R_UNIT_MISMATCH)
                caps.append(0.40)
            else:
                reasons.append(R_BOUNDS)
                caps.append(0.30)

    # --- route
    route: Optional[str] = None
    for w in re.findall(r"[a-z]+", work):
        if w in _ROUTES:
            route = _ROUTES[w]
            break
    if route is None:
        reasons.append(R_NO_ROUTE)
        penalty += 0.05

    # --- timestamp
    if when is None:
        if R_TIME not in reasons:
            reasons.append(R_TIME)
        caps.append(0.45)

    conf = round(max(0.0, min([0.95 - penalty] + caps)), 3)
    seen = set()
    reasons = [r for r in reasons if not (r in seen or seen.add(r))]
    return ExtractedDose(
        raw_text=raw_text, raw_drug=raw_drug, canonical_drug=canonical, drug_class=F.drug_class(canonical),
        dose_value=dose_value, dose_unit=dose_unit, route=route,
        timestamp_iso=fmt_ts(when) if when else None, confidence=conf, ambiguity_reasons=reasons,
        extraction_source="deterministic_parser")


_PHI_PATTERNS = (
    re.compile(r"\b(?:MRN|Pt\s*ID|Patient\s*ID)\s*[:#-]?\s*[A-Za-z0-9-]+\b", re.IGNORECASE),
    re.compile(r"\bPatient(?:\s+Name)?\s*[:=]\s*[A-Z][A-Za-z'.-]+(?:\s+[A-Z][A-Za-z'.-]+){0,2}"),
    re.compile(r"\bDOB\s*[:#]?\s*\d{1,4}[-/]\d{1,2}[-/]\d{1,4}\b", re.IGNORECASE),
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
)


def strip_patient_identifiers(text: str) -> str:
    """Redact common patient-identifier tokens before optional external SERV advisory calls."""
    cleaned = text
    for rx in _PHI_PATTERNS:
        cleaned = rx.sub("[REDACTED]", cleaned)
    return cleaned


def extract_with_serv_advisory(raw_text: str, reference_date: Any, serv_client: Any = None) -> ExtractedDose:
    """Deterministic extraction, optionally confirmed by SERV for borderline (0.50 <= conf < 0.80) notes.

    The advisory can only *confirm* what the parser already read: it can never supply a missing dose,
    a missing timestamp, fix an out-of-bounds dose, or resolve a blocking ambiguity. Any failure keeps
    the deterministic result. Patient identifiers are scrubbed before calling external inference.
    """
    base = extract_dose(raw_text, reference_date)
    if serv_client is None or not (0.50 <= base.confidence < 0.80):
        return base
    if BLOCKING_REASONS & set(base.ambiguity_reasons):
        return base
    if base.canonical_drug is None or base.dose_value is None or base.timestamp_iso is None:
        return base
    safe_text = strip_patient_identifiers(raw_text)
    try:
        adv = serv_client.extract(safe_text)
    except Exception:   # NotConfigured, ServCallFailed, or a misbehaving client: fail closed
        return base
    try:
        if float(adv["confidence"]) < 0.80:
            return base
        quote = str(adv["quote"]).strip().lower()
        if not quote or quote not in safe_text.lower():
            return base
        exact = {m.canonical for m in F.find_drugs(str(adv["drug"])) if m.kind != "fuzzy"}
        if exact != {base.canonical_drug}:
            return base
        if adv["dose_value"] is not None:
            unit = _UNITS.get(str(adv["dose_unit"] or "").lower(), base.dose_unit)
            conv = F.convert_dose(float(adv["dose_value"]), unit or base.dose_unit or "",
                                  base.dose_unit or "")
            if conv is None or abs(conv - base.dose_value) > 1e-9:
                return base
        if adv["time_hhmm"] is not None:
            if str(adv["time_hhmm"]) != base.timestamp_iso[11:16]:
                return base
    except (KeyError, TypeError, ValueError):
        return base
    data = base.to_dict()
    data["confidence"] = round(min(0.85, float(adv["confidence"])), 3)
    data["ambiguity_reasons"] = base.ambiguity_reasons + ["serv_advisory_confirmed"]
    data["extraction_source"] = "serv_advisory_validated"
    return ExtractedDose.from_dict(data)
