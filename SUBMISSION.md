# ChartLock — Accountable Agents Submission

> **Disclaimer:** Research prototype. Not a medical device. Formulary rules are physician-reviewed prototype guardrails (`physician_reviewed_prototype`), not clinically validated. Real medication timelines come from PhysioNet MIMIC-IV-ED Demo v2.2 (ODbL-1.0); EHR outage windows and handwritten paper MAR notes are synthetic.

## Project Basics
- **Project Name:** ChartLock
- **Tagline (Elevator Pitch):** Stop duplicate ER doses when the EHR comes back up — an accountable 3-shard reconciliation guard for paper downtime MAR entries.
- **Track Choice & Rationale:** **Community & Operations**
  - *Rationale:* Unplanned EHR downtimes hit emergency department clinical operations directly, spiking nurse workload and forcing rushed manual paper-to-eMAR re-entry. ChartLock protects frontline ED medication operations with deterministic safety holds, honest ambiguity refusals, idempotent replay blocking, and reversible human accountability.
- **Repository:** `https://github.com/DrAhmed7887/hack-accountable-slay`
- **Live Interactive Demo:** `https://drahmed7887.github.io/hack-accountable-slay/` `[enable Pages at G5]`
- **Local Live Server (30-second judge check):** `PYTHONPATH=src uvicorn api.app:app --port 8000` (or static fallback `python3 -m http.server 8000` -> `/web/`)

---

## The Problem & Clinical Stake
When an emergency department EHR goes down, nurses chart medications on paper. When the system comes back online, staff must re-key handwritten paper Medication Administration Record (MAR) notes into the live eMAR under heavy ED load.

Published safety literature documents the stake:
- In a 2025 retrospective analysis of 204 hospital EHR downtime adverse event reports, **96.1%** (n=196) were unplanned, medication-related events were the single largest category (**25.5%**, n=52), and **76.0%** disrupted patient care (`PMID:41135583`).
- Across 76 EHR-downtime safety reports screened from 80,381 reports, medication ordering and administration accounted for **14.5%** (n=11), and **46%** (n=35) noted missing or unfollowed downtime procedures (`PMID:28575417`).
- During a 96-hour EHR breakdown across three EDs, high staff workload (>=4/6) jumped from **28.5% to 38.4%** at a regional trauma center ED (p=0.006) and **22.9% to 41%** at a rural community ED (p=0.0002) (`PMID:31572707`).

Standard exact-string EHR re-entry checks fail when a paper note uses a brand name (`Lovenox` vs pre-outage `heparin`, `Dilaudid` vs `morphine`), has clock skew between a wall clock and Pyxis dispense, is illegible (`morphine ?mg IV`), or gets double-submitted on reconnect.

---

## What ChartLock Does (3-Shard Decision Map)

Every paper MAR note passes through three typed, deterministic shards (with an optional, fail-closed advisory check):

1. **Shard 1 — Extract & Honest-Failure Gate (`src/downtime_guard/shard1_extract.py`, Rule + Deterministic Parser)**
   - Extracts `drug`, `dose`, `route`, and `timestamp` from messy free text.
   - Names every missing, contradictory, or out-of-bounds field and lowers `confidence`.
   - Below the `0.80` confidence floor, ChartLock refuses (`REFUSE_AMBIGUOUS`) and escalates to a human instead of guessing.
2. **Optional SERV Advisory (`src/downtime_guard/serv_adapter.py`, Fail-Closed LLM Hook)**
   - Off by default; fails closed. Can only confirm what the deterministic parser already extracted — never fills a missing dose/time or overrides an out-of-bounds guard.
3. **Shard 2 — Reconcile & ISO 14971 Scoring (`src/downtime_guard/shard2_reconcile.py`, `formulary.py`, Rule + Structured Risk Model)**
   - Reconciles against pre-outage MIMIC-IV-ED Pyxis records inside each drug's safety window plus a **20-minute clock-skew buffer** (`DEFAULT_CLOCK_SKEW_MINUTES = 20`).
   - Maps brand names, abbreviations, typos, and same-class high-alert overlaps (`opioid_analgesic`, `anticoagulant`, `benzodiazepine`).
   - Computes ISO 14971-style `severity × P1 × P2` risk score and emits one of four verdicts: `CLEAN_NEW`, `DUPLICATE_HARD_HOLD`, `HOLD_REVIEW`, or `REFUSE_AMBIGUOUS`.
4. **Shard 3 — Idempotent Action, Human Hold & Undo (`src/downtime_guard/shard3_actions.py`, State Machine + SHA-256 Audit Chain)**
   - Auto-syncs `CLEAN_NEW` entries with deterministic idempotency keys (blocking duplicate network/button retries).
   - Holds `DUPLICATE_HARD_HOLD` and `HOLD_REVIEW` entries in `HELD_FOR_HUMAN`; overrides or rejections require a named `clinician_id` and a clinical `reason` of at least **5 characters** (`MIN_REASON_CHARS = 5`).
   - Appends every event to a **SHA-256 hash-chained audit log** (`prev_hash` -> `entry_hash`) and supports one-click **UNDO** rollback of premature approvals or clean syncs, freeing the idempotency slot while re-checking any retry.

---

## Accountability Layer & Recorded Wrong Decision + Undo
- **Permissions & Thresholds:** Only `HELD_FOR_HUMAN` items can be overridden or rejected; only `AUTO_SYNCED` or `OVERRIDDEN_APPROVED` items can be undone. Missing clinician ID or `< 5` character reasons are rejected with an inline guard error.
- **Recorded Wrong Decision & Undo (`eval/results/recorded_wrong_decision_undo.json`, stay `30225689`):**
  1. `hydromorphone` paper note 25 min after a charted `Morphine Sulfat 4mg/1mL 1mL VIAL` dose -> held (`HELD_FOR_HUMAN`, audit seq 2).
  2. Premature clinician override approved (`rn_a`, `OVERRIDDEN_APPROVED`, audit seq 3 — the recorded wrong decision).
  3. Unrelated clean note (`ondansetron`) auto-synced (`AUTO_SYNCED`, audit seq 4).
  4. Second reviewer (`pharmacist_b`) catches the prior morphine dose and executes **UNDO** (`UNDONE_ROLLED_BACK`, `UNDO-0001`, audit seq 5). `ondansetron` remains committed to the MAR.
  5. Retry of the same `hydromorphone` note after undo is still held (`HELD_FOR_HUMAN`, audit seq 6).
  - **Audit chain verification:** All **6** entries verify (`verify_audit_chain` = `[true, 6]`); editing entry `seq 3` in a tampered copy breaks verification immediately at **seq 3** (`[false, 3]`).

---

## Benchmark & Testing Evidence (Works Beyond the Demo)
Reproduced deterministically via `PYTHONPATH=src python3 eval/run_benchmark.py --seed 42 --check` (`eval/results/benchmark_v1.json`):
- **Scope:** **257 cases** across **165 real MIMIC-IV-ED Demo v2.2 stays** (`seed = 42`, 4 strata: `100` true duplicates, `60` clean new orders, `49` ambiguous notes, `48` replay & adversarial notes).

| Metric | ChartLock | Naive Exact Re-entry |
|---|---:|---:|
| True duplicates caught (`n=100`) | **100/100** | 15/100 |
| High-alert duplicates caught (`n=50`) | **50/50** | 10% (`5/50`) |
| False blocks on clean new orders (`n=60`) | **0/60** | 0% (`0/60`) |
| Honest refusal on ambiguous notes (`n=49`) | **49/49** | 0/49 (`0%`) |
| Unsafe auto-syncs on ambiguous notes (`n=49`) | **0** | 49 |
| Replay blocked (`n=16`) | **16/16** | 0/16 (`16` double writes) |
| Unsafe auto-syncs on adversarial notes (`n=32`) | **0** | 32 |
| Silent drops / audit chain failures | **0 / 0** | — |

- **Automated Test Suite:** `pytest -q` passes **188/188 tests (100%)**, including **83 Python/JS parity tests** (`tests/test_js_parity.py`), FastAPI endpoint tests (`tests/test_api.py`), and failure-oriented tests covering low-confidence refusal, missing/out-of-bounds single doses (`morphine > 20 mg`, `hydromorphone > 4 mg`, `fentanyl > 200 mcg`, `vancomycin > 2500 mg`), clinician ID/reason enforcement, tamper detection, and fail-closed SERV advisory behavior.
- **Live Free-Text Sandbox:** Judges can paste any unseen paper MAR note into either the **ER Workstation (With vs Without)** or **Outage Sandbox** tab—both run identically via FastAPI (`/api/*`) or the parity-checked offline JS engine (`web/engine.js`).

---

## Data Card & Honest Limits
- **Dataset:** PhysioNet `MIMIC-IV-ED Demo v2.2` (`ODbL-1.0`), `100` patients, `222` stays, `1,082` Pyxis dispenses, `2,764` medrecon rows. Zero PHI.
- **Disclosure:** Pre-outage doses are real Pyxis records; EHR outage windows (`45–90 min`) and handwritten paper MAR notes are deterministically generated from the formulary. This tests engineering consistency and regression safety, not clinical validity.
- **Rules Status:** Clinical intervals, dose bounds, and ISMP tiers are tagged `physician_reviewed_prototype` (not clinically validated).
- **Deployment Scope:** In-memory state without EHR write-back, authentication, or image OCR (typed text input).

---

## Built With
Python · FastAPI · Pydantic · Vanilla JavaScript (parity-checked port) · HTML/CSS · PhysioNet MIMIC-IV-ED Demo v2.2 (`ODbL-1.0`) · pytest · Playwright
