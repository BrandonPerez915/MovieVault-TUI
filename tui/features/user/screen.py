"""
Main User Screen (`HomeScreen`) (`tui/screens/user/home/main.py`).

Composes the 5 user tabs via focused mixins:
1. Home (`home_tab.py`)
2. Feed (`feed_tab.py`)
3. My Lists (`lists_tab.py`)
4. Explore (`explore_tab.py`)
5. Profile (inline `ProfileView` + guest gate)
"""

from typing import Any, Dict, List, Optional, Tuple

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.events import Resize
from textual.screen import Screen
from textual.timer import Timer
from textual.widgets import Button, Input, ListView, Static, TabbedContent, TabPane

from services.user.AuthService import AuthService, UserSession
from services.movies.CatalogService import MovieSummary
from services.user.ProfileService import UserListSummary
from services.user.SettingsService import SettingsService
from tui.features.user.lists.modals import ManageListModal
from tui.features.user.movies.modals import ReviewMovieModal
from tui.features.user.profile.modals import SocialActionModal
from tui.shared.modals import UserMenuModal, UserSwitchModal
from tui.features.help import HelpScreen
from tui.features.settings import SettingsScreen
from tui.features.user.constants import _format_user_menu_label
from tui.features.user.explore.tab import HomeExploreMixin
from tui.features.user.feed.tab import HomeFeedMixin
from tui.features.user.home.tab import HomeCatalogMixin
from tui.features.user.lists.tab import HomeListsMixin
from tui.shared.widgets.toast import show_success_toast
from tui.shared.widgets.poster import PosterImage
from tui.features.user.profile.profile_view import ProfileView


class HomeScreen(
    HomeCatalogMixin,
    HomeFeedMixin,
    HomeListsMixin,
    HomeExploreMixin,
):
    """Main consumer-facing screen of MovieVault."""

    BINDINGS = [
        Binding("1", "goto_tab('tab-home')", "Home", show=False),
        Binding("2", "goto_tab('tab-feed')", "Feed", show=False),
        Binding("3", "goto_tab('tab-lists')", "Lists", show=False),
        Binding("4", "goto_tab('tab-explore')", "Explore", show=False),
        Binding("5", "goto_tab('tab-profile')", "Profile", show=False),
        Binding("/", "focus_search", "Search", show=True),
        Binding("r", "open_review_modal", "Review", show=True),
        Binding("l", "open_list_modal", "Lists", show=True),
        Binding("u", "switch_user", "Switch User", show=True),
        Binding("f1", "open_help", "Help", show=True),
        Binding("ctrl+l", "logout", "Login", show=True),
        Binding("ctrl+q", "app.quit", "Quit", show=True),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._popular_page: int = 1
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

    def compose(self) -> ComposeResult:
        session = AuthService().current_session
        with Horizontal(id="top-bar"):
            yield Static("[bold #58a6ff]∅ MOVIEVAULT[/]", id="top-bar-brand")
            yield Static("", id="top-bar-spacer")
            yield Button(_format_user_menu_label(session), id="btn-user-menu")

        with TabbedContent(id="user-tabs"):
            yield from self._compose_home_tab()
            yield from self._compose_feed_tab()
            yield from self._compose_lists_tab()
            yield from self._compose_explore_tab()
            yield from self._compose_profile_tab(session)

        # Floating overlay suggestion list for Explore debounced inputs
        yield ListView(id="explore-suggestions-list", classes="filter-suggestions-list")

    def _compose_profile_tab(self, session: Optional[UserSession]) -> ComposeResult:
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
            elif action == "switch_admin_view":
                self.app.switch_screen("admin")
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

        self.app.push_screen(UserMenuModal(session, current_view="user"), _after)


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
        self.set_focus(None)
        tabs.active = tab_id
        self.call_after_refresh(self._ensure_user_tab_active, tab_id)
        if tab_id == "tab-lists":
            self._load_my_lists()
        elif tab_id == "tab-profile":
            self._refresh_my_profile()

    def _ensure_user_tab_active(self, tab_id: str) -> None:
        tabs = self.query_one("#user-tabs", TabbedContent)
        if tabs.active != tab_id:
            self.set_focus(None)
            tabs.active = tab_id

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
