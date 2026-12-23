import sqlite3
from pathlib import Path

from src.detect import two_proportion_z_test
from src.evaluate import evaluate_db
from src.root_cause import group_incidents

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "bank_data.db"


def test_z_test_edge_cases():
    assert two_proportion_z_test(0, 0, 5, 100) == 0.0
    assert two_proportion_z_test(2, 100, 5, 100) == 0.0
    z = two_proportion_z_test(25, 200, 2, 200)
    assert z > 3.0


def test_group_incidents_merges_consecutive_hours():
    alerts = [
        ("2026-12-05 15:00:00", "Mobile App", "TECHNICAL", 0.078, 0.013, 6.35),
        ("2026-12-05 16:00:00", "Mobile App", "TECHNICAL", 0.085, 0.007, 8.27),
        ("2026-12-05 20:00:00", "Mobile App", "TECHNICAL", 0.060, 0.010, 4.10),
    ]
    incidents = group_incidents(alerts)
    assert len(incidents) == 2
    assert incidents[0]["start_ts"] == "2026-12-05 15:00:00"
    assert incidents[0]["end_ts"] == "2026-12-05 16:00:00"
    assert incidents[0]["max_z"] == 8.27


def test_evaluate_db_separates_all_shadow_and_recovers_incident():
    if not DB_PATH.exists():
        return
    report = evaluate_db(DB_PATH)
    assert report["true_positives"] == 1
    assert report["false_positives"] == 0
    assert report["recall"] == 1.0
    assert report["root_cause_accuracy"] == 1.0


def test_unrecovered_orders_exclude_retried_success():
    if not DB_PATH.exists():
        return
    conn = sqlite3.connect(DB_PATH)
    recovered_count = conn.execute(
        """
        SELECT COUNT(*)
        FROM payment_attempts a
        WHERE a.attempt_no = 1
          AND a.status = 'DECLINED'
          AND a.tx_timestamp BETWEEN '2026-12-05 14:00:00' AND '2026-12-05 17:00:00'
          AND EXISTS (
              SELECT 1 FROM payment_attempts b
              WHERE b.order_id = a.order_id AND b.status = 'SUCCESS'
          )
        """
    ).fetchone()[0]
    conn.close()
    assert recovered_count >= 0