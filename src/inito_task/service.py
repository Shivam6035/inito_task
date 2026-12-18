"""Application service coordinating ingestion, grouping, lifecycle, and queries."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .db import CrashDatabase, DEFAULT_DB_PATH
from .grouper import IssueSignature, OnlineGrouper
from .models import BatchSummary, IssueSummary, ParsedReport
from .normalizer import detect_app_prefixes, normalize_trace
from .parser import parse_report_file, parse_report_stream
from .prioritizer import compute_importance_score


class CategoriserService:
    """High-level orchestration layer shared by the CLI and FastAPI web dashboard."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db = CrashDatabase(db_path)

    def reset(self) -> None:
        """Forget all processed files and reset all issues and counters."""
        self.db.reset()

    def ingest_file(self, file_path: str | Path) -> BatchSummary:
        """Ingest a weekly crash report file from disk."""
        path = Path(file_path)
        existing_ids = self.db.get_all_report_ids()
        parsed = parse_report_file(path, existing_report_ids=existing_ids)
        return self._commit_parsed_reports(
            filename=path.name,
            valid_reports=parsed.valid_reports,
            duplicate_count=parsed.duplicate_count,
            invalid_count=parsed.invalid_count,
        )

    def ingest_text(self, filename: str, content: str) -> BatchSummary:
        """Ingest crash reports from raw text (e.g., uploaded via FastAPI)."""
        existing_ids = self.db.get_all_report_ids()
        parsed = parse_report_stream(content.splitlines(), existing_report_ids=existing_ids)
        return self._commit_parsed_reports(
            filename=filename,
            valid_reports=parsed.valid_reports,
            duplicate_count=parsed.duplicate_count,
            invalid_count=parsed.invalid_count,
        )

    def _commit_parsed_reports(
        self,
        *,
        filename: str,
        valid_reports: list[ParsedReport],
        duplicate_count: int,
        invalid_count: int,
    ) -> BatchSummary:
        processed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Load persisted dynamic app prefixes & grouper state so restarts stay consistent
        app_prefixes = self.db.get_app_prefixes()
        batch_prefixes = detect_app_prefixes(r.raw_stack_trace for r in valid_reports)
        app_prefixes.update(batch_prefixes)

        grouper = OnlineGrouper(self.db.load_issue_signatures())

        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO batches(filename, processed_at, added_count, duplicate_count, invalid_count)
                VALUES(?, ?, ?, ?, ?);
                """,
                (filename, processed_at, len(valid_reports), duplicate_count, invalid_count),
            )
            batch_id = int(cur.lastrowid)
            self.db.save_app_prefixes(conn, app_prefixes)

            next_seq = self.db.get_next_issue_number(conn)
            seq_updated = False

            batch_reports_by_issue: dict[str, list[ParsedReport]] = defaultdict(list)
            new_issues_meta: dict[str, tuple[str, object, ParsedReport]] = {}
            learned_aliases: list[tuple[str, str, str]] = []

            for report in valid_reports:
                nt = normalize_trace(report.raw_stack_trace, app_prefixes)
                iid, reason = grouper.match(nt, report.crashed)
                if iid is None:
                    iid = f"ISS-{next_seq:04d}"
                    next_seq += 1
                    seq_updated = True
                    sig = IssueSignature(
                        issue_id=iid,
                        primary_exception=nt.primary_exception,
                        normalized_message=nt.normalized_message,
                        in_app_frames=nt.in_app_frames,
                        in_app_packages=nt.in_app_packages,
                        system_frames=nt.system_frames,
                        crashed=report.crashed,
                        fingerprints={nt.exact_fingerprint},
                    )
                    grouper.register_signature(sig)
                    new_issues_meta[iid] = (nt.suggested_title, nt, report)
                    learned_aliases.append((nt.exact_fingerprint, iid, "tier1_initial"))
                elif reason != "tier1_exact":
                    learned_aliases.append((nt.exact_fingerprint, iid, reason))

                batch_reports_by_issue[iid].append(report)

            if seq_updated:
                self.db.set_issue_sequence(conn, next_seq - 1)

            # 1. Insert brand-new issues
            for iid, (title, nt, first_rep) in new_issues_meta.items():
                reps = batch_reports_by_issue[iid]
                first_seen = min(r.timestamp for r in reps)
                last_seen = max(r.timestamp for r in reps)
                crashed_cnt = sum(1 for r in reps if r.crashed)
                conn.execute(
                    """
                    INSERT INTO issues(
                        issue_id, title, primary_exception, normalized_message,
                        in_app_frames_json, in_app_pkgs_json, system_frames_json,
                        crashed_default, example_stack_trace,
                        first_batch_id, last_batch_id, prev_last_batch_id, status,
                        first_seen, last_seen, total_reports, crashed_reports
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'new', ?, ?, ?, ?);
                    """,
                    (
                        iid,
                        title,
                        nt.primary_exception,
                        nt.normalized_message,
                        json.dumps(list(nt.in_app_frames)),
                        json.dumps(list(nt.in_app_packages)),
                        json.dumps(list(nt.system_frames)),
                        1 if first_rep.crashed else 0,
                        first_rep.raw_stack_trace,
                        batch_id,
                        batch_id,
                        first_seen,
                        last_seen,
                        len(reps),
                        crashed_cnt,
                    ),
                )

            # 2. Update existing issues that received reports in this batch
            existing_rows = {
                r["issue_id"]: r
                for r in conn.execute(
                    """
                    SELECT issue_id, last_batch_id, first_seen, last_seen,
                           total_reports, crashed_reports
                    FROM issues;
                    """
                ).fetchall()
            }

            for iid, reps in batch_reports_by_issue.items():
                if iid in new_issues_meta:
                    continue
                row = existing_rows[iid]
                prev_last = int(row["last_batch_id"])
                status = "ongoing" if prev_last == batch_id - 1 else "back"
                new_first = min(row["first_seen"], *(r.timestamp for r in reps))
                new_last = max(row["last_seen"], *(r.timestamp for r in reps))
                new_total = int(row["total_reports"]) + len(reps)
                new_crashed = int(row["crashed_reports"]) + sum(1 for r in reps if r.crashed)

                conn.execute(
                    """
                    UPDATE issues
                    SET prev_last_batch_id = ?,
                        last_batch_id = ?,
                        status = ?,
                        first_seen = ?,
                        last_seen = ?,
                        total_reports = ?,
                        crashed_reports = ?
                    WHERE issue_id = ?;
                    """,
                    (prev_last, batch_id, status, new_first, new_last, new_total, new_crashed, iid),
                )

            # 3. Mark issues absent from this batch as 'quiet'
            conn.execute(
                "UPDATE issues SET status = 'quiet' WHERE last_batch_id < ?;",
                (batch_id,),
            )

            # 4. Persist learned aliases (Tier-1 initial + Tier-2 refactor bridges)
            for fp, iid, reason in learned_aliases:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO issue_aliases(fingerprint, issue_id, match_reason, created_batch)
                    VALUES(?, ?, ?, ?);
                    """,
                    (fp, iid, reason, batch_id),
                )

            # 5. Bulk-insert reports
            conn.executemany(
                """
                INSERT INTO reports(
                    report_id, issue_id, batch_id, timestamp, release,
                    user_id, device, crashed, raw_stack_trace
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                [
                    (
                        r.report_id,
                        iid,
                        batch_id,
                        r.timestamp,
                        r.release,
                        r.user_id,
                        r.device,
                        1 if r.crashed else 0,
                        r.raw_stack_trace,
                    )
                    for iid, reps in batch_reports_by_issue.items()
                    for r in reps
                ],
            )

            # 6. Persist per-batch per-issue stats for active-impact prioritisation
            conn.executemany(
                """
                INSERT INTO issue_batch_stats(
                    issue_id, batch_id, report_count, crashed_count, unique_users, anon_reports
                ) VALUES(?, ?, ?, ?, ?, ?);
                """,
                [
                    (
                        iid,
                        batch_id,
                        len(reps),
                        sum(1 for r in reps if r.crashed),
                        len({r.user_id for r in reps if r.user_id}),
                        sum(1 for r in reps if r.user_id is None),
                    )
                    for iid, reps in batch_reports_by_issue.items()
                ],
            )

        return BatchSummary(
            batch_id=batch_id,
            filename=filename,
            processed_at=processed_at,
            added_count=len(valid_reports),
            duplicate_count=duplicate_count,
            invalid_count=invalid_count,
        )

    def list_issues(self, status_filter: Optional[str] = None) -> list[IssueSummary]:
        """Return all issues ordered by active-impact importance (highest first)."""
        latest_batch_id = self.db.get_latest_batch_id()
        if latest_batch_id is None:
            return []

        issue_rows = self.db.fetch_all_issue_rows()
        cum_users = self.db.fetch_cumulative_user_counts()
        releases_map = self.db.fetch_issue_releases()
        curr_stats = self.db.fetch_batch_stats(latest_batch_id)

        summaries: list[IssueSummary] = []
        for row in issue_rows:
            status = row["status"]
            if status_filter and status != status_filter:
                continue

            iid = row["issue_id"]
            total_reports = int(row["total_reports"])
            crashed_reports = int(row["crashed_reports"])
            total_users = cum_users.get(iid, 0)
            overall_crashed_ratio = (crashed_reports / total_reports) if total_reports else 0.0

            st = curr_stats.get(iid)
            curr_reports = int(st["report_count"]) if st else 0
            curr_users = int(st["unique_users"]) if st else 0
            curr_anon = int(st["anon_reports"]) if st else 0
            curr_crashed = int(st["crashed_count"]) if st else 0
            curr_crashed_ratio = (curr_crashed / curr_reports) if curr_reports else overall_crashed_ratio

            score = compute_importance_score(
                status=status,
                current_week_users=curr_users,
                current_week_reports=curr_reports,
                current_week_anon_reports=curr_anon,
                current_week_crashed_ratio=curr_crashed_ratio,
                total_users=total_users,
                total_reports=total_reports,
                overall_crashed_ratio=overall_crashed_ratio,
            )

            summaries.append(
                IssueSummary(
                    issue_id=iid,
                    title=row["title"],
                    status=status,
                    importance_score=score,
                    total_reports=total_reports,
                    total_users=total_users,
                    current_week_reports=curr_reports,
                    current_week_users=curr_users,
                    crashed_ratio=round(overall_crashed_ratio, 3),
                    first_seen=row["first_seen"],
                    last_seen=row["last_seen"],
                    releases=releases_map.get(iid, []),
                    example_stack_trace=row["example_stack_trace"],
                    primary_exception=row["primary_exception"],
                )
            )

        # Active issues always sort strictly ahead of quiet issues, then by score descending
        summaries.sort(
            key=lambda x: (
                0 if x.status != "quiet" else 1,
                -x.importance_score,
                -x.current_week_users,
                -x.total_users,
                x.issue_id,
            )
        )
        return summaries

    def get_issue_detail(
        self,
        issue_id: str,
        report_limit: Optional[int] = None,
        report_offset: int = 0,
    ) -> Optional[dict]:
        """Return full issue metadata, learned aliases, and associated reports."""
        summaries = {s.issue_id: s for s in self.list_issues()}
        summary = summaries.get(issue_id)
        if summary is None:
            return None

        reports = self.db.fetch_issue_reports(
            issue_id,
            limit=report_limit,
            offset=report_offset,
        )
        aliases = self.db.fetch_issue_aliases(issue_id)
        return {
            "issue": summary,
            "aliases": aliases,
            "reports": reports,
        }

    def list_batches(self) -> list[BatchSummary]:
        return self.db.list_batches()