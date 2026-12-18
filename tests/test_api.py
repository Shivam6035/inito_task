"""Integration tests for the FastAPI endpoints and end-to-end upload/reset workflow."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from inito_task.web.app import create_app


WEEK1_SAMPLE = """=== report r_api_01 ===
time: 2026-11-02T09:00:00Z
release: 1.0.0
user: u_1
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
\tat org.acme.app.charts.MoodChart.drawAverage(MoodChart.kt:102)

=== report r_api_01 ===
time: 2026-11-02T09:00:00Z
release: 1.0.0
user: u_1
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
\tat org.acme.app.charts.MoodChart.drawAverage(MoodChart.kt:102)

=== report r_api_bad ===
time: 2026-11-02T09:00:00Z
release: 1.0.0
crashed: yes
"""

WEEK2_SAMPLE = """=== report r_api_02 ===
time: 2026-11-09T09:00:00Z
release: 1.1.0
user: u_2
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
\tat org.acme.app.charts.MoodChart.drawAverage(MoodChart.kt:120)

=== report r_api_03 ===
time: 2026-11-09T10:00:00Z
release: 1.1.0
user: u_3
device: Samsung S24 (Android 15)
crashed: no

java.net.SocketTimeoutException: timeout
\tat org.acme.app.sync.SyncClient.push(SyncClient.kt:88)
"""


def test_api_ingest_list_detail_and_reset_workflow(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "api_test.db")
    client = TestClient(app)

    # Dashboard HTML served at root
    home = client.get("/")
    assert home.status_code == 200
    assert "Crash Report Categoriser" in home.text

    # Initial empty state
    empty = client.get("/api/issues")
    assert empty.status_code == 200
    assert empty.json()["issues"] == []
    assert empty.json()["latest_batch"] is None

    # Upload Week 1
    r1 = client.post(
        "/api/ingest",
        files={"file": ("week1.txt", WEEK1_SAMPLE.encode("utf-8"), "text/plain")},
    )
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["batch"]["added_count"] == 1
    assert body1["batch"]["duplicate_count"] == 1
    assert body1["batch"]["invalid_count"] == 1
    assert len(body1["issues"]) == 1
    issue_a_id = body1["issues"][0]["issue_id"]
    assert body1["issues"][0]["status"] == "new"

    # Upload Week 2
    r2 = client.post(
        "/api/ingest",
        files={"file": ("week2.txt", WEEK2_SAMPLE.encode("utf-8"), "text/plain")},
    )
    assert r2.status_code == 200
    issues2 = {i["issue_id"]: i for i in r2.json()["issues"]}
    assert len(issues2) == 2
    assert issues2[issue_a_id]["status"] == "ongoing"
    assert issues2[issue_a_id]["total_reports"] == 2
    assert issues2[issue_a_id]["total_users"] == 2
    assert issues2[issue_a_id]["releases"] == ["1.0.0", "1.1.0"]

    # Filter by status
    only_new = client.get("/api/issues", params={"status": "new"})
    assert only_new.status_code == 200
    assert len(only_new.json()["issues"]) == 1

    # Issue detail + view all reports
    detail = client.get(f"/api/issues/{issue_a_id}", params={"all_reports": "true"})
    assert detail.status_code == 200
    djson = detail.json()
    assert djson["issue"]["issue_id"] == issue_a_id
    assert len(djson["reports"]) == 2
    assert {r["report_id"] for r in djson["reports"]} == {"r_api_01", "r_api_02"}

    # Missing issue returns 404
    missing = client.get("/api/issues/ISS-9999")
    assert missing.status_code == 404

    # Batches history
    batches_res = client.get("/api/batches")
    assert batches_res.status_code == 200
    assert len(batches_res.json()["batches"]) == 2

    # Reset clears state completely
    reset_res = client.post("/api/reset")
    assert reset_res.status_code == 200
    after_reset = client.get("/api/issues")
    assert after_reset.json()["issues"] == []
    assert after_reset.json()["batches"] == []