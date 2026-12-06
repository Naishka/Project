PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS subscription (
    id TEXT PRIMARY KEY,
    group_name TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    purchase_kopecks INTEGER NOT NULL CHECK (purchase_kopecks > 0)
);
CREATE TABLE IF NOT EXISTS settlement (
    snapshot_id TEXT PRIMARY KEY,
    subscription_id TEXT UNIQUE NOT NULL REFERENCES subscription(id),
    payload TEXT NOT NULL,
    posted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
