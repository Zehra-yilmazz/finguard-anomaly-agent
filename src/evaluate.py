import sqlite3
from datetime import datetime
from pathlib import Path

from src.root_cause import group_incidents, select_hierarchical_root_cause, _fetch_alert_timestamps

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "bank_data.db"
TS_FMT = "%Y-%m-%d %H:%M:%S"

# generate.py ile uyumlu beklenen (ground-truth) kriz tanımı
EXPECTED_INCIDENTS = [
    {
        "name": "Mobile App v4.3 Technical Outage",
        "scope": "Mobile App",
        "category": "TECHNICAL",
        "start_ts": "2026-12-05 14:00:00",
        "end_ts": "2026-12-05 17:00:00",
        "expected_root_cause_values": {"v4.3", "3DS Timeout"},
    }
]


def _overlaps(inc_start: datetime, inc_end: datetime, exp_start: datetime, exp_end: datetime) -> bool:
    return inc_start <= exp_end and inc_end >= exp_start


def evaluate_db(db_path: Path = DB_PATH, expected_incidents=EXPECTED_INCIDENTS):
    conn = sqlite3.connect(db_path)
    alerts = conn.execute(
        "SELECT alert_ts, scope, decline_category, actual_rate, baseline_rate, z_score FROM alert_log"
    ).fetchall()

    incidents = group_incidents(alerts)
    matched_expected = set()
    incident_reports = []

    false_positives = 0
    scope_shadow_alerts = 0
    delays_hours = []
    root_cause_hits = 0

    for idx, inc in enumerate(incidents, 1):
        excluded_ts = _fetch_alert_timestamps(conn, inc["scope"], inc["category"])
        selected_dims, single_summaries = select_hierarchical_root_cause(conn, inc, excluded_ts)

        detected_values = {top["value"] for _, top in single_summaries}
        inc_start = datetime.strptime(inc["start_ts"], TS_FMT)
        inc_end = datetime.strptime(inc["end_ts"], TS_FMT)

        matched_exp_idx = None
        for exp_idx, exp in enumerate(expected_incidents):
            exp_start = datetime.strptime(exp["start_ts"], TS_FMT)
            exp_end = datetime.strptime(exp["end_ts"], TS_FMT)
            if (
                inc["scope"] == exp["scope"]
                and inc["category"] == exp["category"]
                and _overlaps(inc_start, inc_end, exp_start, exp_end)
            ):
                matched_exp_idx = exp_idx
                break

        if matched_exp_idx is not None:
            matched_expected.add(matched_exp_idx)
            exp = expected_incidents[matched_exp_idx]
            exp_start = datetime.strptime(exp["start_ts"], TS_FMT)
            # Saat dilimi ancak bittiginde degerlendirilebilir, bu yuzden +1 saat
            delay_h = max(0.0, (inc_start - exp_start).total_seconds() / 3600.0 + 1)
            delays_hours.append(delay_h)

            rc_ok = detected_values == exp["expected_root_cause_values"]
            if rc_ok:
                root_cause_hits += 1
            label = "TRUE_POSITIVE"
        else:
            # Aynı zaman aralığında alt kapsamda yakalanmış krizin ALL yansıması mı?
            is_all_shadow = inc["scope"] == "ALL" and any(
                other["scope"] != "ALL"
                and other["category"] == inc["category"]
                and _overlaps(
                    inc_start,
                    inc_end,
                    datetime.strptime(other["start_ts"], TS_FMT),
                    datetime.strptime(other["end_ts"], TS_FMT),
                )
                for other in incidents
            )
            if is_all_shadow:
                scope_shadow_alerts += 1
                label = "ALL_SHADOW"
            else:
                false_positives += 1
                label = "FALSE_POSITIVE"
            rc_ok = False

        incident_reports.append({
            "id": idx,
            "label": label,
            "scope": inc["scope"],
            "category": inc["category"],
            "window": f"{inc['start_ts']} -> {inc['end_ts']}",
            "max_z": inc["max_z"],
            "detected_values": sorted(detected_values),
            "selected_dims": selected_dims,
            "rc_ok": rc_ok,
        })

    conn.close()

    total_expected = len(expected_incidents)
    true_positives = len(matched_expected)
    recall = true_positives / total_expected if total_expected else 0.0
    precision_denom = true_positives + false_positives
    precision = true_positives / precision_denom if precision_denom else 0.0
    mean_ttd_hours = sum(delays_hours) / len(delays_hours) if delays_hours else None
    rc_accuracy = root_cause_hits / true_positives if true_positives else 0.0

    return {
        "total_incidents": len(incidents),
        "true_positives": true_positives,
        "total_expected": total_expected,
        "false_positives": false_positives,
        "all_shadow_alerts": scope_shadow_alerts,
        "recall": round(recall, 4),
        "precision_excl_shadow": round(precision, 4),
        "mean_ttd_hours": round(mean_ttd_hours, 2) if mean_ttd_hours is not None else None,
        "root_cause_accuracy": round(rc_accuracy, 4),
        "incidents": incident_reports,
    }


def run_evaluation():
    report = evaluate_db()

    print("=== FINGUARD v1.0 DEĞERLENDİRME RAPORU ===")
    print(f"Toplam olay (incident)     : {report['total_incidents']}")
    print(f"Yakalanan kriz (TP)        : {report['true_positives']} / {report['total_expected']}")
    print(f"Yanlış alarm (FP)          : {report['false_positives']}")
    print(f"ALL kapsama gölgesi        : {report['all_shadow_alerts']}")
    print(f"Recall (Duyarlılık)        : {report['recall'] * 100:.1f}%")
    print(f"Precision (Gölge hariç)    : {report['precision_excl_shadow'] * 100:.1f}%")
    if report["mean_ttd_hours"] is not None:
        print(f"Ort. Tespit Gecikmesi (TTD): {report['mean_ttd_hours']:.1f} saat")
    print(f"Kök Neden Doğruluğu        : {report['root_cause_accuracy'] * 100:.1f}%\n")

    for item in report["incidents"]:
        print(
            f"  #{item['id']} [{item['label']:<14}] {item['scope']:<10} | {item['category']:<9} | "
            f"{item['window']} | Max Z={item['max_z']} | Sinyaller={item['detected_values']}"
        )


if __name__ == "__main__":
    run_evaluation()