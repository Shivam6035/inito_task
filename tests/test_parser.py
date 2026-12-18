"""Tests for streaming crash report parsing, schema validation, and deduplication hygiene."""

from __future__ import annotations

from pathlib import Path

from inito_task.parser import parse_block, parse_report_file, parse_report_stream


VALID_REPORT = """=== report r_001 ===
time: 2026-11-02T09:23:00Z
release: 1.0.0
user: u_100
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
\tat kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)
\tat org.acme.shop.chart.ChartView.draw(ChartView.kt:102)
"""


def test_parse_valid_report_with_optional_missing_user() -> None:
    text = """=== report r_anon ===
time: 2026-11-02T09:23:00Z
release: 1.0.0
device: Pixel 8 (Android 15)
crashed: no

java.lang.NullPointerException
\tat org.acme.shop.cart.CartStore.save(CartStore.kt:42)
"""
    res = parse_report_stream(text.splitlines())
    assert len(res.valid_reports) == 1
    assert res.invalid_count == 0
    assert res.duplicate_count == 0
    rep = res.valid_reports[0]
    assert rep.report_id == "r_anon"
    assert rep.user_id is None
    assert rep.crashed is False


def test_validate_before_deduplicate_order() -> None:
    """Invalid blocks reusing an ID must be counted as invalid, never poison seen IDs."""
    text = """=== report r_same ===
time: 2026-11-02T09:23:00Z
release: 1.0.0
crashed: yes

=== report r_same ===
time: 2026-11-02T09:23:00Z
release: 1.0.0
device: Pixel 8 (Android 15)
crashed: yes

java.lang.NullPointerException
\tat org.acme.shop.cart.CartStore.save(CartStore.kt:42)

=== report r_same ===
time: 2026-11-02T09:23:00Z
release: 1.0.0
device: Pixel 8 (Android 15)
crashed: yes

java.lang.NullPointerException
\tat org.acme.shop.cart.CartStore.save(CartStore.kt:42)

=== report r_same ===
time: 2026-11-02T09:23:00Z
release: 1.0.0
device: Pixel 8 (Android 15)
crashed: yes

<html><body><h1>502 Bad Gateway</h1></body></html>
"""
    res = parse_report_stream(text.splitlines())
    assert len(res.valid_reports) == 1
    assert res.duplicate_count == 1
    assert res.invalid_count == 2


def test_cross_file_deduplication() -> None:
    res = parse_report_stream(VALID_REPORT.splitlines(), existing_report_ids={"r_001"})
    assert len(res.valid_reports) == 0
    assert res.duplicate_count == 1
    assert res.invalid_count == 0


def test_rejects_messy_and_adversarial_inputs_without_crashing(tmp_path: Path) -> None:
    messy_payload = (
        "=== report  ===\n"
        "time: 2026-11-02T09:00:00Z\nrelease: 1.0\ndevice: Pixel\ncrashed: yes\n\n"
        "java.lang.Error\n\tat org.acme.A.b(A.kt:1)\n\n"
        "=== report r_truncated ===\n"
        "time: 2026-11-02T09:00:00Z\nrelease: 1.0\nde\n\n"
        "=== report r_bad_time ===\n"
        "time: not-a-timestamp\nrelease: 1.0\ndevice: Pixel\ncrashed: yes\n\n"
        "java.lang.Error\n\tat org.acme.A.b(A.kt:1)\n\n"
        "=== report r_bad_crashed ===\n"
        "time: 2026-11-02T09:00:00Z\nrelease: 1.0\ndevice: Pixel\ncrashed: maybe\n\n"
        "java.lang.Error\n\tat org.acme.A.b(A.kt:1)\n\n"
        "=== report r_empty_body ===\n"
        "time: 2026-11-02T09:00:00Z\nrelease: 1.0\ndevice: Pixel\ncrashed: yes\n\n\n"
        "=== report r_html ===\n"
        "time: 2026-11-02T09:00:00Z\nrelease: 1.0\ndevice: Pixel\ncrashed: yes\n\n"
        "<html><body>502 Bad Gateway</body></html>\n\n"
        + VALID_REPORT
    )
    f = tmp_path / "messy.txt"
    # Inject invalid UTF-8 bytes inside a malformed block to verify encoding safety
    f.write_bytes(b"=== report r_bad_utf8 ===\ntime: \xff\xfe\n\n" + messy_payload.encode("utf-8"))

    res = parse_report_file(f)
    assert len(res.valid_reports) == 1
    assert res.valid_reports[0].report_id == "r_001"
    assert res.invalid_count == 7
    assert res.duplicate_count == 0


def test_empty_file_and_crlf_line_endings(tmp_path: Path) -> None:
    empty_file = tmp_path / "empty.txt"
    empty_file.write_text("", encoding="utf-8")
    empty_res = parse_report_file(empty_file)
    assert empty_res.valid_reports == []
    assert empty_res.invalid_count == 0
    assert empty_res.duplicate_count == 0

    crlf_file = tmp_path / "crlf.txt"
    crlf_file.write_bytes(VALID_REPORT.replace("\n", "\r\n").encode("utf-8"))
    crlf_res = parse_report_file(crlf_file)
    assert len(crlf_res.valid_reports) == 1
    assert crlf_res.valid_reports[0].report_id == "r_001"


def test_parse_block_missing_line_number_in_frame_is_valid() -> None:
    block = [
        "=== report r_noline ===",
        "time: 2026-11-02T09:00:00Z",
        "release: 1.0.0",
        "device: Pixel 7 (Android 14)",
        "crashed: yes",
        "",
        "java.lang.RuntimeException: boom",
        "\tat org.acme.app.Worker.run(Worker.kt)",
        "\tat android.os.Looper.loop(Native Method)",
    ]
    parsed = parse_block(block)
    assert parsed is not None
    assert parsed.report_id == "r_noline"