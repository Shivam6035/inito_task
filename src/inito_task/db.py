# CREATE TABLE IF NOT EXISTS batches (
#     batch_id        INTEGER PRIMARY KEY AUTOINCREMENT,
#     filename        TEXT NOT NULL,
#     processed_at    TEXT NOT NULL,
#     added_count     INTEGER NOT NULL,
#     duplicate_count INTEGER NOT NULL,
#     invalid_count   INTEGER NOT NULL
# );

# CREATE TABLE IF NOT EXISTS issues (
#     issue_id            TEXT PRIMARY KEY,          -- Immutable stable ID, e.g. ISS-0001
#     title               TEXT NOT NULL,
#     primary_exception   TEXT NOT NULL,
#     normalized_message  TEXT NOT NULL,
#     in_app_frames_json  TEXT NOT NULL,             -- JSON list of canonical in-app frames
#     in_app_pkgs_json    TEXT NOT NULL,             -- JSON list of in-app packages
#     system_frames_json  TEXT NOT NULL,             -- JSON list of non-boilerplate system frames
#     crashed_default     INTEGER NOT NULL,          -- 1 = fatal, 0 = caught
#     example_stack_trace TEXT NOT NULL,
#     first_batch_id      INTEGER NOT NULL,
#     last_batch_id       INTEGER NOT NULL,
#     prev_last_batch_id  INTEGER,                   -- Tracks previous active batch to compute 'back' vs 'ongoing'
#     status              TEXT NOT NULL DEFAULT 'new',
#     first_seen          TEXT NOT NULL,             -- Cumulative min(timestamp)
#     last_seen           TEXT NOT NULL,             -- Cumulative max(timestamp)
#     total_reports       INTEGER NOT NULL DEFAULT 0,
#     crashed_reports     INTEGER NOT NULL DEFAULT 0,
#     FOREIGN KEY (first_batch_id) REFERENCES batches(batch_id)
# );

# CREATE TABLE IF NOT EXISTS issue_aliases (
#     fingerprint     TEXT PRIMARY KEY,              -- Tier-1 exact hash or Tier-2 learned alias
#     issue_id        TEXT NOT NULL,
#     match_reason    TEXT NOT NULL,                 -- tier1_exact | tier2_helper_extraction | tier2_rename...
#     created_batch   INTEGER NOT NULL,
#     FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE
# );

# CREATE TABLE IF NOT EXISTS reports (
#     report_id       TEXT PRIMARY KEY,              -- Enforces cross-file deduplication at the DB layer
#     issue_id        TEXT NOT NULL,
#     batch_id        INTEGER NOT NULL,
#     timestamp       TEXT NOT NULL,
#     release         TEXT NOT NULL,
#     user_id         TEXT,                          -- NULL allowed; excluded from COUNT(DISTINCT user_id)
#     device          TEXT NOT NULL,
#     crashed         INTEGER NOT NULL,
#     raw_stack_trace TEXT NOT NULL,
#     FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
#     FOREIGN KEY (batch_id) REFERENCES batches(batch_id)
# );

# CREATE TABLE IF NOT EXISTS issue_batch_stats (
#     issue_id        TEXT NOT NULL,
#     batch_id        INTEGER NOT NULL,
#     report_count    INTEGER NOT NULL DEFAULT 0,
#     crashed_count   INTEGER NOT NULL DEFAULT 0,
#     unique_users    INTEGER NOT NULL DEFAULT 0,
#     anon_reports    INTEGER NOT NULL DEFAULT 0,
#     PRIMARY KEY (issue_id, batch_id),
#     FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
#     FOREIGN KEY (batch_id) REFERENCES batches(batch_id)
# );

# CREATE INDEX IF NOT EXISTS idx_reports_issue ON reports(issue_id);
# CREATE INDEX IF NOT EXISTS idx_reports_batch ON reports(batch_id);
# CREATE INDEX IF NOT EXISTS idx_reports_issue_user ON reports(issue_id, user_id);
# CREATE INDEX IF NOT EXISTS idx_aliases_issue ON issue_aliases(issue_id);

"""SQLite persistence layer (WAL mode) for crash reports, issues, aliases, and batches."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from .grouper import IssueSignature
from .models import BatchSummary

DEFAULT_DB_PATH = Path("crash_categoriser.db")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS metadata (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS batches (
    batch_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    filename        TEXT NOT NULL,
    processed_at    TEXT NOT NULL,
    added_count     INTEGER NOT NULL,
    duplicate_count INTEGER NOT NULL,
    invalid_count   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS issues (
    issue_id            TEXT PRIMARY KEY,
    title               TEXT NOT NULL,
    primary_exception   TEXT NOT NULL,
    normalized_message  TEXT NOT NULL,
    in_app_frames_json  TEXT NOT NULL,
    in_app_pkgs_json    TEXT NOT NULL,
    system_frames_json  TEXT NOT NULL,
    crashed_default     INTEGER NOT NULL,
    example_stack_trace TEXT NOT NULL,
    first_batch_id      INTEGER NOT NULL,
    last_batch_id       INTEGER NOT NULL,
    prev_last_batch_id  INTEGER,
    status              TEXT NOT NULL DEFAULT 'new',
    first_seen          TEXT NOT NULL,
    last_seen           TEXT NOT NULL,
    total_reports       INTEGER NOT NULL DEFAULT 0,
    crashed_reports     INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (first_batch_id) REFERENCES batches(batch_id)
);

CREATE TABLE IF NOT EXISTS issue_aliases (
    fingerprint   TEXT PRIMARY KEY,
    issue_id      TEXT NOT NULL,
    match_reason  TEXT NOT NULL,
    created_batch INTEGER NOT NULL,
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS reports (
    report_id       TEXT PRIMARY KEY,
    issue_id        TEXT NOT NULL,
    batch_id        INTEGER NOT NULL,
    timestamp       TEXT NOT NULL,
    release         TEXT NOT NULL,
    user_id         TEXT,
    device          TEXT NOT NULL,
    crashed         INTEGER NOT NULL,
    raw_stack_trace TEXT NOT NULL,
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (batch_id) REFERENCES batches(batch_id)
);

CREATE TABLE IF NOT EXISTS issue_batch_stats (
    issue_id      TEXT NOT NULL,
    batch_id      INTEGER NOT NULL,
    report_count  INTEGER NOT NULL DEFAULT 0,
    crashed_count INTEGER NOT NULL DEFAULT 0,
    unique_users  INTEGER NOT NULL DEFAULT 0,
    anon_reports  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (issue_id, batch_id),
    FOREIGN KEY (issue_id) REFERENCES issues(issue_id) ON DELETE CASCADE,
    FOREIGN KEY (batch_id) REFERENCES batches(batch_id)
);

CREATE INDEX IF NOT EXISTS idx_reports_issue ON reports(issue_id);
CREATE INDEX IF NOT EXISTS idx_reports_batch ON reports(batch_id);
CREATE INDEX IF NOT EXISTS idx_reports_issue_user ON reports(issue_id, user_id);
CREATE INDEX IF NOT EXISTS idx_aliases_issue ON issue_aliases(issue_id);
"""


class CrashDatabase:
    """Thin, transactional SQLite repository with WAL mode and full reset support."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)

    def reset(self) -> None:
        """Clear all ingested state so the categoriser starts cleanly from scratch."""
        with self.transaction() as conn:
            conn.execute("DELETE FROM issue_batch_stats;")
            conn.execute("DELETE FROM reports;")
            conn.execute("DELETE FROM issue_aliases;")
            conn.execute("DELETE FROM issues;")
            conn.execute("DELETE FROM batches;")
            conn.execute("DELETE FROM metadata;")
            conn.execute("DELETE FROM sqlite_sequence;")

    def get_app_prefixes(self) -> set[str]:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT value FROM metadata WHERE key = 'app_prefixes';"
            ).fetchone()
            return set(json.loads(row["value"])) if row else set()

    def save_app_prefixes(self, conn: sqlite3.Connection, prefixes: set[str]) -> None:
        conn.execute(
            """
            INSERT INTO metadata(key, value) VALUES('app_prefixes', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value;
            """,
            (json.dumps(sorted(prefixes)),),
        )

    def get_all_report_ids(self) -> set[str]:
        with self.transaction() as conn:
            rows = conn.execute("SELECT report_id FROM reports;").fetchall()
            return {r["report_id"] for r in rows}

    def get_next_issue_number(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT value FROM metadata WHERE key = 'issue_seq';").fetchone()
        return int(row["value"]) + 1 if row else 1

    def set_issue_sequence(self, conn: sqlite3.Connection, last_num: int) -> None:
        conn.execute(
            """
            INSERT INTO metadata(key, value) VALUES('issue_seq', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value;
            """,
            (str(last_num),),
        )

    def load_issue_signatures(self) -> list[IssueSignature]:
        with self.transaction() as conn:
            issue_rows = conn.execute("SELECT * FROM issues;").fetchall()
            alias_rows = conn.execute("SELECT fingerprint, issue_id FROM issue_aliases;").fetchall()

        aliases_by_issue: dict[str, set[str]] = {}
        for ar in alias_rows:
            aliases_by_issue.setdefault(ar["issue_id"], set()).add(ar["fingerprint"])

        signatures: list[IssueSignature] = []
        for row in issue_rows:
            iid = row["issue_id"]
            signatures.append(
                IssueSignature(
                    issue_id=iid,
                    primary_exception=row["primary_exception"],
                    normalized_message=row["normalized_message"],
                    in_app_frames=tuple(json.loads(row["in_app_frames_json"])),
                    in_app_packages=tuple(json.loads(row["in_app_pkgs_json"])),
                    system_frames=tuple(json.loads(row["system_frames_json"])),
                    crashed=bool(row["crashed_default"]),
                    fingerprints=aliases_by_issue.get(iid, set()),
                )
            )
        return signatures

    def get_latest_batch_id(self) -> Optional[int]:
        with self.transaction() as conn:
            row = conn.execute("SELECT MAX(batch_id) AS max_id FROM batches;").fetchone()
            return int(row["max_id"]) if row and row["max_id"] is not None else None

    def list_batches(self) -> list[BatchSummary]:
        with self.transaction() as conn:
            rows = conn.execute("SELECT * FROM batches ORDER BY batch_id ASC;").fetchall()
        return [
            BatchSummary(
                batch_id=r["batch_id"],
                filename=r["filename"],
                processed_at=r["processed_at"],
                added_count=r["added_count"],
                duplicate_count=r["duplicate_count"],
                invalid_count=r["invalid_count"],
            )
            for r in rows
        ]

    def fetch_all_issue_rows(self) -> list[sqlite3.Row]:
        with self.transaction() as conn:
            return conn.execute("SELECT * FROM issues;").fetchall()

    def fetch_issue_row(self, issue_id: str) -> Optional[sqlite3.Row]:
        with self.transaction() as conn:
            return conn.execute(
                "SELECT * FROM issues WHERE issue_id = ?;",
                (issue_id,),
            ).fetchone()

    def fetch_cumulative_user_counts(self) -> dict[str, int]:
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT issue_id, COUNT(DISTINCT user_id) AS user_cnt
                FROM reports
                WHERE user_id IS NOT NULL
                GROUP BY issue_id;
                """
            ).fetchall()
        return {r["issue_id"]: int(r["user_cnt"]) for r in rows}

    def fetch_issue_releases(self) -> dict[str, list[str]]:
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT issue_id, release
                FROM reports
                ORDER BY issue_id ASC, release ASC;
                """
            ).fetchall()
        out: dict[str, list[str]] = {}
        for r in rows:
            out.setdefault(r["issue_id"], []).append(r["release"])
        return out

    def fetch_batch_stats(self, batch_id: int) -> dict[str, sqlite3.Row]:
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM issue_batch_stats WHERE batch_id = ?;",
                (batch_id,),
            ).fetchall()
        return {r["issue_id"]: r for r in rows}

    def fetch_issue_reports(
        self,
        issue_id: str,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> list[dict]:
        query = """
            SELECT r.report_id, r.batch_id, b.filename AS batch_filename,
                   r.timestamp, r.release, r.user_id, r.device,
                   r.crashed, r.raw_stack_trace
            FROM reports r
            JOIN batches b ON b.batch_id = r.batch_id
            WHERE r.issue_id = ?
            ORDER BY r.timestamp DESC, r.report_id ASC
        """
        params: list[object] = [issue_id]
        if limit is not None:
            query += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])

        with self.transaction() as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            {
                "report_id": r["report_id"],
                "batch_id": r["batch_id"],
                "batch_filename": r["batch_filename"],
                "timestamp": r["timestamp"],
                "release": r["release"],
                "user_id": r["user_id"],
                "device": r["device"],
                "crashed": bool(r["crashed"]),
                "raw_stack_trace": r["raw_stack_trace"],
            }
            for r in rows
        ]

    def fetch_issue_aliases(self, issue_id: str) -> list[dict]:
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT fingerprint, match_reason, created_batch
                FROM issue_aliases
                WHERE issue_id = ?
                ORDER BY created_batch ASC, fingerprint ASC;
                """,
                (issue_id,),
            ).fetchall()
        return [dict(r) for r in rows]