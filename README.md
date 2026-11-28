# ChartLock

**Research prototype. Not a medical device. Formulary rules are physician-reviewed prototype guardrails (`physician_reviewed_prototype`), not clinically validated.**

**Live Demo (no setup, ~30 s):** https://drahmed7887.github.io/hack-accountable-slay/

**Buyer:** Hospital patient-safety and clinical IT leads who own EHR downtime and uptime recovery procedures.
**Stake:** When an EHR goes down, nurses chart on paper; when it comes back, someone re-keys those entries by hand. A repeated high-alert dose, or a guessed illegible note, can reach a patient.
**Headline outcome:** **`100/100` duplicates caught vs `15/100` naive · `49/49` ambiguous notes refused · `0` unsafe auto-syncs · `16/16` replays blocked** on `257` cases across `165` real MIMIC-IV-ED Demo v2.2 stays.

ChartLock reconciles each paper note against the pre-outage record and does one of four things:
auto-sync a clean entry, hold a likely duplicate for a named human, refuse an ambiguous note, or block a replay.
Every step is appended to a SHA-256 hash-chained audit log, and every human override can be undone.

![Workflow: one paper note through Shard 1, the optional SERV advisory, Shard 2 and Shard 3](docs/workflow.svg)

## Try it

CLI and tests run offline, no keys, no network:

```bash
PYTHONPATH=src python3 -m downtime_guard.cli demo
pytest -q && python3 eval/run_benchmark.py --seed 42 --check
```

Browser workspace (opens on the **ER Workstation (With vs Without)** live comparison; connects to FastAPI when served by `uvicorn`, or falls back to the parity-checked JavaScript port):

```bash
PYTHONPATH=src uvicorn api.app:app --port 8000   # live connected backend + ER workstation at http://localhost:8000/
python3 -m http.server 8000                      # static fallback at http://localhost:8000/web/
```

It also works from GitHub Pages or by opening `web/index.html` directly: the data ships as `web/data/bundle.js`.

## Headline result

Seed 42, 257 cases on 165 real MIMIC-IV-ED Demo v2.2 stays (ODbL-1.0). Pre-outage doses are real Pyxis records;
paper notes are synthetic (see Limits). Source: `eval/results/benchmark_v1.json`.

| Metric | ChartLock | Naive Exact Re-entry |
|---|---|---|
| True duplicates caught (n=100) | **100/100** | 15/100 |
| High-alert duplicates caught (n=50) | **50/50** | 10% |
| False blocks on clean new orders (n=60) | **0/60** | 0% |
| Honest refusal on ambiguous notes (n=49) | **49/49** | 0/49 |
| Unsafe auto-syncs on ambiguous notes | **0** | 49 |
| Replay blocked (n=16) | **16/16** | 0/16 (16 double writes) |
| Unsafe auto-syncs on adversarial notes (n=32) | **0** | 32 |

"Naive Exact Re-entry" re-keys every note unless the drug name and the exact minute both match a pre-outage dose. It has no brand mapping, skew tolerance, refusal gate or idempotency.
It is given the structured entry, the most favourable form for it.

## Decision Map

| Shard | File | Decision |
|---|---|---|
| 1 Extract | `src/downtime_guard/shard1_extract.py` | Reads drug, dose, route and time from messy text. Names every failed field and lowers confidence. Below 0.80 the note is refused. |
| Optional SERV advisory | `src/downtime_guard/serv_adapter.py` | Fail-closed. Can only confirm what the parser already read; never fills a missing dose or time. Off by default. |
| 2 Reconcile | `src/downtime_guard/shard2_reconcile.py`, `formulary.py` | Compares with pre-outage doses inside the safety window plus a 20 minute clock-skew buffer. Scores severity × P1 × P2 (ISO 14971 style). Verdict: `CLEAN_NEW`, `DUPLICATE_HARD_HOLD`, `HOLD_REVIEW` or `REFUSE_AMBIGUOUS`. |
| 3 Action | `src/downtime_guard/shard3_actions.py` | Auto-sync, hold, refuse or block replay (idempotency key). Override and reject need a clinician ID and a reason of at least 5 characters. Undo frees the idempotency slot. SHA-256 audit chain. |

## Accountability layer

- Held items wait for a named human. An empty clinician ID or a short reason is refused, and the refusal is shown.
- Only `HELD_FOR_HUMAN` items can be overridden or rejected. Only synced or overridden items can be undone.
- `eval/results/recorded_wrong_decision_undo.json` records a premature override on a real stay, a second reviewer's undo,
  and the retry being held again. The browser replay regenerates the same six entry hashes.
- Editing any audit entry breaks the chain at that entry (`tamper_detection` in the same file).

## Layout

```
src/downtime_guard/   formulary, three shards, SERV adapter, CLI
web/                  workspace (engine.js is the JS port, app.js the UI, data/bundle.js the data)
api/app.py            FastAPI wrapper serving web/ plus /api/*
eval/                 run_benchmark.py and results/*.json
tests/                pytest suite incl. Python vs JavaScript parity and API tests
scripts/              export_web_bundle.py, make_workflow.py
docs/                 workflow.svg, workflow.png, workflow_4x5.png
```

Regenerate the web assets: `python3 scripts/export_web_bundle.py && python3 scripts/make_workflow.py`.
Judge map: `JUDGES.md`. Every claim mapped to a file and key: `CLAIMS.md`. Data: `DATA_CARD.md`.

## Limits

- Paper notes are synthetic and generated from the same formulary ChartLock uses. The benchmark shows engineering consistency and regression safety, not clinical validity.
- Pyxis dispenses stand in for pre-outage administrations; MIMIC-IV-ED Demo contains no outage and no paper charting.
- All intervals, dose bounds and ISMP tiers are physician-reviewed prototype guardrails (`physician_reviewed_prototype`). This is not validated for clinical use.
- The parser covers the formulary in `formulary.py`. Unmapped Pyxis items (`canonical_drug` None) are skipped during interval comparison, and unknown drugs are refused or escalated. Input is typed text, not images.
- Outage window checks flag out-of-window paper timestamps as reasons without changing the hold/clean verdict; web fonts load from Google Fonts when online with system fallbacks offline.
- The naive baseline is one simple strategy, not a vendor product, so the comparison is an engineering reference only.
- State is in memory with no authentication, persistence or EHR integration. The audit log proves tampering is detectable, not that a deployment is secure.
