SELECT
    tx_timestamp,
    tx_date,
    tx_hour,
    channel,
    COUNT(*) AS total_orders,
    SUM(CASE WHEN status = 'DECLINED' AND decline_category = 'TECHNICAL' THEN 1 ELSE 0 END) AS tech_declined,
    SUM(CASE WHEN status = 'DECLINED' AND decline_category = 'CUSTOMER' THEN 1 ELSE 0 END) AS cust_declined
FROM payment_attempts
WHERE attempt_no = 1
GROUP BY tx_timestamp, tx_date, tx_hour, channel
ORDER BY tx_timestamp;