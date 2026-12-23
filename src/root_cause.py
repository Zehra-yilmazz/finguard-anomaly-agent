import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "bank_data.db"
TS_FMT = "%Y-%m-%d %H:%M:%S"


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
    not_null_sql = " AND ".join(f"{c} IS NOT NULL" for c in dim_cols)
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
    totals = {}
    declines = {}
    n_dims = len(dim_cols)

    for r in rows:
        ts_str, dow, hr = r[0], r[1], int(r[2])
        if ts_str in excluded_ts or (dow, hr) not in allowed_pairs:
            continue
        key = r[3 : 3 + n_dims]
        total, dec_cnt = r[3 + n_dims], r[4 + n_dims]
        totals[key] = totals.get(key, 0) + total
        declines[key] = declines.get(key, 0) + dec_cnt

    return {
        key: (declines[key] / totals[key] if totals[key] > 0 else 0.0)
        for key in totals
    }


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
    not_null_sql = " AND ".join(f"{c} IS NOT NULL" for c in dim_cols)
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
    for r in inc_rows:
        key = r[:n_dims]
        total, dec_cnt = r[n_dims], r[n_dims + 1]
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


def select_hierarchical_root_cause(conn, inc, excluded_ts, min_lift_ratio=0.25):
    """
    Önce tek boyutları kıyaslar; en güçlü boyutu seçer.
    İkinci boyutu yalnızca fazla ret açıklayıcılığını anlamlı artırırsa ekler.
    """
    candidate_dims = ["decline_reason", "app_version", "bank"]
    single_summaries = []

    for dim in candidate_dims:
        rows = analyze_dimension(conn, inc, [dim], excluded_ts=excluded_ts)
        if rows:
            single_summaries.append((dim, rows[0]))

    if not single_summaries:
        return None, []

    primary_dim, primary_top = max(single_summaries, key=lambda x: x[1]["excess_dec"])
    selected_dims = [primary_dim]
    selected_top = primary_top

    for extra_dim in candidate_dims:
        if extra_dim == primary_dim:
            continue
        combo_rows = analyze_dimension(conn, inc, [primary_dim, extra_dim], excluded_ts=excluded_ts)
        if not combo_rows:
            continue
        combo_top = combo_rows[0]
        # Hücre küçülmesini önlemek için en az 5 fazla ret ve anlamlı artış ister
        if (
            combo_top["excess_dec"] >= 5.0
            and combo_top["excess_dec"] >= selected_top["excess_dec"] * (1.0 + min_lift_ratio)
        ):
            selected_dims = [primary_dim, extra_dim]
            selected_top = combo_top

    return selected_dims, single_summaries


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

    low_loss = lost_volume * 0.60 * 0.015
    high_loss = lost_volume * 0.90 * 0.025
    return {
        "unrecovered_orders": lost_orders,
        "unrecovered_volume_try": round(lost_volume, 2),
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
        print(
            f"  Tahmini komisyon kaybı : {fin['estimated_fee_loss_range_try'][0]:,.2f} TL "
            f"- {fin['estimated_fee_loss_range_try'][1]:,.2f} TL"
        )
        print()

    conn.close()


if __name__ == "__main__":
    run_root_cause()