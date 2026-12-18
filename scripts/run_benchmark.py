"""Run 3-way clustering ablation on labelled-sample.txt and 4-week sequential validation."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

# Allow running directly via `python scripts/run_benchmark.py` without editable install
ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from inito_task.evaluation import run_ablation
from inito_task.grouper import IssueSignature, OnlineGrouper
from inito_task.normalizer import detect_app_prefixes, normalize_trace
from inito_task.parser import parse_report_file


def run_four_week_check(data_dir: Path) -> None:
    print("\n=== Sequential Multi-Week Grouping & Refactor Verification ===")
    seen_ids: set[str] = set()
    grouper = OnlineGrouper()
    app_prefixes: set[str] = set()
    issue_counter = 0
    issue_meta: dict[str, dict] = {}
    tier2_bridges: list[tuple[int, str, str, str, str]] = []

    for week in range(1, 5):
        file_path = data_dir / f"reports-week{week}.txt"
        if not file_path.exists():
            print(f"Skipping missing file: {file_path}")
            continue
        parsed = parse_report_file(file_path, existing_report_ids=seen_ids)
        seen_ids.update(r.report_id for r in parsed.valid_reports)
        app_prefixes.update(detect_app_prefixes(r.raw_stack_trace for r in parsed.valid_reports))

        active_this_week: Counter[str] = Counter()
        for report in parsed.valid_reports:
            nt = normalize_trace(report.raw_stack_trace, app_prefixes)
            iid, reason = grouper.match(nt, report.crashed)
            if iid is None:
                issue_counter += 1
                iid = f"ISS-{issue_counter:04d}"
                grouper.register_signature(
                    IssueSignature(
                        issue_id=iid,
                        primary_exception=nt.primary_exception,
                        normalized_message=nt.normalized_message,
                        in_app_frames=nt.in_app_frames,
                        in_app_packages=nt.in_app_packages,
                        system_frames=nt.system_frames,
                        crashed=report.crashed,
                        fingerprints={nt.exact_fingerprint},
                    )
                )
                issue_meta[iid] = {
                    "title": nt.suggested_title,
                    "weeks": set(),
                    "releases": set(),
                    "reports": 0,
                    "users": set(),
                }
            elif reason != "tier1_exact":
                tier2_bridges.append((week, report.release, iid, reason, nt.suggested_title))

            info = issue_meta[iid]
            info["weeks"].add(week)
            info["releases"].add(report.release)
            info["reports"] += 1
            if report.user_id:
                info["users"].add(report.user_id)
            active_this_week[iid] += 1

        print(
            f"Week {week} ({file_path.name}): added={len(parsed.valid_reports):4d} | "
            f"dup={parsed.duplicate_count:2d} | invalid={parsed.invalid_count:2d} | "
            f"active_issues={len(active_this_week):2d} | cumulative_issues={len(issue_meta):2d}"
        )

    print(f"\nLearned Tier-2 Drift / Refactor Aliases ({len(tier2_bridges)}):")
    for week, rel, iid, reason, title in tier2_bridges:
        print(f"  Week {week} (rel {rel}) -> {iid} [{reason}]: {title[:80]}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark Crash Report Categoriser grouping.")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=ROOT / "crash-report-categoriser" / "data",
        help="Directory containing labelled-sample.txt and reports-week1..4.txt",
    )
    args = parser.parse_args()

    labelled_file = args.data_dir / "labelled-sample.txt"
    if not labelled_file.exists():
        raise SystemExit(f"Could not find {labelled_file}")

    metrics_list, diagnostics = run_ablation(labelled_file)
    print("=== Ablation Study on labelled-sample.txt (500 reports) ===")
    header = (
        f"{'Method':<36} | {'Clusters':>8} | {'B3-Prec':>7} | {'B3-Rec':>7} | "
        f"{'B3-F1':>7} | {'V-Meas':>7} | {'ARI':>7} | {'Over':>4} | {'Under':>5}"
    )
    print(header)
    print("-" * len(header))
    for m in metrics_list:
        print(
            f"{m.name:<36} | {m.predicted_issues:>4d}/{m.true_issues:<3d} | "
            f"{m.bcubed_precision:>7.4f} | {m.bcubed_recall:>7.4f} | "
            f"{m.bcubed_f1:>7.4f} | {m.v_measure:>7.4f} | "
            f"{m.adjusted_rand_index:>7.4f} | {m.over_grouped_clusters:>4d} | {m.under_grouped_issues:>5d}"
        )

    print("\nMatch Reason Breakdown (Full Grouper):", ", ".join(diagnostics["match_reasons"]))
    if diagnostics["over_grouped"]:
        print("Over-grouped clusters:", diagnostics["over_grouped"])
    if diagnostics["under_grouped"]:
        print("Under-grouped issues:", diagnostics["under_grouped"])

    run_four_week_check(args.data_dir)


if __name__ == "__main__":
    main()