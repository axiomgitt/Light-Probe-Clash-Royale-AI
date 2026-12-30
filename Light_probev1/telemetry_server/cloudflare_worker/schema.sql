-- Cloudflare D1 schema for Light AI opt-in replay telemetry (light-replay-telemetry.v1).
-- For a new database AND for one made with an older version: it only adds what is missing, no battle is lost.
-- No account IDs, no player names, no IP addresses, no exact timestamps (date only).

CREATE TABLE IF NOT EXISTS replays (
    replay_sha256 TEXT PRIMARY KEY,
    received_on TEXT NOT NULL,
    recorded_on TEXT,
    game TEXT,
    arena TEXT,
    arena_gid INTEGER,
    mode TEXT,
    game_mode TEXT,
    game_mode_gid INTEGER,
    mode_template TEXT,
    mode_template_gid INTEGER,
    recorded_side INTEGER,
    recorded_by TEXT,
    model_bridge TEXT,
    checkpoint_sha256 TEXT,
    game_version TEXT,
    abi TEXT,
    reader TEXT,
    app_version TEXT,
    deck0 TEXT,
    deck1 TEXT,
    deck0_complete INTEGER,
    deck1_complete INTEGER,
    winner INTEGER,
    crowns0 INTEGER,
    crowns1 INTEGER,
    terminated INTEGER,
    trophies0 INTEGER,
    trophies1 INTEGER,
    medals0 INTEGER,
    medals1 INTEGER,
    sampling_mode TEXT,
    confirmed_plays INTEGER,
    failed_plays INTEGER,
    avg_elixir REAL,
    inference_ms_median REAL,
    obs_ms_median REAL,
    humanized_touch INTEGER,
    first_tick INTEGER,
    last_tick INTEGER,
    frames INTEGER,
    missing_ticks INTEGER,
    plays_count INTEGER,
    has_frames INTEGER
);

CREATE INDEX IF NOT EXISTS idx_replays_mode ON replays(mode);
CREATE INDEX IF NOT EXISTS idx_replays_model ON replays(recorded_by, model_bridge);
CREATE INDEX IF NOT EXISTS idx_replays_date ON replays(recorded_on);

-- Battles received before the files moved to R2. Still readable, nothing new is written here.
CREATE TABLE IF NOT EXISTS replay_blobs (
    replay_sha256 TEXT PRIMARY KEY REFERENCES replays(replay_sha256) ON DELETE CASCADE,
    payload_gz BLOB NOT NULL
);

-- Files saved in the R2 bucket (battles/<replay_sha256>.json.gz). No link to `replays` on purpose: a line without
-- its battle tells the nightly clean-up which file to remove.
CREATE TABLE IF NOT EXISTS replay_files (
    replay_sha256 TEXT PRIMARY KEY,
    saved_on TEXT NOT NULL,
    bytes INTEGER NOT NULL
) WITHOUT ROWID;

-- Bytes stored per day, in total ('total') and in this database alone ('db'), so the Worker can stop in time.
CREATE TABLE IF NOT EXISTS usage (
    day TEXT PRIMARY KEY,
    uploads INTEGER NOT NULL,
    bytes INTEGER NOT NULL
);
-- Battles that were there before this table are counted once.
INSERT OR IGNORE INTO usage (day, uploads, bytes)
SELECT d.day, COUNT(r.replay_sha256), COALESCE(SUM(LENGTH(b.payload_gz) + COALESCE(LENGTH(r.deck0), 4) + COALESCE(LENGTH(r.deck1), 4) + 2000), 0)
FROM (SELECT 'total' AS day UNION ALL SELECT 'db') d
LEFT JOIN (replay_blobs b JOIN replays r ON r.replay_sha256 = b.replay_sha256) ON 1 GROUP BY d.day;

-- Players online: a random number made each time Light AI opens, never an account or an IP address. `seen` counts
-- steps of 5 minutes. Emptied every night.
CREATE TABLE IF NOT EXISTS online (
    id TEXT PRIMARY KEY,
    seen INTEGER NOT NULL,
    version TEXT NOT NULL,
    playing INTEGER NOT NULL
) WITHOUT ROWID;

-- Hourly archive of online player counts (aggregate totals only, kept forever for long-term charts).
CREATE TABLE IF NOT EXISTS online_history (
    ts INTEGER PRIMARY KEY,
    online INTEGER NOT NULL,
    playing INTEGER NOT NULL
) WITHOUT ROWID;
