"""App-agnostic stack trace parser, dynamic package detector, and normalizer."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from typing import Iterable, Optional

from .models import ExceptionBlock, NormalizedTrace, StackFrame

SYSTEM_PREFIXES = (
    "java.",
    "javax.",
    "jdk.",
    "sun.",
    "com.sun.",
    "kotlin.",
    "kotlinx.",
    "android.",
    "androidx.",
    "com.android.",
    "dalvik.",
    "libcore.",
    "org.apache.",
    "org.json.",
    "org.xml.",
    "org.w3c.",
    "okhttp3.",
    "okio.",
    "retrofit2.",
    "com.squareup.",
    "com.google.",
    "io.reactivex.",
    "io.ktor.",
    "io.grpc.",
    "com.fasterxml.",
    "org.jetbrains.",
    "org.slf4j.",
    "ch.qos.",
    "com.facebook.",
    "io.flutter.",
)

BOILERPLATE_SYMBOLS = {
    "android.os.Handler.handleCallback",
    "android.os.Handler.dispatchMessage",
    "android.os.Looper.loopOnce",
    "android.os.Looper.loop",
    "android.app.ActivityThread.main",
    "java.lang.reflect.Method.invoke",
    "com.android.internal.os.RuntimeInit$MethodAndArgsCaller.run",
    "com.android.internal.os.ZygoteInit.main",
    "android.view.Choreographer$CallbackRecord.run",
    "android.view.Choreographer.doCallbacks",
    "android.view.Choreographer.doFrame",
    "android.view.Choreographer$FrameDisplayEventReceiver.run",
    "java.lang.Thread.run",
    "java.util.concurrent.ThreadPoolExecutor.runWorker",
    "java.util.concurrent.ThreadPoolExecutor$Worker.run",
    "java.util.concurrent.FutureTask.run",
    "kotlin.coroutines.jvm.internal.BaseContinuationImpl.resumeWith",
    "kotlinx.coroutines.DispatchedTask.run",
    "kotlinx.coroutines.AbstractCoroutine.resumeWith",
    "kotlinx.coroutines.internal.ScopeCoroutine.afterResume",
    "kotlinx.coroutines.internal.LimitedDispatcher$Worker.run",
    "kotlinx.coroutines.scheduling.CoroutineScheduler$Worker.runSafely",
    "kotlinx.coroutines.scheduling.CoroutineScheduler$Worker.executeTask",
    "kotlinx.coroutines.scheduling.CoroutineScheduler$Worker.runWorker",
    "kotlinx.coroutines.scheduling.CoroutineScheduler$Worker.run",
    "kotlinx.coroutines.EventLoopImplBase.processNextEvent",
}

GENERIC_WRAPPERS = {
    "java.lang.RuntimeException",
    "java.util.concurrent.ExecutionException",
    "java.lang.reflect.InvocationTargetException",
    "android.util.AndroidRuntimeException",
}

JVM_FRAME_RE = re.compile(r"^\s*at\s+([^\s(]+)\(([^)]*)\)")
CAUSED_BY_RE = re.compile(r"^\s*Caused by:\s*(.+)$")
SUPPRESSED_RE = re.compile(r"^\s*Suppressed:\s*(.+)$")
ELIDED_RE = re.compile(r"^\s*\.\.\.\s*\d+\s+more\s*$")

UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
URL_QUERY_RE = re.compile(r'(https?://[^\s?"\']+)\?[^\s"\']*')
ISO_TS_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?\b")
DATE_SLASH_RE = re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b")
HEX_ADDR_RE = re.compile(r"(?:0x[0-9a-fA-F]+|@[0-9a-fA-F]{4,}|#[0-9a-fA-F]{6,})")
VIEW_HASH_RE = re.compile(r"\{[0-9a-fA-F]{6,}\b")
LOCALE_RE = re.compile(r"\b[a-z]{2}_[A-Z]{2}\b")
QUOTED_VAL_RE = re.compile(r'(["\'])(?:\\.|[^\\"\'])*\1')
JSON_PATH_IDX_RE = re.compile(r"\[\d+\]")
FILE_EXT_RE = re.compile(r"<UUID>\.[A-Za-z0-9]{2,5}\b")
UPPER_ENUM_RE = re.compile(r":\s+[A-Z][A-Z0-9_]{2,}\b")
NUM_RE = re.compile(r"\b\d+(?:[.,]\d+)?\b")
MULTI_SPACE_RE = re.compile(r"\s+")

LAMBDA_NUM_RE = re.compile(r"\$lambda\$\d+")
COROUTINE_NUM_RE = re.compile(r"\$\d+(?=\.|$)")
COMPOSE_NUM_RE = re.compile(r"(\$\d+)+(?=\.|$)")


def is_system_symbol(symbol: str) -> bool:
    return symbol.startswith(SYSTEM_PREFIXES)


def _split_symbol(symbol: str) -> tuple[str, str, str]:
    parts = symbol.rsplit(".", 2)
    if len(parts) == 3:
        return parts[0], parts[1], parts[2]
    if len(parts) == 2:
        return "", parts[0], parts[1]
    return "", "", parts[0]


def canonicalize_symbol(symbol: str) -> str:
    """Normalize anonymous lambda numbers and coroutine numbering without losing identity."""
    sym = LAMBDA_NUM_RE.sub("$lambda", symbol)
    pkg, cls, meth = _split_symbol(sym)
    cls_clean = COMPOSE_NUM_RE.sub("", cls)
    cls_clean = COROUTINE_NUM_RE.sub("", cls_clean)
    return f"{pkg}.{cls_clean}.{meth}" if pkg else f"{cls_clean}.{meth}"


def extract_package_prefix(symbol: str, depth: int = 2) -> Optional[str]:
    if is_system_symbol(symbol):
        return None
    pkg, _, _ = _split_symbol(symbol)
    segs = [s for s in pkg.split(".") if s]
    if len(segs) < 2:
        return None
    return ".".join(segs[:depth]) + "."


def _parse_exception_header(text: str) -> tuple[str, str]:
    if ":" in text:
        left, right = text.split(":", 1)
        left = left.strip()
        if " " not in left and left:
            return left, right.strip()
    return text.strip() or "UnknownException", ""


def _parse_location(loc: str) -> tuple[Optional[str], Optional[int]]:
    if not loc or loc in ("Native Method", "Unknown Source"):
        return loc or None, None
    if ":" in loc:
        fname, lno = loc.rsplit(":", 1)
        try:
            return fname, int(lno)
        except ValueError:
            return fname, None
    return loc, None


def normalize_message(message: str, exception_type: str = "") -> str:
    """Scrub dynamic runtime literals while preserving structural error semantics."""
    if not message:
        return ""
    msg = message.splitlines()[0].strip()
    msg = URL_QUERY_RE.sub(r"\1", msg)
    msg = UUID_RE.sub("<UUID>", msg)
    msg = FILE_EXT_RE.sub("<UUID>.<EXT>", msg)
    msg = ISO_TS_RE.sub("<TIMESTAMP>", msg)
    msg = DATE_SLASH_RE.sub("<DATE>", msg)
    msg = JSON_PATH_IDX_RE.sub("[<IDX>]", msg)
    msg = VIEW_HASH_RE.sub("{<OBJ>", msg)
    msg = HEX_ADDR_RE.sub("<HEX>", msg)
    msg = LOCALE_RE.sub("<LOCALE>", msg)
    msg = UPPER_ENUM_RE.sub(": <ENUM>", msg)

    if "Attempt to invoke" not in msg and "permission." not in msg:
        msg = QUOTED_VAL_RE.sub('"<VAL>"', msg)

    msg = re.sub(r"(?i)\b(pack|key|tag|id)\s+[a-z0-9]+-[a-z0-9-]+\b", r"\1 <SLUG>", msg)
    # Preserve HTTP status codes (e.g., HTTP 500 vs HTTP 401) while scrubbing other numbers
    msg = re.sub(r"\bHTTP\s+(\d{3})\b", r"HTTP_CODE_\1", msg)
    msg = NUM_RE.sub("<NUM>", msg)
    msg = re.sub(r"\bHTTP_CODE_(\d{3})\b", r"HTTP \1", msg)
    msg = MULTI_SPACE_RE.sub(" ", msg).strip()
    return msg


def parse_stack_blocks(raw_trace: str) -> list[ExceptionBlock]:
    """Parse main exception and Caused by chains; ignore Suppressed blocks for grouping."""
    blocks: list[ExceptionBlock] = []
    lines = raw_trace.splitlines()
    in_suppressed = False
    current_exc: Optional[str] = None
    current_msg_lines: list[str] = []
    current_frames: list[StackFrame] = []
    seen_first_frame = False

    def flush() -> None:
        nonlocal current_exc, current_msg_lines, current_frames, seen_first_frame
        if current_exc is not None:
            raw_msg = "\n".join(current_msg_lines).strip()
            blocks.append(
                ExceptionBlock(
                    exception_type=current_exc,
                    raw_message=raw_msg,
                    normalized_message=normalize_message(raw_msg, current_exc),
                    frames=current_frames,
                )
            )
        current_exc = None
        current_msg_lines = []
        current_frames = []
        seen_first_frame = False

    for line in lines:
        if SUPPRESSED_RE.match(line):
            in_suppressed = True
            continue
        caused_match = CAUSED_BY_RE.match(line)
        if caused_match:
            in_suppressed = False
            flush()
            exc_type, msg = _parse_exception_header(caused_match.group(1).strip())
            current_exc = exc_type
            if msg:
                current_msg_lines.append(msg)
            continue
        if in_suppressed or ELIDED_RE.match(line):
            continue

        frame_match = JVM_FRAME_RE.match(line)
        if frame_match:
            seen_first_frame = True
            symbol = frame_match.group(1).strip()
            file_name, line_no = _parse_location(frame_match.group(2).strip())
            pkg, cls, meth = _split_symbol(symbol)
            current_frames.append(
                StackFrame(
                    raw=line.strip(),
                    symbol=symbol,
                    package=pkg,
                    class_name=cls,
                    method_name=meth,
                    file_name=file_name,
                    line_number=line_no,
                )
            )
            continue

        if current_exc is None:
            exc_type, msg = _parse_exception_header(line.strip())
            current_exc = exc_type
            if msg:
                current_msg_lines.append(msg)
        elif not seen_first_frame:
            current_msg_lines.append(line.strip())

    flush()
    return blocks


def collapse_recursion(frames: list[str]) -> list[str]:
    """Collapse repeating recursive cycles (e.g., StackOverflowError [A, B, A, B, ...] -> [A, B])."""
    if len(frames) < 4:
        return frames
    for period in range(1, 7):
        if len(frames) >= period * 3:
            pattern = frames[:period]
            repeats = 0
            idx = 0
            while idx + period <= len(frames) and frames[idx : idx + period] == pattern:
                repeats += 1
                idx += period
            if repeats >= 3:
                return pattern + frames[idx:]
    return frames


def detect_app_prefixes(raw_traces: Iterable[str]) -> set[str]:
    """Dynamically infer in-app package prefixes without hardcoding any app name."""
    counts: Counter[str] = Counter()
    for trace in raw_traces:
        for line in trace.splitlines():
            m = JVM_FRAME_RE.match(line)
            if not m:
                continue
            prefix = extract_package_prefix(m.group(1), depth=2)
            if prefix:
                counts[prefix] += 1
    if not counts:
        return set()
    total = sum(counts.values())
    return {p for p, c in counts.items() if c / total >= 0.05}


def _short_exception_name(exc: str) -> str:
    return exc.rsplit(".", 1)[-1]


def _short_frame_name(symbol: str) -> str:
    parts = symbol.rsplit(".", 2)
    return f"{parts[-2]}.{parts[-1]}" if len(parts) >= 2 else symbol


def _is_in_app_frame(symbol: str, app_prefixes: set[str]) -> bool:
    if is_system_symbol(symbol):
        return False
    if app_prefixes:
        return any(symbol.startswith(p) for p in app_prefixes)
    return True


def normalize_trace(raw_trace: str, app_prefixes: Optional[set[str]] = None) -> NormalizedTrace:
    """Extract canonical exception, normalized message, in-app chain, and Tier-1 fingerprint."""
    blocks = parse_stack_blocks(raw_trace)
    if not blocks:
        fp = hashlib.sha1(raw_trace.encode("utf-8", errors="ignore")).hexdigest()[:16]
        return NormalizedTrace(
            primary_exception="UnknownError",
            outer_exception="UnknownError",
            exception_chain=("UnknownError",),
            normalized_message="",
            raw_message="",
            in_app_frames=(),
            in_app_packages=(),
            system_frames=(),
            all_frames=(),
            exact_fingerprint=fp,
            suggested_title="UnknownError",
        )

    prefixes = app_prefixes or set()
    exc_chain = tuple(b.exception_type for b in blocks)
    outer_exc = blocks[0].exception_type

    block_in_app = [
        [f for f in blk.frames if _is_in_app_frame(f.symbol, prefixes)] for blk in blocks
    ]

    primary_idx = 0
    if len(blocks) > 1:
        deep_with_app = [i for i in range(len(blocks) - 1, -1, -1) if block_in_app[i]]
        if deep_with_app:
            if outer_exc in GENERIC_WRAPPERS and deep_with_app[0] > 0:
                primary_idx = deep_with_app[0]
            else:
                primary_idx = 0
        elif outer_exc in GENERIC_WRAPPERS:
            primary_idx = len(blocks) - 1

    in_app_raw: list[str] = []
    in_app_pkgs: list[str] = []
    sys_raw: list[str] = []
    all_raw: list[str] = []

    ordered_blocks = [blocks[primary_idx]] + [b for i, b in enumerate(blocks) if i != primary_idx]
    for blk in ordered_blocks:
        for f in blk.frames:
            canon = canonicalize_symbol(f.symbol)
            all_raw.append(canon)
            if _is_in_app_frame(f.symbol, prefixes):
                in_app_raw.append(canon)
                in_app_pkgs.append(f.package)
            elif f.symbol not in BOILERPLATE_SYMBOLS and canon not in BOILERPLATE_SYMBOLS:
                sys_raw.append(canon)

    in_app_collapsed = tuple(collapse_recursion(in_app_raw))
    sys_collapsed = tuple(collapse_recursion(sys_raw))
    all_collapsed = tuple(collapse_recursion(all_raw))

    uniq_pkgs = list(dict.fromkeys(p for p in in_app_pkgs if p))

    primary_exc = blocks[primary_idx].exception_type
    primary_norm_msg = blocks[primary_idx].normalized_message
    primary_raw_msg = blocks[primary_idx].raw_message

    if len(blocks) > 2 and outer_exc in GENERIC_WRAPPERS and not block_in_app[-1]:
        for blk in reversed(blocks):
            if blk.exception_type not in GENERIC_WRAPPERS:
                primary_exc = blk.exception_type
                primary_norm_msg = blk.normalized_message
                primary_raw_msg = blk.raw_message
                break

    if in_app_collapsed:
        fp_parts = ["APP", primary_exc, "|".join(in_app_collapsed[:6])]
        if primary_norm_msg and ("HTTP " in primary_norm_msg or "permission." in primary_norm_msg):
            fp_parts.append(primary_norm_msg)
    else:
        fp_parts = ["SYS", primary_exc, "|".join(sys_collapsed[:4]), primary_norm_msg[:120]]

    exact_fp = hashlib.sha1("::".join(fp_parts).encode("utf-8")).hexdigest()[:16]

    short_exc = _short_exception_name(primary_exc)
    if in_app_collapsed:
        top = _short_frame_name(in_app_collapsed[0])
        if len(in_app_collapsed) > 1 and any(
            k in top for k in ("Base", "Companion", "ApiClient", "Dates.")
        ):
            loc_str = f"{_short_frame_name(in_app_collapsed[-1])} -> {top}"
        else:
            loc_str = top
    elif sys_collapsed:
        loc_str = _short_frame_name(sys_collapsed[0])
    else:
        loc_str = "unknown location"

    msg_preview = primary_norm_msg[:70] if primary_norm_msg else ""
    title = f"{short_exc} in {loc_str}: {msg_preview}" if msg_preview else f"{short_exc} in {loc_str}"

    return NormalizedTrace(
        primary_exception=primary_exc,
        outer_exception=outer_exc,
        exception_chain=exc_chain,
        normalized_message=primary_norm_msg,
        raw_message=primary_raw_msg,
        in_app_frames=in_app_collapsed,
        in_app_packages=tuple(uniq_pkgs),
        system_frames=sys_collapsed,
        all_frames=all_collapsed,
        exact_fingerprint=exact_fp,
        suggested_title=title,
    )