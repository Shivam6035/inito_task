"""Explainable active-impact prioritisation scoring for crash issues."""

from __future__ import annotations

import math

STATUS_MULTIPLIER = {
    "back": 1.15,     # Regressions that re-appeared after being quiet deserve an urgency boost
    "new": 1.10,      # Newly introduced issues deserve rapid triage
    "ongoing": 1.00,  # Active continuing issues
    "quiet": 0.05,    # Inactive in latest file; strictly ranked below active issues
}

FATAL_WEIGHT = 1.00
CAUGHT_WEIGHT = 0.25


def compute_importance_score(
    *,
    status: str,
    current_week_users: int,
    current_week_reports: int,
    current_week_anon_reports: int,
    current_week_crashed_ratio: float,
    total_users: int,
    total_reports: int,
    overall_crashed_ratio: float,
) -> float:
    """Rank issues hurting the most people RIGHT NOW highest.

    Formula:
        ActiveReach = current_week_users (plus dampened sqrt fallback for anonymous reports)
                      + 0.15 * ln(1 + current_week_reports)
        Severity    = 0.25 + 0.75 * crashed_ratio     (1.0 for 100% fatal, 0.25 for 100% caught)
        StatusMult  = 1.15 (back) | 1.10 (new) | 1.00 (ongoing) | 0.05 (quiet)

    For quiet issues (0 current-week impact), fall back to a strongly decayed historical
    score so quiet issues remain cleanly ordered among themselves below all active issues.
    """
    status_mult = STATUS_MULTIPLIER.get(status, 1.0)

    if status == "quiet" or current_week_reports == 0:
        hist_reach = max(float(total_users), 0.5 * math.sqrt(max(total_reports, 0)))
        hist_severity = CAUGHT_WEIGHT + (FATAL_WEIGHT - CAUGHT_WEIGHT) * overall_crashed_ratio
        score = STATUS_MULTIPLIER["quiet"] * math.log1p(hist_reach) * hist_severity
        return round(score, 4)

    # Current-week unique users dominate; anonymous reports contribute a dampened sqrt signal
    anon_reach = 0.5 * math.sqrt(max(current_week_anon_reports, 0))
    effective_reach = max(float(current_week_users), anon_reach)
    if current_week_users > 0 and current_week_anon_reports > 0:
        effective_reach = float(current_week_users) + 0.25 * math.sqrt(current_week_anon_reports)

    # Mild log-scaled frequency bonus breaks ties without letting a 1-user crash loop dominate
    freq_bonus = 0.15 * math.log1p(current_week_reports)
    severity = CAUGHT_WEIGHT + (FATAL_WEIGHT - CAUGHT_WEIGHT) * current_week_crashed_ratio

    # Tiny cumulative tie-breaker for deterministic ordering on identical current-week counts
    cumulative_tiebreak = 0.01 * math.log1p(total_users + total_reports)

    score = ((effective_reach + freq_bonus) * severity * status_mult) + cumulative_tiebreak
    return round(score, 4)