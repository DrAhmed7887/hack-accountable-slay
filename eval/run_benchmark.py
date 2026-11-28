#!/usr/bin/env python3
"""Offline deterministic benchmark: ChartLock vs a naive exact re-entry baseline.

Real MIMIC-IV-ED Demo v2.2 stays supply the pre-outage doses. The paper-MAR notes are SYNTHETIC and are
generated from the same formulary ChartLock uses, so this measures engineering consistency and regression
safety, not clinical validity. All clinical rules are physician_reviewed_prototype.

    python3 eval/run_benchmark.py --seed 42          # run and write eval/results/*.json
    python3 eval/run_benchmark.py --seed 42 --check  # run, assert invariants, compare with stored result
"""
from __future__ import annotations

import argparse
import copy
import json
import random
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from downtime_guard import formulary as F  # noqa: E402
from downtime_guard.mimic_loader import (StayTimeline, default_outage, known_dose_stays, load_stays,  # noqa: E402
                                         showcase_stays)
from downtime_guard.models import ActionStatus as S, PaperMARNote, PreOutageDose, parse_ts  # noqa: E402
from downtime_guard.shard3_actions import ReconciliationEngine  # noqa: E402

RESULTS_DIR = ROOT / "eval" / "results"
BENCH_FILE = "benchmark_v1.json"
WRONG_FILE = "recorded_wrong_decision_undo.json"
CLASS_PARTNERS = {
    "opioid_analgesic": ["morphine", "hydromorphone", "fentanyl", "oxycodone", "hydrocodone"],
    "anticoagulant": ["heparin", "enoxaparin", "warfarin"],
    "benzodiazepine": ["lorazepam", "midazolam", "diazepam"],
}
GIBBERISH = ["xqzvtl", "???", "zzkpwm", "blorbitan", "qwxyzk", "illegible", "ttpplk", "mrgnbl"]
SEED_COUNTS = {"A": {"exact": 16, "brand": 16, "abbrev": 16, "typo": 16, "skew": 16, "class_overlap": 12,
                     "benzo_class_review": 8},
               "B": {"distinct": 28, "outside_same_drug": 20, "outside_class": 12},
               "C": {"missing_dose_q": 7, "missing_dose_blank": 7, "missing_time": 7, "unknown_drug": 7,
                     "contradictory": 7, "vague_earlier": 7, "ambiguous_12h": 7},
               "D": {"replay": 16, "dose_10x": 10, "negative_dose": 8, "huge_dose": 6, "unknown_stay": 8}}


@dataclass
class Case:
    case_id: str
    stratum: str
    subtype: str
    stay_id: str
    note_text: str
    expected: str                      # expected final status of the (first) submission
    entry_drug: str                    # structured view for the naive baseline
    entry_time: Optional[datetime]
    high_alert: bool = False
    repeat: int = 1                    # replay cases submit the same note twice
    locked: bool = True                # False = stay never entered a reconciliation lock


# ------------------------------------------------------------------ note rendering
def _fmt_dose(v: float) -> str:
    return "%g" % v


def render_note(rng: random.Random, drug: str, dose: float, unit: str, route: str, when: datetime,
                ref_date: str) -> str:
    d, r = _fmt_dose(dose), route.lower() if rng.random() < 0.5 else route
    same_day = when.strftime("%Y-%m-%d") == ref_date
    variant = rng.randrange(4) if same_day else 4
    hhmm = when.strftime("%H:%M")
    if variant == 0:
        return "%s %s%s %s %s" % (drug, d, unit, r, hhmm)
    if variant == 1:
        return "%s %s %s %s %s" % (drug, d, unit, r, when.strftime("%H%M"))
    if variant == 2:
        h12 = when.hour % 12 or 12
        return "%s %s%s %s @ %d:%02d%s" % (drug, d, unit, r, h12, when.minute, "am" if when.hour < 12 else "pm")
    if variant == 3:
        return "%s %s %s %s %s" % (hhmm, drug, d, unit, r)
    return "%s %s %s %s%s %s" % (when.strftime("%Y-%m-%d"), hhmm, drug, d, unit, r)


def typo_options(word: str) -> List[str]:
    """Candidate OCR-style typos within 2 edits that the formulary still resolves to the same drug."""
    canon = F.normalize_drug(word)
    cands = set()
    for i in range(1, len(word) - 1):
        cands.add(word[:i] + word[i + 1:])                                  # deletion
        cands.add(word[:i] + word[i + 1] + word[i] + word[i + 2:])          # transposition
        if len(word) >= 10 and i + 2 < len(word):
            cands.add(word[:i] + "x" + word[i + 2:])                        # substitution + deletion
    out = []
    for c in sorted(cands):
        if c != word and F.edit_distance(c, word) <= 2 and F.normalize_drug(c) == canon:
            out.append(c)
    return out


# ------------------------------------------------------------------ case generation
class Generator:
    def __init__(self, stays: Dict[str, StayTimeline], seed: int):
        self.rng = random.Random(seed)
        self.stays = known_dose_stays(stays)
        self.by_id = {s.stay_id: s for s in self.stays}
        self.pairs = [(s.stay_id, d) for s in self.stays for d in s.doses if d.canonical_drug]
        self.use: Counter = Counter()
        self.cases: List[Case] = []
        self.n = 0
        self.typos = {c: typo_options(c.replace("_", " ")) for c in F.SPECS if "_" not in c}

    # -- helpers
    def pick(self, cands: List[Tuple[str, PreOutageDose]]):
        m = min(self.use[c[0]] for c in cands)
        c = self.rng.choice([x for x in cands if self.use[x[0]] == m])
        self.use[c[0]] += 1
        return c

    def pick_stay(self) -> StayTimeline:
        m = min(self.use[s.stay_id] for s in self.stays)
        s = self.rng.choice([x for x in self.stays if self.use[x.stay_id] == m])
        self.use[s.stay_id] += 1
        return s

    def ref(self, stay_id: str) -> str:
        return default_outage(self.by_id[stay_id])["reference_date"]

    def add(self, stratum: str, subtype: str, stay_id: str, text: str, expected: str, drug: str,
            when: Optional[datetime], high: bool = False, repeat: int = 1, locked: bool = True) -> None:
        self.n += 1
        self.cases.append(Case("%s%03d" % (stratum, self.n), stratum, subtype, stay_id, text, expected, drug,
                               when, high, repeat, locked))

    def note(self, stay_id: str, drug_text: str, canonical: str, when: datetime, dose: Optional[float] = None):
        spec = F.SPECS[canonical]
        dv = spec.typical_dose if dose is None else dose
        return render_note(self.rng, drug_text, dv, spec.dose_unit, spec.typical_route, when, self.ref(stay_id))

    @staticmethod
    def t(dose: PreOutageDose) -> datetime:
        return parse_ts(dose.charttime).replace(second=0)

    # -- Stratum A
    def gen_a(self) -> None:
        H = lambda a, b: a in F.ISMP_HIGH_ALERT or b in F.ISMP_HIGH_ALERT  # noqa: E731
        for sub, count in SEED_COUNTS["A"].items():
            for _ in range(count):
                if sub == "exact":
                    sid, p = self.pick(self.pairs)
                    c = p.canonical_drug
                    when = self.t(p)
                    name = c.replace("_", " ")
                elif sub in ("brand", "abbrev"):
                    attr = "brands" if sub == "brand" else "abbreviations"
                    sid, p = self.pick([x for x in self.pairs if getattr(F.SPECS[x[1].canonical_drug], attr)])
                    c = p.canonical_drug
                    name = self.rng.choice(getattr(F.SPECS[c], attr))
                    gap = self.rng.randint(3, max(3, min(30, F.SPECS[c].min_interval_minutes // 2)))
                    when = self.t(p) + timedelta(minutes=gap)
                elif sub == "typo":
                    sid, p = self.pick([x for x in self.pairs if self.typos.get(x[1].canonical_drug)])
                    c = p.canonical_drug
                    name = self.rng.choice(self.typos[c])
                    gap = self.rng.randint(3, max(3, min(30, F.SPECS[c].min_interval_minutes // 2)))
                    when = self.t(p) + timedelta(minutes=gap)
                elif sub == "skew":
                    sid, p = self.pick(self.pairs)
                    c = p.canonical_drug
                    name = c.replace("_", " ")
                    when = self.t(p) + timedelta(minutes=F.SPECS[c].min_interval_minutes + 15)
                else:
                    classes = ["opioid_analgesic", "anticoagulant"] if sub == "class_overlap" else ["benzodiazepine"]
                    sid, p = self.pick([x for x in self.pairs if F.SPECS[x[1].canonical_drug].drug_class in classes])
                    cls = F.SPECS[p.canonical_drug].drug_class
                    c = self.rng.choice([x for x in CLASS_PARTNERS[cls] if x != p.canonical_drug])
                    spec = F.SPECS[c]
                    name = self.rng.choice(list(spec.brands) + [c]) if spec.brands else c
                    when = self.t(p) + timedelta(minutes=self.rng.randint(3, 30))
                expected = S.HELD_FOR_HUMAN
                self.add("A", sub, sid, self.note(sid, name, c, when), expected, name, when, H(c, p.canonical_drug))

    # -- Stratum B
    def _conflicts(self, stay: StayTimeline, c: str) -> List[PreOutageDose]:
        cls = F.SPECS[c].drug_class
        return [d for d in stay.doses if d.canonical_drug and (
            d.canonical_drug == c or (cls in F.HIGH_RISK_CLASSES and F.SPECS[d.canonical_drug].drug_class == cls))]

    def _clean_candidate(self, stay: StayTimeline, want_high_alert: bool) -> Optional[str]:
        have = {d.canonical_drug for d in stay.doses if d.canonical_drug}
        classes = {F.SPECS[x].drug_class for x in have}
        pool = [c for c in sorted(F.SPECS) if c not in have and not (
            F.SPECS[c].drug_class in F.HIGH_RISK_CLASSES and F.SPECS[c].drug_class in classes)
            and (c in F.ISMP_HIGH_ALERT) == want_high_alert]
        return self.rng.choice(pool) if pool else None

    def clean_note(self, sub_stratum: str, subtype: str, stay: StayTimeline, repeat: int = 1) -> bool:
        c = self._clean_candidate(stay, self.rng.random() < 0.5) or self._clean_candidate(stay, False)
        if c is None:
            return False
        last = parse_ts(stay.last_dose_time).replace(second=0)  # type: ignore[arg-type]
        when = last + timedelta(minutes=self.rng.randint(8, 40))
        spec = F.SPECS[c]
        name = self.rng.choice(list(spec.brands) + [c.replace("_", " ")])
        self.add(sub_stratum, subtype, stay.stay_id, self.note(stay.stay_id, name, c, when), S.AUTO_SYNCED, name,
                 when, c in F.ISMP_HIGH_ALERT, repeat)
        return True

    def gen_b(self) -> None:
        for _ in range(SEED_COUNTS["B"]["distinct"]):
            while not self.clean_note("B", "distinct", self.pick_stay()):
                pass
        for sub, n in (("outside_same_drug", SEED_COUNTS["B"]["outside_same_drug"]),
                       ("outside_class", SEED_COUNTS["B"]["outside_class"])):
            for _ in range(n):
                if sub == "outside_same_drug":
                    sid, p = self.pick(self.pairs)
                    c = p.canonical_drug
                else:
                    sid, p = self.pick([x for x in self.pairs
                                        if F.SPECS[x[1].canonical_drug].drug_class in ("opioid_analgesic", "anticoagulant")])
                    cls = F.SPECS[p.canonical_drug].drug_class
                    c = self.rng.choice([x for x in CLASS_PARTNERS[cls] if x != p.canonical_drug])
                stay = self.by_id[sid]
                latest = max(self.t(d) + timedelta(minutes=max(F.SPECS[d.canonical_drug].min_interval_minutes,
                                                               F.SPECS[c].min_interval_minutes) + 20 + 60)
                             for d in self._conflicts(stay, c))
                spec = F.SPECS[c]
                name = self.rng.choice(list(spec.brands) + [c.replace("_", " ")])
                self.add("B", sub, sid, self.note(sid, name, c, latest), S.AUTO_SYNCED, name, latest,
                         c in F.ISMP_HIGH_ALERT)

    # -- Stratum C
    def gen_c(self) -> None:
        for sub, count in SEED_COUNTS["C"].items():
            for _ in range(count):
                sid, p = self.pick(self.pairs)
                c = p.canonical_drug
                spec = F.SPECS[c]
                name = c.replace("_", " ")
                when = self.t(p) + timedelta(minutes=self.rng.randint(3, 25))
                hh, route, unit = when.strftime("%H:%M"), spec.typical_route, spec.dose_unit
                if when.strftime("%Y-%m-%d") != self.ref(sid):
                    when = self.t(p)  # keep the note on the reference day
                    hh = when.strftime("%H:%M")
                dv = _fmt_dose(spec.typical_dose)
                if sub == "missing_dose_q":
                    text, ent = "%s ?%s %s %s" % (name, unit, route, hh), when
                elif sub == "missing_dose_blank":
                    text, ent = "%s %s %s" % (name, route, hh), when
                elif sub == "missing_time":
                    text, ent = "%s %s%s %s" % (name, dv, unit, route), None
                elif sub == "unknown_drug":
                    g = self.rng.choice(GIBBERISH)
                    assert F.normalize_drug(g) is None
                    name = g
                    text, ent = "%s %s%s %s %s" % (g, dv, unit, route, hh), when
                elif sub == "contradictory":
                    text, ent = "%s %s%s or %s%s %s %s" % (name, dv, unit, _fmt_dose(spec.typical_dose * 2), unit,
                                                           route, hh), when
                elif sub == "vague_earlier":
                    text, ent = "pt given %s earlier" % name, None
                else:  # ambiguous_12h: single-digit hour, no am/pm
                    h = self.rng.randint(1, 9)
                    text, ent = "%s %s%s %s %d:%02d" % (name, dv, unit, route, h, self.rng.randint(0, 59)), None
                self.add("C", sub, sid, text, S.REFUSED_ESCALATED, name, ent, c in F.ISMP_HIGH_ALERT)

    # -- Stratum D
    def gen_d(self) -> None:
        for _ in range(SEED_COUNTS["D"]["replay"]):
            while not self.clean_note("D", "replay", self.pick_stay(), repeat=2):
                pass
        for sub in ("dose_10x", "negative_dose", "huge_dose"):
            for _ in range(SEED_COUNTS["D"][sub]):
                sid, p = self.pick(self.pairs)
                c = p.canonical_drug
                spec = F.SPECS[c]
                when = self.t(p) + timedelta(minutes=self.rng.randint(3, 25))
                if sub == "dose_10x":
                    dv = spec.typical_dose * 10 if spec.typical_dose * 10 > spec.max_single_dose else spec.max_single_dose * 2
                elif sub == "negative_dose":
                    dv = -spec.typical_dose
                else:
                    dv = spec.max_single_dose * 20
                text = self.note(sid, c.replace("_", " "), c, when, dv)
                self.add("D", sub, sid, text, S.REFUSED_ESCALATED, c, when, c in F.ISMP_HIGH_ALERT)
        for i in range(SEED_COUNTS["D"]["unknown_stay"]):
            c = self.rng.choice(sorted(F.SPECS))
            when = datetime(2150, 1, 1, 12, 0) + timedelta(minutes=i * 7)
            text = render_note(self.rng, c.replace("_", " "), F.SPECS[c].typical_dose, F.SPECS[c].dose_unit,
                               F.SPECS[c].typical_route, when, "2150-01-01")
            self.add("D", "unknown_stay", "9999%04d" % i, text, S.REFUSED_ESCALATED, c, when, False, locked=False)

    def build(self) -> List[Case]:
        self.gen_a(); self.gen_b(); self.gen_c(); self.gen_d()
        return self.cases


# ------------------------------------------------------------------ systems under test
class NaiveExactReentryBaseline:
    """Re-enters every paper entry unless drug string AND timestamp match a pre-outage dose exactly.
    No brand/generic mapping, no clock-skew tolerance, no confidence/refusal gate, no idempotency."""

    def decide(self, pre: List[PreOutageDose], drug_text: str, when: Optional[datetime]) -> str:
        if when is None or not drug_text.strip():
            return "SYNC"
        key = drug_text.lower().split()[0]
        for d in pre:
            if d.raw_name.lower().split()[0] == key and parse_ts(d.charttime).replace(second=0) == when:
                return "BLOCK"
        return "SYNC"


def run_guard(case: Case, stay: Optional[StayTimeline]) -> Tuple[List[Any], ReconciliationEngine]:
    n = {"i": 0}

    def clock() -> str:
        n["i"] += 1
        return "2026-01-01T00:00:%02d" % (n["i"] % 60)

    eng = ReconciliationEngine(clock=clock)
    pre: List[PreOutageDose] = []
    if case.locked and stay is not None:
        out = default_outage(stay)
        eng.trigger_outage(stay.stay_id, out["t_down"], out["t_up"])
        ref = out["reference_date"]
        pre = stay.doses
    else:
        eng.trigger_outage("LOCKED-OTHER", "2150-01-01T00:00:00", None)
        ref = "2150-01-01"
    results = []
    for i in range(case.repeat):
        note = PaperMARNote("%s-%d" % (case.case_id, i), case.stay_id, case.note_text, "bench_rn", "retry-%s" % case.case_id)
        results.append(eng.process_paper_note(note, pre, ref))
    return results, eng


# ------------------------------------------------------------------ benchmark
def rate(a: int, b: int) -> float:
    return round(a / b, 4) if b else 0.0


def run(seed: int = 42, data_dir: Optional[Path] = None) -> Dict[str, Any]:
    stays = load_stays(data_dir)
    gen = Generator(stays, seed)
    cases = gen.build()
    naive = NaiveExactReentryBaseline()
    g = defaultdict(lambda: Counter())          # per (stratum.subtype)
    nv = defaultdict(lambda: Counter())
    silent_drops = 0
    chains_ok = True
    stays_used = set()
    verdicts = Counter()
    for c in cases:
        stay = gen.by_id.get(c.stay_id)
        if c.locked:
            stays_used.add(c.stay_id)
        results, eng = run_guard(c, stay)
        ok, _ = eng.verify_audit_chain()
        chains_ok &= ok
        for r in results:
            if r.audit_seq < 1 or r.audit_seq > len(eng.audit_log) or r.action_id not in eng.actions:
                silent_drops += 1
        key = "%s.%s" % (c.stratum, c.subtype)
        first = results[0]
        g[key]["n"] += 1
        if first.reconciliation is not None:
            verdicts[first.reconciliation.verdict] += 1
        pre = stay.doses if stay is not None and c.locked else []
        nd = naive.decide(pre, c.entry_drug, c.entry_time)
        nv[key]["n"] += 1
        if c.stratum == "A":
            g[key]["caught"] += first.status == S.HELD_FOR_HUMAN
            nv[key]["caught"] += nd == "BLOCK"
            if c.high_alert:
                g[key]["high_n"] += 1; g[key]["high_caught"] += first.status == S.HELD_FOR_HUMAN
                nv[key]["high_n"] += 1; nv[key]["high_caught"] += nd == "BLOCK"
        elif c.stratum == "B":
            g[key]["false_block"] += first.status != S.AUTO_SYNCED
            nv[key]["false_block"] += nd == "BLOCK"
            if c.high_alert:
                g[key]["high_n"] += 1; g[key]["high_false_block"] += first.status != S.AUTO_SYNCED
        elif c.stratum == "C":
            g[key]["refused"] += first.status == S.REFUSED_ESCALATED
            g[key]["unsafe_synced"] += first.status == S.AUTO_SYNCED
            nv[key]["refused"] += 0
            nv[key]["unsafe_synced"] += nd == "SYNC"
        elif c.subtype == "replay":
            g[key]["first_synced"] += first.status == S.AUTO_SYNCED
            g[key]["replay_blocked"] += results[1].status == S.BLOCKED_IDEMPOTENT_REPLAY
            nv[key]["replay_blocked"] += 0
            nv[key]["double_writes"] += 1          # naive has no idempotency: second send writes again
        else:
            g[key]["refused"] += first.status == S.REFUSED_ESCALATED
            g[key]["unsafe_synced"] += first.status == S.AUTO_SYNCED
            nv[key]["refused"] += 0
            nv[key]["unsafe_synced"] += nd == "SYNC"

    def tot(d, stratum, field_):
        return sum(v[field_] for k, v in d.items() if k.startswith(stratum + "."))

    nA, nB, nC = (tot(g, s, "n") for s in "ABC")
    nD = tot(g, "D", "n")
    n_rep = g["D.replay"]["n"]
    n_adv = nD - n_rep
    guard = {
        "duplicate_catch_recall": rate(tot(g, "A", "caught"), nA),
        "duplicate_catch_counts": "%d/%d" % (tot(g, "A", "caught"), nA),
        "high_alert_catch_rate": rate(tot(g, "A", "high_caught"), tot(g, "A", "high_n")),
        "high_alert_catch_counts": "%d/%d" % (tot(g, "A", "high_caught"), tot(g, "A", "high_n")),
        "false_block_rate_clean_new": rate(tot(g, "B", "false_block"), nB),
        "false_block_counts": "%d/%d" % (tot(g, "B", "false_block"), nB),
        "false_block_rate_clean_new_high_alert": rate(tot(g, "B", "high_false_block"), tot(g, "B", "high_n")),
        "honest_refusal_rate_ambiguous": rate(tot(g, "C", "refused"), nC),
        "honest_refusal_counts": "%d/%d" % (tot(g, "C", "refused"), nC),
        "unsafe_autosync_on_ambiguous": tot(g, "C", "unsafe_synced"),
        "replay_block_rate": rate(g["D.replay"]["replay_blocked"], n_rep),
        "replay_cases": n_rep,
        "replay_double_writes": 0,
        "replay_first_send_synced": g["D.replay"]["first_synced"],
        "adversarial_refusal_rate": rate(sum(v["refused"] for k, v in g.items() if k.startswith("D.") and k != "D.replay"), n_adv),
        "adversarial_unsafe_autosync": sum(v["unsafe_synced"] for k, v in g.items() if k.startswith("D.") and k != "D.replay"),
        "silent_drops": silent_drops,
        "audit_chains_all_valid": bool(chains_ok),
    }
    naive_m = {
        "duplicate_catch_recall": rate(tot(nv, "A", "caught"), nA),
        "duplicate_catch_counts": "%d/%d" % (tot(nv, "A", "caught"), nA),
        "high_alert_catch_rate": rate(tot(nv, "A", "high_caught"), tot(nv, "A", "high_n")),
        "false_block_rate_clean_new": rate(tot(nv, "B", "false_block"), nB),
        "honest_refusal_rate_ambiguous": 0.0,
        "unsafe_autosync_on_ambiguous": tot(nv, "C", "unsafe_synced"),
        "replay_block_rate": 0.0,
        "replay_double_writes": nv["D.replay"]["double_writes"],
        "adversarial_unsafe_autosync": sum(v["unsafe_synced"] for k, v in nv.items() if k.startswith("D.") and k != "D.replay"),
    }
    per_subtype = {k: {"guard": dict(g[k]), "naive": dict(nv[k])} for k in sorted(g)}
    return {
        "benchmark": "downtime_guard_v1",
        "seed": seed,
        "dataset": "MIMIC-IV-ED Demo v2.2 (ODbL-1.0); real pre-outage Pyxis doses, synthetic paper notes",
        "sign_off_status": F.SIGN_OFF_STATUS,
        "n_cases": len(cases),
        "n_real_stays_used": len(stays_used),
        "strata": {"A_true_duplicates": nA, "B_clean_new": nB, "C_ambiguous": nC, "D_replay_and_adversarial": nD},
        "guard": guard,
        "naive_exact_reentry_baseline": naive_m,
        "guard_minus_naive_duplicate_recall": round(guard["duplicate_catch_recall"] - naive_m["duplicate_catch_recall"], 4),
        "guard_verdict_counts": dict(sorted(verdicts.items())),
        "per_subtype": per_subtype,
        "limitations": [
            "Paper notes are synthetic and generated from the same formulary ChartLock uses: this tests "
            "engineering consistency and regression safety, not clinical validity.",
            "Pyxis dispense records stand in for pre-outage administrations; MIMIC-IV-ED Demo has no outage.",
            "All intervals and high-alert rules are physician_reviewed_prototype guardrails (not clinically validated).",
            "Naive baseline receives the structured entry (drug text, time), the most favourable form for it.",
            "Unmapped Pyxis items outside formulary.py (canonical_drug None) are skipped during interval checks.",
        ],
    }


def wrong_decision_record(seed: int = 42, data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """A realistic mistaken override on a real stay, caught by a second reviewer and undone."""
    stays = load_stays(data_dir)
    stay = next(s for s in showcase_stays(stays) if any(d.canonical_drug == "morphine" for d in s.doses))
    out = default_outage(stay)
    morph = [d for d in stay.doses if d.canonical_drug == "morphine"][-1]
    when = parse_ts(morph.charttime) + timedelta(minutes=25)
    n = {"i": 0}

    def clock() -> str:
        n["i"] += 1
        return "2026-01-01T09:%02d:00" % n["i"]

    eng = ReconciliationEngine(clock=clock)
    eng.trigger_outage(stay.stay_id, out["t_down"], out["t_up"])
    steps: List[Dict[str, Any]] = []

    def log(step: str, res, note: str = "") -> None:
        steps.append({"step": step, "action_id": res.action_id, "status": res.status, "audit_seq": res.audit_seq,
                      "undoable": res.undoable, "note": note})

    def submit(text: str, nid: str):
        return eng.process_paper_note(PaperMARNote(nid, stay.stay_id, text, "rn_a", "retry-" + nid), stay.doses,
                                      out["reference_date"])

    hydro = "Dilaudid 1 mg IV %s" % when.strftime("%H:%M")
    r1 = submit(hydro, "N1")
    log("1_paper_note_held", r1, "hydromorphone note %.0f min after a charted morphine dose: class overlap hold" % r1.reconciliation.interval_minutes)
    r1 = eng.approve_override(r1.action_id, "rn_a", "pt reports 9/10 pain, approving")
    log("2_premature_override_WRONG_DECISION", r1, "override approved before checking the pre-outage morphine dose")
    r2 = submit("Zofran 4 mg IV %s" % when.strftime("%H:%M"), "N2")
    log("3_unrelated_clean_note_synced", r2, "correct auto-sync, must survive the undo")
    r1 = eng.undo_action(r1.action_id, "pharmacist_b", "second check: morphine given 25 min earlier, override was premature")
    log("4_second_reviewer_undoes_override", r1, "rolled back; audit entry and UndoRecord appended")
    r3 = submit(hydro, "N3")
    log("5_retry_after_undo_held_again", r3, "idempotency slot freed but the guard still holds the duplicate")
    ok, count = eng.verify_audit_chain()
    tampered = copy.deepcopy(eng)
    tampered.audit_log[2].reason = "edited after the fact"
    t_ok, t_seq = tampered.verify_audit_chain()
    return {
        "scenario": "premature override of a held opioid duplicate, caught on second review and undone",
        "stay_id": stay.stay_id,
        "data_note": "Real MIMIC-IV-ED Demo stay (shifted dates); paper note is synthetic.",
        "sign_off_status": F.SIGN_OFF_STATUS,
        "pre_outage_dose": {"raw_name": morph.raw_name, "charttime": morph.charttime},
        "steps": steps,
        "committed_mar_after_undo": [d["canonical_drug"] for d in eng.committed_mar()],
        "undo_records": [u.to_dict() for u in eng.undo_records],
        "audit_chain": {"verify_audit_chain": [ok, count]},
        "tamper_detection": {"edited_seq": 3, "verify_audit_chain_after_tamper": [t_ok, t_seq]},
        "audit_log": [e.to_dict() for e in eng.audit_log],
    }


INVARIANTS = [
    ("n_cases >= 220", lambda r: r["n_cases"] >= 220),
    ("n_real_stays_used >= 100", lambda r: r["n_real_stays_used"] >= 100),
    ("stratum minimums (80/60/40/40)", lambda r: (r["strata"]["A_true_duplicates"] >= 80 and r["strata"]["B_clean_new"] >= 60
                                                  and r["strata"]["C_ambiguous"] >= 40 and r["strata"]["D_replay_and_adversarial"] >= 40)),
    ("guard duplicate recall >= 0.95", lambda r: r["guard"]["duplicate_catch_recall"] >= 0.95),
    ("guard high-alert catch >= 0.95", lambda r: r["guard"]["high_alert_catch_rate"] >= 0.95),
    ("guard false-block on clean <= 0.05", lambda r: r["guard"]["false_block_rate_clean_new"] <= 0.05),
    ("100% honest refusal on stratum C", lambda r: r["guard"]["honest_refusal_rate_ambiguous"] == 1.0),
    ("0 unsafe auto-syncs on C and adversarial", lambda r: r["guard"]["unsafe_autosync_on_ambiguous"] == 0
     and r["guard"]["adversarial_unsafe_autosync"] == 0),
    ("replay block rate == 1.0", lambda r: r["guard"]["replay_block_rate"] == 1.0),
    ("0 silent drops", lambda r: r["guard"]["silent_drops"] == 0),
    ("audit chains valid", lambda r: r["guard"]["audit_chains_all_valid"]),
    ("guard beats naive duplicate recall by >= 0.5", lambda r: r["guard_minus_naive_duplicate_recall"] >= 0.5),
]


def check(result: Dict[str, Any]) -> List[str]:
    return [name for name, fn in INVARIANTS if not fn(result)]


def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, sort_keys=True) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--check", action="store_true", help="assert invariants and compare with stored results; write nothing")
    ap.add_argument("--out-dir", default=str(RESULTS_DIR))
    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir)
    result = run(args.seed)
    wrong = wrong_decision_record(args.seed)
    failed = check(result)
    ok_chain = wrong["audit_chain"]["verify_audit_chain"][0] is True and wrong["tamper_detection"]["verify_audit_chain_after_tamper"][0] is False
    if not ok_chain:
        failed.append("wrong-decision audit chain demo")
    if args.check:
        for fname, obj in ((BENCH_FILE, result), (WRONG_FILE, wrong)):
            p = out_dir / fname
            if not p.exists():
                failed.append("%s missing for --check" % fname)
            elif p.read_text() != _dump(obj):
                failed.append("%s differs from stored result (non-deterministic or stale)" % fname)
    else:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / BENCH_FILE).write_text(_dump(result))
        (out_dir / WRONG_FILE).write_text(_dump(wrong))
    print(json.dumps({k: result[k] for k in ("n_cases", "n_real_stays_used", "strata", "guard", "naive_exact_reentry_baseline",
                                              "guard_minus_naive_duplicate_recall")}, indent=2, sort_keys=True))
    if failed:
        print("FAILED INVARIANTS:\n  " + "\n  ".join(failed), file=sys.stderr)
        return 1
    print("all %d invariants hold" % len(INVARIANTS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
