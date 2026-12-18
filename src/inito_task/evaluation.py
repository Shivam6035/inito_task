"""Clustering evaluation metrics (B-Cubed, V-Measure, ARI) for labelled-sample.txt."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from .grouper import IssueSignature, OnlineGrouper
from .normalizer import detect_app_prefixes, normalize_trace
from .parser import parse_report_file


@dataclass
class ClusteringMetrics:
    name: str
    num_reports: int
    true_issues: int
    predicted_issues: int
    bcubed_precision: float
    bcubed_recall: float
    bcubed_f1: float
    homogeneity: float
    completeness: float
    v_measure: float
    adjusted_rand_index: float
    over_grouped_clusters: int
    under_grouped_issues: int


def compute_metrics(name: str, true_labels: list[str], pred_labels: list[str]) -> ClusteringMetrics:
    n = len(true_labels)
    if n == 0 or n != len(pred_labels):
        raise ValueError("true_labels and pred_labels must be non-empty and equal length")

    true_clusters: dict[str, set[int]] = defaultdict(set)
    pred_clusters: dict[str, set[int]] = defaultdict(set)
    for idx, (t, p) in enumerate(zip(true_labels, pred_labels)):
        true_clusters[t].add(idx)
        pred_clusters[p].add(idx)

    prec_sum = sum(
        len(true_clusters[t] & pred_clusters[p]) / len(pred_clusters[p])
        for t, p in zip(true_labels, pred_labels)
    )
    rec_sum = sum(
        len(true_clusters[t] & pred_clusters[p]) / len(true_clusters[t])
        for t, p in zip(true_labels, pred_labels)
    )
    bc_prec = prec_sum / n
    bc_rec = rec_sum / n
    bc_f1 = (2 * bc_prec * bc_rec / (bc_prec + bc_rec)) if (bc_prec + bc_rec) else 0.0

    def entropy(groups: dict[str, set[int]]) -> float:
        return -sum((len(g) / n) * math.log(len(g) / n) for g in groups.values() if g)

    h_c = entropy(true_clusters)
    h_k = entropy(pred_clusters)

    h_c_given_k = 0.0
    for idxs in pred_clusters.values():
        for cnt in Counter(true_labels[i] for i in idxs).values():
            h_c_given_k -= (cnt / n) * math.log(cnt / len(idxs))

    h_k_given_c = 0.0
    for idxs in true_clusters.values():
        for cnt in Counter(pred_labels[i] for i in idxs).values():
            h_k_given_c -= (cnt / n) * math.log(cnt / len(idxs))

    homogeneity = 1.0 - (h_c_given_k / h_c) if h_c > 0 else 1.0
    completeness = 1.0 - (h_k_given_c / h_k) if h_k > 0 else 1.0
    v_measure = (
        2 * homogeneity * completeness / (homogeneity + completeness)
        if (homogeneity + completeness) > 0
        else 0.0
    )

    def comb2(x: int) -> int:
        return x * (x - 1) // 2

    contingency = Counter(zip(true_labels, pred_labels))
    sum_comb_c = sum(comb2(len(g)) for g in true_clusters.values())
    sum_comb_k = sum(comb2(len(g)) for g in pred_clusters.values())
    sum_comb = sum(comb2(v) for v in contingency.values())
    total_pairs = comb2(n)
    expected = (sum_comb_c * sum_comb_k) / total_pairs if total_pairs else 0.0
    max_index = 0.5 * (sum_comb_c + sum_comb_k)
    ari = (sum_comb - expected) / (max_index - expected) if (max_index - expected) != 0 else 1.0

    over_grouped = sum(
        1 for idxs in pred_clusters.values() if len({true_labels[i] for i in idxs}) > 1
    )
    under_grouped = sum(
        1 for idxs in true_clusters.values() if len({pred_labels[i] for i in idxs}) > 1
    )

    return ClusteringMetrics(
        name=name,
        num_reports=n,
        true_issues=len(true_clusters),
        predicted_issues=len(pred_clusters),
        bcubed_precision=bc_prec,
        bcubed_recall=bc_rec,
        bcubed_f1=bc_f1,
        homogeneity=homogeneity,
        completeness=completeness,
        v_measure=v_measure,
        adjusted_rand_index=ari,
        over_grouped_clusters=over_grouped,
        under_grouped_issues=under_grouped,
    )


def run_ablation(labelled_path: str | Path) -> tuple[list[ClusteringMetrics], dict[str, list[str]]]:
    """Run 3-way ablation and return metrics plus diagnostic mismatches for the full grouper."""
    parsed = parse_report_file(labelled_path)
    reports = [r for r in parsed.valid_reports if r.issue_id_label]
    true_labels = [r.issue_id_label for r in reports if r.issue_id_label is not None]
    app_prefixes = detect_app_prefixes(r.raw_stack_trace for r in reports)

    # 1. Baseline: exact raw stack trace
    raw_preds = [r.raw_stack_trace for r in reports]
    m_raw = compute_metrics("Baseline: Exact Raw Trace", true_labels, raw_preds)

    # 2. Tier-1 Only: normalized exact fingerprint
    norm_traces = [normalize_trace(r.raw_stack_trace, app_prefixes) for r in reports]
    tier1_preds = [nt.exact_fingerprint for nt in norm_traces]
    m_tier1 = compute_metrics("Tier-1 Only: Normalized Fingerprint", true_labels, tier1_preds)

    # 3. Full Two-Tier Online Grouper
    grouper = OnlineGrouper()
    full_preds: list[str] = []
    match_reasons: Counter[str] = Counter()
    counter = 0
    for r, nt in zip(reports, norm_traces):
        iid, reason = grouper.match(nt, r.crashed)
        match_reasons[reason] += 1
        if iid is None:
            counter += 1
            iid = f"ISS-{counter:04d}"
            grouper.register_signature(
                IssueSignature(
                    issue_id=iid,
                    primary_exception=nt.primary_exception,
                    normalized_message=nt.normalized_message,
                    in_app_frames=nt.in_app_frames,
                    in_app_packages=nt.in_app_packages,
                    system_frames=nt.system_frames,
                    crashed=r.crashed,
                    fingerprints={nt.exact_fingerprint},
                )
            )
        full_preds.append(iid)
    m_full = compute_metrics("Full Two-Tier Online Grouper", true_labels, full_preds)

    pred_to_true: dict[str, set[str]] = defaultdict(set)
    true_to_pred: dict[str, set[str]] = defaultdict(set)
    for t, p in zip(true_labels, full_preds):
        pred_to_true[p].add(t)
        true_to_pred[t].add(p)

    diagnostics = {
        "over_grouped": [
            f"{p} merged {sorted(ts)}" for p, ts in sorted(pred_to_true.items()) if len(ts) > 1
        ],
        "under_grouped": [
            f"{t} split across {sorted(ps)}" for t, ps in sorted(true_to_pred.items()) if len(ps) > 1
        ],
        "match_reasons": [f"{k}={v}" for k, v in match_reasons.most_common()],
    }
    return [m_raw, m_tier1, m_full], diagnostics