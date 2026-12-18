"""Tests for SQLite persistence, issue lifecycle statuses, prioritisation, and reset."""

from __future__ import annotations

from pathlib import Path

from inito_task.service import CategoriserService

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = REPO_ROOT / "crash-report-categoriser" / "data"


def _make_report(
    rid: str,
    ts: str,
    release: str,
    user: str | None,
    crashed: str,
    trace: str,
    device: str = "Pixel 8 (Android 15)",
) -> str:
    user_line = f"user: {user}\n" if user else ""
    return (
        f"=== report {rid} ===\n"
        f"time: {ts}\n"
        f"release: {release}\n"
        f"{user_line}"
        f"device: {device}\n"
        f"crashed: {crashed}\n\n"
        f"{trace.strip()}\n"
    )


TRACE_A = """java.lang.IllegalArgumentException: Cannot round NaN value.
\tat kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)
\tat org.acme.app.charts.MoodChart.drawAverage(MoodChart.kt:102)
\tat org.acme.app.charts.MoodChart.onDraw(MoodChart.kt:61)
"""

TRACE_B = """java.net.SocketTimeoutException: timeout
\tat org.acme.app.sync.SyncClient.push(SyncClient.kt:88)
"""


def test_appendix_lifecycle_transitions_and_stable_ids(tmp_path: Path) -> None:
    """Verify exact Appendix table: A -> new, ongoing, quiet, back; B -> -, new, ongoing, quiet."""
    svc = CategoriserService(tmp_path / "state.db")

    # Week 1: A only
    svc.ingest_text("w1.txt", _make_report("r_01", "2026-11-02T10:00:00Z", "1.0.0", "u_1", "yes", TRACE_A))
    w1 = {i.issue_id: i for i in svc.list_issues()}
    assert len(w1) == 1
    id_a = next(iter(w1))
    assert w1[id_a].status == "new"

    # Week 2: A + B
    w2_text = (
        _make_report("r_02", "2026-11-09T10:00:00Z", "1.0.0", "u_2", "yes", TRACE_A)
        + "\n"
        + _make_report("r_03", "2026-11-09T11:00:00Z", "1.0.0", "u_3", "no", TRACE_B)
    )
    svc.ingest_text("w2.txt", w2_text)
    w2 = {i.issue_id: i for i in svc.list_issues()}
    assert len(w2) == 2
    id_b = [k for k in w2 if k != id_a][0]
    assert w2[id_a].status == "ongoing"
    assert w2[id_b].status == "new"

    # Week 3: B only -> A becomes quiet
    svc.ingest_text("w3.txt", _make_report("r_04", "2026-11-16T10:00:00Z", "1.1.0", "u_3", "no", TRACE_B))
    w3 = {i.issue_id: i for i in svc.list_issues()}
    assert w3[id_a].status == "quiet"
    assert w3[id_b].status == "ongoing"
    # Active issue B must outrank quiet issue A
    assert svc.list_issues()[0].issue_id == id_b

    # Week 4: A returns -> back; B becomes quiet
    svc.ingest_text("w4.txt", _make_report("r_05", "2026-11-23T10:00:00Z", "1.2.0", "u_4", "yes", TRACE_A))
    w4 = {i.issue_id: i for i in svc.list_issues()}
    assert w4[id_a].status == "back"
    assert w4[id_b].status == "quiet"
    assert w4[id_a].total_reports == 3
    assert w4[id_a].total_users == 3
    assert w4[id_a].releases == ["1.0.0", "1.2.0"]


def test_cumulative_stats_missing_users_and_out_of_order_timestamps(tmp_path: Path) -> None:
    svc = CategoriserService(tmp_path / "stats.db")
    # Later timestamp arrives first; earlier delayed report arrives in week 2 without a user ID
    svc.ingest_text("w1.txt", _make_report("r_late", "2026-11-05T12:00:00Z", "2.0.0", "u_1", "yes", TRACE_A))
    svc.ingest_text("w2.txt", _make_report("r_delayed", "2026-11-01T08:00:00Z", "1.9.0", None, "yes", TRACE_A))

    iss = svc.list_issues()[0]
    assert iss.total_reports == 2
    assert iss.total_users == 1  # Missing user ID contributes only to report count
    assert iss.first_seen == "2026-11-01T08:00:00Z"
    assert iss.last_seen == "2026-11-05T12:00:00Z"
    assert iss.releases == ["1.9.0", "2.0.0"]


def test_prioritisation_demotes_single_user_spam_below_broad_user_impact(tmp_path: Path) -> None:
    svc = CategoriserService(tmp_path / "prio.db")
    # Issue A: 50 crash reports from ONE looping user
    spam_reports = "\n".join(
        _make_report(f"r_spam_{i}", f"2026-11-02T00:{i:02d}:00Z", "1.0.0", "u_loop", "yes", TRACE_A)
        for i in range(50)
    )
    # Issue B: 15 fatal crash reports from 15 DIFFERENT users
    broad_reports = "\n".join(
        _make_report(f"r_broad_{i}", f"2026-11-02T01:{i:02d}:00Z", "1.0.0", f"u_{i}", "yes", TRACE_B)
        for i in range(15)
    )
    svc.ingest_text("w1.txt", spam_reports + "\n" + broad_reports)
    ranked = svc.list_issues()
    assert len(ranked) == 2
    assert ranked[0].total_users == 15
    assert ranked[1].total_users == 1
    assert ranked[1].total_reports == 50


def test_persistence_across_restart_and_clean_reset(tmp_path: Path) -> None:
    db_path = tmp_path / "persist.db"
    svc1 = CategoriserService(db_path)
    b1 = svc1.ingest_text("w1.txt", _make_report("r_01", "2026-11-02T10:00:00Z", "1.0.0", "u_1", "yes", TRACE_A))
    assert b1.added_count == 1
    id_before_restart = svc1.list_issues()[0].issue_id

    # Simulate application restart with a new CategoriserService instance on the same SQLite DB
    svc2 = CategoriserService(db_path)
    issues_after = svc2.list_issues()
    assert len(issues_after) == 1
    assert issues_after[0].issue_id == id_before_restart

    # Re-ingesting the same report ID across restart must be caught as duplicate
    b2 = svc2.ingest_text("w2.txt", _make_report("r_01", "2026-11-02T10:00:00Z", "1.0.0", "u_1", "yes", TRACE_A))
    assert b2.added_count == 0
    assert b2.duplicate_count == 1
    assert svc2.list_issues()[0].status == "quiet"

    # Reset clears all state and allows fresh IDs starting again at ISS-0001
    svc2.reset()
    assert svc2.list_issues() == []
    assert svc2.list_batches() == []
    b_fresh = svc2.ingest_text("fresh.txt", _make_report("r_01", "2026-11-02T10:00:00Z", "1.0.0", "u_1", "yes", TRACE_A))
    assert b_fresh.batch_id == 1
    assert b_fresh.added_count == 1
    assert b_fresh.duplicate_count == 0
    assert svc2.list_issues()[0].issue_id == "ISS-0001"


def test_four_week_supplied_dataset_integration(tmp_path: Path) -> None:
    week_files = [DATA_DIR / f"reports-week{w}.txt" for w in range(1, 5)]
    if not all(f.exists() for f in week_files):
        return

    svc = CategoriserService(tmp_path / "four_weeks.db")
    week1_ids: set[str] = set()
    theme_statuses: list[str] = []

    for w_idx, wf in enumerate(week_files, 1):
        batch = svc.ingest_file(wf)
        assert batch.added_count > 5000
        assert batch.invalid_count == 19
        issues = svc.list_issues()
        if w_idx == 1:
            week1_ids = {i.issue_id for i in issues}
        else:
            # Every Week 1 ID must remain immutable across all subsequent weeks
            assert week1_ids.issubset({i.issue_id for i in issues})

        theme_issue = next(i for i in issues if "ThemeManager.apply" in i.title)
        theme_statuses.append(theme_issue.status)

    # ThemeManager.apply is absent in Week 2 and returns in Week 3
    assert theme_statuses == ["new", "quiet", "back", "ongoing"]

    # MoodWidget 1-2 user crash loop must NOT crowd out top 10 broad-impact issues
    final_issues = svc.list_issues()
    top10_titles = [i.title for i in final_issues[:10]]
    assert not any("MoodWidgetRenderer" in t for t in top10_titles)

    # FeedAdapter helper extraction and DraftStore -> DraftRepository rename stay on original IDs
    feed_issues = [i for i in final_issues if "FeedAdapter" in i.title]
    draft_issues = [i for i in final_issues if "Draft" in i.title and "already committed" in i.title]
    assert len(feed_issues) == 1
    assert len(draft_issues) == 1
    assert set(feed_issues[0].releases) == {"4.1.0", "4.2.0", "4.3.0", "4.4.0"}
    assert set(draft_issues[0].releases) == {"4.1.0", "4.2.0", "4.3.0", "4.4.0"}