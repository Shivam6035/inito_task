# Crash Report Categoriser

An incremental, app-agnostic crash-triage system that ingests sequential weekly mobile crash report dumps, groups noisy and evolving stack traces into immutable issues, tracks weekly lifecycle statuses (`new`, `ongoing`, `back`, `quiet`), and ranks issues by active user impact.

State is persisted in a local **SQLite** database (WAL mode) across both CLI runs and application restarts, exposed through a **Typer + Rich CLI** and a self-contained **FastAPI Web Dashboard** with zero external database or Node.js dependencies.

---

## Architecture & Core Pipeline

| Component | Module | Key Mechanism |
| --- | --- | --- |
| **Streaming Parser** | `parser.py` | Streams `=== report <ID> ===` blocks defensively without crashing on malformed UTF-8, truncated headers, empty bodies, or non-trace HTML payloads. Validates schema **before** deduplicating IDs across all processed files. |
| **Stack Normalizer** | `normalizer.py` | Dynamically infers in-app package prefixes per batch (any non-system 2-segment prefix ≥ 5% of non-library frames — zero hardcoded app names). Unwraps `Caused by:` chains, ignores `Suppressed:` blocks for grouping, collapses `StackOverflowError` cycles, normalizes Kotlin lambda/coroutine indices, and scrubs dynamic tokens while preserving HTTP status codes. |
| **Two-Tier Online Grouper** | `grouper.py` | **Tier 1 ($O(1)$):** Exact fingerprint and learned-alias lookup over the full in-app chain (up to 6 frames) so shared wrappers (`BaseFragment`, `ApiClient`, `Dates`) never over-group distinct callers. **Tier 2:** Conservative structural matcher bridging helper extractions, class/method renames, null-check refactors (`NPE` ↔ `IAE`), OOM/SQLite subsystem variants, and framework-only crashes via ReBucket-style Position-Dependent Model (PDM) similarity. |
| **Active-Impact Prioritiser** | `prioritizer.py` | Ranks active issues (`back` 1.15× > `new` 1.10× > `ongoing` 1.00×) strictly above `quiet` issues using current-week unique users (with a dampened $\sqrt{R_{\text{anon}}}$ fallback for anonymous reports) × severity (`1.00` fatal vs `0.25` caught) + log-scaled tie-breakers. |
| **SQLite WAL Store** | `db.py`, `service.py` | Transactional 5-table schema (`batches`, `issues`, `issue_aliases`, `reports`, `issue_batch_stats`) plus `metadata`. Enforces cross-file deduplication via `reports.report_id` primary key, maintains immutable `ISS-XXXX` IDs, computes cumulative min/max timestamps and distinct users/releases, and supports instant full reset. |

---

## Tech Stack & Repository Layout

* **Runtime & Storage:** Python 3.11+, SQLite 3 (built-in `sqlite3`, WAL mode)
* **Interfaces:** Typer + Rich (CLI), FastAPI + Uvicorn + Vanilla HTML/CSS/JS (Web UI)
* **Testing & Evaluation:** Pytest, HTTPX (`TestClient`), pure-Python B-Cubed / V-Measure / ARI evaluator

```text
inito_task/
├── crash-report-categoriser/
│   ├── data/                        # labelled-sample.txt & reports-week1.txt .. reports-week4.txt
│   └── Crash Report Categoriser.pdf
├── src/inito_task/
│   ├── models.py                    # Core dataclasses (ParsedReport, NormalizedTrace, IssueSummary, BatchSummary)
│   ├── parser.py                    # Defensive streaming parser & validate-before-dedup logic
│   ├── normalizer.py                # Dynamic package detection, stack parsing & token scrubbing
│   ├── grouper.py                   # Tier-1 exact/alias index + Tier-2 drift & refactor matcher
│   ├── prioritizer.py               # Active-impact importance scorer
│   ├── db.py                        # SQLite WAL schema, queries, alias store & reset
│   ├── service.py                   # Ingestion orchestration & lifecycle state machine
│   ├── evaluation.py                # Pure-Python B-Cubed, V-Measure & ARI evaluation harness
│   ├── cli.py                       # Typer + Rich CLI entrypoint (`crash-categoriser`)
│   └── web/
│       ├── app.py                   # FastAPI REST API + static dashboard server
│       └── static/index.html        # Interactive single-page triage dashboard
├── scripts/run_benchmark.py         # 3-way ablation study & 4-week verification script
├── tests/
│   ├── test_parser.py               # Hygiene, fuzz/encoding safety & validate-before-dedup tests
│   ├── test_grouper.py              # Ablation bar, synthetic unseen-app refactors & zero-hardcoding guard
│   ├── test_lifecycle_db.py         # Appendix lifecycle, restart persistence, prioritisation & 4-week integration
│   └── test_api.py                  # End-to-end FastAPI upload, detail, filter & reset tests
├── DESIGN.md                        # Concise architectural rationale, tradeoffs & scale analysis
├── pyproject.toml
└── requirements.txt
```

---

## Installation

Requires **Python 3.11+**. No external database or frontend build step is needed.

### Option A — Using `uv` (Recommended)

```bash
git clone <YOUR_PUBLIC_REPO_URL>
cd inito_task
uv sync --extra dev
```

### Option B — Using `pip` & `venv`

**Windows (PowerShell):**
```powershell
git clone <YOUR_PUBLIC_REPO_URL>
cd inito_task
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .
```

**macOS / Linux:**
```bash
git clone <YOUR_PUBLIC_REPO_URL>
cd inito_task
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
```

---

## Running on the Weekly Files in Order

*(If using `uv`, prefix commands with `uv run`. If using an activated `venv`, run `crash-categoriser` directly. Pass `--db path/to/state.db` to override the default `./crash_categoriser.db`.)*

### 1. Command-Line Interface (CLI)

```bash
# Clear any previous state before starting
uv run crash-categoriser reset

# Process the four weekly files sequentially
uv run crash-categoriser ingest crash-report-categoriser/data/reports-week1.txt --top 15
uv run crash-categoriser ingest crash-report-categoriser/data/reports-week2.txt --top 15
uv run crash-categoriser ingest crash-report-categoriser/data/reports-week3.txt --top 15
uv run crash-categoriser ingest crash-report-categoriser/data/reports-week4.txt --top 15
```

After each file, the CLI displays:
* **File Processing Summary:** reports added to issues, duplicates skipped, and invalid reports rejected.
* **Prioritised Issue List:** stable Issue ID, current status (`new` / `ongoing` / `back` / `quiet`), importance score, latest-week and cumulative user/report counts, fatal %, affected releases, and issue title.

**Inspecting issues, viewing all reports, and resetting for another app:**

```bash
# View all tracked issues (optionally filter by status: new | ongoing | back | quiet)
uv run crash-categoriser issues
uv run crash-categoriser issues --status back

# Inspect one issue's cumulative stats, first/last timestamps, example stack trace, and reports
uv run crash-categoriser show ISS-0005 --reports-limit 25
uv run crash-categoriser show ISS-0005 --all-reports

# View processing history across weekly files
uv run crash-categoriser batches

# Wipe all state cleanly before running on another app's dataset
uv run crash-categoriser reset
```

### 2. Interactive Web Dashboard & REST API

```bash
uv run crash-categoriser reset
uv run crash-categoriser serve --host 127.0.0.1 --port 8000
```

Open **http://127.0.0.1:8000** in a browser:
1. Upload `reports-week1.txt` through `reports-week4.txt` in order using **Ingest Weekly File**.
2. Review the live file summary cards, processed-batch pills, status filter tabs (`new`, `ongoing`, `back`, `quiet`), and ranked issue table.
3. Click any issue row to view cumulative metrics, first/last timestamps, affected releases, learned cross-release aliases, example stack trace, and click **Load All Reports** to inspect every linked report.
4. Click **Reset All State** to clear the SQLite database for a fresh dataset.

| Endpoint | Method | Purpose |
| --- | --- | --- |
| `/` | `GET` | Serves the single-page triage dashboard. |
| `/api/ingest` | `POST` | Multipart `.txt` upload; returns batch summary and updated ranked issues. |
| `/api/issues` | `GET` | Returns ranked issues (supports `?status=new\|ongoing\|back\|quiet`) and batch history. |
| `/api/issues/{issue_id}` | `GET` | Returns issue metadata, learned aliases, and reports (`?limit=100&offset=0` or `?all_reports=true`). |
| `/api/batches` | `GET` | Lists all processed files and ingestion counts. |
| `/api/reset` | `POST` | Resets all SQLite tables and sequences to an empty state. |

---

## Testing & Verified Benchmark Results

```bash
# Run all 16 automated tests (parser hygiene, zero-hardcoding, unseen-app refactors, lifecycle, API)
uv run pytest -v

# Run the 3-way clustering ablation & 4-week sequential refactor check
uv run python scripts/run_benchmark.py
```

### Clustering Ablation on `labelled-sample.txt` (500 reports, 37 issues)

| Method | Clusters | B-Cubed Prec | B-Cubed Rec | B-Cubed F1 | V-Measure | ARI | Over | Under |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline: Exact Raw Trace | 345 / 37 | 1.0000 | 0.1886 | 0.3173 | 0.7430 | 0.2703 | 0 | 36 |
| Tier-1 Only: Normalized Fingerprint | 44 / 37 | 1.0000 | 0.8957 | 0.9450 | 0.9731 | 0.9216 | 0 | 4 |
| **Full Two-Tier Online Grouper** | **37 / 37** | **1.0000** | **1.0000** | **1.0000** | **1.0000** | **1.0000** | **0** | **0** |

### 4-Week Sequential Verification (`reports-week1.txt` → `reports-week4.txt`)
* **Totals:** 24,410 valid reports grouped into 40 immutable issues, 253 duplicates dropped, 76 invalid blocks rejected (19 per week) with zero crashes.
* **Cross-release identity preserved (`4.3.0`):** `FeedAdapter.bindAuthor` (helper extraction), `DraftRepository.persistDraft` (class + method rename + lambda renumber), and `SyncWorker.mergeRemote` (`NullPointerException` → `IllegalArgumentException`) all bridge onto their original Week 1 Issue IDs via learned SQLite aliases.
* **Prioritisation & lifecycle verified:** High-volume 2-user widget loop (`MoodWidgetRenderer`, 3,014 reports) is demoted to #35 behind broad-impact crashes (`FeedAdapter`, 930 weekly users; `ImageLoader`, 608 weekly users), while `ThemeManager.apply` transitions cleanly across `new` → `quiet` → `back` → `ongoing`.

---

## Environment, AI Disclosure & Assumptions

* **Operating System Used:** Windows 11 (PowerShell) with Python 3.11+ and `uv`.
* **How AI Tools Were Used:** AI coding assistants (Gemini / IDE assistance) were used to analyze failure modes in the sample reports, scaffold CLI/FastAPI/HTML boilerplate and pytest fixtures, and review edge-case logic (validate-before-dedup, recursion collapse, and SQLite transaction safety). Every grouping rule, prioritisation weight, benchmark metric, and test assertion was verified directly against `labelled-sample.txt`, Weeks 1–4, and a synthetic unseen-app fixture.
* **Assumptions:**
  1. **Validation before deduplication:** Malformed blocks are always counted as `invalid` and never pollute the set of seen valid report IDs.
  2. **Valid stack trace body:** A valid report body must be non-empty and contain at least one recognizable stack frame line (JVM `at ...`, Python `File "...", line N`, or native `#0 0x...`) so error HTML pages (e.g., `502 Bad Gateway`) are rejected as invalid.
  3. **Out-of-order event timestamps:** `first_seen` and `last_seen` are computed as cumulative `min(time)` and `max(time)` across valid ISO-8601 report timestamps rather than arrival order.
  4. **Anonymous reports:** Reports without a `user` field are valid and increment report counts only (`COUNT(DISTINCT user_id)` ignores `NULL`).
  5. **App-agnostic frame classification:** Standard runtime/OS/library prefixes are treated as framework code; dominant remaining package prefixes (≥ 5% of non-system frames) are dynamically treated as in-app code.
  6. **Chronological weekly imports:** Each `ingest` / `/api/ingest` call represents one weekly batch in sequence for assigning `new`, `ongoing`, `back`, and `quiet` statuses.

For deeper architectural reasoning, rejected alternatives, and 1,000× scale analysis, see [`DESIGN.md`](./DESIGN.md).