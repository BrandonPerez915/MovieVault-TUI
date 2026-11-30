"""
Dedicated Movie Search Results Screen (`SearchResultsScreen`)
(backend/tui/screens/user/search_results_screen.py).

Executes the selected query in the background (`@work(thread=True)`),
displays a paginated card grid (`MovieGrid`) with 10 movies per page,
and gracefully informs the user when the catalog was enriched with new
movies from TMDB.
"""

from typing import Dict, List

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, Static
from textual.worker import get_current_worker

from services.movies.CatalogService import MovieSummary
from services.query.QueryCatalogService import QueryResult
from services.query.QueryExecutorService import execute_query
from services.user.SettingsService import SettingsService
from services.movies.TMDBService import TMDBService
from tui.features.user.movies.movie_detail_screen import MovieDetailScreen
from tui.shared.widgets.toast import show_success_toast
from tui.shared.widgets.movie_card import MovieCard
from tui.shared.widgets.movie_grid import MovieGrid
from tui.shared.widgets.state_message import StateMessage


class SearchResultsScreen(Screen):
    """Displays paginated search results in a poster card grid."""

    BINDINGS = [
        Binding("escape", "go_back", "Back to Search", show=True, priority=True),
    ]

    def __init__(
        self,
        query_id: str,
        params: Dict[str, str],
        breadcrumb: str = "Search results",
        tmdb_only: bool = False,
    ) -> None:
        super().__init__()
        self._query_id = query_id
        self._params = dict(params)
        self._breadcrumb = breadcrumb
        self._tmdb_only = bool(tmdb_only)
        self._page = max(1, int(self._params.get("page") or "1"))

    def compose(self) -> ComposeResult:
        yield Static(
            f"[bold #58a6ff]🔍 SEARCH MOVIES[/]  ›  [bold]{self._breadcrumb}[/]",
            id="top-bar",
        )
        with Vertical(classes="detail-page-container"):
            with Horizontal(classes="detail-top-actions"):
                yield Button("◀ New Search [Esc]", variant="default", id="btn-search-back")
                yield Static("", id="search-summary-banner")

            yield StateMessage(id="search-state-msg")
            yield MovieGrid(page_size=SettingsService().page_size, id="search-results-grid")

    def on_mount(self) -> None:
        self._run_page(self._page)

    def _run_page(self, page: int) -> None:
        self._page = max(1, page)
        self._params["page"] = str(self._page)
        state = self.query_one("#search-state-msg", StateMessage)
        if self._tmdb_only:
            state.show_loading("Querying TMDB directly...")
            self._execute_tmdb_search_worker(
                self._params.get("title", ""),
                self._page,
            )
            return
        state.show_loading(
            "Querying catalog (if no local matches exist, TMDB will be searched)..."
        )
        self._execute_search_worker(self._query_id, dict(self._params))

    @work(thread=True, exclusive=True)
    def _execute_tmdb_search_worker(self, query_text: str, page: int) -> None:
        worker = get_current_worker()
        tmdb = TMDBService()
        summaries: List[MovieSummary] = []
        total_results = 0
        error_msg = ""
        try:
            if not tmdb.is_configured:
                error_msg = "TMDB token is not configured in .env."
            else:
                clean = (query_text or "").strip()
                if clean:
                    data = tmdb.get_json(
                        "/search/movie",
                        params={"query": clean, "include_adult": "false", "page": max(1, page)},
                    )
                else:
                    data = tmdb.get_json("/movie/popular", params={"page": max(1, page)})
                raw_results = data.get("results", []) or []
                total_results = int(data.get("total_results") or len(raw_results))
                page_size = SettingsService().page_size
                for m in raw_results[:page_size]:
                    rel = str(m.get("release_date") or "")
                    yr = int(rel[:4]) if len(rel) >= 4 and rel[:4].isdigit() else 0
                    vote_avg = float(m.get("vote_average") or 0.0)
                    summaries.append(
                        MovieSummary(
                            movie_id=str(m.get("id") or m.get("title") or ""),
                            title=str(m.get("title") or "Untitled"),
                            release_year=yr,
                            rating=round(vote_avg / 2.0, 2) if vote_avg > 0 else 0.0,
                            poster_url=tmdb.build_image_url(m.get("poster_path"), "w185"),
                            genres=[],
                        )
                    )
        except Exception as exc:
            error_msg = f"TMDB search error: {exc}"

        if not worker.is_cancelled:
            self.app.call_from_thread(
                self._render_tmdb_search_result,
                summaries,
                total_results,
                error_msg,
            )

    def _render_tmdb_search_result(
        self,
        summaries: List[MovieSummary],
        total_results: int,
        error_msg: str,
    ) -> None:
        state = self.query_one("#search-state-msg", StateMessage)
        banner = self.query_one("#search-summary-banner", Static)
        grid = self.query_one("#search-results-grid", MovieGrid)
        page_size = SettingsService().page_size

        grid.set_movies(
            summaries,
            page=self._page,
            total=total_results,
            page_size=page_size,
        )
        if error_msg:
            grid.display = False
            banner.update("")
            state.show_error(error_msg)
            return
        if not summaries:
            grid.display = False
            banner.update("")
            state.show_empty(
                "No matching movies found on TMDB.",
                "Try a different title or check your spelling.",
            )
            return
        grid.display = True
        state.clear_state()
        banner.update(
            f"[bold #79c0ff]TMDB Direct Search[/] — {total_results:,} total match(es)"
        )

    @work(thread=True, exclusive=True)
    def _execute_search_worker(self, query_id: str, params: Dict[str, str]) -> None:
        worker = get_current_worker()
        res = execute_query(query_id, params)
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_search_result, res)

    def _render_search_result(self, result: QueryResult) -> None:
        state = self.query_one("#search-state-msg", StateMessage)
        banner = self.query_one("#search-summary-banner", Static)
        grid = self.query_one("#search-results-grid", MovieGrid)

        summaries = [
            MovieSummary(
                movie_id=str(r.get("_movie_id") or r.get("movie_title") or ""),
                title=str(r.get("movie_title") or "Untitled"),
                release_year=int(r.get("release_year") or 0),
                rating=float(r.get("avg_rating") or r.get("rating") or 0.0),
                poster_url=str(r.get("_poster_url") or ""),
                genres=list(r.get("_genres") or []),
            )
            for r in result.rows
        ]

        grid.set_movies(
            summaries,
            page=self._page,
            total=result.total_count,
            page_size=SettingsService().page_size,
        )

        if not summaries:
            grid.display = False
            banner.update("")
            query_desc = ", ".join(
                f"{k}='{v}'" for k, v in self._params.items() if k != "page" and v
            )
            target_label = f" ({query_desc})" if query_desc else ""
            state.show_empty(
                f"We couldn't get information for your search{target_label} in local MongoDB or TMDB.",
                "Please check your input, spelling, or try broadening your filters.",
            )
            return

        grid.display = True
        state.clear_state()
        if result.data_source == "tmdb_cached":
            show_success_toast(
                self,
                "✨ Found new movies on TMDB and saved them to your catalog.",
            )

        banner.update(
            f"[bold #79c0ff]{result.total_count} movies found[/]  "
            "[dim](Press Enter or click a poster to view details)[/]"
        )
        grid.focus_first_card()

    @on(MovieGrid.PageRequested)
    def _on_page_requested(self, event: MovieGrid.PageRequested) -> None:
        self._run_page(event.page)

    @on(MovieCard.Selected)
    def _on_card_selected(self, event: MovieCard.Selected) -> None:
        self.app.push_screen(MovieDetailScreen(event.movie_id or event.title))

    @on(Button.Pressed, "#btn-search-back")
    def _on_back(self) -> None:
        self.action_go_back()

    def action_go_back(self) -> None:
        self.app.pop_screen()
