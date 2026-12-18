"""Command-line interface (Typer + Rich) for the Crash Report Categoriser."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
import uvicorn
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .db import DEFAULT_DB_PATH
from .evaluation import run_ablation
from .models import BatchSummary, IssueSummary
from .service import CategoriserService

app = typer.Typer(
    name="crash-categoriser",
    help="Group mobile crash reports into issues, track weekly lifecycle statuses, and prioritise by user impact.",
    no_args_is_help=True,
)
console = Console()

STATUS_COLORS = {
    "new": "bold cyan",
    "ongoing": "bold yellow",
    "back": "bold magenta",
    "quiet": "dim white",
}


def _render_batch_summary(batch: BatchSummary) -> None:
    console.print(
        Panel(
            f"[bold]Batch #{batch.batch_id}:[/bold] {batch.filename}\n"
            f"[green]Added to issues:[/green] {batch.added_count}    "
            f"[yellow]Duplicates skipped:[/yellow] {batch.duplicate_count}    "
            f"[red]Invalid rejected:[/red] {batch.invalid_count}",
            title="File Processing Summary",
            expand=False,
        )
    )


def _render_issues_table(issues: list[IssueSummary], limit: Optional[int] = None) -> None:
    if not issues:
        console.print("[dim]No issues tracked yet. Run `ingest <file>` to process a weekly file.[/dim]")
        return

    shown = issues[:limit] if limit else issues
    table = Table(
        title=f"Prioritised Issues ({len(shown)} of {len(issues)} total)",
        show_lines=False,
    )
    table.add_column("#", justify="right", style="dim")
    table.add_column("Issue ID", style="bold")
    table.add_column("Status")
    table.add_column("Score", justify="right")
    table.add_column("Wk Users", justify="right")
    table.add_column("Tot Users", justify="right")
    table.add_column("Reports", justify="right")
    table.add_column("Fatal%", justify="right")
    table.add_column("Releases")
    table.add_column("Title", overflow="fold")

    for rank, iss in enumerate(shown, 1):
        style = STATUS_COLORS.get(iss.status, "white")
        table.add_row(
            str(rank),
            iss.issue_id,
            f"[{style}]{iss.status}[/{style}]",
            f"{iss.importance_score:.1f}",
            str(iss.current_week_users),
            str(iss.total_users),
            str(iss.total_reports),
            f"{int(round(iss.crashed_ratio * 100))}%",
            ", ".join(iss.releases),
            iss.title,
        )

    console.print(table)


@app.command()
def ingest(
    files: list[Path] = typer.Argument(..., exists=True, readable=True, help="One or more weekly report files in order."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="Path to SQLite state database."),
    top: int = typer.Option(25, "--top", help="Number of top-ranked issues to display after each file (0 = all)."),
) -> None:
    """Ingest weekly crash report file(s) sequentially and display updated summaries and issues."""
    svc = CategoriserService(db)
    for file_path in files:
        batch = svc.ingest_file(file_path)
        _render_batch_summary(batch)
        issues = svc.list_issues()
        _render_issues_table(issues, limit=top if top > 0 else None)


@app.command("issues")
def list_issues_cmd(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="Path to SQLite state database."),
    status: Optional[str] = typer.Option(None, "--status", help="Filter by status: new, ongoing, back, quiet."),
    top: int = typer.Option(0, "--top", help="Limit rows shown (0 = all)."),
) -> None:
    """Display the current prioritised issue list."""
    svc = CategoriserService(db)
    issues = svc.list_issues(status_filter=status)
    _render_issues_table(issues, limit=top if top > 0 else None)


@app.command()
def show(
    issue_id: str = typer.Argument(..., help="Stable Issue ID (e.g. ISS-0001)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="Path to SQLite state database."),
    reports_limit: int = typer.Option(20, "--reports-limit", help="Max reports to list (0 = show all reports)."),
    all_reports: bool = typer.Option(False, "--all-reports", help="Display every report associated with this issue."),
) -> None:
    """Show full details, example stack trace, learned aliases, and associated reports for one issue."""
    svc = CategoriserService(db)
    limit = None if (all_reports or reports_limit <= 0) else reports_limit
    detail = svc.get_issue_detail(issue_id, report_limit=limit)
    if detail is None:
        console.print(f"[red]Issue not found:[/red] {issue_id}")
        raise typer.Exit(code=1)

    iss: IssueSummary = detail["issue"]
    style = STATUS_COLORS.get(iss.status, "white")
    console.print(
        Panel(
            f"[bold]{iss.issue_id}[/bold]  [{style}]{iss.status.upper()}[/{style}]  (Score: {iss.importance_score:.2f})\n"
            f"[bold]Title:[/bold] {iss.title}\n"
            f"[bold]Cumulative:[/bold] {iss.total_reports} reports | {iss.total_users} unique users | {int(round(iss.crashed_ratio * 100))}% fatal\n"
            f"[bold]Latest File:[/bold] {iss.current_week_reports} reports | {iss.current_week_users} unique users\n"
            f"[bold]First Seen:[/bold] {iss.first_seen}    [bold]Last Seen:[/bold] {iss.last_seen}\n"
            f"[bold]Releases:[/bold] {', '.join(iss.releases)}\n"
            f"[bold]Fingerprints / Aliases:[/bold] {len(detail['aliases'])}",
            title="Issue Detail",
            expand=False,
        )
    )
    console.print(Panel(iss.example_stack_trace, title="Example Stack Trace", border_style="cyan"))

    rep_table = Table(
        title=f"Associated Reports (showing {len(detail['reports'])} of {iss.total_reports})"
    )
    rep_table.add_column("Report ID", style="bold")
    rep_table.add_column("Batch")
    rep_table.add_column("Timestamp")
    rep_table.add_column("Release")
    rep_table.add_column("User")
    rep_table.add_column("Device")
    rep_table.add_column("Crashed")

    for rep in detail["reports"]:
        rep_table.add_row(
            rep["report_id"],
            f"#{rep['batch_id']} ({rep['batch_filename']})",
            rep["timestamp"],
            rep["release"],
            rep["user_id"] or "-",
            rep["device"],
            "yes" if rep["crashed"] else "no",
        )
    console.print(rep_table)


@app.command()
def batches(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="Path to SQLite state database."),
) -> None:
    """List all processed weekly files and their ingestion summaries."""
    svc = CategoriserService(db)
    rows = svc.list_batches()
    if not rows:
        console.print("[dim]No files processed yet.[/dim]")
        return
    table = Table(title="Processed Files")
    table.add_column("Batch", justify="right")
    table.add_column("Filename", style="bold")
    table.add_column("Processed At")
    table.add_column("Added", justify="right", style="green")
    table.add_column("Duplicates", justify="right", style="yellow")
    table.add_column("Invalid", justify="right", style="red")
    for b in rows:
        table.add_row(
            str(b.batch_id),
            b.filename,
            b.processed_at,
            str(b.added_count),
            str(b.duplicate_count),
            str(b.invalid_count),
        )
    console.print(table)


@app.command()
def reset(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="Path to SQLite state database."),
) -> None:
    """Clear all persisted state and start processing files from scratch."""
    svc = CategoriserService(db)
    svc.reset()
    console.print(f"[bold green]State cleared.[/bold green] Database `{db}` is ready for fresh files.")


@app.command()
def evaluate(
    labelled_file: Path = typer.Argument(
        Path("crash-report-categoriser/data/labelled-sample.txt"),
        exists=True,
        readable=True,
        help="Path to labelled-sample.txt",
    ),
) -> None:
    """Run the 3-way clustering ablation benchmark against a labelled dataset."""
    metrics_list, diagnostics = run_ablation(labelled_file)
    table = Table(title=f"Clustering Ablation ({labelled_file.name})")
    table.add_column("Method", style="bold")
    table.add_column("Clusters", justify="right")
    table.add_column("B3-Prec", justify="right")
    table.add_column("B3-Rec", justify="right")
    table.add_column("B3-F1", justify="right")
    table.add_column("V-Meas", justify="right")
    table.add_column("ARI", justify="right")
    table.add_column("Over", justify="right")
    table.add_column("Under", justify="right")

    for m in metrics_list:
        table.add_row(
            m.name,
            f"{m.predicted_issues}/{m.true_issues}",
            f"{m.bcubed_precision:.4f}",
            f"{m.bcubed_recall:.4f}",
            f"{m.bcubed_f1:.4f}",
            f"{m.v_measure:.4f}",
            f"{m.adjusted_rand_index:.4f}",
            str(m.over_grouped_clusters),
            str(m.under_grouped_issues),
        )
    console.print(table)
    console.print("Match breakdown:", ", ".join(diagnostics["match_reasons"]))


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host."),
    port: int = typer.Option(8000, "--port", help="Bind port."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="Path to SQLite state database."),
) -> None:
    """Launch the interactive FastAPI web dashboard."""
    from .web.app import create_app

    web_app = create_app(db_path=db)
    console.print(f"[bold green]Starting web dashboard at http://{host}:{port}[/bold green]")
    uvicorn.run(web_app, host=host, port=port)


if __name__ == "__main__":
    app()