import pytest

from downtime_guard import formulary as F
from downtime_guard.models import Verdict
from downtime_guard.shard1_extract import extract_dose
from downtime_guard.shard2_reconcile import reconcile
from helpers import pre, window

REF = "2150-03-11"


def rec(note, doses, skew=20):
    return reconcile(window(), doses, extract_dose(note, REF), skew)


def test_brand_generic_duplicate_hard_hold():
    v = rec("Lovenox 40mg SQ 14:20", [pre("Enoxaparin Sodium")])
    assert v.verdict == Verdict.DUPLICATE_HARD_HOLD and v.matched_pre_outage.canonical_drug == "enoxaparin"


@pytest.mark.parametrize("label,note", [
    ("Morphine Sulfat 4mg/1mL 1mL VIAL", "MSO4 4mg IV 14:30"),
    ("HYDROmorphone (D 1mg/1mL 1mL SYR", "Dilaudid 1 mg IV 14:30"),
    ("Vancomyci 1000mg/200mL 200mL BAG", "Vancomycin 1000 mg IV 14:30"),
    ("Hepari 25000UNIT/250mL 250mL BAG", "heparin 5000 units SQ 14:30"),
    ("Nitroglyce 100mg/250mL 250mL BTL", "ntg 0.4 mg SL 14:05"),
    ("Insulin Human Regular", "Humalog 6 units SQ 14:30"),
])
def test_pyxis_truncated_labels_match_paper_names(label, note):
    assert rec(note, [pre(label)]).verdict == Verdict.DUPLICATE_HARD_HOLD


def test_clock_skew_buffer_extends_window():
    # morphine interval is 120 min; 135 min later is only held because of the 20 min skew buffer
    v = rec("Morphine 4 mg IV 16:15", [pre("Morphine")])
    assert v.verdict == Verdict.DUPLICATE_HARD_HOLD and v.clock_skew_applied and v.safety_window_minutes == 140
    assert rec("Morphine 4 mg IV 16:15", [pre("Morphine")], skew=0).verdict == Verdict.CLEAN_NEW


def test_outside_window_is_clean():
    v = rec("Morphine 4 mg IV 17:00", [pre("Morphine")])
    assert v.verdict == Verdict.CLEAN_NEW and not v.clock_skew_applied


def test_same_class_opioid_overlap_hard_hold_for_class_c():
    v = rec("Dilaudid 1 mg IV 14:20", [pre("Morphine Sulfat 4mg/1mL 1mL VIAL")])
    assert v.verdict == Verdict.DUPLICATE_HARD_HOLD and "same_high_risk_class" in v.reasons[0]
    assert rec("Lovenox 40 mg SQ 14:20", [pre("Heparin Sodium")]).verdict == Verdict.DUPLICATE_HARD_HOLD


def test_class_b_overlap_is_hold_review_but_exact_is_hard_hold():
    assert rec("Versed 2 mg IV 14:20", [pre("LORazepam 2mg/1mL 1mL SYR")]).verdict == Verdict.HOLD_REVIEW
    assert rec("Ativan 1 mg IV 14:20", [pre("LORazepam 2mg/1mL 1mL SYR")]).verdict == Verdict.DUPLICATE_HARD_HOLD


def test_distinct_drug_and_other_stay_are_clean():
    assert rec("Zofran 4 mg IV 14:20", [pre("Morphine")]).verdict == Verdict.CLEAN_NEW
    assert rec("Morphine 4 mg IV 14:20", [pre("Morphine", stay="OTHER")]).verdict == Verdict.CLEAN_NEW


def test_low_confidence_is_refused_not_guessed():
    for note in ("morphine ?mg IV 14:20", "Morphine 4mg IV 2:10", "??? 10mg IV 14:00"):
        v = rec(note, [pre("Morphine")])
        assert v.verdict == Verdict.REFUSE_AMBIGUOUS and v.matched_pre_outage is None
        assert v.iso14971.control_tier == "Escalation Refusal"


def test_iso14971_scoring_and_signoff():
    v = rec("Morphine 4 mg IV 14:20", [pre("Morphine")])
    a = v.iso14971
    assert a.risk_score == a.severity * a.p1_hazard_to_situation * a.p2_situation_to_harm
    assert a.safety_class == "Class C" and a.control_tier == "Inherent Safety Lock"
    assert a.signoff_status == "physician_reviewed_prototype" and 1 <= a.severity <= 5
    clean = F.compute_iso14971("ondansetron", Verdict.CLEAN_NEW, None, 260)
    assert clean.control_tier == "Informational Audit" and clean.safety_class == "Class B"
    assert clean.risk_score < a.risk_score
    with pytest.raises(ValueError):
        F.compute_iso14971("morphine", "MAYBE", None, None)


def test_every_formulary_rule_is_physician_reviewed_prototype():
    assert F.SIGN_OFF_STATUS == "physician_reviewed_prototype"
    assert all(s.sign_off_status == F.SIGN_OFF_STATUS for s in F.SPECS.values())
    assert all(r["sign_off_status"] == F.SIGN_OFF_STATUS for r in F.ISMP_HIGH_ALERT_RULES.values())
    assert F.ISMP_HIGH_ALERT <= set(F.SPECS) and len(F.SPECS) >= 35


@pytest.mark.parametrize("typo,canon", [("ondansetorn", "ondansetron"), ("morphin", "morphine"),
                                        ("vancomysin", "vancomycin"), ("enoxparin", "enoxaparin")])
def test_fuzzy_typos_resolve(typo, canon):
    assert F.normalize_drug(typo) == canon


@pytest.mark.parametrize("junk", ["xqzvtl", "???", "blorbitan", "asdfghjkl", "Aluminum-Magnesium Hy 30mL UDCUP"])
def test_gibberish_is_not_normalized(junk):
    assert F.normalize_drug(junk) is None


def test_dose_bounds():
    assert F.dose_in_bounds("morphine", 4, "mg")[0]
    assert F.dose_in_bounds("morphine", 20, "mg")[0]
    assert not F.dose_in_bounds("morphine", 25, "mg")[0]
    assert not F.dose_in_bounds("morphine", 500, "mg")[0]
    assert not F.dose_in_bounds("morphine", -1, "mg")[0]
    assert F.dose_in_bounds("hydromorphone", 4, "mg")[0]
    assert not F.dose_in_bounds("hydromorphone", 6, "mg")[0]
    assert F.dose_in_bounds("fentanyl", 100, "mcg")[0] and F.dose_in_bounds("fentanyl", 200, "mcg")[0]
    assert not F.dose_in_bounds("fentanyl", 300, "mcg")[0] and not F.dose_in_bounds("fentanyl", 5, "g")[0]
    assert F.dose_in_bounds("vancomycin", 2500, "mg")[0]
    assert not F.dose_in_bounds("vancomycin", 2800, "mg")[0]


@pytest.mark.parametrize("note_text", [
    "morphine 25 mg IV 14:20",
    "hydromorphone 6 mg IV 14:20",
    "fentanyl 300 mcg IV 14:20",
    "vancomycin 2800 mg IV 14:20",
])
def test_tightened_physician_reviewed_caps_refuse_out_of_bounds(note_text):
    ex = extract_dose(note_text, REF)
    assert "implausible_dose_out_of_bounds" in ex.ambiguity_reasons and ex.confidence <= 0.30
    v = rec(note_text, [pre("Morphine")])
    assert v.verdict == Verdict.REFUSE_AMBIGUOUS
