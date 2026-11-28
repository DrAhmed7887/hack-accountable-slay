# Judge map: ChartLock (Accountable Agents)

Research prototype on real MIMIC-IV-ED Demo v2.2 (ODbL-1.0) timelines. Formulary rules are physician-reviewed prototype guardrails (`physician_reviewed_prototype`), not clinically validated. Not a medical device.
Fastest check (about 30 seconds): open the live workspace at https://drahmed7887.github.io/hack-accountable-slay/ (or run locally: `PYTHONPATH=src uvicorn api.app:app --port 8000` at `/`), step through **Connection Drops** -> **Reconnect: Without vs With ChartLock**, or click **Auto-Play Shift Story**. (Static fallback: `python3 -m http.server 8000`, open `/web/`.)

| Criterion | Where to look | Command |
|---|---|---|
| **30% Works beyond the demo** | Any unseen free-text note runs live in the sandbox. 257-case seeded benchmark, 4 strata, plus a naive baseline. JS port checked against Python on 83 parity cases. | `pytest -q && python3 eval/run_benchmark.py --seed 42 --check` |
| **25% Solves a real task** | Reconciling paper MAR entries after an EHR outage: `src/downtime_guard/shard2_reconcile.py`, `formulary.py`. 100/100 duplicates caught vs 15/100; 0/60 false blocks. | `python3 eval/run_benchmark.py --seed 42` |
| **25% Fails honestly** | Low confidence is refused, never guessed: 49/49 ambiguous notes refused, 0 unsafe auto-syncs. Empty clinician ID or short reason is refused in the UI. SERV is advisory and fail-closed. | `pytest -q tests/test_shard1_extract.py tests/test_shard3_actions.py` |
| **20% Shows the work** | `CLAIMS.md` maps each claim to a file and JSON key. `DATA_CARD.md` discloses what is real and synthetic. Limitations are listed in `README.md` and `eval/results/benchmark_v1.json` (`limitations`). | `PYTHONPATH=src python3 -m downtime_guard.cli demo` |

## Decision Map
`docs/workflow.svg` traces `Lovenox 40mg SQ 14:15` through Shard 1, the optional SERV advisory, Shard 2 and Shard 3. Live version: the `Live 3-Shard Decision Map` panel, or the `Decision Map & Audit` tab.

## Accountability layer
- Holds need a named clinician and a reason of at least 5 characters: `shard3_actions.py` (`_check_human`), test `test_override_requires_clinician_and_reason`.
- Undo and a SHA-256 hash-chained audit log: tests `test_undo_rolls_back_frees_slot_and_extends_chain`, `test_audit_chain_detects_tampering`.

## Test cases (12 named, 6 are failure cases)
Success: `test_brand_generic_duplicate_hard_hold`, `test_pyxis_truncated_labels_match_paper_names`, `test_clock_skew_buffer_extends_window`, `test_clean_note_autosyncs_and_is_undoable`, `test_idempotent_replay_is_blocked_and_audited`, `test_same_class_opioid_overlap_hard_hold_for_class_c`.
Failure: `test_low_confidence_is_refused_not_guessed`, `test_missing_or_ambiguous_dose`, `test_out_of_bounds_dose`, `test_override_requires_clinician_and_reason`, `test_audit_chain_detects_tampering`, `test_advisory_failure_keeps_deterministic_result`.
Run all: `pytest -q`. Python vs JavaScript: `pytest -q tests/test_js_parity.py`. API: `pytest -q tests/test_api.py`.

## Recorded wrong decision
`eval/results/recorded_wrong_decision_undo.json`: premature override of a held opioid duplicate, caught by a second reviewer, undone, retry held again; chain valid at 6 entries, tampered copy fails at seq 3. Replay it in the browser with `Replay Recorded Wrong Decision & Undo` (it checks the hashes against this file), or regenerate: `python3 eval/run_benchmark.py --seed 42`.
