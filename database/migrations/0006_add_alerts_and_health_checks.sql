-- The scheduler's alerts and the daily health summary.
-- Both are loaded from files under the data folder's state folder, so they can be rebuilt.

-- One row for each problem the watch job found, from when it opened to when it cleared.
CREATE TABLE ops.alerts (
    alert_id BIGINT PRIMARY KEY,
    alert_key VARCHAR NOT NULL,
    level VARCHAR NOT NULL,
    job_name VARCHAR,
    target VARCHAR,
    message VARCHAR NOT NULL,
    opened_at TIMESTAMPTZ NOT NULL,
    last_seen_at TIMESTAMPTZ NOT NULL,
    closed_at TIMESTAMPTZ,
    sent_at TIMESTAMPTZ,
    send_count INTEGER NOT NULL DEFAULT 0
);

-- One row for each item of the health summary on each day.
CREATE TABLE ops.health_checks (
    check_date DATE NOT NULL,
    item VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    value JSON,
    message VARCHAR,
    computed_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (check_date, item)
);
