"""
User View Main Screen (`HomeScreen`)
(backend/tui/screens/user/home_screen.py).

Designed in the style of a modern Letterboxd frontend:
- Clean tabbed navigation without cluttering the screen:
  1. 🍿 Home (Paginated grid of popular movies with posters)
  2. 🔍 Search (Accessible vertical form per mode -> opens dedicated results page)
  3. 📖 My Diary (Watch history, reviews, likes, lists, and followed accounts)
  4. ✨ For You (Movie and friend affinity recommendations)
  5. 📋 My Lists (Manage personal movie lists)
  6. 📊 My Profile (Instagram-style profile, reviews, watched movies, lists & Wrapped)
- No technical database jargon, raw queries, or latencies.
"""

import math
import re
from typing import Any, Dict, List, Optional, Tuple

from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Resize
from textual.screen import Screen
from textual.timer import Timer
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Input,
    Label,
    ListItem,
    ListView,
    Select,
    Static,
    TabbedContent,
    TabPane,
)
from textual.worker import get_current_worker

from databases.mongodb import MongoConnection
from services.ActionService import ActionService
from services.AuthService import AuthService, UserSession
from services.CatalogService import CatalogService, MovieSummary
from services.PosterService import PosterService
from services.ProfileService import ProfileService, UserListSummary
from services.SettingsService import SettingsService
from services.QueryService import (
    QueryResult,
    execute_query,
    format_cell_value,
    get_column_label,
    get_query_by_id,
)
from tui.modals import (
    AddMovieToListModal,
    ConfirmModal,
    CreateListModal,
    FeedFiltersModal,
    HomeFiltersModal,
    ManageListModal,
    ReviewMovieModal,
    SocialActionModal,
    UserMenuModal,
    UserSwitchModal,
)
from tui.modals.feed import _truncate_movie_title, _truncate_person_name
from tui.screens.help import HelpScreen
from tui.screens.settings import SettingsScreen
from tui.screens.user.movie_detail import MovieDetailScreen
from tui.screens.user.person import PersonScreen
from tui.screens.user.query_results import QueryResultsScreen
from tui.screens.user.reviews import ReviewsScreen
from tui.screens.user.search_results import SearchResultsScreen
from tui.toast import show_success_toast
from tui.widgets.feed_item import FeedItemCard
from tui.widgets.figlet_header import FigletHeader, render_figlet_markup
from tui.widgets.movie_card import MovieCard
from tui.widgets.movie_grid import MovieGrid
from tui.widgets.person_card import populate_carousel_bar
from tui.widgets.poster import PosterImage
from tui.widgets.profile_view import ProfileView
from tui.widgets.state_message import StateMessage

SEARCH_MODES = [
    ("Movies by title, decade, and language", "mongo_req_1"),
    ("Movies by genre, country, and director", "mongo_req_2"),
    ("Movies by rating, director, and decade", "mongo_req_3"),
    ("Movies by keywords in synopsis", "mongo_req_4"),
    ("Movies by actor and/or director", "mongo_req_6"),
    ("Actor impact analysis and filmography", "mongo_req_7"),
]

DIARY_MODES = [
    ("Recently watched movies", "cassandra_req_1"),
    ("Watched movies filtered by genre", "cassandra_req_2"),
    ("My published reviews", "cassandra_req_3"),
    ("My reviews by rating range", "cassandra_req_4"),
    ("Review history for a movie", "cassandra_req_5"),
    ("Liked reviews", "cassandra_req_6"),
    ("My movie list activity", "cassandra_req_7"),
    ("Followed accounts", "cassandra_req_8"),
]

REC_MODES = [
    ("Users who liked my favorite review", "dgraph_req_1"),
    ("Movies watched by friends in last 7 days", "dgraph_req_2"),
    ("Same-genre movies not in my list", "dgraph_req_3"),
    ("Movies liked by friends (same director)", "dgraph_req_4"),
    ("Movies with actors from films I liked", "dgraph_req_5"),
    ("Potential friends with shared tastes (≥5 in common)", "dgraph_req_6"),
    ("Unwatched movies in my list liked by friends", "dgraph_req_7"),
    ("Movies by recent Actor + Director combo", "dgraph_req_8"),
]

SOCIAL_MODES = [
    ("Search users by username", "social_users"),
    ("Search community reviews (user, movie, keywords)", "social_reviews"),
    ("Recent user & community activity", "social_recent_activity"),
]

SOCIAL_FIELDS: Dict[str, List[Tuple[str, str, str]]] = {
    "social_users": [
        ("username", "Username (optional, leave empty to list all):", "e.g. alex, sofia..."),
    ],
    "social_reviews": [
        ("username", "Author username (optional):", "e.g. sofia_noir"),
        ("movie_title", "Movie title (optional):", "e.g. Inception"),
        ("keywords", "Review keywords (optional):", "e.g. cinematography"),
    ],
    "social_recent_activity": [
        ("username", "Username (optional, leave empty for community feed):", "e.g. marco_scifi"),
    ],
}

_EXPLORE_DEBOUNCE_FIELDS: Dict[str, str] = {
    "title": "movie",
    "movie_title": "movie",
    "favorite_movie_title": "movie",
    "selected_movie_title": "movie",
    "director": "director",
    "director_name": "director",
    "actor": "actor",
    "actor_name": "actor",
    "username": "user",
    "list_name": "list",
}

HOME_ASCII_BANNER = render_figlet_markup(
    "MovieVault",
    font="slant",
    color="#58a6ff",
    subtitle="Your Personal Film Catalog, Reviews & Discovery Vault",
)


def _format_user_menu_label(session: Optional[UserSession]) -> str:
    return f"@{session.username} ▾" if session else "Explorer ▾"


class HomeScreen(Screen):
    """Accessible Letterboxd-style main screen for end users."""

    BINDINGS = [
        Binding("f1", "open_help", "Help", show=True, priority=True),
        Binding("f2", "open_settings", "Settings", show=True, priority=True),
        Binding("slash", "focus_search", "Search", show=True),
        Binding("1", "goto_tab('tab-home')", "Home", show=False),
        Binding("2", "goto_tab('tab-feed')", "Feed", show=False),
        Binding("3", "goto_tab('tab-lists')", "Lists", show=False),
        Binding("4", "goto_tab('tab-explore')", "Explore", show=False),
        Binding("5", "goto_tab('tab-profile')", "Profile", show=False),
        Binding("ctrl+n", "open_review_modal", "Review", show=True, priority=True),
        Binding("ctrl+b", "open_list_modal", "My Lists", show=True, priority=True),
        Binding("ctrl+u", "switch_user", "Switch User", show=True, priority=True),
        Binding("ctrl+l", "logout", "Log Out", show=True, priority=True),
        Binding("ctrl+q", "app.quit", "Quit", show=True, priority=True),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._popular_page = 1
        self._foryou_movies: List[MovieSummary] = []
        self._foryou_offset: int = 0
        self._genre_sections: List[Tuple[str, List[MovieSummary]]] = []
        self._genre_offsets: Dict[str, int] = {}
        self._home_filters: Dict[str, str] = {}
        self._cards_per_row: int = 3
        self._user_lists: List[UserListSummary] = []
        self._selected_list_name: str = ""
        self._explore_debounce_timer: Optional[Timer] = None
        self._explore_active_input: Optional[Input] = None
        self._explore_suppress_debounce: bool = False

    def compose(self) -> ComposeResult:
        session = AuthService().current_session
        with Horizontal(id="top-bar"):
            yield Static("[bold #58a6ff]∅ MOVIEVAULT[/]", id="top-bar-brand")
            yield Static("", id="top-bar-spacer")
            yield Button(_format_user_menu_label(session), id="btn-user-menu")

        with TabbedContent(id="user-tabs"):
            # -------------------- TAB 1: HOME --------------------
            with TabPane("Home", id="tab-home"):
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

                    yield Static(
                        "FOR YOU — RECOMMENDED MOVIES:",
                        classes="panel-heading",
                    )
                    with Horizontal(classes="carousel-row"):
                        yield Button("<", id="btn-foryou-prev", classes="carousel-nav-btn")
                        yield Horizontal(id="home-foryou-bar", classes="chips-bar")
                        yield Button(">", id="btn-foryou-next", classes="carousel-nav-btn")

                    yield Vertical(id="home-genres-container")

            # -------------------- TAB 2: FEED (FRIENDS & COMMUNITY ACTIVITY) --------------------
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

            # -------------------- TAB 3: MY LISTS --------------------
            with TabPane("Lists", id="tab-lists"):
                with Vertical(classes="tab-page-container"):
                    with Vertical(id="lists-guest-box", classes="guest-gate-box"):
                        with Vertical(classes="guest-gate-card"):
                            yield Static(
                                "[bold #58a6ff]You haven't signed up yet[/]",
                                classes="guest-gate-title",
                            )
                            yield Static(
                                "[dim]Sign in or create an account to create and manage your personal movie lists.[/]",
                                classes="guest-gate-subtitle",
                            )
                            with Horizontal(classes="guest-gate-actions"):
                                yield Button(
                                    "Sign Up",
                                    variant="primary",
                                    classes="btn-guest-signup",
                                )
                                yield Button(
                                    "Back to Home",
                                    variant="default",
                                    classes="btn-guest-home",
                                )
                    yield StateMessage(id="lists-state-msg")

                    with Horizontal(id="lists-workspace"):
                        with Vertical(id="lists-sidebar"):
                            yield Static("Your Lists:", classes="panel-heading")
                            yield ListView(id="my-lists-listview")
                            yield Button("＋ New List", variant="success", id="btn-lists-create")
                        with Vertical(id="lists-detail-panel"):
                            yield FigletHeader(
                                "Select a list",
                                font="smslant",
                                color="#d2a8ff",
                                subtitle="Select a list on the left",
                                id="lists-selected-heading",
                            )
                            yield Static("", id="lists-selected-description")
                            with Horizontal(id="lists-detail-actions"):
                                yield Button("＋ Add Movie", variant="primary", id="btn-lists-add-movie")
                                yield Button("Delete List", variant="error", id="btn-lists-delete")
                            yield MovieGrid(
                                page_size=12,
                                id="my-lists-movie-grid",
                                removable=True,
                            )

            # -------------------- TAB 3: EXPLORE (MOVIES, ACTIVITY, RECOMMENDATIONS) --------------------
            with TabPane("Explore", id="tab-explore"):
                with VerticalScroll(classes="tab-page-scroll"):
                    with Vertical(id="explore-container"):
                        with Horizontal(id="explore-selector-bar"):
                            yield Label("Section:")
                            yield Select(
                                [
                                    ("Movies", "movies"),
                                    ("Activity", "activity"),
                                    ("Recommendations", "recs"),
                                    ("Social", "social"),
                                ],
                                value="movies",
                                allow_blank=False,
                                id="explore-section-select",
                            )

                        with Vertical(id="search-form-card", classes="query-form-card"):
                            yield FigletHeader(
                                "Movies",
                                font="slant",
                                color="#58a6ff",
                                subtitle="Choose how to search. If a movie is not in your local catalog, it will automatically be fetched from TMDB.",
                            )
                            yield Label("Search criteria:", classes="field-label")
                            yield Select(
                                SEARCH_MODES,
                                value="mongo_req_1",
                                allow_blank=False,
                                id="search-mode-select",
                                classes="form-mode-select",
                            )
                            yield Vertical(id="search-dynamic-fields")
                            with Horizontal(classes="form-submit-row"):
                                yield Button(
                                    "🔍 Search [Enter]",
                                    variant="success",
                                    id="btn-submit-search",
                                )

                        with Vertical(id="diary-form-card", classes="query-form-card"):
                            yield FigletHeader(
                                "Activity",
                                font="slant",
                                color="#58a6ff",
                                subtitle="Choose an activity query for your active session. Results open in a dedicated view.",
                            )
                            yield Label("Activity to query:", classes="field-label")
                            yield Select(
                                DIARY_MODES,
                                value="cassandra_req_1",
                                allow_blank=False,
                                id="diary-mode-select",
                                classes="form-mode-select",
                            )
                            yield Vertical(id="diary-dynamic-fields")
                            with Horizontal(classes="form-submit-row"):
                                yield Button(
                                    "🔍 Search [Enter]",
                                    variant="success",
                                    id="btn-run-diary",
                                )

                        with Vertical(id="rec-form-card", classes="query-form-card"):
                            yield FigletHeader(
                                "Recommendations",
                                font="smslant",
                                color="#58a6ff",
                                subtitle="Choose a recommendation criterion based on your profile and friends. Results open in a dedicated view.",
                            )
                            yield Label("Recommendation type:", classes="field-label")
                            yield Select(
                                REC_MODES,
                                value="dgraph_req_2",
                                allow_blank=False,
                                id="rec-mode-select",
                                classes="form-mode-select",
                            )
                            yield Vertical(id="rec-dynamic-fields")
                            with Horizontal(classes="form-submit-row"):
                                yield Button(
                                    "🔍 Search [Enter]",
                                    variant="success",
                                    id="btn-run-recs",
                                )

                        with Vertical(id="social-form-card", classes="query-form-card"):
                            yield FigletHeader(
                                "Social",
                                font="slant",
                                color="#d2a8ff",
                                subtitle="Discover users, search community reviews, and explore recent social activity.",
                            )
                            yield Label("Social query:", classes="field-label")
                            yield Select(
                                SOCIAL_MODES,
                                value="social_users",
                                allow_blank=False,
                                id="social-mode-select",
                                classes="form-mode-select",
                            )
                            yield Vertical(id="social-dynamic-fields")
                            with Horizontal(classes="form-submit-row"):
                                yield Button(
                                    "🔍 Search [Enter]",
                                    variant="success",
                                    id="btn-run-social",
                                )

            # -------------------- TAB 6: MY PROFILE --------------------
            with TabPane("Profile", id="tab-profile"):
                with Vertical(classes="tab-page-container"):
                    with Vertical(id="profile-guest-box", classes="guest-gate-box"):
                        with Vertical(classes="guest-gate-card"):
                            yield Static(
                                "[bold #58a6ff]You haven't signed up yet[/]",
                                classes="guest-gate-title",
                            )
                            yield Static(
                                "[dim]Sign in or create an account to view your profile, reviews, watched movies, and Wrapped.[/]",
                                classes="guest-gate-subtitle",
                            )
                            with Horizontal(classes="guest-gate-actions"):
                                yield Button(
                                    "Sign Up",
                                    variant="primary",
                                    classes="btn-guest-signup",
                                )
                                yield Button(
                                    "Back to Home",
                                    variant="default",
                                    classes="btn-guest-home",
                                )
                    yield ProfileView(
                        target_username=session.username if session else "",
                        id="my-profile-view",
                    )

        # Floating overlay suggestion list for Explore debounced inputs
        yield ListView(id="explore-suggestions-list", classes="filter-suggestions-list")

    def on_mount(self) -> None:
        self._feed_batch_size: int = 12
        self._feed_sections: Dict[str, List[Dict[str, Any]]] = {
            "reviewed": [],
            "viewed": [],
            "liked": [],
            "rated": [],
        }
        self._feed_offsets: Dict[str, int] = {
            "reviewed": 0,
            "viewed": 0,
            "liked": 0,
            "rated": 0,
        }
        self._feed_has_more: Dict[str, bool] = {
            "reviewed": False,
            "viewed": False,
            "liked": False,
            "rated": False,
        }
        self._feed_loading_more: Dict[str, bool] = {
            "reviewed": False,
            "viewed": False,
            "liked": False,
            "rated": False,
        }
        self._feed_search_query: str = ""
        self._feed_scope: str = "all"
        self._feed_movie_filter: str = ""
        self._feed_start_date: str = ""
        self._feed_end_date: str = ""
        for btn_id in ("#btn-foryou-prev", "#btn-foryou-next"):
            self.query_one(btn_id, Button).display = False
        self.query_one("#explore-suggestions-list", ListView).display = False
        for sec_key in ("reviewed", "viewed", "liked", "rated"):
            self.query_one(f"#btn-feed-prev-{sec_key}", Button).display = False
            self.query_one(f"#btn-feed-next-{sec_key}", Button).display = False

        self._refresh_header()
        self._set_explore_section("movies")
        self._rebuild_search_fields("mongo_req_1")
        self._rebuild_diary_fields("cassandra_req_1")
        self._rebuild_rec_fields("dgraph_req_2")
        self._rebuild_social_fields("social_users")
        self._load_popular_page(1)
        self._load_feed()
        self._load_my_lists()
        self._refresh_my_profile()
        default_tab = SettingsService().default_tab
        if default_tab != "tab-home":
            self.query_one("#user-tabs", TabbedContent).active = default_tab

    def on_resize(self, event: Resize) -> None:
        new_per_row = self._calc_cards_per_row()
        if new_per_row != self._cards_per_row:
            self._cards_per_row = new_per_row
            self._update_foryou_row()
            for idx in range(len(self._genre_sections)):
                self._update_genre_row(idx)
        for sec_key in ("reviewed", "viewed", "liked", "rated"):
            if self._feed_sections.get(sec_key):
                self._render_feed_section(sec_key)

    def _calc_cards_per_row(self) -> int:
        """Calculates how many MovieCards fit in a single row based on terminal width (fallback: 3)."""
        try:
            term_width = self.size.width or self.app.size.width
        except Exception:
            term_width = 0
        if not term_width or term_width <= 0:
            return 3
        usable_width = max(23, term_width - 20)
        return max(1, usable_width // 23)

    def on_screen_resume(self) -> None:
        self._refresh_header()
        self._load_feed()
        self._load_my_lists()
        self._refresh_my_profile()

    @on(TabbedContent.TabActivated, "#user-tabs")
    def _on_main_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        self._hide_explore_suggestions()
        pane_id = event.pane.id if event.pane else ""
        if pane_id == "tab-feed":
            self._load_feed()
        elif pane_id == "tab-lists":
            self._load_my_lists()
        elif pane_id == "tab-profile":
            self._refresh_my_profile()

    def _refresh_header(self) -> None:
        session = AuthService().current_session
        self.query_one("#btn-user-menu", Button).label = _format_user_menu_label(session)

    @on(Button.Pressed, "#btn-user-menu")
    def _on_user_menu_pressed(self) -> None:
        session = AuthService().current_session

        def _after(action: Optional[str]) -> None:
            if action == "profile":
                self.query_one("#user-tabs", TabbedContent).active = "tab-profile"
                self._refresh_my_profile()
            elif action == "review":
                self.action_open_review_modal()
            elif action == "lists":
                self.query_one("#user-tabs", TabbedContent).active = "tab-lists"
                self._load_my_lists()
            elif action == "settings":
                self.action_open_settings()
            elif action == "help":
                self.action_open_help()
            elif action == "switch_user":
                self.action_switch_user()
            elif action == "logout":
                self.action_logout()

        self.app.push_screen(UserMenuModal(session), _after)

    # =========================================================================
    # TAB 2: FRIENDS FEED
    # =========================================================================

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

        bar = self.query_one(f"#feed-bar-{sec_key}", Horizontal)
        prev_btn = self.query_one(f"#btn-feed-prev-{sec_key}", Button)
        next_btn = self.query_one(f"#btn-feed-next-{sec_key}", Button)

        if not items:
            bar.remove_children()
            bar.mount(Static(f"[dim]{empty_msg}[/]", classes="empty-inline-msg"))
            prev_btn.display = False
            next_btn.display = False
            return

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
            from tui.screens.user.profile import ProfileScreen

            self.app.push_screen(ProfileScreen(event.username))

    @on(FeedItemCard.MovieSelected)
    def _on_feed_movie_selected(self, event: FeedItemCard.MovieSelected) -> None:
        if event.movie_title:
            self.app.push_screen(MovieDetailScreen(event.movie_title))

    # =========================================================================
    # TAB 1: HOME / NETFLIX-STYLE GENRE & FOR YOU CAROUSELS
    # =========================================================================

    def _load_popular_page(self, page: int = 1) -> None:
        self._popular_page = max(1, page)
        state = self.query_one("#home-state-msg", StateMessage)
        state.show_loading("Loading movies by genre from catalog...")
        self._fetch_popular_worker(self._popular_page)

    @work(thread=True, exclusive=True, group="home-popular")
    def _fetch_popular_worker(self, page: int) -> None:
        worker = get_current_worker()
        try:
            mongo = MongoConnection()
            db = mongo.database if mongo.initialized else None
        except Exception:
            db = None
        sections, total = CatalogService().get_movies_by_genres(
            db,
            per_genre_limit=16,
            filters=self._home_filters,
        )
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_popular, sections, total)

    def _render_popular(
        self,
        sections: List[Tuple[str, List[MovieSummary]]],
        total: int,
    ) -> None:
        state = self.query_one("#home-state-msg", StateMessage)
        self._genre_sections = sections
        self._cards_per_row = self._calc_cards_per_row()
        self._update_foryou_row()

        container = self.query_one("#home-genres-container", Vertical)
        container.remove_children()

        if not sections or total == 0:
            state.show_empty(
                "Your local catalog does not have saved movies yet.",
                "Search for movies by title or genre to add them to your catalog.",
            )
            return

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

    # =========================================================================
    # SHARED QUERY FORM HELPERS & TAB 2/3/4 FORMS
    # =========================================================================

    def _hide_explore_suggestions(self) -> None:
        try:
            lv = self.query_one("#explore-suggestions-list", ListView)
            lv.display = False
        except Exception:
            pass

    @on(events.DescendantFocus)
    def _on_explore_descendant_focus(self, event: events.DescendantFocus) -> None:
        lv = self.query_one("#explore-suggestions-list", ListView)
        if not lv.display:
            return
        widget = event.widget
        if (
            widget is self._explore_active_input
            or widget is lv
            or lv in widget.ancestors
        ):
            return
        lv.display = False

    @on(Input.Changed, ".query-field-input")
    def _on_explore_field_changed(self, event: Input.Changed) -> None:
        if self._explore_suppress_debounce:
            return
        inp = event.input
        if self.focused is not inp:
            return
        kind = _EXPLORE_DEBOUNCE_FIELDS.get(inp.name or "")
        if not kind:
            self._hide_explore_suggestions()
            return
        if self._explore_debounce_timer is not None:
            self._explore_debounce_timer.stop()
        q = event.value.strip()
        if not q:
            lv = self.query_one("#explore-suggestions-list", ListView)
            lv.clear()
            lv.display = False
            return
        self._explore_active_input = inp
        self._explore_debounce_timer = self.set_timer(
            0.4,
            lambda: self._explore_debounce_worker(kind, q),
        )

    @work(thread=True, exclusive=True, group="explore-debounce")
    def _explore_debounce_worker(self, kind: str, query: str) -> None:
        worker = get_current_worker()
        items: List[Tuple[str, str]] = []  # (full_value, display_markup)
        try:
            mongo = MongoConnection()
            db = mongo.database if mongo.initialized else None
            if db is not None:
                if kind == "movie":
                    movies = CatalogService().search_movies_local(db, query, limit=8)
                    for m in movies:
                        yr = str(m.release_year) if m.release_year else "—"
                        rt = f"★ {m.rating:.1f}" if m.rating else "★ —"
                        short_t = _truncate_movie_title(m.title)
                        items.append(
                            (m.title, f"{short_t} [dim]({yr})[/]  [bold #f0883e]{rt}[/]")
                        )
                elif kind in ("director", "actor"):
                    col = "directors" if kind == "director" else "actors"
                    rx = {"$regex": re.escape(query), "$options": "i"}
                    for doc in db[col].find(
                        {"name": rx},
                        {"name": 1, "nationality": 1, "birth_year": 1},
                    ).limit(8):
                        n = str(doc.get("name") or "").strip()
                        if n:
                            short_n = _truncate_person_name(n)
                            nat = str(doc.get("nationality") or "").strip()
                            byear = str(doc.get("birth_year") or "").strip()
                            meta_parts = [p for p in (nat, byear) if p]
                            meta_str = f" [dim]({' · '.join(meta_parts)})[/]" if meta_parts else ""
                            items.append((n, f"{short_n}{meta_str}"))
                elif kind == "user":
                    clean_u = query.lstrip("@")
                    rx = {"$regex": re.escape(clean_u), "$options": "i"}
                    for doc in db["users"].find({"username": rx}, {"username": 1}).limit(8):
                        un = str(doc.get("username") or "").strip()
                        if un:
                            items.append((un, f"@{un}"))
                elif kind == "list":
                    session = AuthService().current_session
                    if session is not None:
                        udoc = db["users"].find_one(
                            {"username": session.username}, {"lists": 1}
                        )
                        ql = query.lower()
                        for lst in (udoc or {}).get("lists") or []:
                            lname = str(lst.get("name") or "").strip()
                            if lname and ql in lname.lower():
                                cnt = len(lst.get("movies") or [])
                                items.append((lname, f"{lname} [dim]({cnt} movies)[/]"))
        except Exception:
            pass
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_explore_suggestions, items)

    def _render_explore_suggestions(self, items: List[Tuple[str, str]]) -> None:
        lv = self.query_one("#explore-suggestions-list", ListView)
        inp = self._explore_active_input
        lv.clear()
        if not items or inp is None or self.focused is not inp:
            lv.display = False
            return
        for full_val, markup in items:
            lv.append(ListItem(Label(markup), name=full_val))
        reg = inp.region
        lv.styles.width = max(24, reg.width)
        lv.styles.offset = (reg.x, reg.y + reg.height)
        lv.display = True

    @on(ListView.Selected, "#explore-suggestions-list")
    def _on_explore_suggestion_selected(self, event: ListView.Selected) -> None:
        chosen = event.item.name or ""
        inp = self._explore_active_input
        if chosen and inp is not None:
            self._explore_suppress_debounce = True
            try:
                inp.value = chosen
            finally:
                self._explore_suppress_debounce = False
            inp.focus()
        self._hide_explore_suggestions()

    def _rebuild_query_fields(
        self,
        container_id: str,
        query_id: str,
        input_class: str,
    ) -> None:
        container = self.query_one(container_id, Vertical)
        container.remove_children()
        spec = get_query_by_id(query_id)
        if spec is None:
            return

        inline_pairs = {
            ("start_date", "end_date"),
            ("start_decade", "end_decade"),
            ("genre", "country"),
            ("actor", "director"),
            ("min_rating", "director"),
            ("min_rating", "max_rating"),
        }
        visible_params = [p for p in spec.params if p.name not in ("page", "username")]
        idx = 0
        while idx < len(visible_params):
            p = visible_params[idx]
            if (
                idx + 1 < len(visible_params)
                and (p.name, visible_params[idx + 1].name) in inline_pairs
            ):
                end_p = visible_params[idx + 1]
                row = Horizontal(classes="inline-fields-row")
                container.mount(row)
                for col_param, col_cls in (
                    (p, "inline-field-col"),
                    (end_p, "inline-field-col inline-field-col-last"),
                ):
                    col = Vertical(classes=col_cls)
                    row.mount(col)
                    col.mount(Label(f"{col_param.label}:", classes="field-label"))
                    col.mount(
                        Input(
                            value=col_param.default,
                            placeholder=col_param.placeholder,
                            name=col_param.name,
                            classes=f"query-field-input {input_class}",
                        )
                    )
                idx += 2
                continue

            container.mount(Label(f"{p.label}:", classes="field-label"))
            container.mount(
                Input(
                    value=p.default,
                    placeholder=p.placeholder,
                    name=p.name,
                    classes=f"query-field-input {input_class}",
                )
            )
            idx += 1

    def _collect_query_params(
        self,
        query_id: str,
        input_class: str,
    ) -> Dict[str, str]:
        spec = get_query_by_id(query_id)
        defaults = {p.name: p.default for p in spec.params} if spec else {}
        params: Dict[str, str] = {}
        for inp in self.query(f".{input_class}"):
            if isinstance(inp, Input) and inp.name:
                val = inp.value.strip()
                if not val and defaults.get(inp.name):
                    val = defaults[inp.name]
                params[inp.name] = val
        return params

    @staticmethod
    def _build_breadcrumb(
        modes: List[Tuple[str, str]],
        query_id: str,
        params: Dict[str, str],
        fallback: str,
    ) -> str:
        mode_label = next((label for label, qid in modes if qid == query_id), fallback)
        summary_parts = [f"{k}={v}" for k, v in params.items() if k != "page" and v]
        return f"{mode_label} ({', '.join(summary_parts)})" if summary_parts else mode_label

    # =========================================================================
    # TAB 2: EXPLORE (MOVIES, ACTIVITY, RECOMMENDATIONS)
    # =========================================================================

    @on(Select.Changed, "#explore-section-select")
    def _on_explore_section_changed(self, event: Select.Changed) -> None:
        self._set_explore_section(str(event.value))

    def _set_explore_section(self, section: str) -> None:
        self.query_one("#search-form-card", Vertical).display = section == "movies"
        self.query_one("#diary-form-card", Vertical).display = section == "activity"
        self.query_one("#rec-form-card", Vertical).display = section == "recs"
        self.query_one("#social-form-card", Vertical).display = section == "social"

    @on(Select.Changed, "#search-mode-select")
    def _on_search_mode_changed(self, event: Select.Changed) -> None:
        self._rebuild_search_fields(str(event.value))

    def _rebuild_search_fields(self, query_id: str) -> None:
        self._rebuild_query_fields("#search-dynamic-fields", query_id, "search-field-input")

    @on(Button.Pressed, "#btn-submit-search")
    def _on_submit_search_btn(self) -> None:
        self._trigger_search()

    @on(Input.Submitted, ".search-field-input")
    def _on_submit_search_input(self) -> None:
        self._trigger_search()

    def _trigger_search(self) -> None:
        query_id = str(self.query_one("#search-mode-select", Select).value)
        params = self._collect_query_params(query_id, "search-field-input")
        params["page"] = "1"

        if query_id == "mongo_req_7":
            actor_name = params.get("actor_name", "") or "Leonardo DiCaprio"
            self.app.push_screen(
                PersonScreen(actor_name, kind="actor", display_name=actor_name)
            )
            return

        if query_id == "mongo_req_5":
            m_title = params.get("movie_title", "") or "Inception"
            kw = params.get("keywords", "")
            self.app.push_screen(ReviewsScreen(m_title, initial_keywords=kw))
            return

        breadcrumb = self._build_breadcrumb(SEARCH_MODES, query_id, params, "Movie Search")
        self.app.push_screen(SearchResultsScreen(query_id, params, breadcrumb=breadcrumb))

    # =========================================================================
    # TAB 3: MY DIARY AND ACTIVITY (CASSANDRA)
    # =========================================================================

    @on(Select.Changed, "#diary-mode-select")
    def _on_diary_mode_changed(self, event: Select.Changed) -> None:
        self._rebuild_diary_fields(str(event.value))

    def _rebuild_diary_fields(self, query_id: str) -> None:
        self._rebuild_query_fields("#diary-dynamic-fields", query_id, "diary-field-input")

    @on(Button.Pressed, "#btn-run-diary")
    def _on_run_diary_btn(self) -> None:
        self._trigger_diary()

    @on(Input.Submitted, ".diary-field-input")
    def _on_submit_diary_input(self) -> None:
        self._trigger_diary()

    def _trigger_diary(self) -> None:
        query_id = str(self.query_one("#diary-mode-select", Select).value)
        params = self._collect_query_params(query_id, "diary-field-input")
        breadcrumb = self._build_breadcrumb(DIARY_MODES, query_id, params, "Activity")
        self.app.push_screen(
            QueryResultsScreen(
                query_id=query_id,
                params=params,
                section_title="📖 ACTIVITY",
                breadcrumb=breadcrumb,
                back_label="◀ Back to Activity [Esc]",
                loading_msg="Querying your activity history...",
                empty_title="No activity records found for this period.",
                empty_hint="Log watched movies or reviews, or adjust your date filters.",
            )
        )

    # =========================================================================
    # TAB 4: FOR YOU / RECOMMENDATIONS (DGRAPH)
    # =========================================================================

    @on(Select.Changed, "#rec-mode-select")
    def _on_rec_mode_changed(self, event: Select.Changed) -> None:
        self._rebuild_rec_fields(str(event.value))

    def _rebuild_rec_fields(self, query_id: str) -> None:
        self._rebuild_query_fields("#rec-dynamic-fields", query_id, "rec-field-input")

    @on(Button.Pressed, "#btn-run-recs")
    def _on_run_recs_btn(self) -> None:
        self._trigger_recs()

    @on(Input.Submitted, ".rec-field-input")
    def _on_submit_recs_input(self) -> None:
        self._trigger_recs()

    def _trigger_recs(self) -> None:
        query_id = str(self.query_one("#rec-mode-select", Select).value)
        params = self._collect_query_params(query_id, "rec-field-input")
        breadcrumb = self._build_breadcrumb(REC_MODES, query_id, params, "For You")
        self.app.push_screen(
            QueryResultsScreen(
                query_id=query_id,
                params=params,
                section_title="✨ FOR YOU",
                breadcrumb=breadcrumb,
                back_label="◀ Back to For You [Esc]",
                loading_msg="Computing personalized recommendations...",
                empty_title="No recommendations available for this criterion yet.",
                empty_hint="Rate movies, create lists, or follow other users to trigger suggestions.",
            )
        )

    # =========================================================================
    # EXPLORE: SOCIAL (USERS, REVIEWS, RECENT ACTIVITY)
    # =========================================================================

    @on(Select.Changed, "#social-mode-select")
    def _on_social_mode_changed(self, event: Select.Changed) -> None:
        self._rebuild_social_fields(str(event.value))

    def _rebuild_social_fields(self, query_id: str) -> None:
        if query_id in SOCIAL_FIELDS:
            container = self.query_one("#social-dynamic-fields", Vertical)
            container.remove_children()
            for name, label_text, placeholder in SOCIAL_FIELDS[query_id]:
                container.mount(Label(label_text, classes="field-label"))
                container.mount(
                    Input(
                        placeholder=placeholder,
                        name=name,
                        classes="query-field-input social-field-input",
                    )
                )
        else:
            self._rebuild_query_fields("#social-dynamic-fields", query_id, "social-field-input")

    @on(Button.Pressed, "#btn-run-social")
    def _on_run_social_btn(self) -> None:
        self._trigger_social()

    @on(Input.Submitted, ".social-field-input")
    def _on_submit_social_input(self) -> None:
        self._trigger_social()

    def _trigger_social(self) -> None:
        query_id = str(self.query_one("#social-mode-select", Select).value)
        if query_id in SOCIAL_FIELDS:
            params: Dict[str, str] = {}
            for inp in self.query(".social-field-input"):
                if isinstance(inp, Input) and inp.name:
                    params[inp.name] = inp.value.strip()
        else:
            params = self._collect_query_params(query_id, "social-field-input")

        breadcrumb = self._build_breadcrumb(SOCIAL_MODES, query_id, params, "Social")
        self.app.push_screen(
            QueryResultsScreen(
                query_id=query_id,
                params=params,
                section_title="👥 SOCIAL",
                breadcrumb=breadcrumb,
                back_label="◀ Back to Social [Esc]",
                loading_msg="Searching social records...",
                empty_title="No social records found.",
                empty_hint="Try another username, movie title, or keyword.",
            )
        )

    # =========================================================================
    # TAB 5: MY LISTS
    # =========================================================================

    def _load_my_lists(self) -> None:
        session = AuthService().current_session
        state = self.query_one("#lists-state-msg", StateMessage)
        guest_box = self.query_one("#lists-guest-box", Vertical)
        workspace = self.query_one("#lists-workspace", Horizontal)
        if session is None:
            self._user_lists = []
            state.clear_state()
            workspace.display = False
            guest_box.display = True
            return

        guest_box.display = False
        workspace.display = True
        state.show_loading(f"Loading lists for @{session.username}...")
        self._fetch_my_lists_worker(session.username)

    @work(thread=True, exclusive=True, group="home-lists")
    def _fetch_my_lists_worker(self, username: str) -> None:
        worker = get_current_worker()
        lists = ProfileService().get_user_lists(username)
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_my_lists, lists)

    def _render_my_lists(self, lists: List[UserListSummary]) -> None:
        self._user_lists = lists
        state = self.query_one("#lists-state-msg", StateMessage)
        lv = self.query_one("#my-lists-listview", ListView)
        lv.clear()

        if not lists:
            self._selected_list_name = ""
            state.show_empty(
                "You do not have any personal lists yet.",
                "Click '＋ New List' or press Ctrl+B to add a movie to a new list.",
            )
            self._render_selected_list_detail(None)
            return

        state.clear_state()
        for lst in lists:
            lv.append(
                ListItem(
                    Label(f"{lst.name} [dim]({lst.movies_count})[/]"),
                    name=lst.name,
                )
            )

        selected = next(
            (l for l in lists if l.name == self._selected_list_name),
            lists[0],
        )
        self._selected_list_name = selected.name
        self._render_selected_list_detail(selected)

    def _render_selected_list_detail(self, lst: Optional[UserListSummary]) -> None:
        heading = self.query_one("#lists-selected-heading", FigletHeader)
        desc_widget = self.query_one("#lists-selected-description", Static)
        grid = self.query_one("#my-lists-movie-grid", MovieGrid)

        if lst is None:
            heading.set_header("No list", subtitle="No list selected.")
            desc_widget.display = False
            desc_widget.update("")
            grid.set_movies([], page=1, total=0, page_size=12)
            return

        heading.set_header(
            lst.name,
            subtitle=f"{lst.movies_count} movies — click a poster to view details",
            single_word_max_len=10,
        )
        desc_widget.display = True
        if lst.description:
            desc_widget.update(f"[bold #58a6ff]Description:[/] {lst.description}")
        else:
            desc_widget.update("[bold #58a6ff]Description:[/] [dim italic]Not provided[/]")
        grid.set_movies(
            lst.movies,
            page=1,
            total=lst.movies_count,
            page_size=max(1, lst.movies_count),
        )

    @on(ListView.Selected, "#my-lists-listview")
    def _on_select_my_list(self, event: ListView.Selected) -> None:
        name = str(event.item.name or "")
        self._selected_list_name = name
        matched = next((l for l in self._user_lists if l.name == name), None)
        self._render_selected_list_detail(matched)

    @on(Button.Pressed, "#btn-lists-create")
    def _on_lists_create(self) -> None:
        def _after(msg: Optional[str]) -> None:
            if msg:
                show_success_toast(self, msg)
                self._load_my_lists()
                self._refresh_my_profile()

        self.app.push_screen(CreateListModal(), _after)

    @on(Button.Pressed, "#btn-lists-add-movie")
    def _on_lists_add_movie(self) -> None:
        session = AuthService().current_session
        state = self.query_one("#lists-state-msg", StateMessage)
        if session is None:
            state.show_error("Sign in to add movies to lists.")
            return
        if not self._selected_list_name:
            state.show_error("Select or create a list first.")
            return

        def _after(msg: Optional[str]) -> None:
            if msg:
                show_success_toast(self, msg)
                self._load_my_lists()
                self._refresh_my_profile()

        self.app.push_screen(AddMovieToListModal(self._selected_list_name), _after)

    @on(Button.Pressed, "#btn-lists-delete")
    def _on_lists_delete(self) -> None:
        session = AuthService().current_session
        state = self.query_one("#lists-state-msg", StateMessage)
        if session is None:
            state.show_error("Sign in to delete lists.")
            return
        if not self._selected_list_name:
            state.show_error("Select a list first.")
            return

        list_name = self._selected_list_name

        def _after_confirm(confirmed: bool) -> None:
            if not confirmed:
                return
            ok, msg = ActionService().delete_list(session, list_name)
            if ok:
                state.show_success(msg)
                show_success_toast(self, msg)
                self._selected_list_name = ""
                self._load_my_lists()
                self._refresh_my_profile()
            else:
                state.show_error(msg)

        self.app.push_screen(
            ConfirmModal(
                title="Delete List",
                message=f"Delete list '{list_name}' and all its movies?",
                confirm_label="Accept",
                confirm_variant="error",
            ),
            _after_confirm,
        )

    @on(MovieCard.RemoveRequested)
    def _on_lists_remove_movie(self, event: MovieCard.RemoveRequested) -> None:
        session = AuthService().current_session
        state = self.query_one("#lists-state-msg", StateMessage)
        if session is None:
            state.show_error("Sign in to modify lists.")
            return
        if not self._selected_list_name:
            state.show_error("Select a list first.")
            return

        list_name = self._selected_list_name
        movie_title = event.title

        def _after_confirm(confirmed: bool) -> None:
            if not confirmed:
                return
            ok, msg = ActionService().remove_movie_from_list(
                session,
                list_name,
                movie_title,
            )
            if ok:
                state.show_success(msg)
                show_success_toast(self, msg)
                self._load_my_lists()
                self._refresh_my_profile()
            else:
                state.show_error(msg)

        self.app.push_screen(
            ConfirmModal(
                title="Remove Movie",
                message=f"Remove '{movie_title}' from '{list_name}'?",
                confirm_label="Accept",
                confirm_variant="error",
            ),
            _after_confirm,
        )

    # =========================================================================
    # TAB 6: MY PROFILE
    # =========================================================================

    def _refresh_my_profile(self) -> None:
        session = AuthService().current_session
        guest_box = self.query_one("#profile-guest-box", Vertical)
        prof_view = self.query_one("#my-profile-view", ProfileView)
        if session is None:
            prof_view.display = False
            guest_box.display = True
            return
        guest_box.display = False
        prof_view.display = True
        prof_view.load_profile(session.username)

    @on(Button.Pressed, ".btn-guest-signup")
    def _on_guest_signup_pressed(self) -> None:
        self.action_logout()

    @on(Button.Pressed, ".btn-guest-home")
    def _on_guest_home_pressed(self) -> None:
        self.action_goto_tab("tab-home")

    @on(ProfileView.ProfileUpdated, "#my-profile-view")
    def _on_my_profile_updated(self, _event: ProfileView.ProfileUpdated) -> None:
        self._refresh_header()
        self._load_my_lists()

    # =========================================================================
    # GLOBAL USER ACTIONS
    # =========================================================================

    def action_open_help(self) -> None:
        self.app.push_screen(HelpScreen())

    def action_open_settings(self) -> None:
        def _after(display_changed: Optional[bool]) -> None:
            self._refresh_header()
            if display_changed:
                self._update_foryou_row()
                for idx in range(len(self._genre_sections)):
                    self._update_genre_row(idx)
                for poster in self.query(PosterImage):
                    poster.refresh_poster()
                self._load_my_lists()

        self.app.push_screen(SettingsScreen(), _after)

    def action_goto_tab(self, tab_id: str) -> None:
        tabs = self.query_one("#user-tabs", TabbedContent)
        tabs.active = tab_id
        if tab_id == "tab-lists":
            self._load_my_lists()
        elif tab_id == "tab-profile":
            self._refresh_my_profile()

    def action_focus_search(self) -> None:
        tabs = self.query_one("#user-tabs", TabbedContent)
        tabs.active = "tab-home"
        self.query_one("#home-quick-search-input", Input).focus()

    def action_open_review_modal(self) -> None:
        def _after(msg: Optional[str]) -> None:
            if msg:
                self._refresh_my_profile()

        self.app.push_screen(ReviewMovieModal(), _after)

    def action_open_list_modal(self) -> None:
        def _after(msg: Optional[str]) -> None:
            if msg:
                show_success_toast(self, msg)
                self._load_my_lists()
                self._refresh_my_profile()

        self.app.push_screen(ManageListModal(), _after)

    def action_open_social_modal(self) -> None:
        self.app.push_screen(SocialActionModal())

    def action_switch_user(self) -> None:
        def _after(new_session: Optional[UserSession]) -> None:
            if new_session is not None:
                self._refresh_header()
                self._load_my_lists()
                self._refresh_my_profile()

        self.app.push_screen(UserSwitchModal(), _after)

    def action_logout(self) -> None:
        AuthService().logout()
        self.app.switch_screen("auth")
