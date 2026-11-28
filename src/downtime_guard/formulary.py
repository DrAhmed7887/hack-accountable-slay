"""ED formulary: normalization, classes, ISMP high-alert set, intervals, dose bounds, ISO 14971 scoring.

Every interval, dose bound and high-alert rule below is a physician-reviewed prototype guardrail
and carries SIGN_OFF_STATUS = "physician_reviewed_prototype". Not clinically validated.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .models import ISO14971Assessment, Verdict

SIGN_OFF_STATUS = "physician_reviewed_prototype"

DRUG_CLASSES = (
    "opioid_analgesic", "anticoagulant", "insulin", "electrolyte_high_alert", "antiemetic",
    "antipyretic_analgesic", "nsaid", "antibiotic", "beta_blocker", "benzodiazepine",
    "loop_diuretic", "ppi", "nitrate", "electrolyte", "vitamin", "other",
)

# ISMP high-alert "Class C" set (as specified for this project).
ISMP_HIGH_ALERT = frozenset({
    "insulin", "heparin", "enoxaparin", "warfarin", "morphine", "hydromorphone", "fentanyl",
    "oxycodone", "potassium_chloride", "magnesium_sulfate", "vancomycin", "nitroglycerin",
})
ISMP_HIGH_ALERT_RULES = {
    d: {"rule": "ISMP high-alert medication: re-dose inside safety window is a hard hold",
        "sign_off_status": SIGN_OFF_STATUS}
    for d in sorted(ISMP_HIGH_ALERT)
}

# Classes where a different drug of the same class inside the window is treated as a duplicate risk.
HIGH_RISK_CLASSES = frozenset({"opioid_analgesic", "anticoagulant", "benzodiazepine"})

CLASS_B_CLASSES = frozenset({"benzodiazepine", "antibiotic", "beta_blocker", "nsaid", "loop_diuretic",
                             "antiemetic", "antipyretic_analgesic"})
CLASS_B_DRUGS = frozenset({"haloperidol", "naloxone", "octreotide", "calcium_gluconate", "dextrose_50",
                           "hydrocodone"})


@dataclass(frozen=True)
class DoseSpec:
    canonical: str
    drug_class: str
    min_interval_minutes: int
    max_single_dose: float
    dose_unit: str
    typical_dose: float
    typical_route: str
    brands: Tuple[str, ...] = ()
    abbreviations: Tuple[str, ...] = ()
    other_aliases: Tuple[str, ...] = ()
    sign_off_status: str = SIGN_OFF_STATUS


def _d(canonical, cls, interval, maxd, unit, typ, route, brands=(), abbr=(), other=()):
    return DoseSpec(canonical, cls, interval, float(maxd), unit, float(typ), route,
                    tuple(brands), tuple(abbr), tuple(other))


_SPECS: List[DoseSpec] = [
    _d("morphine", "opioid_analgesic", 120, 20, "mg", 4, "IV", ["duramorph"], ["mso4"], ["morphine sulfat", "morphine sulfate"]),
    _d("hydromorphone", "opioid_analgesic", 120, 4, "mg", 1, "IV", ["dilaudid"], [], ["hydromorphone (d", "hydromorph"]),
    _d("fentanyl", "opioid_analgesic", 60, 200, "mcg", 50, "IV", ["sublimaze"], [], ["fentanyl citrate"]),
    _d("oxycodone", "opioid_analgesic", 240, 30, "mg", 5, "PO", ["percocet", "oxycontin", "roxicodone"], [], []),
    _d("hydrocodone", "opioid_analgesic", 240, 20, "mg", 5, "PO", ["vicodin", "norco"], [], ["hydrocodone-acetamin"]),
    _d("heparin", "anticoagulant", 240, 10000, "units", 5000, "SQ", [], [], ["hepari", "heparin sodium"]),
    _d("heparin_flush", "other", 60, 1000, "units", 100, "IV", [], [], ["heparin flush"]),
    _d("enoxaparin", "anticoagulant", 720, 150, "mg", 40, "SQ", ["lovenox"], [], []),
    _d("warfarin", "anticoagulant", 1440, 15, "mg", 5, "PO", ["coumadin", "jantoven"], [], []),
    _d("insulin", "insulin", 120, 50, "units", 6, "SQ", ["humalog", "novolog", "lantus", "humulin", "novolin"], [],
       ["insulin human regular", "insulin regular", "insulin lispro", "insulin aspart", "insulin glargine"]),
    _d("potassium_chloride", "electrolyte_high_alert", 240, 40, "meq", 20, "PO", ["klor-con"], ["kcl"],
       ["potassium chloride", "potassium cl"]),
    _d("magnesium_sulfate", "electrolyte_high_alert", 240, 6, "g", 2, "IV", [], ["mgso4"],
       ["magnesium sulfate", "magnesium sulfat", "magnesium sulf"]),
    _d("vancomycin", "antibiotic", 480, 2500, "mg", 1000, "IV", ["vancocin"], ["vanc"], ["vancomyci"]),
    _d("ondansetron", "antiemetic", 240, 16, "mg", 4, "IV", ["zofran"], [], []),
    _d("metoclopramide", "antiemetic", 360, 20, "mg", 10, "IV", ["reglan"], [], []),
    _d("acetaminophen", "antipyretic_analgesic", 240, 1000, "mg", 650, "PO", ["tylenol"], ["apap"], []),
    _d("ibuprofen", "nsaid", 360, 800, "mg", 400, "PO", ["motrin", "advil"], [], []),
    _d("ketorolac", "nsaid", 360, 30, "mg", 15, "IV", ["toradol"], [], []),
    _d("aspirin", "nsaid", 1440, 650, "mg", 325, "PO", [], ["asa"], []),
    _d("ceftriaxone", "antibiotic", 720, 4000, "mg", 1000, "IV", ["rocephin"], [], []),
    _d("cefepime", "antibiotic", 480, 2000, "mg", 1000, "IV", ["maxipime"], [], []),
    _d("piperacillin_tazobactam", "antibiotic", 360, 4500, "mg", 3375, "IV", ["zosyn"], ["pip-tazo", "pip/tazo"],
       ["piperacillin-tazobactam", "piperacillin tazobactam"]),
    _d("amoxicillin", "antibiotic", 480, 1000, "mg", 500, "PO", ["amoxil"], [], []),
    _d("azithromycin", "antibiotic", 1440, 1000, "mg", 500, "PO", ["zithromax"], [], []),
    _d("ciprofloxacin", "antibiotic", 720, 750, "mg", 400, "IV", ["cipro"], [], ["ciprofloxa"]),
    _d("metronidazole", "antibiotic", 480, 1000, "mg", 500, "IV", ["flagyl"], [], []),
    _d("metoprolol", "beta_blocker", 360, 100, "mg", 25, "PO", ["lopressor", "toprol"], [],
       ["metoprolol tartrate", "metoprolol succinate"]),
    _d("labetalol", "beta_blocker", 120, 300, "mg", 20, "IV", ["trandate"], [], []),
    _d("lisinopril", "other", 1440, 80, "mg", 10, "PO", ["zestril", "prinivil"], [], []),
    _d("lorazepam", "benzodiazepine", 120, 8, "mg", 1, "IV", ["ativan"], [], []),
    _d("midazolam", "benzodiazepine", 60, 20, "mg", 2, "IV", ["versed"], [], []),
    _d("diazepam", "benzodiazepine", 120, 20, "mg", 5, "IV", ["valium"], [], []),
    _d("furosemide", "loop_diuretic", 240, 200, "mg", 40, "IV", ["lasix"], [], []),
    _d("pantoprazole", "ppi", 720, 80, "mg", 40, "IV", ["protonix"], [], []),
    _d("omeprazole", "ppi", 720, 80, "mg", 20, "PO", ["prilosec"], [], []),
    _d("nitroglycerin", "nitrate", 15, 10, "mg", 0.4, "SL", ["nitrostat", "tridil"], ["ntg"], ["nitroglyce"]),
    _d("calcium_gluconate", "electrolyte", 120, 4, "g", 1, "IV", [], [], ["calcium gluconate", "calcium gluco", "ca gluconate"]),
    _d("thiamine", "vitamin", 720, 500, "mg", 100, "IV", [], [], []),
    _d("folic_acid", "vitamin", 1440, 5, "mg", 1, "PO", [], [], ["folic acid", "folate"]),
    _d("dextrose_50", "other", 30, 50, "g", 25, "IV", [], ["d50"], ["dextrose 50%", "dextrose 50"]),
    _d("naloxone", "other", 15, 10, "mg", 0.4, "IV", ["narcan"], [], []),
    _d("octreotide", "other", 480, 500, "mcg", 100, "IV", ["sandostatin"], [], []),
    _d("lactulose", "other", 240, 120, "ml", 30, "PO", ["kristalose", "enulose"], [], []),
    _d("lidocaine", "other", 60, 300, "mg", 100, "IV", ["xylocaine"], [], []),
    _d("albuterol", "other", 20, 10, "mg", 2.5, "INH", ["ventolin", "proventil"], [], []),
    _d("diphenhydramine", "other", 240, 100, "mg", 25, "IV", ["benadryl"], [], []),
    _d("haloperidol", "other", 120, 20, "mg", 5, "IM", ["haldol"], [], []),
]

SPECS: Dict[str, DoseSpec] = {s.canonical: s for s in _SPECS}
assert all(s.drug_class in DRUG_CLASSES for s in _SPECS)

# alias -> (canonical, kind)
ALIASES: Dict[str, Tuple[str, str]] = {}
for _s in _SPECS:
    _generic = _s.canonical.replace("_", " ")
    ALIASES.setdefault(_generic, (_s.canonical, "generic"))
    ALIASES.setdefault(_s.canonical, (_s.canonical, "generic"))
    for _a in _s.brands:
        ALIASES.setdefault(_a, (_s.canonical, "brand"))
    for _a in _s.abbreviations:
        ALIASES.setdefault(_a, (_s.canonical, "abbreviation"))
    for _a in _s.other_aliases:
        ALIASES.setdefault(_a, (_s.canonical, "pyxis_or_label"))

_ALT = "|".join(re.escape(a) for a in sorted(ALIASES, key=lambda x: (-len(x), x)))
_ALIAS_RE = re.compile(r"(?<![a-z0-9])(?:%s)(?![a-z0-9])" % _ALT)
_FUZZY_KEYS = sorted(a for a in ALIASES if re.fullmatch(r"[a-z]{6,}", a))


def edit_distance(a: str, b: str) -> int:
    """Optimal string alignment distance (insert, delete, substitute, adjacent transposition)."""
    la, lb = len(a), len(b)
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            c = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + c)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[la][lb]


def max_fuzzy_distance(token_len: int) -> int:
    """Bounded tolerance: tokens of 6-7 letters allow 1 edit, 8+ letters allow 2. Shorter: exact only."""
    if token_len < 6:
        return 0
    return 1 if token_len < 8 else 2


@dataclass(frozen=True)
class DrugMatch:
    canonical: str
    start: int
    end: int
    kind: str      # generic | brand | abbreviation | pyxis_or_label | fuzzy
    distance: int


def find_drugs(text: str) -> List[DrugMatch]:
    """All drug mentions in text (exact alias hits, then bounded fuzzy hits), ordered by position."""
    low = text.lower()
    out: List[DrugMatch] = []
    masked = list(low)
    for m in _ALIAS_RE.finditer(low):
        canon, kind = ALIASES[m.group(0)]
        out.append(DrugMatch(canon, m.start(), m.end(), kind, 0))
        for i in range(m.start(), m.end()):
            masked[i] = " "
    rest = "".join(masked)
    for m in re.finditer(r"[a-z]{6,}", rest):
        tok = m.group(0)
        limit = max_fuzzy_distance(len(tok))
        if limit == 0:
            continue
        best, cands = limit + 1, set()
        for key in _FUZZY_KEYS:
            if abs(len(key) - len(tok)) > limit:
                continue
            dist = edit_distance(tok, key)
            if dist < best:
                best, cands = dist, {ALIASES[key][0]}
            elif dist == best:
                cands.add(ALIASES[key][0])
        if best <= limit and len(cands) == 1:
            out.append(DrugMatch(next(iter(cands)), m.start(), m.end(), "fuzzy", best))
    out.sort(key=lambda x: x.start)
    return out


def normalize_drug(text: str) -> Optional[str]:
    """Canonical drug for a Pyxis label, brand, abbreviation or typo; None for unknown/gibberish."""
    found = {m.canonical for m in find_drugs(text)}
    if len(found) == 1:
        return next(iter(found))
    if len(found) > 1:
        first = find_drugs(text)[0]
        return first.canonical
    return None


def drug_class(canonical: Optional[str]) -> Optional[str]:
    return SPECS[canonical].drug_class if canonical in SPECS else None


def min_interval_minutes(canonical: str) -> int:
    return SPECS[canonical].min_interval_minutes


_UNIT_TO_BASE = {"mcg": 0.001, "mg": 1.0, "g": 1000.0}


def convert_dose(value: float, unit: str, target_unit: str) -> Optional[float]:
    """Convert between mass units; same non-mass unit passes through; incompatible -> None."""
    if unit == target_unit:
        return value
    if unit in _UNIT_TO_BASE and target_unit in _UNIT_TO_BASE:
        return value * _UNIT_TO_BASE[unit] / _UNIT_TO_BASE[target_unit]
    return None


def dose_in_bounds(canonical: str, value: float, unit: str) -> Tuple[bool, str]:
    """(ok, reason). Rejects non-finite/non-positive doses, incompatible units and doses over the max single dose."""
    spec = SPECS[canonical]
    if not math.isfinite(value) or value <= 0:
        return False, "non_positive_dose"
    conv = convert_dose(value, unit, spec.dose_unit)
    if conv is None:
        return False, "unit_mismatch_for_drug"
    if conv > spec.max_single_dose:
        return False, "exceeds_max_single_dose"
    return True, "ok"


def safety_class_for(canonical: Optional[str]) -> str:
    if canonical in ISMP_HIGH_ALERT:
        return "Class C"
    if canonical in CLASS_B_DRUGS or drug_class(canonical) in CLASS_B_CLASSES:
        return "Class B"
    if canonical is None:
        return "Class B"   # unknown drug: be conservative
    return "Class A"


_SEVERITY_OVERRIDE = {
    "insulin": 5, "heparin": 5, "enoxaparin": 5, "morphine": 5, "hydromorphone": 5, "fentanyl": 5,
    "potassium_chloride": 5, "warfarin": 4, "oxycodone": 4, "magnesium_sulfate": 4,
    "nitroglycerin": 4, "vancomycin": 3,
}
_SEVERITY_BY_SAFETY = {"Class C": 4, "Class B": 3, "Class A": 2}
_P1_BY_VERDICT = {Verdict.CLEAN_NEW: 1, Verdict.HOLD_REVIEW: 3,
                  Verdict.DUPLICATE_HARD_HOLD: 4, Verdict.REFUSE_AMBIGUOUS: 2}
_P2_BY_SAFETY = {"Class C": 4, "Class B": 3, "Class A": 2}


def compute_iso14971(canonical_drug: Optional[str], verdict_type: str,
                     interval_minutes: Optional[float], safety_window_minutes: Optional[int]) -> ISO14971Assessment:
    """ISO 14971-style scoring: risk_score = severity * P1 * P2 (1..125). Physician-reviewed prototype."""
    if verdict_type not in Verdict.ALL:
        raise ValueError("unknown verdict_type %r" % verdict_type)
    sc = safety_class_for(canonical_drug)
    severity = _SEVERITY_OVERRIDE.get(canonical_drug or "", _SEVERITY_BY_SAFETY[sc])
    p1 = _P1_BY_VERDICT[verdict_type]
    close = (verdict_type in (Verdict.DUPLICATE_HARD_HOLD, Verdict.HOLD_REVIEW)
             and interval_minutes is not None and safety_window_minutes
             and interval_minutes < 0.5 * safety_window_minutes)
    if close:
        p1 = min(5, p1 + 1)
    p2 = _P2_BY_SAFETY[sc]
    if verdict_type == Verdict.DUPLICATE_HARD_HOLD and sc == "Class C":
        tier = "Inherent Safety Lock"
    elif verdict_type in (Verdict.DUPLICATE_HARD_HOLD, Verdict.HOLD_REVIEW):
        tier = "Protective Hard Hold"
    elif verdict_type == Verdict.REFUSE_AMBIGUOUS:
        tier = "Escalation Refusal"
    else:
        tier = "Informational Audit"
    rationale = ("%s severity=%d P1=%d P2=%d for %s under %s; %s. Scales and thresholds are physician-reviewed "
                 "prototype guardrails (physician_reviewed_prototype), not clinically validated."
                 % (sc, severity, p1, p2, canonical_drug or "unknown drug", verdict_type, tier))
    return ISO14971Assessment(severity, p1, p2, severity * p1 * p2, sc, tier, rationale, SIGN_OFF_STATUS)


def typical_dose(canonical: str) -> Tuple[float, str, str]:
    s = SPECS[canonical]
    return s.typical_dose, s.dose_unit, s.typical_route
