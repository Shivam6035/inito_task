"""Domain models for crash reports, parsed stack traces, issues, and summaries."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class StackFrame:
    raw: str
    symbol: str           # e.g. com.example.app.feed.FeedAdapter.bindEntry
    package: str          # e.g. com.example.app.feed
    class_name: str       # e.g. FeedAdapter
    method_name: str      # e.g. bindEntry
    file_name: Optional[str] = None
    line_number: Optional[int] = None


@dataclass
class ExceptionBlock:
    exception_type: str
    raw_message: str
    normalized_message: str
    frames: list[StackFrame] = field(default_factory=list)


@dataclass
class ParsedReport:
    report_id: str
    timestamp: str        # ISO-8601 UTC timestamp string
    release: str
    user_id: Optional[str]
    device: str
    crashed: bool
    raw_stack_trace: str
    issue_id_label: Optional[str] = None  # Present only in labelled-sample.txt


@dataclass
class NormalizedTrace:
    primary_exception: str          # Unwrapped actionable/root exception type
    outer_exception: str            # Outermost exception type
    exception_chain: tuple[str, ...]
    normalized_message: str         # Scrubbed message of primary exception
    raw_message: str                # Raw message of primary exception
    in_app_frames: tuple[str, ...]  # Canonical in-app frame symbols (recursion collapsed)
    in_app_packages: tuple[str, ...]
    system_frames: tuple[str, ...]  # Non-boilerplate framework/runtime frames
    all_frames: tuple[str, ...]
    exact_fingerprint: str          # Tier-1 O(1) lookup fingerprint
    suggested_title: str


@dataclass
class ParseResult:
    valid_reports: list[ParsedReport]
    invalid_count: int
    duplicate_count: int
    total_blocks: int


@dataclass
class BatchSummary:
    batch_id: int
    filename: str
    processed_at: str
    added_count: int
    duplicate_count: int
    invalid_count: int


@dataclass
class IssueSummary:
    issue_id: str
    title: str
    status: str                     # new | ongoing | back | quiet
    importance_score: float
    total_reports: int
    total_users: int
    current_week_reports: int
    current_week_users: int
    crashed_ratio: float
    first_seen: str
    last_seen: str
    releases: list[str]
    example_stack_trace: str
    primary_exception: str