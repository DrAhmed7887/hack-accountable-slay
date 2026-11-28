# Data Card

## Primary Source: PhysioNet MIMIC-IV-ED Demo v2.2
- **Source:** https://physionet.org/content/mimic-iv-ed-demo/2.2/
- **License:** Open Data Commons Open Database License v1.0 (**ODbL-1.0**, `data/mimic_iv_ed_demo/LICENSE.txt`)
- **Access:** Open-access, de-identified emergency department sample (`100` patients, `222` stays, `1,082` `pyxis` medication dispensing events, `2,764` `medrecon` reconciliation records, `222` `triage` rows). Zero PHI; zero restricted DUA data.
- **Files included (`data/mimic_iv_ed_demo/`):**
  - `edstays.csv.gz` (`222` rows)
  - `pyxis.csv.gz` (`1,082` rows)
  - `medrecon.csv.gz` (`2,764` rows)
  - `triage.csv.gz` (`222` rows)
  - `LICENSE.txt` and `manifest.json` (SHA-256 checksums)

## How the Benchmark Uses This Data (Disclosure)
- **Real medication timelines:** Every patient stay, timestamp, GSN, and Pyxis drug record in the benchmark and web sandbox is extracted from `MIMIC-IV-ED Demo v2.2`.
- **Seeded outage & paper-MAR benchmark (`eval/run_benchmark.py --seed 42`):** Because public de-identified EHR datasets do not label unplanned IT outages or handwritten paper MAR notes, the benchmark deterministically injects 45–90 minute EHR outage windows onto multi-medication ED stays (`n = 150` stays with >= 2 Pyxis rows) and generates 4 strata of realistic downtime paper MAR notes (exact/brand-generic/abbreviation/OCR-perturbed duplicates, clean new orders, ambiguous/illegible notes, and replay/adversarial inputs).
- **Clinical rules status:** Minimum safe re-dosing intervals, single-dose caps, and ISMP high-alert tiers in ChartLock are tagged `physician_reviewed_prototype` in code and UI (physician-reviewed prototype guardrails, not clinically validated).
