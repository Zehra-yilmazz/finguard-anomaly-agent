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
src/generate.py
      │
      ▼
data/bank_data.db (SQLite)
      │
      ▼
src/detect.py  ◀── sql/metrics.sql
      │
      ▼
alert_log (two-proportion Z-test + dynamic window + filters)
      │
      ├──▶ src/root_cause.py ──▶ root-cause signals + financial impact
      │
      └──▶ src/evaluate.py   ──▶ TP / FP / ALL_SHADOW / TTD / root-cause accuracy

tests/test_pipeline.py: pytest checks for the pipeline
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
- **Root-Cause Accuracy:** Passes only if the detected signals exactly match the injected ones (`v4.3` and `3DS Timeout`).

## v1.0 Verification Summary

- **Test Suite:** `pytest -v` → `4 passed` (Z-test edge cases, consecutive incident grouping, `ALL_SHADOW` separation, and retry-recovery SQL check).
- **Benchmark Scenario (`Mobile App` v4.3 3DS outage, synthetic data, single seed):**
  - **Recall:** 1 / 1
  - **False positives:** 0 (one aggregate `ALL` echo reported separately)
  - **TTD:** 2.0 hours
  - **Root cause:** `3DS Timeout` + `v4.3`

## Limitations

- **Synthetic data:** All data is generated locally, and the results come from a single seed and a single incident.
- **Threshold tuning:** Thresholds were chosen on the same scenario they are evaluated on.
- **Aggregate echo:** The `ALL` echo still reports a spurious `BankA` signal.
- **Financial impact:** It starts at the first alert and uses assumed commission and permanent-loss rates.
- **Test fixtures:** Some tests depend on a local `data/bank_data.db` and pass without checking anything if it is missing.
- **Production readiness:** SQLite simulation only; no live ingestion, schema contracts or concurrency controls.

## Business Framing

Raw decline rates in payment systems rarely speak for themselves. A single elevated hour does not automatically mean an outage, and a localized failure can echo across aggregate dashboards. In this project, the business problem was framed around three operational realities:

- **Alert fatigue vs. missed outages:** Waking on-call engineers for small, low-volume fluctuations erodes trust in monitoring; missing sustained degradations carries direct revenue and SLA risk.
- **Actionable triage:** Knowing "something is off" is not enough—teams need scope, category, and component attribution (such as channel, app version, or issuer/bank surface) to act quickly.
- **True financial impact:** A payment that fails on a first attempt and succeeds on a retry is not the same as unrecovered order loss.

## Challenges & Engineering Iterations

| Challenge | Why It Mattered | Resolution |
| :--- | :--- | :--- |
| **Low-volume night false positives** | Small sample sizes during off-peak hours produced high Z-scores from just a few extra declines. | Combined dynamic baseline windowing (`MIN_SAMPLE_SIZE = 100`), volume/excess thresholds (`MIN_EXCESS_DECLINES = 5`, `MIN_HOUR_DECLINES = 3`), and consecutive-hour confirmation (`CONSECUTIVE_HOURS_REQUIRED = 2`). |
| **Baseline feedback loops** | Ongoing outages leaking into historical windows risked turning a fault into the "new normal." | Excluded alerted hours from subsequent baseline calculations. |
| **Cross-scope double counting** | Child-channel incidents naturally rippled into aggregate `ALL` totals, inflating false-positive counts. | Introduced `ALL_SHADOW` classification so aggregate reflections are tracked separately from standalone false alarms. |
| **Overstated loss estimates** | Retried orders that eventually succeeded distorted unrecovered loss reporting. | Enforced SQL-level filtering so recovered (`SUCCESS`) attempts are excluded from unrecovered order loss metrics. |
| **Packaging & environment friction** | Direct script execution, `uv`/`.venv` setup, and import paths caused `ModuleNotFoundError` issues. | Standardized package-relative imports (`src.*`), isolated `.venv` execution, and `pytest` coverage across core edge cases. |

## Key Questions That Shaped the Design

1. **Is this statistically notable or operationally material?** Led to pairing the one-sided two-proportion Z-test with explicit excess-decline and consecutive-hour gates.
2. **Is the historical comparison actually healthy?** Motivated same-hour seasonality preservation and excluding alerted hours from future baselines.
3. **What does a duplicate signal across scopes buy the on-call team?** Resulted in `ALL_SHADOW` separation so precision reflects real triage burden.
4. **How much value was truly unrecovered?** Shaped retry-aware SQL accounting rather than naive decline totals.
5. **How do we know changes actually improved the system?** Anchored iteration in `evaluate.py` (`TP`, `FP`, `ALL_SHADOW`, `Recall`, `Precision`, `TTD`) and `pytest` regression checks.

## How I Use This Project for Growth

Beyond implementing a detector, I treat `finguard-anomaly-agent` as a deliberate lab for analytical judgment: translating ambiguous operational symptoms into falsifiable hypotheses, questioning my own assumptions (baselines, shadows, retries), and verifying every trade-off with reproducible metrics before expanding scope.

## Roadmap (`v1.1+`)

- Isolated test databases with `tmp_path`
- Multiple incidents, campaign traps and multi-seed evaluation
- GitHub Actions CI for `pytest`
- Streamlit dashboard

## How to Run

    pip install -r requirements.txt
    python src/generate.py
    python src/detect.py
    python -m src.root_cause
    python -m src.evaluate
    python -m pytest
