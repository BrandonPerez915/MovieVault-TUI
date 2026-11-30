"""
Home catalog tab mixin (`tui/screens/user/home/home_tab.py`).
"""

from typing import Any, Dict, List, Optional, Tuple

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Input, Static, TabPane
from textual.worker import get_current_worker

from config import MONGO_HOST, MONGO_PORT
from databases import is_mongodb_reachable
from databases.mongodb import MongoConnection
from services.user.AuthService import AuthService
from services.movies.CatalogService import CatalogService, MovieSummary
from services.user.SettingsService import SettingsService
from tui.features.user.feed.modals import HomeFiltersModal
from tui.features.user.constants import HOME_ASCII_BANNER
from tui.features.user.movies.movie_detail_screen import MovieDetailScreen
from tui.features.user.home.search_results_screen import SearchResultsScreen
from tui.shared.widgets.toast import show_error_toast, show_success_toast
from tui.shared.widgets.movie_card import MovieCard
from tui.shared.widgets.person_card import populate_carousel_bar
from tui.shared.widgets.state_message import StateMessage


class HomeCatalogMixin(Screen):
    """Tab 1: Home catalog carousels, filters modal, and quick search."""

    def _compose_home_tab(self) -> ComposeResult:
        with TabPane("Home", id="tab-home"):
            with Vertical(id="home-mongo-offline-box", classes="guest-gate-box"):
                with Vertical(classes="guest-gate-card"):
                    yield Static(
                        "[bold #f85149]MongoDB is not reachable[/]",
                        classes="guest-gate-title",
                    )
                    yield Static(
                        f"[dim]Could not connect to MongoDB at {MONGO_HOST}:{MONGO_PORT}. "
                        "Make sure the MongoDB Docker container is running and try reconnecting.[/]",
                        classes="guest-gate-subtitle",
                    )
                    with Horizontal(classes="guest-gate-actions"):
                        yield Button(
                            "Reconnect",
                            variant="primary",
                            id="btn-home-mongo-reconnect",
                        )

            with VerticalScroll(id="home-netflix-scroll", classes="detail-page-scroll"):
                with Vertical(id="home-hero-header"):
                    yield Static(HOME_ASCII_BANNER, id="home-ascii-banner")
                    with Horizontal(id="home-search-row"):
                        yield Input(
                            placeholder="Search movies by title (press Enter)...",
                            id="home-quick-search-input",
                        )
                        yield Button(
                            "🔍",
                            variant="success",
                            id="btn-home-quick-search",
                            classes="search-icon-btn",
                        )
                        yield Button(
                            "⚙️ Filters",
                            variant="primary",
                            id="btn-home-filters",
                        )

                yield StateMessage(id="home-state-msg")

                with Vertical(id="home-foryou-section"):
                    yield Static(
                        "FOR YOU — RECOMMENDED MOVIES:",
                        classes="panel-heading",
                    )
                    with Horizontal(classes="carousel-row"):
                        yield Button("<", id="btn-foryou-prev", classes="carousel-nav-btn")
                        yield Horizontal(id="home-foryou-bar", classes="chips-bar")
                        yield Button(">", id="btn-foryou-next", classes="carousel-nav-btn")

                yield Vertical(id="home-genres-container")


    def _load_popular_page(self, page: int = 1) -> None:
        self._popular_page = max(1, page)
        self.query_one("#home-mongo-offline-box", Vertical).display = False
        self.query_one("#home-netflix-scroll", VerticalScroll).display = True
        state = self.query_one("#home-state-msg", StateMessage)
        state.show_loading("Loading movies by genre from catalog...")
        self._fetch_popular_worker(self._popular_page)

    @work(thread=True, exclusive=True, group="home-popular")
    def _fetch_popular_worker(self, page: int) -> None:
        worker = get_current_worker()
        mongo_ok = is_mongodb_reachable()
        db = None
        if mongo_ok:
            try:
                mongo = MongoConnection()
                db = mongo.database if mongo.initialized else None
            except Exception:
                db = None
                mongo_ok = False
        if not mongo_ok or db is None:
            if not worker.is_cancelled:
                self.app.call_from_thread(self._render_home_mongo_offline)
            return
        sections, total = CatalogService().get_movies_by_genres(
            db,
            per_genre_limit=16,
            filters=self._home_filters,
        )
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_popular, sections, total)

    def _render_home_mongo_offline(self) -> None:
        self.query_one("#home-state-msg", StateMessage).clear_state()
        self.query_one("#home-netflix-scroll", VerticalScroll).display = False
        self.query_one("#home-mongo-offline-box", Vertical).display = True
        self.query_one("#btn-home-mongo-reconnect", Button).disabled = False

    @on(Button.Pressed, "#btn-home-mongo-reconnect")
    def _on_home_mongo_reconnect(self) -> None:
        self.query_one("#btn-home-mongo-reconnect", Button).disabled = True
        self._retry_home_mongo_worker()

    @work(thread=True, exclusive=True, group="home-mongo-retry")
    def _retry_home_mongo_worker(self) -> None:
        worker = get_current_worker()
        ok = is_mongodb_reachable(reset=True)
        if not worker.is_cancelled:
            self.app.call_from_thread(self._after_home_mongo_retry, ok)

    def _after_home_mongo_retry(self, ok: bool) -> None:
        self.query_one("#btn-home-mongo-reconnect", Button).disabled = False
        if ok:
            show_success_toast(self.app, "Connected to MongoDB!")
            self._load_popular_page(1)
            self._load_feed()
            self._load_my_lists()
            self._refresh_my_profile()
        else:
            show_error_toast(
                self.app,
                f"MongoDB is still unreachable at {MONGO_HOST}:{MONGO_PORT}.",
            )

    def _render_popular(
        self,
        sections: List[Tuple[str, List[MovieSummary]]],
        total: int,
    ) -> None:
        self.query_one("#home-mongo-offline-box", Vertical).display = False
        self.query_one("#home-netflix-scroll", VerticalScroll).display = True
        state = self.query_one("#home-state-msg", StateMessage)
        self._genre_sections = sections
        self._cards_per_row = self._calc_cards_per_row()
        self._update_foryou_row()

        container = self.query_one("#home-genres-container", Vertical)
        container.remove_children()

        foryou_sec = self.query_one("#home-foryou-section", Vertical)
        if not sections or total == 0:
            foryou_sec.display = False
            state.show_empty(
                "Your local catalog does not have saved movies yet.",
                "Search for movies by title or genre to add them to your catalog.",
            )
            return

        foryou_sec.display = True
        state.clear_state()
        for index, (genre_name, movies) in enumerate(sections):
            self._genre_offsets.setdefault(genre_name, 0)
            container.mount(
                Static(
                    f"{genre_name.upper()} ({len(movies)})",
                    classes="panel-heading",
                )
            )
            row = Horizontal(classes="carousel-row")
            container.mount(row)
            btn_prev = Button(
                "<",
                id=f"btn-genre-prev-{index}",
                name=f"prev|{index}",
                classes="carousel-nav-btn home-genre-nav",
            )
            bar = Horizontal(id=f"home-genre-bar-{index}", classes="chips-bar")
            btn_next = Button(
                ">",
                id=f"btn-genre-next-{index}",
                name=f"next|{index}",
                classes="carousel-nav-btn home-genre-nav",
            )
            row.mount(btn_prev)
            row.mount(bar)
            row.mount(btn_next)
            self._update_genre_row(index, bar=bar, btn_prev=btn_prev, btn_next=btn_next)

    def _update_foryou_row(self) -> None:
        per_row = self._cards_per_row
        bar = self.query_one("#home-foryou-bar", Horizontal)
        btn_prev = self.query_one("#btn-foryou-prev", Button)
        btn_next = self.query_one("#btn-foryou-next", Button)
        bar.remove_children()

        if not self._foryou_movies:
            btn_prev.display = False
            btn_next.display = False
            bar.mount(
                Static(
                    "[dim]No personalized recommendations yet (Dgraph recommendation queries pending implementation).[/]"
                )
            )
            return

        max_offset = max(0, len(self._foryou_movies) - per_row)
        self._foryou_offset = max(0, min(self._foryou_offset, max_offset))
        show_nav = len(self._foryou_movies) > per_row
        btn_prev.display = show_nav
        btn_next.display = show_nav
        if show_nav:
            btn_prev.disabled = self._foryou_offset <= 0
            btn_next.disabled = self._foryou_offset >= max_offset

        cards = [
            MovieCard(m)
            for m in self._foryou_movies[self._foryou_offset : self._foryou_offset + per_row]
        ]
        populate_carousel_bar(bar, cards, per_row)

    def _update_genre_row(
        self,
        idx: int,
        *,
        bar: Optional[Horizontal] = None,
        btn_prev: Optional[Button] = None,
        btn_next: Optional[Button] = None,
    ) -> None:
        if not (0 <= idx < len(self._genre_sections)):
            return
        genre_name, movies = self._genre_sections[idx]
        per_row = self._cards_per_row
        try:
            if bar is None:
                bar = self.query_one(f"#home-genre-bar-{idx}", Horizontal)
            if btn_prev is None:
                btn_prev = self.query_one(f"#btn-genre-prev-{idx}", Button)
            if btn_next is None:
                btn_next = self.query_one(f"#btn-genre-next-{idx}", Button)
        except Exception:
            return

        if not movies:
            btn_prev.display = False
            btn_next.display = False
            bar.remove_children()
            bar.mount(Static("[dim]No movies in this genre[/]"))
            return

        max_offset = max(0, len(movies) - per_row)
        cur_offset = max(0, min(self._genre_offsets.get(genre_name, 0), max_offset))
        self._genre_offsets[genre_name] = cur_offset

        show_nav = len(movies) > per_row
        btn_prev.display = show_nav
        btn_next.display = show_nav
        if show_nav:
            btn_prev.disabled = cur_offset <= 0
            btn_next.disabled = cur_offset >= max_offset

        cards = [
            MovieCard(m)
            for m in movies[cur_offset : cur_offset + per_row]
        ]
        populate_carousel_bar(bar, cards, per_row)

    @on(Button.Pressed, "#btn-foryou-prev")
    def _on_foryou_prev(self) -> None:
        if self._foryou_offset > 0:
            self._foryou_offset -= 1
            self._update_foryou_row()

    @on(Button.Pressed, "#btn-foryou-next")
    def _on_foryou_next(self) -> None:
        if self._foryou_offset + self._cards_per_row < len(self._foryou_movies):
            self._foryou_offset += 1
            self._update_foryou_row()

    @on(Button.Pressed, ".home-genre-nav")
    def _on_genre_nav_pressed(self, event: Button.Pressed) -> None:
        raw = event.button.name or ""
        parts = raw.split("|", 1)
        if len(parts) != 2:
            return
        direction, idx_str = parts
        try:
            idx = int(idx_str)
        except ValueError:
            return
        if not (0 <= idx < len(self._genre_sections)):
            return
        genre_name, movies = self._genre_sections[idx]
        cur_offset = self._genre_offsets.get(genre_name, 0)
        if direction == "prev" and cur_offset > 0:
            self._genre_offsets[genre_name] = cur_offset - 1
            self._update_genre_row(idx)
        elif direction == "next" and cur_offset + self._cards_per_row < len(movies):
            self._genre_offsets[genre_name] = cur_offset + 1
            self._update_genre_row(idx)

    @on(Button.Pressed, "#btn-home-quick-search")
    def _on_home_quick_search_btn(self) -> None:
        self._trigger_home_quick_search()

    @on(Input.Submitted, "#home-quick-search-input")
    def _on_home_quick_search_submit(self) -> None:
        self._trigger_home_quick_search()

    def _trigger_home_quick_search(self) -> None:
        query_text = self.query_one("#home-quick-search-input", Input).value.strip()
        params: Dict[str, str] = {
            "title": query_text,
            "start_decade": "1950",
            "end_decade": "2020",
            "language": "",
            "page": "1",
        }
        tmdb_only = SettingsService().home_search_tmdb_only
        breadcrumb = (
            f"🎬 Quick Search (title={query_text})"
            if query_text
            else "🎬 Quick Search (All Movies)"
        )
        if tmdb_only:
            breadcrumb = f"{breadcrumb} [TMDB]"
        self.app.push_screen(
            SearchResultsScreen(
                "mongo_req_1",
                params,
                breadcrumb=breadcrumb,
                tmdb_only=tmdb_only,
            )
        )

    @on(Button.Pressed, "#btn-home-filters")
    def _on_home_filters_pressed(self) -> None:
        def _after(filters: Optional[Dict[str, str]]) -> None:
            if filters is None:
                return
            self._home_filters = {k: v for k, v in filters.items() if v}
            self._genre_offsets.clear()
            self._load_popular_page(1)

        self.app.push_screen(HomeFiltersModal(self._home_filters), _after)

    @on(Button.Pressed, "#btn-home-refresh")
    def _on_home_refresh(self) -> None:
        self._load_popular_page(self._popular_page)

    @on(Button.Pressed, "#btn-home-seed-quick")
    def _on_home_seed_quick(self) -> None:
        state = self.query_one("#home-state-msg", StateMessage)
        state.show_loading(
            "Downloading 20 popular movies from TMDB with their directors and cast..."
        )
        self._quick_seed_worker(20)

    @work(thread=True, exclusive=True, group="home-seed")
    def _quick_seed_worker(self, count: int) -> None:
        worker = get_current_worker()
        try:
            mongo = MongoConnection()
            db = mongo.database if mongo.initialized else None
        except Exception:
            db = None
        report = CatalogService().populate_popular(
            db=db,
            n=count,
            include_person_details=True,
        )
        if not worker.is_cancelled:
            self.app.call_from_thread(self._after_quick_seed, report.new_movies, report.skipped_existing)

    def _after_quick_seed(self, new_movies: int, skipped: int) -> None:
        self._load_popular_page(1)
        state = self.query_one("#home-state-msg", StateMessage)
        state.show_success(
            f"Catalog updated: {new_movies} new movies added ({skipped} already existed)."
        )

    @on(MovieCard.Selected)
    def _on_any_card_selected(self, event: MovieCard.Selected) -> None:
        self.app.push_screen(MovieDetailScreen(event.movie_id or event.title))

