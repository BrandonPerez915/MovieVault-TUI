"""
Admin TMDB Catalog Ingestion tab mixin (`tui/features/admin/catalog/seed_tab.py`).
"""

from typing import List

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Input, Label, ProgressBar, RichLog, Select, Static, Switch, TabPane
from textual.worker import get_current_worker

from databases.mongodb import MongoConnection
from services.movies.CatalogService import CatalogService, PopulateReport
from services.movies.TMDBService import TMDBService
from tui.shared.widgets.loading_spinner import LoadingSpinner
from tui.shared.widgets.toast import show_error_toast


SEED_ACTIONS = [
    ("Populate database from N popular movies", "popular"),
    ("Populate database by title keywords", "query"),
    ("Populate database by genre & country", "genre_country"),
    ("Populate database by actor / director filmography", "person"),
]

_SEED_ACTION_SUBTITLES = {
    "popular": "Download N popular movies, directors, and cast from TMDB without duplicates.",
    "query": "Search TMDB by title keywords (e.g. Minions) and ingest matching films.",
    "genre_country": "Discover and ingest TMDB films filtered by genre and country.",
    "person": "Ingest top movies from an actor or director's TMDB filmography.",
}


class AdminSeedMixin(Screen):
    """Tab 4: Recursive non-duplicate catalog ingestion from TMDB."""

    def _compose_seed_tab(self) -> ComposeResult:
        with TabPane("TMDB Catalog", id="tab-seed"):
            with VerticalScroll(id="seed-container"):
                with Horizontal(id="seed-action-bar"):
                    yield Label("Action:", id="seed-action-label")
                    yield Select(
                        SEED_ACTIONS,
                        value="popular",
                        allow_blank=False,
                        id="seed-action-select",
                    )

                with Vertical(id="seed-split-body"):
                    with Vertical(id="seed-params-box"):
                        yield Static("[bold #58a6ff]TMDB INGESTION[/]", id="seed-panel-title")
                        yield Static(
                            f"[dim]{_SEED_ACTION_SUBTITLES['popular']}[/]",
                            id="seed-panel-subtitle",
                        )

                        with Vertical(id="seed-query-group", classes="seed-field-group hidden"):
                            yield Label("Title Keywords:", classes="field-label")
                            yield Input(
                                placeholder="e.g. Minions, Batman, Interstellar...",
                                id="inp-seed-query",
                            )

                        with Vertical(id="seed-genre-country-group", classes="seed-field-group hidden"):
                            yield Label("Genre:", classes="field-label")
                            yield Input(placeholder="e.g. Sci-Fi, Drama", id="inp-seed-genre")
                            yield Label("Country:", classes="field-label")
                            yield Input(placeholder="e.g. USA, Japan, Mexico", id="inp-seed-country")

                        with Vertical(id="seed-person-group", classes="seed-field-group hidden"):
                            yield Label("Actor / Director:", classes="field-label")
                            yield Input(
                                placeholder="e.g. Christopher Nolan, Leonardo DiCaprio...",
                                id="inp-seed-person",
                            )

                        with Vertical(classes="seed-field-group"):
                            yield Label("Movies (N):", classes="field-label")
                            yield Input(value="25", placeholder="e.g. 50", id="inp-seed-count")

                        with Horizontal(id="seed-enrich-row"):
                            yield Label("Enrich People", id="lbl-seed-enrich")
                            enrich_sw = Switch(value=True, id="switch-seed-full-person")
                            enrich_sw.tooltip = "Fetch /person/{id} bio, birth year, and nationality"
                            yield enrich_sw

                        with Horizontal(id="seed-actions-row"):
                            yield Button("Clear", variant="default", id="btn-seed-clear")
                            start_btn = Button("▶ Start", variant="success", id="btn-start-seed")
                            start_btn.tooltip = "Shortcut: Ctrl+E"
                            yield start_btn

                    with Vertical(id="seed-output-col"):
                        with Vertical(id="seed-output-box"):
                            yield Static(
                                "[bold #58a6ff]INGESTION LOG[/]  [dim]•[/]  [bold #0d1117 on #79c0ff] TMDB API [/]",
                                classes="panel-heading",
                            )
                            yield ProgressBar(total=100, show_eta=True, id="seed-progress-bar")
                            yield LoadingSpinner(
                                "[dim]Select an action, configure parameters, and press '▶ Start'.[/]",
                                id="seed-summary-status",
                            )
                            yield RichLog(highlight=True, markup=True, id="seed-log")

    def _sync_seed_layout(self) -> None:
        try:
            split = self.query_one("#seed-split-body", Vertical)
        except Exception:
            return
        if self.size.width >= 120:
            split.add_class("split-wide")
        else:
            split.remove_class("split-wide")

    @on(Select.Changed, "#seed-action-select")
    def _on_seed_action_changed(self, event: Select.Changed) -> None:
        if event.value is None or event.value == Select.BLANK:
            return
        action = str(event.value)
        self.query_one("#seed-panel-subtitle", Static).update(
            f"[dim]{_SEED_ACTION_SUBTITLES.get(action, '')}[/]"
        )
        self.query_one("#seed-query-group", Vertical).set_class(action != "query", "hidden")
        self.query_one("#seed-genre-country-group", Vertical).set_class(
            action != "genre_country", "hidden"
        )
        self.query_one("#seed-person-group", Vertical).set_class(action != "person", "hidden")
        count_inp = self.query_one("#inp-seed-count", Input)
        if action == "popular":
            if not count_inp.value.strip() or count_inp.value.strip() == "10":
                count_inp.value = "25"
        else:
            if not count_inp.value.strip() or count_inp.value.strip() == "25":
                count_inp.value = "10"

    @on(Button.Pressed, "#btn-seed-clear")
    def _on_seed_clear_pressed(self) -> None:
        self.query_one("#seed-log", RichLog).clear()
        self.query_one("#seed-progress-bar", ProgressBar).update(total=100, progress=0)
        status = self.query_one("#seed-summary-status", LoadingSpinner)
        status.stop_spinner(hide=False)
        status.update("[dim]Select an action, configure parameters, and press '▶ Start'.[/]")

    @on(Button.Pressed, "#btn-start-seed")
    def on_start_seed_pressed(self) -> None:
        self._start_seed_process()

    def _start_seed_process(self) -> None:
        action = str(self.query_one("#seed-action-select", Select).value or "popular")
        raw_n = self.query_one("#inp-seed-count", Input).value.strip()
        try:
            n = max(1, min(500, int(raw_n)))
        except ValueError:
            n = 25 if action == "popular" else 10

        include_person = bool(self.query_one("#switch-seed-full-person", Switch).value)
        query_text = self.query_one("#inp-seed-query", Input).value.strip()
        genre_text = self.query_one("#inp-seed-genre", Input).value.strip()
        country_text = self.query_one("#inp-seed-country", Input).value.strip()
        person_text = self.query_one("#inp-seed-person", Input).value.strip()

        if action == "query" and not query_text:
            show_error_toast(self.app, "Please enter title keywords first.")
            self.query_one("#inp-seed-query", Input).focus()
            return
        if action == "genre_country" and not (genre_text or country_text):
            show_error_toast(self.app, "Please enter a genre and/or country.")
            self.query_one("#inp-seed-genre", Input).focus()
            return
        if action == "person" and not person_text:
            show_error_toast(self.app, "Please enter an actor or director name.")
            self.query_one("#inp-seed-person", Input).focus()
            return

        pbar = self.query_one("#seed-progress-bar", ProgressBar)
        pbar.update(total=n, progress=0)

        log = self.query_one("#seed-log", RichLog)
        log.clear()
        action_desc = {
            "popular": f"{n} popular movies",
            "query": f"up to {n} movies matching '{query_text}'",
            "genre_country": f"up to {n} movies (genre='{genre_text or 'any'}', country='{country_text or 'any'}')",
            "person": f"up to {n} movies for '{person_text}'",
        }.get(action, f"{n} movies")
        log.write(f"[bold #58a6ff]▶ Starting TMDB ingestion: {action_desc}...[/]")
        self.query_one("#seed-summary-status", LoadingSpinner).start_spinner(
            f"Processing 0 / {n} movies..."
        )
        self.query_one("#btn-start-seed", Button).disabled = True
        self._seed_worker(
            action=action,
            n=n,
            include_person=include_person,
            query_text=query_text,
            genre_text=genre_text,
            country_text=country_text,
            person_text=person_text,
        )

    @work(thread=True, exclusive=True, group="admin-seed")
    def _seed_worker(
        self,
        action: str,
        n: int,
        include_person: bool,
        query_text: str = "",
        genre_text: str = "",
        country_text: str = "",
        person_text: str = "",
    ) -> None:
        worker = get_current_worker()
        try:
            mongo = MongoConnection()
            db = mongo.database if mongo.initialized else None
        except Exception:
            db = None

        def _progress_cb(curr: int, total: int, title: str, tag: str) -> None:
            if not worker.is_cancelled:
                self.app.call_from_thread(self._on_seed_step, curr, total, title, tag)

        catalog = CatalogService()
        if action == "popular":
            report = catalog.populate_popular(
                db=db,
                n=n,
                include_person_details=include_person,
                on_progress=_progress_cb,
            )
        else:
            report = self._ingest_custom_action(
                db=db,
                catalog=catalog,
                action=action,
                n=n,
                include_person=include_person,
                query_text=query_text,
                genre_text=genre_text,
                country_text=country_text,
                person_text=person_text,
                on_progress=_progress_cb,
            )

        if not worker.is_cancelled:
            self.app.call_from_thread(self._on_seed_complete, report)

    def _ingest_custom_action(
        self,
        db,
        catalog: CatalogService,
        action: str,
        n: int,
        include_person: bool,
        query_text: str,
        genre_text: str,
        country_text: str,
        person_text: str,
        on_progress,
    ) -> PopulateReport:
        report = PopulateReport(requested=n)
        tmdb = TMDBService()
        if db is None:
            report.errors += 1
            on_progress(0, max(1, n), "MongoDB is not connected.", "error")
            return report
        if not tmdb.is_configured:
            report.errors += 1
            on_progress(0, max(1, n), "TMDB_READ_ACCESS_TOKEN is not configured in .env.", "error")
            return report

        movie_ids: List[int] = []
        seen: set[int] = set()

        try:
            if action == "query":
                kw_tokens = [t.lower() for t in query_text.split() if t.strip()]
                fallback_ids: List[int] = []
                page = 1
                while len(movie_ids) < n and page <= 10:
                    results = tmdb.search_movies(query_text, page=page) or []
                    if not results:
                        break
                    for m in results:
                        mid = m.get("id")
                        if not mid or int(mid) in seen:
                            continue
                        title_hay = f"{m.get('title') or ''} {m.get('original_title') or ''}".lower()
                        if all(tok in title_hay for tok in kw_tokens):
                            seen.add(int(mid))
                            movie_ids.append(int(mid))
                            if len(movie_ids) >= n:
                                break
                        else:
                            fallback_ids.append(int(mid))
                    page += 1
                if not movie_ids and fallback_ids:
                    movie_ids = fallback_ids[:n]
            elif action == "genre_country":
                added = catalog.fallback_by_genre_country(
                    db, genre_text, country_text, "", limit=n
                )
                report.processed = added
                report.new_movies = added
                on_progress(added, max(1, added), f"Genre/Country batch ({added} added)", "new")
                return report
            elif action == "person":
                people = tmdb.search_person(person_text) or []
                if people:
                    pid = people[0].get("id")
                    credits = tmdb.person_movie_credits(int(pid)) if pid else {}
                    combined = list(credits.get("cast") or []) + list(credits.get("crew") or [])
                    combined.sort(key=lambda x: float(x.get("popularity") or 0.0), reverse=True)
                    for m in combined:
                        mid = m.get("id")
                        if mid and int(mid) not in seen:
                            seen.add(int(mid))
                            movie_ids.append(int(mid))
                            if len(movie_ids) >= n:
                                break
        except Exception as exc:
            report.errors += 1
            on_progress(0, max(1, n), f"TMDB search failed: {exc}", "error")
            return report

        total = len(movie_ids)
        if total == 0:
            on_progress(0, 1, "No matching movies found on TMDB.", "error")
            return report

        for idx, tmdb_id in enumerate(movie_ids, start=1):
            report.processed += 1
            try:
                movie_doc, was_created, new_actors, new_directors = catalog.ingest_movie(
                    db,
                    tmdb_id,
                    include_person_details=include_person,
                )
                title = str((movie_doc or {}).get("title") or f"TMDB #{tmdb_id}")
                if movie_doc is not None and was_created:
                    report.new_movies += 1
                    report.new_actors += int(new_actors or 0)
                    report.new_directors += int(new_directors or 0)
                    on_progress(idx, total, title, "new")
                elif movie_doc is not None:
                    report.skipped_existing += 1
                    on_progress(idx, total, title, "skipped")
                else:
                    report.errors += 1
                    on_progress(idx, total, f"{title} (could not be ingested)", "error")
            except Exception as exc:
                report.errors += 1
                on_progress(idx, total, f"TMDB #{tmdb_id}: {exc}", "error")

        return report

    def _on_seed_step(self, curr: int, total: int, title: str, tag: str) -> None:
        pbar = self.query_one("#seed-progress-bar", ProgressBar)
        pbar.update(total=max(1, total), progress=curr)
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
