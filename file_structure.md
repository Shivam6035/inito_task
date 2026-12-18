inito_task/
├── crash-report-categoriser/
│   ├── data/
│   │   ├── labelled-sample.txt
│   │   ├── reports-week1.txt
│   │   ├── reports-week2.txt
│   │   ├── reports-week3.txt
│   │   └── reports-week4.txt
│   └── Crash Report Categoriser.pdf
├── src/
│   └── inito_task/
│       ├── __init__.py
│       ├── models.py            # Dataclasses: ParsedReport, NormalizedTrace, IssueSummary, BatchSummary
│       ├── parser.py            # Streaming parser & validator (validate BEFORE deduplicating)
│       ├── normalizer.py        # Dynamic app-package detection, Caused-by unwrapping, recursion collapse, token scrubbing
│       ├── grouper.py           # Tier-1 exact/alias lookup + Tier-2 drift & refactor similarity matcher
│       ├── prioritizer.py       # Active-impact importance scorer (current-week unique users * severity * recency)
│       ├── db.py                # SQLite schema initialization, WAL connection manager, CRUD, & reset
│       ├── service.py           # Ingestion orchestration, lifecycle state machine (new/ongoing/back/quiet)
│       ├── evaluation.py        # Pure-Python B-Cubed, V-Measure, ARI & ablation benchmark on labelled-sample.txt
│       ├── cli.py               # Typer + Rich CLI entrypoint
│       └── web/
│           ├── __init__.py
│           ├── app.py           # FastAPI app serving REST endpoints + dashboard
│           └── static/
│               └── index.html   # Single-page interactive triage dashboard
├── scripts/
│   └── run_benchmark.py         # Runs ablation study & full 4-week verification report
├── tests/
│   ├── test_parser.py           # Truncated blocks, empty IDs, HTML bodies, invalid-before-valid ID collisions
│   ├── test_grouper.py          # Over-grouping guards, helper extraction, class/method renames, NPE->IAE refactor
│   ├── test_lifecycle_db.py     # Immutable IDs, new->ongoing->quiet->back transitions, restart persistence, reset
│   └── test_api.py              # FastAPI endpoint & upload workflow tests
├── .gitignore
├── .python-version
├── DESIGN.md                    # <= 2 pages answering the 4 required design questions with benchmark evidence
├── pyproject.toml
├── README.md                    # Setup, run instructions, OS, AI usage disclosure, assumptions
└── requirements.txt