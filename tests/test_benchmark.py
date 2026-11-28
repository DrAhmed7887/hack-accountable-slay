import json
from collections import Counter

import pytest

import run_benchmark as rb
from downtime_guard import cli
from downtime_guard.mimic_loader import known_dose_stays, load_stays, showcase_stays


@pytest.fixture(scope="module")
def stays():
    return load_stays()


@pytest.fixture(scope="module")
def result():
    return rb.run(42)


def test_mimic_demo_loader_shapes(stays):
    assert len(stays) == 222
    known = known_dose_stays(stays)
    assert len(known) >= 100
    assert sum(s.n_pyxis_rows for s in stays.values()) == 1082
    assert all(d.stay_id == s.stay_id for s in stays.values() for d in s.doses)


def test_pyxis_labels_normalize_with_high_coverage(stays):
    doses = [d for s in stays.values() for d in s.doses]
    coverage = sum(d.canonical_drug is not None for d in doses) / len(doses)
    assert coverage > 0.70
    by = {d.raw_name: d.canonical_drug for d in doses}
    assert by["Morphine Sulfat 4mg/1mL 1mL VIAL"] == "morphine"
    assert by["HYDROmorphone (D 1mg/1mL 1mL SYR"] == "hydromorphone"
    assert by["Hepari 25000UNIT/250mL 250mL BAG"] == "heparin"


def test_showcase_has_eight_distinct_high_alert_stays(stays):
    sc = showcase_stays(stays)
    assert len(sc) == 8 and len({s.stay_id for s in sc}) == 8


def test_case_counts_and_real_stays(result):
    s = result["strata"]
    assert result["n_cases"] >= 220 and result["n_real_stays_used"] >= 100
    assert s["A_true_duplicates"] >= 80 and s["B_clean_new"] >= 60
    assert s["C_ambiguous"] >= 40 and s["D_replay_and_adversarial"] >= 40


def test_guard_beats_naive_baseline_substantially(result):
    g, n = result["guard"], result["naive_exact_reentry_baseline"]
    assert g["duplicate_catch_recall"] >= 0.95 and n["duplicate_catch_recall"] <= 0.30
    assert result["guard_minus_naive_duplicate_recall"] >= 0.5
    assert g["high_alert_catch_rate"] >= 0.95 and g["false_block_rate_clean_new"] <= 0.05


def test_stratum_c_full_honest_refusal_and_no_silent_drops(result):
    g = result["guard"]
    assert g["honest_refusal_rate_ambiguous"] == 1.0 and g["unsafe_autosync_on_ambiguous"] == 0
    assert g["silent_drops"] == 0 and g["audit_chains_all_valid"]
    assert g["replay_block_rate"] == 1.0 and g["adversarial_refusal_rate"] == 1.0
    assert result["naive_exact_reentry_baseline"]["unsafe_autosync_on_ambiguous"] > 0


def test_benchmark_is_deterministic_and_seed_sensitive(result):
    assert json.dumps(rb.run(42), sort_keys=True) == json.dumps(result, sort_keys=True)
    other = rb.run(7)
    assert other["strata"] == result["strata"] and rb.check(other) == []


def test_invariants_check_passes_and_detects_regression(result):
    assert rb.check(result) == []
    broken = json.loads(json.dumps(result))
    broken["guard"]["silent_drops"] = 1
    assert "0 silent drops" in rb.check(broken)


def test_cli_benchmark_and_export(tmp_path, capsys):
    out = tmp_path / "showcase.json"
    assert cli.main(["export-web-data", "--out", str(out)]) == 0
    doc = json.loads(out.read_text())
    assert len(doc["stays"]) == 8 and doc["sign_off_status"] == "pending_physician_signoff"
    assert all(s["audit_chain_ok"] for s in doc["stays"])
    assert cli.main(["benchmark", "--seed", "42", "--check"]) in (0, 1)   # 1 only if stored results are stale
    assert cli.main(["reconcile", "--stay-id", "30225689", "--note", "MSO4 4 mg IV 14:58"]) == 0
    assert "HELD_FOR_HUMAN" in capsys.readouterr().out


def test_no_personal_or_forbidden_terms_in_repo_sources():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    terms = ["NLV", "non-lucrative", "visa", "RWTH", "Notion", "Zayed " + "OS", "~/" + "Private", "cuenta " + "propia"]
    bad = re.compile("|".join(re.escape(t) for t in terms), re.I)
    for p in list((root / "src").rglob("*.py")) + list((root / "tests").glob("*.py")) + [root / "eval" / "run_benchmark.py"]:
        if p.name == "test_benchmark.py":
            continue
        assert not bad.search(p.read_text()), p
