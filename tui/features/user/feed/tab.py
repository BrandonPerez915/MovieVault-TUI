"""
Community Feed tab mixin (`tui/screens/user/home/feed_tab.py`).
"""

from typing import Any, Dict, List, Optional, Tuple

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Input, Static, TabPane
from textual.worker import get_current_worker

from services.user.AuthService import AuthService
from services.user.ProfileService import ProfileService
from tui.features.user.feed.modals import FeedFiltersModal
from tui.features.user.movies.movie_detail_screen import MovieDetailScreen
from tui.features.user.profile.profile_screen import ProfileScreen
from tui.features.user.feed.feed_item import FeedItemCard
from tui.shared.widgets.figlet_header import FigletHeader, render_figlet_markup
from tui.shared.widgets.person_card import populate_carousel_bar
from tui.shared.widgets.state_message import StateMessage


class HomeFeedMixin(Screen):
    """Tab 2: Friends & community activity carousels and feed filters."""

    def _compose_feed_tab(self) -> ComposeResult:
        with TabPane("Feed", id="tab-feed"):
            with VerticalScroll(id="feed-list-scroll", classes="detail-page-scroll"):
                with Vertical(id="feed-hero-header"):
                    yield Static(
                        render_figlet_markup(
                            "Feed",
                            font="slant",
                            color="#58a6ff",
                            subtitle="Recent reviews, views, likes, and ratings from friends and the community.",
                        ),
                        id="feed-ascii-banner",
                    )
                    with Horizontal(id="feed-search-row"):
                        yield Input(
                            placeholder="Search activity by @username or movie title (press Enter)...",
                            id="feed-search-input",
                        )
                        yield Button(
                            "🔍",
                            variant="success",
                            id="btn-feed-quick-search",
                            classes="search-icon-btn",
                        )
                        yield Button(
                            "⚙️ Filters",
                            variant="primary",
                            id="btn-feed-filters",
                        )

                yield StateMessage(id="feed-state-msg")

                for sec_key, sec_title in (
                    ("reviewed", "REVIEWS"),
                    ("viewed", "VIEWS"),
                    ("liked", "LIKES"),
                    ("rated", "RATES"),
                ):
                    with Vertical(id=f"feed-sec-{sec_key}", classes="feed-section-block"):
                        yield Static(
                            sec_title,
                            id=f"feed-heading-{sec_key}",
                            classes="panel-heading feed-section-heading",
                        )
                        with Horizontal(classes="carousel-row feed-carousel-row"):
                            yield Button(
                                "<",
                                id=f"btn-feed-prev-{sec_key}",
                                name=sec_key,
                                classes="carousel-nav-btn feed-carousel-nav-btn btn-feed-sec-prev",
                            )
                            yield Horizontal(
                                id=f"feed-bar-{sec_key}",
                                classes="chips-bar feed-chips-bar",
                            )
                            yield Button(
                                ">",
                                id=f"btn-feed-next-{sec_key}",
                                name=sec_key,
                                classes="carousel-nav-btn feed-carousel-nav-btn btn-feed-sec-next",
                            )


    def _calc_feed_cards_per_row(self) -> int:
        try:
            term_width = self.size.width or self.app.size.width
        except Exception:
            term_width = 0
        if not term_width or term_width <= 0:
            return 2
        usable = max(44, term_width - 20)
        return max(1, usable // 45)

    def _load_feed(self) -> None:
        session = AuthService().current_session
        state = self.query_one("#feed-state-msg", StateMessage)
        viewer = session.username if session is not None else ""
        for sec_key in ("reviewed", "viewed", "liked", "rated"):
            self._feed_offsets[sec_key] = 0
            self._feed_loading_more[sec_key] = False
        state.show_loading("Loading activity feed...")
        self._fetch_feed_all_worker(
            viewer,
            self._feed_search_query,
            self._feed_scope,
            self._feed_movie_filter,
            self._feed_start_date,
            self._feed_end_date,
        )

    @work(thread=True, exclusive=True, group="home-feed")
    def _fetch_feed_all_worker(
        self,
        username: str,
        search_query: str,
        scope: str,
        movie_title: str,
        start_date: str,
        end_date: str,
    ) -> None:
        worker = get_current_worker()
        svc = ProfileService()
        results: Dict[str, Tuple[List[Dict[str, Any]], bool]] = {}
        for sec_key in ("reviewed", "viewed", "liked", "rated"):
            if worker.is_cancelled:
                return
            results[sec_key] = svc.get_feed_section_page(
                username,
                sec_key,
                skip=0,
                limit=self._feed_batch_size,
                search_query=search_query,
                scope=scope,
                movie_title=movie_title,
                start_date=start_date,
                end_date=end_date,
            )
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_feed_all, results)

    def _render_feed_all(
        self,
        results: Dict[str, Tuple[List[Dict[str, Any]], bool]],
    ) -> None:
        state = self.query_one("#feed-state-msg", StateMessage)
        total_loaded = 0
        for sec_key in ("reviewed", "viewed", "liked", "rated"):
            items, has_more = results.get(sec_key, ([], False))
            self._feed_sections[sec_key] = list(items)
            self._feed_has_more[sec_key] = bool(has_more)
            self._feed_offsets[sec_key] = 0
            self._feed_loading_more[sec_key] = False
            total_loaded += len(items)
            self._render_feed_section(sec_key)

        if total_loaded == 0:
            state.show_empty(
                "No matching activity found.",
                "Try clearing your filter or switching the scope selector.",
            )
        else:
            state.clear_state()

    def _render_feed_section(self, sec_key: str) -> None:
        titles_map = {
            "reviewed": ("[bold #3fb950]REVIEWS[/]", "No reviews found."),
            "viewed": ("[bold #58a6ff]VIEWS[/]", "No watched movies found."),
            "liked": ("[bold #f85149]LIKES[/]", "No liked movies found."),
            "rated": ("[bold #f0883e]RATES[/]", "No ratings found."),
        }
        title_markup, empty_msg = titles_map[sec_key]
        items = self._feed_sections.get(sec_key) or []
        has_more = self._feed_has_more.get(sec_key, False)
        offset = self._feed_offsets.get(sec_key, 0)
        per_row = self._calc_feed_cards_per_row()

        count_suffix = f"{len(items)}+" if has_more else str(len(items))
        self.query_one(f"#feed-heading-{sec_key}", Static).update(
            f"{title_markup}  [dim]({count_suffix})[/]"
        )

        sec_box = self.query_one(f"#feed-sec-{sec_key}", Vertical)
        bar = self.query_one(f"#feed-bar-{sec_key}", Horizontal)
        prev_btn = self.query_one(f"#btn-feed-prev-{sec_key}", Button)
        next_btn = self.query_one(f"#btn-feed-next-{sec_key}", Button)

        if not items:
            bar.remove_children()
            prev_btn.display = False
            next_btn.display = False
            sec_box.display = False
            return

        sec_box.display = True

        max_offset = max(0, len(items) - per_row)
        offset = max(0, min(offset, max_offset))
        self._feed_offsets[sec_key] = offset

        needs_nav = len(items) > per_row or has_more
        prev_btn.display = needs_nav
        next_btn.display = needs_nav
        prev_btn.disabled = offset <= 0
        next_btn.disabled = (
            self._feed_loading_more.get(sec_key, False)
            or (offset + per_row >= len(items) and not has_more)
        )

        visible = items[offset : offset + per_row]
        cards = [
            FeedItemCard(
                username=str(ev.get("username") or ""),
                action=str(ev.get("action") or sec_key),
                description=str(ev.get("description") or ""),
                movie_title=str(ev.get("movie_title") or ""),
                avatar_url=str(ev.get("avatar_url") or ""),
                movie_poster_url=str(ev.get("poster_url") or ""),
                rating=float(ev.get("rating") or 0.0),
                detail=str(ev.get("detail") or ""),
                created_at=str(ev.get("created_at") or ""),
                time_ago=str(ev.get("time_ago") or ""),
            )
            for ev in visible
        ]
        populate_carousel_bar(
            bar,
            cards,
            per_row,
            empty_slot_class="carousel-feed-empty-slot",
        )

    @work(thread=True, exclusive=False)
    def _fetch_feed_more_worker(self, sec_key: str, skip: int) -> None:
        worker = get_current_worker()
        session = AuthService().current_session
        viewer = session.username if session is not None else ""
        more_items, has_more = ProfileService().get_feed_section_page(
            viewer,
            sec_key,
            skip=skip,
            limit=self._feed_batch_size,
            search_query=self._feed_search_query,
            scope=self._feed_scope,
            movie_title=self._feed_movie_filter,
            start_date=self._feed_start_date,
            end_date=self._feed_end_date,
        )
        if not worker.is_cancelled:
            self.app.call_from_thread(
                self._on_feed_more_loaded, sec_key, more_items, has_more
            )

    def _on_feed_more_loaded(
        self,
        sec_key: str,
        more_items: List[Dict[str, Any]],
        has_more: bool,
    ) -> None:
        self._feed_loading_more[sec_key] = False
        self._feed_has_more[sec_key] = bool(has_more)
        if more_items:
            self._feed_sections[sec_key].extend(more_items)
            self._feed_offsets[sec_key] += 1
        self._render_feed_section(sec_key)

    @on(Button.Pressed, ".btn-feed-sec-prev")
    def _on_feed_sec_prev(self, event: Button.Pressed) -> None:
        sec_key = event.button.name or ""
        if sec_key in self._feed_offsets and self._feed_offsets[sec_key] > 0:
            self._feed_offsets[sec_key] -= 1
            self._render_feed_section(sec_key)

    @on(Button.Pressed, ".btn-feed-sec-next")
    def _on_feed_sec_next(self, event: Button.Pressed) -> None:
        sec_key = event.button.name or ""
        if sec_key not in self._feed_sections:
            return
        per_row = self._calc_feed_cards_per_row()
        items = self._feed_sections[sec_key]
        offset = self._feed_offsets[sec_key]
        if offset + per_row < len(items):
            self._feed_offsets[sec_key] += 1
            self._render_feed_section(sec_key)
        elif self._feed_has_more.get(sec_key) and not self._feed_loading_more.get(sec_key):
            self._feed_loading_more[sec_key] = True
            self.query_one(f"#btn-feed-next-{sec_key}", Button).disabled = True
            self._fetch_feed_more_worker(sec_key, skip=len(items))

    @on(Button.Pressed, "#btn-feed-quick-search")
    @on(Input.Submitted, "#feed-search-input")
    def _on_feed_search_submit(self) -> None:
        self._feed_search_query = self.query_one("#feed-search-input", Input).value.strip()
        self._load_feed()

    @on(Button.Pressed, "#btn-feed-filters")
    def _on_feed_filters_pressed(self) -> None:
        def _after(filters: Optional[Dict[str, str]]) -> None:
            if filters is None:
                return
            self._feed_scope = filters.get("scope", "all")
            self._feed_movie_filter = filters.get("movie_title", "")
            self._feed_start_date = filters.get("start_date", "")
            self._feed_end_date = filters.get("end_date", "")
            self._feed_search_query = self.query_one("#feed-search-input", Input).value.strip()
            self._load_feed()

        self.app.push_screen(
            FeedFiltersModal(
                scope=self._feed_scope,
                movie_title=self._feed_movie_filter,
                start_date=self._feed_start_date,
                end_date=self._feed_end_date,
            ),
            _after,
        )

    @on(FeedItemCard.UserSelected)
    def _on_feed_user_selected(self, event: FeedItemCard.UserSelected) -> None:
        if event.username:
            from tui.features.user.profile.profile_screen import ProfileScreen

            self.app.push_screen(ProfileScreen(event.username))

    @on(FeedItemCard.MovieSelected)
    def _on_feed_movie_selected(self, event: FeedItemCard.MovieSelected) -> None:
        if event.movie_title:
            self.app.push_screen(MovieDetailScreen(event.movie_title))

