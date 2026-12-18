CREATE TABLE IF NOT EXISTS batches (
    batch_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    filename        TEXT NOT NULL,
    processed_at    TEXT NOT NULL,
    added_count     INTEGER NOT NULL,
    duplicate_count INTEGER NOT NULL,
    invalid_count   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS issues (
    issue_id            TEXT PRIMARY KEY,          -- Immutable stable ID, e.g. ISS-0001
    title               TEXT NOT NULL,
    primary_exception   TEXT NOT NULL,
    normalized_message  TEXT NOT NULL,
    in_app_frames_json  TEXT NOT NULL,             -- JSON list of canonical in-app frames
    in_app_pkgs_json    TEXT NOT NULL,             -- JSON list of in-app packages
    system_frames_json  TEXT NOT NULL,             -- JSON list of non-boilerplate system frames
    crashed_default     INTEGER NOT NULL,          -- 1 = fatal, 0 = caught
    example_stack_trace TEXT NOT NULL,
    first_batch_id      INTEGER NOT NULL,
    last_batch_id       INTEGER NOT NULL,
    prev_last_batch_id  INTEGER,                   -- Tracks previous active batch to compute 'back' vs 'ongoing'
    status              TEXT NOT NULL DEFAULT 'new',
    first_seen          TEXT NOT NULL,             -- Cumulative min(timestamp)
    last_seen           TEXT NOT NULL,             -- Cumulative max(timestamp)
    total_reports       INTEGER NOT NULL DEFAULT 0,
    crashed_reports     INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (first_batch_id) REFERENCES batches(batch_id)
);

CREATE TABLE IF NOT EXISTS issue_aliases (
    fingerprint     TEXT PRIMARY KEY,              -- Tier-1 exact hash or Tier-2 learned alias
    issue_id        TEXT NOT NULL,
    match_reason    TEXT NOT NULL,                 -- tier1_exact | tier2_helper_extraction | tier2_rename...
    created_batch   INTEGER NOT NULL,
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS reports (
    report_id       TEXT PRIMARY KEY,              -- Enforces cross-file deduplication at the DB layer
    issue_id        TEXT NOT NULL,
    batch_id        INTEGER NOT NULL,
    timestamp       TEXT NOT NULL,
    release         TEXT NOT NULL,
    user_id         TEXT,                          -- NULL allowed; excluded from COUNT(DISTINCT user_id)
    device          TEXT NOT NULL,
    crashed         INTEGER NOT NULL,
    raw_stack_trace TEXT NOT NULL,
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (batch_id) REFERENCES batches(batch_id)
);

CREATE TABLE IF NOT EXISTS issue_batch_stats (
    issue_id        TEXT NOT NULL,
    batch_id        INTEGER NOT NULL,
    report_count    INTEGER NOT NULL DEFAULT 0,
    crashed_count   INTEGER NOT NULL DEFAULT 0,
    unique_users    INTEGER NOT NULL DEFAULT 0,
    anon_reports    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (issue_id, batch_id),
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (batch_id) REFERENCES batches(batch_id)
);

CREATE INDEX IF NOT EXISTS idx_reports_issue ON reports(issue_id);
CREATE INDEX IF NOT EXISTS idx_reports_batch ON reports(batch_id);
CREATE INDEX IF NOT EXISTS idx_reports_issue_user ON reports(issue_id, user_id);
CREATE INDEX IF NOT EXISTS idx_aliases_issue ON issue_aliases(issue_id);