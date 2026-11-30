"""
MovieVault Technical Administration Panel (`AdminScreen`)
(`tui/screens/admin/main.py`).

Composes the 4 modular admin tabs:
1. Panel (`panel.py`): Live database & TMDB health, catalog metrics, and navigation.
2. Requirements Inspector (`inspector.py`): Official 24 requirements with JSON Tree,
   Interactive Table, Explain Query, Exact Query modal, and debounced autocomplete.
3. Query Console (`console.py`): Ad-hoc MongoDB (JSON), Cassandra (CQL), and Dgraph (DQL).
4. TMDB Catalog (`seed.py`): Recursive non-duplicate catalog ingestion from TMDB.
"""

from typing import Any, Dict, List, Optional

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.events import Resize
from textual.screen import Screen
from textual.timer import Timer
from textual.widgets import Button, DataTable, Input, ListView, Static, TabbedContent, Tree

from services.user.AuthService import AuthService
from services.query.QueryCatalogService import QueryResult, QuerySpec
from tui.shared.modals import UserMenuModal
from tui.features.admin.console.tab import AdminConsoleMixin
from tui.features.admin.helpers import _format_user_menu_label
from tui.features.admin.inspector.tab import AdminInspectorMixin
from tui.features.admin.panel.tab import AdminPanelMixin
from tui.features.admin.catalog.seed_tab import AdminSeedMixin
from tui.features.help import HelpScreen
from tui.features.settings import SettingsScreen


class AdminScreen(
    AdminPanelMixin,
    AdminInspectorMixin,
    AdminConsoleMixin,
    AdminSeedMixin,
):
    """Clean, structured Admin Panel matching the main MovieVault layout."""

    BINDINGS = [
        Binding("f1", "open_help", "Help", show=True, priority=True),
        Binding("f3", "switch_to_user_view", "User View", show=True, priority=True),
        Binding("1", "goto_tab('tab-admin-panel')", "Panel", show=False),
        Binding("2", "goto_tab('tab-inspector')", "Inspector", show=False),
        Binding("3", "goto_tab('tab-console')", "Console", show=False),
        Binding("4", "goto_tab('tab-seed')", "TMDB Catalog", show=False),
        Binding("ctrl+e", "execute_active_query", "Run Query", show=True, priority=True),
        Binding("ctrl+l", "logout", "Go to Login", show=True, priority=True),
        Binding("ctrl+q", "app.quit", "Quit", show=True, priority=True),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._active_engine: str = "MongoDB"
        self._current_queries: List[QuerySpec] = []
        self._active_query: Optional[QuerySpec] = None
        self._explain_enabled: bool = False
        self._results_format: str = "json"
        self._expanded_table_row_idx: Optional[int] = None
        self._last_req_result: Optional[QueryResult] = None
        self._last_req_explain: Optional[Dict[str, Any]] = None
        self._inspector_active_input: Optional[Input] = None
        self._inspector_debounce_timer: Optional[Timer] = None
        self._inspector_suppress_debounce: bool = False
        self._console_view_mode: str = "json"
        self._console_explain_enabled: bool = False
        self._console_last_rows: Optional[List[Any]] = None
        self._console_last_explain: Optional[Dict[str, Any]] = None
        self._console_last_engine: str = "MongoDB"
        self._console_last_ms: float = 0.0
        self._console_expanded_row_idx: Optional[int] = None

    def compose(self) -> ComposeResult:
        session = AuthService().current_session
        with Horizontal(id="top-bar"):
            yield Static("[bold #58a6ff]∅ MOVIEVAULT[/]", id="top-bar-brand")
            yield Static("", id="top-bar-spacer")
            yield Button(_format_user_menu_label(session), id="btn-user-menu")

        with TabbedContent(id="admin-tabs"):
            yield from self._compose_panel_tab()
            yield from self._compose_inspector_tab()
            yield from self._compose_console_tab()
            yield from self._compose_seed_tab()

        # Floating overlay suggestion list for Requirements Inspector debounced inputs
        yield ListView(id="inspector-suggestions-list", classes="filter-suggestions-list")

    def on_mount(self) -> None:
        self.query_one("#inspector-suggestions-list", ListView).display = False
        res_tree = self.query_one("#admin-results-tree", Tree)
        res_tree.guide_depth = 3

        res_table = self.query_one("#admin-results-table", DataTable)
        res_table.cursor_type = "row"
        res_table.zebra_stripes = True

        sub_table = self.query_one("#admin-table-subtable", DataTable)
        sub_table.cursor_type = "row"
        sub_table.zebra_stripes = True

        console_tree = self.query_one("#console-results-tree", Tree)
        console_tree.guide_depth = 3

        console_table = self.query_one("#console-results-table", DataTable)
        console_table.cursor_type = "row"
        console_table.zebra_stripes = True

        console_sub_table = self.query_one("#console-table-subtable", DataTable)
        console_sub_table.cursor_type = "row"
        console_sub_table.zebra_stripes = True

        self._set_console_view_mode("json")
        self._refresh_header()
        self._refresh_panel_overview()
        self._load_engine("MongoDB", run_initial=False)
        self._sync_inspector_layout()
        self._sync_console_layout()
        self._sync_seed_layout()

    def on_screen_resume(self) -> None:
        self._refresh_header()
        self._refresh_panel_overview()

    def on_resize(self, _event: Resize) -> None:
        self._sync_inspector_layout()
        self._sync_console_layout()
        self._sync_seed_layout()

    def _refresh_header(self) -> None:
        session = AuthService().current_session
        self.query_one("#btn-user-menu", Button).label = _format_user_menu_label(session)

    @on(Button.Pressed, "#btn-user-menu")
    def _on_user_menu_pressed(self) -> None:
        session = AuthService().current_session

        def _after(action: Optional[str]) -> None:
            if action == "switch_user_view":
                self.app.switch_screen("home")
            elif action == "settings":
                self.app.push_screen(SettingsScreen())
            elif action == "help":
                self.app.push_screen(HelpScreen())
            elif action == "logout":
                self.action_logout()

        self.app.push_screen(UserMenuModal(session, current_view="admin"), _after)

    # =========================================================================
    # GLOBAL NAVIGATION ACTIONS
    # =========================================================================

    def action_goto_tab(self, tab_id: str) -> None:
        tabs = self.query_one("#admin-tabs", TabbedContent)
        self.set_focus(None)
        tabs.active = tab_id
        self.call_after_refresh(self._ensure_admin_tab_active, tab_id)

    def _ensure_admin_tab_active(self, tab_id: str) -> None:
        tabs = self.query_one("#admin-tabs", TabbedContent)
        if tabs.active != tab_id:
            self.set_focus(None)
            tabs.active = tab_id

    def action_open_help(self) -> None:
        self.app.push_screen(HelpScreen())

    def action_switch_to_user_view(self) -> None:
        self.app.switch_screen("home")

    def action_logout(self) -> None:
        AuthService().logout()
        self.app.switch_screen("auth")
