# FinGuard Anomaly Agent (`v1.0`)

A modular payment transaction monitoring and anomaly detection pipeline built for banking and fintech decline analysis. It detects statistically significant decline-rate spikes, performs hierarchical root-cause attribution, filters low-volume noise, separates scope shadows, and evaluates detections against ground-truth incidents.

---

## Problem & Objective

In payment processing, raw decline rates are noisy and easily misread. A single elevated hour does not necessarily indicate a production incident, and a spike in a sub-channel can echo across aggregate totals. This project focuses on:

- Monitoring hourly payment attempts across scopes (`ALL`, `Mobile App`, etc.) and decline categories (`TECHNICAL`, `CUSTOMER`).
- Preventing alert fatigue through consecutive-hour confirmation, minimum excess/hourly decline thresholds, dynamic windowing, and feedback-loop exclusion.
- Benchmarking pipeline quality with an automated evaluation harness (`TP`, `FP`, `ALL_SHADOW`, `Recall`, `Precision`, `TTD`, and root-cause accuracy).

---

## Architecture & Data Flow

```text
sql/metrics.sql
      │
      ▼
src/generate.py        ──▶  data/bank_data.db (SQLite)
                                    │
                                    ▼
src/detect.py          ──▶  alert_log (two-proportion Z-test + dynamic window + filters)
                                    │
                                    ▼
src/root_cause.py      ──▶  incident grouping & hierarchical root-cause signals
                                    │
                                    ▼
src/evaluate.py        ──▶  TP / FP / ALL_SHADOW / TTD / root-cause report
                                    │
                                    ▼
tests/test_pipeline.py ──▶  pytest verification suite
```

## Key Engineering Decisions & Trade-offs

| Decision | Chosen Approach | Rationale |
| :--- | :--- | :--- |
| **Statistical Test** | One-sided two-proportion Z-test (`two_proportion_z_test`) | Compares decline proportions across varying hourly volumes while only flagging upward degradations (`p1 > p2`). |
| **Baseline & Windowing** | Same-hour historical baseline + dynamic window (`MIN_SAMPLE_SIZE = 100`) | Preserves intraday/weekly seasonality; expands up to 3 hours during low-volume night hours while staying at 1 hour during peak traffic. |
| **Feedback-Loop Guard** | Exclude alerted hours from future baselines | Stops ongoing outages from becoming the "new normal" and masking recovery or duration. |
| **Noise Filtering** | `MIN_EXCESS_DECLINES = 5`, `MIN_HOUR_DECLINES = 3`, `CONSECUTIVE_HOURS_REQUIRED = 2` | Suppresses small night-time fluctuations (e.g., 2–3 extra declines) that trigger false pages without hurting technical outage recall. |
| **Shadow Separation** | `ALL_SHADOW` classification | Avoids double-counting an aggregate `ALL` reflection as a separate `FALSE_POSITIVE` when a child channel (`Mobile App`) already captured the incident. |
| **Loss Accounting** | Exclude orders recovered by retry (`SUCCESS`) | Prevents retried and eventually successful payments from inflating unrecovered financial loss estimates. |

## Evaluation Metrics

- **Recall:** Primary safety metric—measures whether real incidents were caught (`100.0%` on the benchmark outage).
- **Precision (Excl. Shadow):** Measures operational signal quality without penalizing aggregate `ALL` echoes.
- **Time-To-Detection (TTD):** Measures detection latency in hours from incident onset to first alert.
- **Root-Cause Accuracy:** Verifies whether attributed signals (e.g., `v4.3`, `BankA`) point engineers to the right failure surface.

## v1.0 Verification Summary

- **Test Suite:** `pytest -v` → `4 passed` (Z-test edge cases, consecutive incident grouping, `ALL_SHADOW` separation, and retry-recovery SQL check).
- **Benchmark Scenario (`Mobile App` v4.3 Technical Outage):**
  - **Recall:** `100.0%` (`1 / 1`)
  - **Precision (Excl. Shadow):** Verified after eliminating the low-volume night false positive
  - **TTD:** `1.0 hour`
  - **Root-Cause Accuracy:** `100.0%`

## Limitations & Roadmap (`v1.1+`)

- **Local Simulation Scope:** Currently uses SQLite and synthetic scenarios; production deployment requires multi-region ingestion, schema contracts, and stricter concurrency controls.
- **Test Fixtures:** Integration checks currently reference local `data/bank_data.db`; migrating them to isolated `tmp_path` SQLite fixtures will speed up CI runs.
- **Next Iterations:** Multi-incident scenarios, automated regression thresholds, GitHub Actions CI for `pytest`, and richer cross-channel correlation.
