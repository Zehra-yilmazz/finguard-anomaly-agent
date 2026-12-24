import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "bank_data.db"
TS_FMT = "%Y-%m-%d %H:%M:%S"

# Varsayimlar (veriden olculmez)
PERMANENT_LOSS_RATE = (0.60, 0.90)  # baska bir siparisle de geri donmeyen musteri payi
COMMISSION_RATE = (0.015, 0.025)


def group_incidents(alerts):
    """Ardışık (arada en fazla 1 saat olan) alarmları tek bir olayda gruplar."""
    if not alerts:
        return []
    alerts = sorted(alerts, key=lambda x: (x[1], x[2], x[0]))
    incidents = []

    for ts_str, scope, cat, actual_r, base_r, z in alerts:
        dt = datetime.strptime(ts_str, TS_FMT)
        if (
            incidents
            and incidents[-1]["scope"] == scope
            and incidents[-1]["category"] == cat
            and (dt - incidents[-1]["end_dt"]) <= timedelta(hours=1)
        ):
            inc = incidents[-1]
            inc["end_dt"] = dt
            inc["end_ts"] = ts_str
            inc["alert_timestamps"].append(ts_str)
            inc["max_z"] = max(inc["max_z"], z)
            inc["peak_rate"] = max(inc["peak_rate"], actual_r)
            inc["_base_sum"] += base_r
            inc["_base_cnt"] += 1
            inc["baseline_rate"] = round(inc["_base_sum"] / inc["_base_cnt"], 4)
        else:
            incidents.append({
                "scope": scope,
                "category": cat,
                "start_ts": ts_str,
                "end_ts": ts_str,
                "start_dt": dt,
                "end_dt": dt,
                "alert_timestamps": [ts_str],
                "max_z": z,
                "peak_rate": actual_r,
                "baseline_rate": base_r,
                "_base_sum": base_r,
                "_base_cnt": 1,
            })

    for inc in incidents:
        inc.pop("_base_sum", None)
        inc.pop("_base_cnt", None)
    return incidents


def _fetch_alert_timestamps(conn, scope, cat):
    """Sızıntısız baz temizliği için sistemin kendi ürettiği alarm saatlerini döndürür."""
    if scope == "ALL":
        rows = conn.execute(
            "SELECT DISTINCT alert_ts FROM alert_log WHERE decline_category = ?",
            (cat,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT DISTINCT alert_ts FROM alert_log WHERE scope IN ('ALL', ?) AND decline_category = ?",
            (scope, cat),
        ).fetchall()
    return {r[0] for r in rows}


def _to_rate_counts(rows, dim_cols):
    """rows: (*boyutlar, adet, ret). Ret nedeni varsa payda, nedenden bagimsiz tum siparislerdir."""
    keep = [i for i, c in enumerate(dim_cols) if c != "decline_reason"]
    totals, declines = {}, {}
    for r in rows:
        key, n, k = tuple(r[:-2]), r[-2], r[-1]
        group = tuple(key[i] for i in keep)
        totals[group] = totals.get(group, 0) + n
        declines[key] = declines.get(key, 0) + k
    return {key: (totals[tuple(key[i] for i in keep)], k)
            for key, k in declines.items() if all(v is not None for v in key)}


def _build_baseline_rate_map(conn, inc, dim_cols, excluded_ts):
    """
    Olay penceresindeki saatlerle aynı haftanın günü ve aynı saat dilimine ait,
    yalnızca olaydan önceki ve alert_log'da olmayan kayıtlarla boyut baz oranlarını üretir.
    """
    scope = inc["scope"]
    cat = inc["category"]
    s_ts = inc["start_ts"]
    where_scope = "" if scope == "ALL" else "AND channel = ?"
    scope_params = [] if scope == "ALL" else [scope]

    dow_hour_rows = conn.execute(
        f"""
        SELECT DISTINCT strftime('%w', tx_timestamp) AS dow, tx_hour
        FROM payment_attempts
        WHERE attempt_no = 1
          AND tx_timestamp BETWEEN ? AND ?
          {where_scope}
        """,
        [s_ts, inc["end_ts"]] + scope_params,
    ).fetchall()
    if not dow_hour_rows:
        return {}

    cols_sql = ", ".join(dim_cols)
    not_null_sql = " AND ".join(f"{c} IS NOT NULL" for c in dim_cols if c != "decline_reason") or "1=1"
    rows = conn.execute(
        f"""
        SELECT tx_timestamp, strftime('%w', tx_timestamp) AS dow, tx_hour, {cols_sql},
               COUNT(*) AS total,
               SUM(CASE WHEN status = 'DECLINED' AND decline_category = ? THEN 1 ELSE 0 END) AS dec_cnt
        FROM payment_attempts
        WHERE attempt_no = 1
          AND tx_timestamp < ?
          {where_scope}
          AND {not_null_sql}
        GROUP BY tx_timestamp, dow, tx_hour, {cols_sql}
        """,
        [cat, s_ts] + scope_params,
    ).fetchall()

    allowed_pairs = {(r[0], int(r[1])) for r in dow_hour_rows}
    kept = [
        (*r[3:-2], r[-2], r[-1])
        for r in rows
        if r[0] not in excluded_ts and (r[1], int(r[2])) in allowed_pairs
    ]
    return {key: k / n for key, (n, k) in _to_rate_counts(kept, dim_cols).items()}


def analyze_dimension(conn, inc, dim_cols, excluded_ts=None):
    """Tek veya çoklu boyutta (aynı gün/saat bazına göre) fazla ret hesabı yapar."""
    if isinstance(dim_cols, str):
        dim_cols = [dim_cols]
    if excluded_ts is None:
        excluded_ts = _fetch_alert_timestamps(conn, inc["scope"], inc["category"])

    scope = inc["scope"]
    cat = inc["category"]
    where_scope = "" if scope == "ALL" else "AND channel = ?"
    scope_params = [] if scope == "ALL" else [scope]

    cols_sql = ", ".join(dim_cols)
    not_null_sql = " AND ".join(f"{c} IS NOT NULL" for c in dim_cols if c != "decline_reason") or "1=1"
    n_dims = len(dim_cols)

    inc_rows = conn.execute(
        f"""
        SELECT {cols_sql}, COUNT(*) AS total,
               SUM(CASE WHEN status = 'DECLINED' AND decline_category = ? THEN 1 ELSE 0 END) AS dec_cnt
        FROM payment_attempts
        WHERE attempt_no = 1
          AND tx_timestamp BETWEEN ? AND ?
          {where_scope}
          AND {not_null_sql}
        GROUP BY {cols_sql}
        """,
        [cat, inc["start_ts"], inc["end_ts"]] + scope_params,
    ).fetchall()

    base_map = _build_baseline_rate_map(conn, inc, dim_cols, excluded_ts)
    results = []
    for key, (total, dec_cnt) in _to_rate_counts(inc_rows, dim_cols).items():
        exp_rate = base_map.get(key, 0.0)
        excess = dec_cnt - (total * exp_rate)
        if excess > 0:
            results.append({
                "values": key,
                "value": " | ".join(str(v) for v in key),
                "total": total,
                "actual_dec": dec_cnt,
                "expected_dec": round(total * exp_rate, 1),
                "excess_dec": round(excess, 1),
            })

    results.sort(key=lambda x: x["excess_dec"], reverse=True)
    return results


def select_hierarchical_root_cause(conn, inc, excluded_ts, min_concentration=0.25):
    """
    Bir degeri yalnizca fazla retteki payi, trafikteki payindan belirgin yuksekse raporlar.
    Ret nedeni icin trafik payi olmadigindan fazla retin yaridan cogunu aciklamasi istenir.
    """
    signals = []
    for dim in ["decline_reason", "app_version", "bank"]:
        rows = analyze_dimension(conn, inc, [dim], excluded_ts=excluded_ts)
        if not rows:
            continue
        top = rows[0]
        excess_share = top["excess_dec"] / sum(r["excess_dec"] for r in rows)
        if dim == "decline_reason":
            concentrated = excess_share >= 0.5
        else:
            # rows yalnizca fazlaligi olan degerleri icerir; trafik tum pencereden sayilir
            scope = inc["scope"]
            all_traffic = conn.execute(
                "SELECT COUNT(*) FROM payment_attempts WHERE attempt_no = 1 "
                "AND tx_timestamp BETWEEN ? AND ?" + ("" if scope == "ALL" else " AND channel = ?"),
                [inc["start_ts"], inc["end_ts"]] + ([] if scope == "ALL" else [scope]),
            ).fetchone()[0]
            concentrated = excess_share - top["total"] / all_traffic >= min_concentration
        if concentrated and top["excess_dec"] >= 5:
            signals.append((dim, top))
    return [d for d, _ in signals] or None, signals


def estimate_financial_impact(conn, inc):
    """
    Sipariş bazında (order_id) tekrar denemede kurtarılamayan kesin kayıpları
    hesaplar ve komisyon/kurtarılamama varsayımlarıyla bir aralık (min-max) verir.
    """
    scope = inc["scope"]
    cat = inc["category"]
    where_scope = "" if scope == "ALL" else "AND a.channel = ?"
    params = [inc["start_ts"], inc["end_ts"], cat] + ([] if scope == "ALL" else [scope])

    lost_orders, lost_volume = conn.execute(
        f"""
        SELECT COUNT(DISTINCT a.order_id), COALESCE(SUM(a.amount_try), 0)
        FROM payment_attempts a
        WHERE a.attempt_no = 1
          AND a.tx_timestamp BETWEEN ? AND ?
          AND a.status = 'DECLINED'
          AND a.decline_category = ?
          {where_scope}
          AND NOT EXISTS (
              SELECT 1 FROM payment_attempts b
              WHERE b.order_id = a.order_id AND b.status = 'SUCCESS'
          )
        """,
        params,
    ).fetchone()

    # Normalde de olacak retleri dus: yalnizca bazin uzerindeki pay krize yazilir
    orders, declined = conn.execute(
        f"""
        SELECT COUNT(*), COALESCE(SUM(a.status = 'DECLINED' AND a.decline_category = ?), 0)
        FROM payment_attempts a
        WHERE a.attempt_no = 1 AND a.tx_timestamp BETWEEN ? AND ? {where_scope}
        """,
        [cat, inc["start_ts"], inc["end_ts"]] + ([] if scope == "ALL" else [scope]),
    ).fetchone()
    expected = orders * inc["baseline_rate"]
    excess_share = max(0.0, declined - expected) / declined if declined else 0.0
    excess_volume = lost_volume * excess_share

    low_loss = excess_volume * PERMANENT_LOSS_RATE[0] * COMMISSION_RATE[0]
    high_loss = excess_volume * PERMANENT_LOSS_RATE[1] * COMMISSION_RATE[1]
    return {
        "unrecovered_orders": lost_orders,
        "unrecovered_volume_try": round(lost_volume, 2),
        "excess_volume_try": round(excess_volume, 2),
        "estimated_fee_loss_range_try": (round(low_loss, 2), round(high_loss, 2)),
    }


def run_root_cause():
    conn = sqlite3.connect(DB_PATH)
    alerts = conn.execute(
        "SELECT alert_ts, scope, decline_category, actual_rate, baseline_rate, z_score FROM alert_log"
    ).fetchall()
    incidents = group_incidents(alerts)

    if not incidents:
        print("Analiz edilecek alarm bulunamadı.")
        conn.close()
        return

    print(f"Toplam {len(incidents)} tekil olay (incident) bulundu.\n")
    for idx, inc in enumerate(incidents, 1):
        excluded_ts = _fetch_alert_timestamps(conn, inc["scope"], inc["category"])
        selected_dims, single_summaries = select_hierarchical_root_cause(conn, inc, excluded_ts)

        print(f"=== Olay #{idx}: {inc['scope']} | {inc['category']} ===")
        print(f"  Zaman aralığı     : {inc['start_ts']} -> {inc['end_ts']} ({len(inc['alert_timestamps'])} alarm saati)")
        print(f"  Tepe ret oranı    : {inc['peak_rate']*100:.1f}% (Ort. Baz: {inc['baseline_rate']*100:.1f}%, Max Z={inc['max_z']})")

        for dim, top in single_summaries:
            print(
                f"  Tek boyut {dim:<14}: {top['value']} "
                f"(Gerçekleşen: {top['actual_dec']}, Beklenen: {top['expected_dec']}, Fazla: +{top['excess_dec']})"
            )

        if selected_dims:
            combo_rows = analyze_dimension(conn, inc, selected_dims, excluded_ts=excluded_ts)
            if combo_rows:
                best = combo_rows[0]
                print(
                    f"  Seçilen kök neden ({' + '.join(selected_dims)}): {best['value']} "
                    f"(Fazla: +{best['excess_dec']})"
                )

        fin = estimate_financial_impact(conn, inc)
        print(f"  Kurtarılamayan sipariş : {fin['unrecovered_orders']} adet (Hacim: {fin['unrecovered_volume_try']:,.2f} TL)")
        print(f"  Krize atfedilen hacim : {fin['excess_volume_try']:,.2f} TL")
        print(
            f"  Tahmini komisyon kaybı : {fin['estimated_fee_loss_range_try'][0]:,.2f} TL "
            f"- {fin['estimated_fee_loss_range_try'][1]:,.2f} TL"
        )
        print()

    conn.close()


if __name__ == "__main__":
    run_root_cause()