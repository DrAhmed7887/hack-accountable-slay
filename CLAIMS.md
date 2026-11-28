# Claims and evidence (ChartLock)

Every number below is read from a committed file. Formulary rules and tiers are physician-reviewed prototype guardrails (`physician_reviewed_prototype`); nothing here claims clinical validation.
Reproduce: `python3 eval/run_benchmark.py --seed 42 --check`. B = `eval/results/benchmark_v1.json`, R = `eval/results/recorded_wrong_decision_undo.json`.

| Claim | File | Key or test |
|---|---|---|
| 257 cases on 165 real stays, seed 42 | B | `n_cases`, `n_real_stays_used`, `seed` |
| Strata sizes 100 / 60 / 49 / 48 | B | `strata.A_true_duplicates`, `B_clean_new`, `C_ambiguous`, `D_replay_and_adversarial` |
| Duplicate catch 100/100 (ChartLock) vs 15/100 (naive) | B | `guard.duplicate_catch_counts`, `naive_exact_reentry_baseline.duplicate_catch_counts` |
| High-alert catch 50/50 vs 10% | B | `guard.high_alert_catch_counts`, `naive_exact_reentry_baseline.high_alert_catch_rate` |
| 0/60 false blocks on clean new orders | B | `guard.false_block_counts` |
| 49/49 honest refusal vs 0% | B | `guard.honest_refusal_counts`, `naive_exact_reentry_baseline.honest_refusal_rate_ambiguous` |
| 0 unsafe auto-syncs on ambiguous notes (naive: 49) | B | `guard.unsafe_autosync_on_ambiguous`, `naive_exact_reentry_baseline.unsafe_autosync_on_ambiguous` |
| 0 unsafe auto-syncs on adversarial notes (naive: 32) | B | `guard.adversarial_unsafe_autosync`, `naive_exact_reentry_baseline.adversarial_unsafe_autosync` |
| Replay blocked 16/16; naive double-writes 16 | B | `guard.replay_block_rate`, `guard.replay_first_send_synced`, `naive_exact_reentry_baseline.replay_double_writes` |
| 0 silent drops; all audit chains valid | B | `guard.silent_drops`, `guard.audit_chains_all_valid` |
| ChartLock minus naive duplicate recall = 0.85 | B | `guard_minus_naive_duplicate_recall` |
| Limitations stated | B | `limitations` |
| Physician-reviewed prototype rules | B, R; `src/downtime_guard/formulary.py` | `sign_off_status`; `SIGN_OFF_STATUS`; test `test_every_formulary_rule_is_physician_reviewed_prototype` |
| Wrong override caught and undone on a real stay | R | `steps`, `undo_records`, `committed_mar_after_undo` |
| Audit chain valid (6 entries); edit at seq 3 detected | R | `audit_chain.verify_audit_chain`, `tamper_detection` |
| Override needs clinician ID and 5+ character reason | `shard3_actions.py` | `MIN_REASON_CHARS`; test `test_override_requires_clinician_and_reason` |
| Idempotent replay blocked | `shard3_actions.py` | `idempotency_key`; test `test_idempotent_replay_is_blocked_and_audited` |
| 20 minute clock-skew buffer; 0.80 confidence floor | `shard2_reconcile.py` | `DEFAULT_CLOCK_SKEW_MINUTES`, `CONFIDENCE_FLOOR` |
| ISO 14971 style severity × P1 × P2 | `formulary.py` | `compute_iso14971`; test `test_iso14971_scoring_and_signoff` |
| SERV can only confirm, fails closed | `shard1_extract.py`, `serv_adapter.py` | `extract_with_serv_advisory`; tests `test_advisory_*`, `test_serv_adapter.py` |
| Browser engine equals Python engine (ASCII input + banker's rounding + hashes) | `web/engine.js` | `tests/test_js_parity.py` |
| Browser replay reproduces the recorded hashes | `web/app.js`, R | `replayRecorded`, `audit_log[].entry_hash` |
| Page works with no backend | `web/data/bundle.js` | `scripts/export_web_bundle.py` |
| API mirrors the engine | `api/app.py` | `tests/test_api.py` |
| Diagram numbers are computed by the engine | `scripts/make_workflow.py` | `trace()` |
