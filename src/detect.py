import sqlite3
import math
from pathlib import Path
from collections import defaultdict
from datetime import datetime, timedelta

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "bank_data.db"
SQL_PATH = BASE_DIR / "sql" / "metrics.sql"

WARMUP_DAYS = 28
MIN_SAMPLE_SIZE = 100
Z_THRESHOLD = 3.0
MIN_ABS_INCREASE = 0.015
MIN_EXCESS_DECLINES = 5.0
MIN_HOUR_DECLINES = 3
CONSECUTIVE_HOURS_REQUIRED = 2
TS_FMT = "%Y-%m-%d %H:%M:%S"


def two_proportion_z_test(k1: int, n1: int, k2: int, n2: int) -> float:
    if n1 == 0 or n2 == 0:
        return 0.0
    p1 = k1 / n1
    p2 = k2 / n2
    if p1 <= p2:
        return 0.0
    p_pool = (k1 + k2) / (n1 + n2)
    se = math.sqrt(p_pool * (1 - p_pool) * (1 / n1 + 1 / n2))
    if se == 0:
        return 0.0
    return (p1 - p2) / se


def load_hourly_metrics(conn: sqlite3.Connection):
    query = SQL_PATH.read_text(encoding="utf-8")
    rows = conn.execute(query).fetchall()

    data = defaultdict(lambda: {"n": 0, "TECHNICAL": 0, "CUSTOMER": 0})
    all_ts = set()
    channels = set()

    for ts_str, _date_str, _hour, ch, total_orders, tech_dec, cust_dec in rows:
        all_ts.add(ts_str)
        channels.add(ch)

        data[(ch, ts_str)]["n"] += total_orders
        data[(ch, ts_str)]["TECHNICAL"] += tech_dec
        data[(ch, ts_str)]["CUSTOMER"] += cust_dec

        data[("ALL", ts_str)]["n"] += total_orders
        data[("ALL", ts_str)]["TECHNICAL"] += tech_dec
        data[("ALL", ts_str)]["CUSTOMER"] += cust_dec

    return data, sorted(all_ts), ["ALL"] + sorted(channels)


def build_window_timestamps(
    curr_dt: datetime,
    data: dict,
    scope: str,
    ts_set: set,
    max_hours: int = 3,
    min_samples: int = MIN_SAMPLE_SIZE,
):
    """
    Gündüz (tek saatte hacim yeterliyse) 1 saatlik pencere kullanır.
    Gece gibi düşük hacimli saatlerde min_samples'a ulaşana kadar en fazla max_hours geriye genişler.
    """
    window_dts = []
    total_n = 0
    for back in range(max_hours):
        dt = curr_dt - timedelta(hours=back)
        ts_str = dt.strftime(TS_FMT)
        if ts_str not in ts_set:
            continue
        window_dts.append(dt)
        total_n += data[(scope, ts_str)]["n"]
        if total_n >= min_samples:
            break
    return sorted(window_dts)


def run_detection():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("DELETE FROM alert_log")
    conn.commit()

    data, all_ts, scopes = load_hourly_metrics(conn)
    if not all_ts:
        print("Veri bulunamadı. Önce 'py src/generate.py' çalıştırın.")
        conn.close()
        return

    ts_set = set(all_ts)
    start_dt = datetime.strptime(all_ts[0], TS_FMT)
    eval_start_dt = start_dt + timedelta(days=WARMUP_DAYS)

    own_alerts = defaultdict(set)
    consecutive_hits = defaultdict(int)
    logged_alerts = []

    for ts_str in all_ts:
        curr_dt = datetime.strptime(ts_str, TS_FMT)
        if curr_dt < eval_start_dt:
            continue

        for scope in scopes:
            for cat in ("TECHNICAL", "CUSTOMER"):
                window_dts = build_window_timestamps(
                    curr_dt, data, scope, ts_set, max_hours=3, min_samples=MIN_SAMPLE_SIZE
                )
                curr_n = sum(data[(scope, d.strftime(TS_FMT))]["n"] for d in window_dts)
                curr_k = sum(data[(scope, d.strftime(TS_FMT))][cat] for d in window_dts)

                if curr_n < MIN_SAMPLE_SIZE:
                    consecutive_hits[(scope, cat)] = 0
                    continue

                base_n = 0
                base_k = 0
                max_weeks = (curr_dt - start_dt).days // 7
                for week in range(1, max_weeks + 1):
                    prev_strs = [(d - timedelta(weeks=week)).strftime(TS_FMT) for d in window_dts]
                    if any(t in own_alerts[(scope, cat)] for t in prev_strs):
                        continue
                    for t in prev_strs:
                        if t in ts_set:
                            base_n += data[(scope, t)]["n"]
                            base_k += data[(scope, t)][cat]

                if base_n < MIN_SAMPLE_SIZE:
                    consecutive_hits[(scope, cat)] = 0
                    continue

                actual_rate = curr_k / curr_n
                baseline_rate = base_k / base_n
                excess_k = curr_k - (curr_n * baseline_rate)
                z = two_proportion_z_test(curr_k, curr_n, base_k, base_n)

                hour_rec = data[(scope, ts_str)]
                hour_k = hour_rec[cat]
                hour_rate = hour_k / hour_rec["n"] if hour_rec["n"] else 0.0

                is_hit = (
                    z >= Z_THRESHOLD
                    and (actual_rate - baseline_rate) >= MIN_ABS_INCREASE
                    and (hour_rate - baseline_rate) >= MIN_ABS_INCREASE
                    and excess_k >= MIN_EXCESS_DECLINES
                    and hour_k >= MIN_HOUR_DECLINES
                )

                consecutive_hits[(scope, cat)] = consecutive_hits[(scope, cat)] + 1 if is_hit else 0

                if consecutive_hits[(scope, cat)] >= CONSECUTIVE_HOURS_REQUIRED:
                    # Hem mevcut saati hem krizin başlangıç saatlerini gelecekteki bazdan dışla
                    for back in range(CONSECUTIVE_HOURS_REQUIRED):
                        prev_ts = (curr_dt - timedelta(hours=back)).strftime(TS_FMT)
                        if prev_ts in ts_set:
                            own_alerts[(scope, cat)].add(prev_ts)

                    logged_alerts.append((
                        ts_str,
                        scope,
                        cat,
                        round(actual_rate, 4),
                        round(baseline_rate, 4),
                        round(z, 2),
                    ))

    conn.executemany(
        """
        INSERT INTO alert_log (alert_ts, scope, decline_category, actual_rate, baseline_rate, z_score)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        logged_alerts,
    )
    conn.commit()
    conn.close()

    print(f"OK: Tespit tamamlandı. Toplam {len(logged_alerts)} alarm satırı 'alert_log' tablosuna yazıldı.")
    for a in logged_alerts:
        print(f"  [{a[0]}] Kapsam={a[1]:<15} Kategori={a[2]:<10} Oran={a[3]*100:.1f}% (Baz: {a[4]*100:.1f}%) Z={a[5]}")


if __name__ == "__main__":
    run_detection()