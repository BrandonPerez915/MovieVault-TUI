"""
Admin TMDB Catalog Ingestion tab mixin (`tui/screens/admin/seed.py`).
"""

from datetime import datetime

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Checkbox, Input, Label, ProgressBar, RichLog, TabPane
from textual.worker import get_current_worker

from databases.mongodb import MongoConnection
from services.movies.CatalogService import CatalogService, PopulateReport
from tui.shared.widgets.toast import show_error_toast, show_success_toast
from tui.shared.widgets.figlet_header import FigletHeader
from tui.shared.widgets.loading_spinner import LoadingSpinner


class AdminSeedMixin(Screen):
    """Tab 4: Recursive non-duplicate catalog ingestion from TMDB."""

    def _compose_seed_tab(self) -> ComposeResult:
        with TabPane("TMDB Catalog", id="tab-seed"):
            with Vertical(id="seed-container"):
                yield FigletHeader(
                    "TMDB Catalog",
                    font="slant",
                    color="#58a6ff",
                    subtitle="Recursively download popular movies, directors, and up to 10 cast members into MongoDB without duplicates.",
                    id="seed-figlet-header",
                )
                with Horizontal(id="seed-controls-row"):
                    yield Label("Movies (N):")
                    yield Input(value="25", placeholder="e.g. 50", id="inp-seed-count")
                    yield Checkbox(
                        "Enrich people (/person/{id} bio, birth year, nationality)",
                        value=True,
                        id="chk-seed-full-person",
                    )
                    yield Button("Start Ingestion", variant="success", id="btn-start-seed")

                yield ProgressBar(total=100, show_eta=True, id="seed-progress-bar")
                yield LoadingSpinner(
                    "[dim]Ready to start. You can also run `python main.py --seed N` from CLI.[/]",
                    id="seed-summary-status",
                )
                yield RichLog(highlight=True, markup=True, id="seed-log")

    @on(Button.Pressed, "#btn-start-seed")
    def on_start_seed_pressed(self) -> None:
        self._start_seed_process()

    def _start_seed_process(self) -> None:
        raw_n = self.query_one("#inp-seed-count", Input).value.strip()
        try:
            n = max(1, min(500, int(raw_n)))
        except ValueError:
            n = 25

        include_person = self.query_one("#chk-seed-full-person", Checkbox).value
        pbar = self.query_one("#seed-progress-bar", ProgressBar)
        pbar.update(total=n, progress=0)

        log = self.query_one("#seed-log", RichLog)
        log.clear()
        log.write(
            f"[bold #58a6ff]▶ Starting recursive ingestion of {n} popular movies from TMDB...[/]"
        )
        self.query_one("#seed-summary-status", LoadingSpinner).start_spinner(
            f"Processing 0 / {n} movies..."
        )
        self.query_one("#btn-start-seed", Button).disabled = True
        self._seed_worker(n, include_person)

    @work(thread=True, exclusive=True, group="admin-seed")
    def _seed_worker(self, n: int, include_person: bool) -> None:
        worker = get_current_worker()
        try:
            mongo = MongoConnection()
            db = mongo.database if mongo.initialized else None
        except Exception:
            db = None

        def _progress_cb(curr: int, total: int, title: str, tag: str) -> None:
            if not worker.is_cancelled:
                self.app.call_from_thread(self._on_seed_step, curr, total, title, tag)

        report = CatalogService().populate_popular(
            db=db,
            n=n,
            include_person_details=include_person,
            on_progress=_progress_cb,
        )
        if not worker.is_cancelled:
            self.app.call_from_thread(self._on_seed_complete, report)

    def _on_seed_step(self, curr: int, total: int, title: str, tag: str) -> None:
        pbar = self.query_one("#seed-progress-bar", ProgressBar)
        pbar.update(total=total, progress=curr)
        log = self.query_one("#seed-log", RichLog)

        if tag == "new":
            log.write(f"[bold #3fb950]✔ [{curr}/{total}] NEW:[/] {title} (+ directors/cast)")
        elif tag == "skipped":
            log.write(f"[dim]↷ [{curr}/{total}] ALREADY EXISTS:[/] {title}")
        else:
            log.write(f"[bold #f85149]✖ [{curr}/{total}] ERROR:[/] {title}")

        self.query_one("#seed-summary-status", LoadingSpinner).set_spinner_text(
            f"Processing {curr} / {total}: {title}"
        )

    def _on_seed_complete(self, report: PopulateReport) -> None:
        self.query_one("#btn-start-seed", Button).disabled = False
        status = self.query_one("#seed-summary-status", LoadingSpinner)
        status.stop_spinner(hide=False)
        summary = (
            f"[bold #3fb950]✔ POPULATION COMPLETE:[/] Processed: {report.processed}  │  "
            f"New movies: [bold]{report.new_movies}[/]  │  "
            f"Skipped (duplicates): {report.skipped_existing}  │  "
            f"New actors: [bold]{report.new_actors}[/]  │  "
            f"New directors: [bold]{report.new_directors}[/]  │  "
            f"Errors: {report.errors}"
        )
        status.update(summary)
        self.query_one("#seed-log", RichLog).write(f"\n{summary}")
        self._load_catalog_stats_worker()

