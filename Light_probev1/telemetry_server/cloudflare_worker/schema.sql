-- Cloudflare D1 schema for Light AI opt-in replay telemetry (light-replay-telemetry.v1).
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

-- Full gzipped JSON payload stored separately so metadata queries stay fast.
CREATE TABLE IF NOT EXISTS replay_blobs (
    replay_sha256 TEXT PRIMARY KEY REFERENCES replays(replay_sha256) ON DELETE CASCADE,
    payload_gz BLOB NOT NULL
);
