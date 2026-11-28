import pytest

from downtime_guard.formulary import dose_in_bounds
from downtime_guard.models import ExtractedDose
from downtime_guard.shard1_extract import extract_dose, extract_with_serv_advisory

REF = "2026-11-28"


def test_brand_dose_route_and_tilde_time():
    e = extract_dose("Lovenox 40mg SQ ~14:15", REF)
    assert (e.canonical_drug, e.dose_value, e.dose_unit, e.route) == ("enoxaparin", 40.0, "mg", "SQ")
    assert e.timestamp_iso == "2026-11-28T14:15:00" and e.confidence >= 0.9 and not e.ambiguity_reasons


def test_bare_hhmm_and_unit_assumed_from_formulary():
    e = extract_dose("Zofran 4 IV 1430", REF)
    assert e.canonical_drug == "ondansetron" and e.dose_unit == "mg"
    assert e.timestamp_iso.endswith("14:30:00") and e.confidence >= 0.8


def test_abbreviation_with_am_pm_time():
    e = extract_dose("MSO4 2mg iv @ 2:10pm", REF)
    assert e.canonical_drug == "morphine" and e.timestamp_iso == "2026-11-28T14:10:00" and e.route == "IV"


def test_full_iso_prefix_and_embedded_date_override_reference_date():
    assert extract_dose("2026-11-28 14:15 Morphine 4 mg IV", "1999-01-01").timestamp_iso == "2026-11-28T14:15:00"
    e = extract_dose("Vancomycin 1000mg IV 2150-03-11 04:10", REF)
    assert e.timestamp_iso == "2150-03-11T04:10:00" and e.dose_value == 1000 and e.confidence >= 0.9


def test_unknown_drug_is_refused_with_reason():
    e = extract_dose("??? 10mg IV 14:00", REF)
    assert e.canonical_drug is None and e.confidence <= 0.35 and "illegible_or_unknown_drug" in e.ambiguity_reasons
    g = extract_dose("xqzvtl 5mg IV 14:00", REF)
    assert g.canonical_drug is None and g.confidence <= 0.35


@pytest.mark.parametrize("text", ["morphine ?mg IV 14:00", "morphine IV 14:00", "morphine dose unclear IV 14:00"])
def test_missing_or_ambiguous_dose(text):
    e = extract_dose(text, REF)
    assert e.confidence <= 0.40 and "missing_or_ambiguous_dose" in e.ambiguity_reasons and e.dose_value is None


def test_missing_timestamp():
    e = extract_dose("Morphine 4 mg IV", REF)
    assert e.timestamp_iso is None and e.confidence <= 0.45
    assert "missing_administration_timestamp" in e.ambiguity_reasons
    v = extract_dose("pt given insulin earlier", REF)
    assert v.canonical_drug == "insulin" and v.confidence <= 0.40


@pytest.mark.parametrize("text", ["morphine 500mg IV 14:00", "morphine -4mg IV 14:00", "hydromorphone 20 mg IV 14:00",
                                  "heparin 500000 units IV 14:00"])
def test_out_of_bounds_dose(text):
    e = extract_dose(text, REF)
    assert e.confidence <= 0.30 and "implausible_dose_out_of_bounds" in e.ambiguity_reasons


def test_contradictory_note():
    for text in ("morphine 2mg or 4mg IV 14:00", "morphine 4 mg and zofran 4 mg IV 14:00"):
        e = extract_dose(text, REF)
        assert e.confidence <= 0.45 and "contradictory_note_content" in e.ambiguity_reasons


def test_single_digit_hour_without_am_pm_is_ambiguous():
    e = extract_dose("Morphine 4mg IV 2:10", REF)
    assert e.confidence < 0.8 and "ambiguous_12h_time" in e.ambiguity_reasons


def test_drug_name_digits_are_not_doses():
    e = extract_dose("18:43 dextrose 50 25 g iv", REF)
    assert e.canonical_drug == "dextrose_50" and e.dose_value == 25 and e.confidence >= 0.9


def test_extracted_dose_json_roundtrip_and_strict_types():
    e = extract_dose("Lovenox 40mg SQ ~14:15", REF)
    assert ExtractedDose.from_dict(e.to_dict()) == e
    with pytest.raises(TypeError):
        ExtractedDose("x", "x", None, None, None, None, None, None, "high")  # type: ignore[arg-type]


# ---- SERV advisory hook
class FakeServ:
    def __init__(self, reply=None, exc=None):
        self.reply, self.exc, self.calls, self.last_text = reply, exc, 0, ""

    def extract(self, text):
        self.calls += 1
        self.last_text = text
        if self.exc:
            raise self.exc
        return self.reply


BORDERLINE = "vancomysn 1000 1430"


def _adv(**kw):
    base = {"drug": "vancomycin", "dose_value": 1000, "dose_unit": "mg", "route": None, "time_hhmm": "14:30",
            "quote": "vancomysn 1000", "confidence": 0.9}
    base.update(kw)
    return base


def test_advisory_confirms_borderline_note_without_changing_values():
    base = extract_dose(BORDERLINE, REF)
    assert 0.5 <= base.confidence < 0.8
    out = extract_with_serv_advisory(BORDERLINE, REF, FakeServ(_adv()))
    assert out.confidence >= 0.8 and out.extraction_source == "serv_advisory_validated"
    assert (out.canonical_drug, out.dose_value, out.timestamp_iso) == (base.canonical_drug, base.dose_value, base.timestamp_iso)


@pytest.mark.parametrize("reply", [_adv(drug="heparin"), _adv(dose_value=100), _adv(time_hhmm="15:30"),
                                   _adv(confidence=0.5), _adv(quote="not in the note")])
def test_advisory_disagreement_keeps_deterministic_result(reply):
    base = extract_dose(BORDERLINE, REF)
    assert extract_with_serv_advisory(BORDERLINE, REF, FakeServ(reply)) == base


def test_advisory_failure_keeps_deterministic_result():
    base = extract_dose(BORDERLINE, REF)
    assert extract_with_serv_advisory(BORDERLINE, REF, FakeServ(exc=RuntimeError("boom"))) == base


@pytest.mark.parametrize("text", ["morphine ?mg IV 14:00", "Morphine 4 mg IV", "morphine 500mg IV 14:00",
                                  "Morphine 4mg IV 2:10"])
def test_advisory_never_overrides_blocking_failures(text):
    client = FakeServ(_adv(drug="morphine", dose_value=4, time_hhmm="14:00", quote="morphine", confidence=0.99))
    out = extract_with_serv_advisory(text, REF, client)
    assert out == extract_dose(text, REF) and out.confidence < 0.8


def test_nan_dose_rejected_in_bounds():
    assert dose_in_bounds("morphine", float("nan"), "mg") == (False, "non_positive_dose")


def test_advisory_strips_patient_identifiers_before_sending():
    client = FakeServ(_adv())
    out = extract_with_serv_advisory("Patient: Jane Doe; MRN: A987654; vancomysn 1000 1430", REF, client)
    assert client.calls == 1
    assert "A987654" not in client.last_text and "Jane Doe" not in client.last_text
    assert out.extraction_source == "serv_advisory_validated"
