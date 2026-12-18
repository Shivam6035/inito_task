"""Two-tier online crash report grouper with refactor and drift resilience."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .models import NormalizedTrace

EQUIVALENT_NULL_EXCEPTIONS = {
    ("java.lang.NullPointerException", "java.lang.IllegalArgumentException"),
    ("java.lang.IllegalArgumentException", "java.lang.NullPointerException"),
}

SUBSYSTEM_ANCHOR_EXCEPTIONS = {
    "java.lang.OutOfMemoryError",
    "java.util.ConcurrentModificationException",
}


@dataclass
class IssueSignature:
    """Lightweight online representation of an existing issue for Tier-2 matching."""

    issue_id: str
    primary_exception: str
    normalized_message: str
    in_app_frames: tuple[str, ...]
    in_app_packages: tuple[str, ...]
    system_frames: tuple[str, ...]
    crashed: bool
    fingerprints: set[str] = field(default_factory=set)


def _strip_generated_suffix(frame: str) -> str:
    return re.sub(r"(_Impl|\$\$JsonAdapter)(?=\.)", "", frame)


def _is_contiguous_suffix(shorter: tuple[str, ...], longer: tuple[str, ...]) -> bool:
    if not shorter or len(shorter) > len(longer):
        return False
    offset = len(longer) - len(shorter)
    if offset > 2:
        return False
    return longer[offset:] == shorter


def _shared_tail_length(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    count = 0
    for fa, fb in zip(reversed(a), reversed(b)):
        if fa == fb:
            count += 1
        else:
            break
    return count


def _position_weighted_frame_sim(a: tuple[str, ...], b: tuple[str, ...], decay: float = 0.75) -> float:
    """Position-Dependent Model (PDM) sequence similarity inspired by Microsoft ReBucket."""
    if not a or not b:
        return 0.0
    m, n = len(a), len(b)
    dp = [[0.0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            w = decay ** min(i - 1, j - 1)
            if a[i - 1] == b[j - 1]:
                match_score = w
            elif (
                _strip_generated_suffix(a[i - 1]).rsplit(".", 1)[0]
                == _strip_generated_suffix(b[j - 1]).rsplit(".", 1)[0]
            ):
                match_score = 0.65 * w
            else:
                match_score = 0.0
            dp[i][j] = max(dp[i - 1][j], dp[i][j - 1], dp[i - 1][j - 1] + match_score)
    denom = sum(decay ** k for k in range(max(m, n)))
    return dp[m][n] / denom if denom > 0 else 0.0


def _message_similarity(msg_a: str, msg_b: str) -> float:
    if not msg_a and not msg_b:
        return 1.0
    if not msg_a or not msg_b:
        return 0.0
    if msg_a == msg_b:
        return 1.0
    ta = set(msg_a.lower().split())
    tb = set(msg_b.lower().split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


class OnlineGrouper:
    """Two-tier online matcher preserving immutable Issue IDs across releases.

    Tier 1: O(1) exact fingerprint / learned-alias lookup.
    Tier 2: Conservative structural drift & cross-release refactor matcher.
    """

    def __init__(self, signatures: Optional[list[IssueSignature]] = None) -> None:
        self.signatures: dict[str, IssueSignature] = {}
        self.fp_index: dict[str, str] = {}
        if signatures:
            for sig in signatures:
                self.register_signature(sig)

    def register_signature(self, sig: IssueSignature) -> None:
        self.signatures[sig.issue_id] = sig
        for fp in sig.fingerprints:
            self.fp_index[fp] = sig.issue_id

    def register_alias(self, fingerprint: str, issue_id: str) -> None:
        self.fp_index[fingerprint] = issue_id
        if issue_id in self.signatures:
            self.signatures[issue_id].fingerprints.add(fingerprint)

    def match(self, trace: NormalizedTrace, crashed: bool) -> tuple[Optional[str], str]:
        """Return (matched_issue_id, match_reason) or (None, 'new_issue')."""
        if trace.exact_fingerprint in self.fp_index:
            return self.fp_index[trace.exact_fingerprint], "tier1_exact"

        best_id: Optional[str] = None
        best_score = 0.0
        best_reason = "new_issue"

        for iid, sig in self.signatures.items():
            score, reason = self._score_pair(trace, crashed, sig)
            if score > best_score:
                best_score = score
                best_id = iid
                best_reason = reason

        if best_id is not None and best_score >= 0.80:
            self.register_alias(trace.exact_fingerprint, best_id)
            return best_id, best_reason

        return None, "new_issue"

    def _score_pair(
        self,
        trace: NormalizedTrace,
        crashed: bool,
        sig: IssueSignature,
    ) -> tuple[float, str]:
        same_exc = trace.primary_exception == sig.primary_exception
        msg_sim = _message_similarity(trace.normalized_message, sig.normalized_message)

        # Case A: Null-check exception refactor at identical in-app stack (!! -> requireNotNull)
        if (
            not same_exc
            and (trace.primary_exception, sig.primary_exception) in EQUIVALENT_NULL_EXCEPTIONS
            and crashed == sig.crashed
            and trace.in_app_frames
            and trace.in_app_frames == sig.in_app_frames
            and (
                "null" in trace.normalized_message.lower()
                or "null" in sig.normalized_message.lower()
                or (not trace.normalized_message or not sig.normalized_message)
            )
        ):
            return 0.92, "tier2_null_check_refactor"

        if not same_exc:
            return 0.0, "diff_exception"

        if crashed != sig.crashed:
            return 0.0, "diff_severity"

        a = trace.in_app_frames
        b = sig.in_app_frames

        # Case B: Zero in-app frames (framework-only crashes)
        if not a and not b:
            sys_sim = _position_weighted_frame_sim(trace.system_frames[:6], sig.system_frames[:6])
            if sys_sim >= 0.85 and msg_sim >= 0.75:
                return 0.88, "tier2_system_only_match"
            return 0.0, "no_match"

        if not a or not b:
            return 0.0, "no_match"

        if trace.normalized_message and sig.normalized_message and msg_sim < 0.50:
            return 0.0, "diff_message"

        # Case C: Extracted helper frame inserted on top or suffix match
        if _is_contiguous_suffix(a, b) or _is_contiguous_suffix(b, a):
            if msg_sim >= 0.80:
                return 0.95, "tier2_helper_extraction"

        # Case D: Shared downstream call chain (e.g. OOM at readAll/scale/decode)
        shared_tail = _shared_tail_length(a, b)
        if shared_tail >= 2 and msg_sim >= 0.80:
            top_pkg_a = a[0].rsplit(".", 2)[0] if a[0].count(".") >= 2 else ""
            top_pkg_b = b[0].rsplit(".", 2)[0] if b[0].count(".") >= 2 else ""
            if top_pkg_a == top_pkg_b:
                return 0.91, "tier2_shared_tail_same_pkg"

        # Case E: Class + method rename anchored by caller + package + exact specific message
        if (
            shared_tail >= 1
            and trace.normalized_message
            and trace.normalized_message == sig.normalized_message
            and len(trace.normalized_message.split()) >= 3
        ):
            top_pkg_a = a[0].rsplit(".", 2)[0] if a[0].count(".") >= 2 else ""
            top_pkg_b = b[0].rsplit(".", 2)[0] if b[0].count(".") >= 2 else ""
            if top_pkg_a and top_pkg_a == top_pkg_b:
                return 0.90, "tier2_rename_caller_msg_anchor"

        # Case F: Database lock / concurrency contention across multiple callers hitting the same layer
        if (
            "SQLite" in trace.primary_exception
            or "Lock" in trace.primary_exception
            or trace.primary_exception in SUBSYSTEM_ANCHOR_EXCEPTIONS
        ):
            if a[0] == b[0]:
                return 0.89, "tier2_concurrency_same_top"
            if (
                len(a) >= 2
                and len(b) >= 2
                and a[0].rsplit(".", 1)[0] == b[0].rsplit(".", 1)[0]
                and a[1] == b[1]
            ):
                return 0.89, "tier2_db_lock_same_repo"

        # Case G: StackOverflow truncation or minor mid-stack shifts with matching anchors
        if a[0] == b[0] and (a[-1] == b[-1] or (len(a) >= 2 and len(b) >= 2 and a[:2] == b[:2])):
            if trace.primary_exception == "java.lang.StackOverflowError":
                return 0.90, "tier2_recursion_truncation"
            pdm = _position_weighted_frame_sim(a, b)
            combined = 0.75 * pdm + 0.25 * msg_sim
            if combined >= 0.82:
                return combined, "tier2_pdm_match"

        return 0.0, "no_match"