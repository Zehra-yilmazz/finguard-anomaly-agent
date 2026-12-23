import sqlite3
import random
from datetime import datetime, timedelta
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "bank_data.db"


def init_db(conn: sqlite3.Connection):
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS payment_attempts")
    cur.execute("DROP TABLE IF EXISTS ground_truth_events")
    cur.execute("DROP TABLE IF EXISTS alert_log")

    cur.execute("""
        CREATE TABLE payment_attempts (
            order_id TEXT,
            attempt_no INTEGER,
            tx_timestamp TEXT,
            tx_date TEXT,
            tx_hour INTEGER,
            channel TEXT,
            bank TEXT,
            app_version TEXT,
            status TEXT,
            decline_reason TEXT,
            decline_category TEXT,   -- 'TECHNICAL' veya 'CUSTOMER'
            amount_try REAL
        )
    """)

    cur.execute("""
        CREATE TABLE ground_truth_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            start_timestamp TEXT,
            end_timestamp TEXT,
            affected_channel TEXT,
            affected_bank TEXT,
            affected_app_version TEXT,
            affected_reason TEXT,
            description TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE alert_log (
            alert_ts TEXT,
            scope TEXT,              -- 'ALL' veya kanal adı
            decline_category TEXT,   -- 'TECHNICAL' veya 'CUSTOMER'
            actual_rate REAL,
            baseline_rate REAL,
            z_score REAL
        )
    """)
    conn.commit()


def reason_category(reason: str) -> str:
    if reason in ("3DS Timeout", "Bank Network Error", "POS/ATM Network Error"):
        return "TECHNICAL"
    return "CUSTOMER"


def generate(seed: int = 42, days: int = 45):
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    init_db(conn)
    random.seed(seed)

    channels = ["Mobile App", "Web E-Commerce", "Physical POS", "ATM"]
    banks = ["BankA", "BankB", "BankC"]
    app_versions = ["v4.1", "v4.2", "v4.3"]
    online_tech = ["3DS Timeout", "Bank Network Error"]
    offline_tech = ["POS/ATM Network Error"]
    customer_reasons = ["Insufficient Funds", "Wrong PIN", "Card Limit Exceeded", "Fraud Suspected"]

    start_dt = datetime(2026, 11, 1, 0, 0)
    # Tek kriz: 35. gün (28 günlük ısınma sonrası), 14:00 - 17:00 (4 saat)
    crisis_start = start_dt + timedelta(days=34, hours=14)
    crisis_end = start_dt + timedelta(days=34, hours=17)

    conn.execute("""
        INSERT INTO ground_truth_events (
            start_timestamp, end_timestamp, affected_channel,
            affected_bank, affected_app_version, affected_reason, description
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        crisis_start.strftime("%Y-%m-%d %H:00:00"),
        crisis_end.strftime("%Y-%m-%d %H:00:00"),
        "Mobile App", "ALL", "v4.3", "3DS Timeout",
        "v4.3 güncellemesi sonrası Mobile App 3DS Timeout krizi"
    ))

    rows = []
    order_seq = 1

    for day in range(days):
        curr_day = start_dt + timedelta(days=day)
        wk_mult = 1.2 if curr_day.weekday() >= 5 else 1.0
        for hour in range(24):
            curr_ts = curr_day + timedelta(hours=hour)
            ts_str = curr_ts.strftime("%Y-%m-%d %H:00:00")
            date_str = curr_ts.strftime("%Y-%m-%d")
            hr_mult = 0.25 if 1 <= hour <= 6 else (1.3 if 12 <= hour <= 20 else 0.85)
            in_crisis_hour = (crisis_start <= curr_ts <= crisis_end)

            for ch in channels:
                is_online = ch in ("Mobile App", "Web E-Commerce")
                base_orders = int(random.randint(150, 250) * wk_mult * hr_mult)
                for _ in range(max(10, base_orders)):
                    oid = f"ORD-{order_seq:07d}"
                    order_seq += 1
                    bk = random.choice(banks)
                    av = random.choice(app_versions) if ch == "Mobile App" else "N/A"
                    amt = round(random.uniform(250, 1200), 2)

                    is_crisis_hit = in_crisis_hour and ch == "Mobile App" and av == "v4.3"
                    fail_prob = 0.28 if is_crisis_hit else 0.025

                    failed = random.random() < fail_prob
                    if not failed:
                        rows.append((oid, 1, ts_str, date_str, hour, ch, bk, av, "SUCCESS", None, None, amt))
                    else:
                        if is_crisis_hit and random.random() < 0.85:
                            rsn = "3DS Timeout"
                        elif random.random() < 0.35:
                            rsn = random.choice(online_tech if is_online else offline_tech)
                        else:
                            rsn = random.choice(customer_reasons)
                        cat = reason_category(rsn)
                        rows.append((oid, 1, ts_str, date_str, hour, ch, bk, av, "DECLINED", rsn, cat, amt))

                        # %40 ihtimalle 2. deneme (tekrar deneme etkisi)
                        if random.random() < 0.40:
                            retry_ok = random.random() < (0.30 if is_crisis_hit else 0.70)
                            if retry_ok:
                                rows.append((oid, 2, ts_str, date_str, hour, ch, bk, av, "SUCCESS", None, None, amt))
                            else:
                                rows.append((oid, 2, ts_str, date_str, hour, ch, bk, av, "DECLINED", rsn, cat, amt))

    conn.executemany("""
        INSERT INTO payment_attempts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, rows)
    conn.commit()
    conn.close()
    print(f"OK: {len(rows):,} deneme kaydi '{DB_PATH}' dosyasina yazildi.")


if __name__ == "__main__":
    generate(seed=42, days=45)