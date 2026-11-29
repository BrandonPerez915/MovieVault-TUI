"""
Admin Panel overview tab mixin (`tui/screens/admin/panel.py`).
"""

from typing import Any, Dict, Optional

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Static, TabbedContent, TabPane
from textual.worker import get_current_worker

from databases import get_databases_status
from databases.mongodb import MongoConnection
from services.movies.TMDBService import TMDBService
from tui.features.admin.catalog.catalog_screen import AdminCatalogScreen
from tui.features.admin.panel.connection_screen import AdminConnectionScreen
from tui.features.admin.helpers import ClickableStatCard
from tui.features.admin.catalog.movies_screen import AdminMoviesScreen
from tui.shared.widgets.toast import show_info_toast
from tui.shared.widgets.figlet_header import FigletHeader


class AdminPanelMixin(Screen):
    """Tab 1: Live database & TMDB health, catalog metrics, and quick navigation."""

    def _compose_panel_tab(self) -> ComposeResult:
        with TabPane("Panel", id="tab-admin-panel"):
            with VerticalScroll(id="admin-panel-scroll", classes="detail-page-scroll"):
                yield FigletHeader(
                    "Admin Panel",
                    font="slant",
                    color="#58a6ff",
                    subtitle="System health, catalog overview, and administrative tools.",
                    id="admin-panel-figlet",
                )

                with Horizontal(id="admin-panel-toolbar"):
                    yield Static(
                        "[bold #79c0ff]System Connections & Catalog Status[/]",
                        classes="panel-heading",
                    )
                    yield Static("", id="admin-panel-spacer")
                    yield Button("↻ Refresh Status", id="btn-admin-refresh-health")

                with Horizontal(id="admin-health-cards"):
                    with ClickableStatCard(
                        id="card-health-mongodb",
                        classes="admin-stat-card admin-stat-card-clickable",
                    ):
                        yield Static("MongoDB  [dim]▸[/]", classes="admin-stat-title")
                        yield Static("Checking...", id="health-mongodb", classes="admin-stat-val")
                    with ClickableStatCard(
                        id="card-health-cassandra",
                        classes="admin-stat-card admin-stat-card-clickable",
                    ):
                        yield Static("Cassandra  [dim]▸[/]", classes="admin-stat-title")
                        yield Static("Checking...", id="health-cassandra", classes="admin-stat-val")
                    with ClickableStatCard(
                        id="card-health-dgraph",
                        classes="admin-stat-card admin-stat-card-clickable",
                    ):
                        yield Static("Dgraph  [dim]▸[/]", classes="admin-stat-title")
                        yield Static("Checking...", id="health-dgraph", classes="admin-stat-val")
                    with ClickableStatCard(
                        id="card-health-tmdb",
                        classes="admin-stat-card admin-stat-card-clickable",
                    ):
                        yield Static("TMDB API  [dim]▸[/]", classes="admin-stat-title")
                        yield Static("Checking...", id="health-tmdb", classes="admin-stat-val")

                yield Static(
                    "[bold #79c0ff]Catalog Overview (MongoDB)[/]",
                    classes="panel-heading",
                )
                with Horizontal(id="admin-catalog-cards"):
                    with ClickableStatCard(
                        id="card-stat-movies",
                        classes="admin-stat-card admin-stat-card-clickable",
                    ):
                        yield Static("Movies  [dim]▸[/]", classes="admin-stat-title")
                        yield Static("—", id="stat-movies-count", classes="admin-stat-val")
                    with ClickableStatCard(
                        id="card-stat-actors",
                        classes="admin-stat-card admin-stat-card-clickable",
                    ):
                        yield Static("Actors  [dim]▸[/]", classes="admin-stat-title")
                        yield Static("—", id="stat-actors-count", classes="admin-stat-val")
                    with ClickableStatCard(
                        id="card-stat-directors",
                        classes="admin-stat-card admin-stat-card-clickable",
                    ):
                        yield Static("Directors  [dim]▸[/]", classes="admin-stat-title")
                        yield Static("—", id="stat-directors-count", classes="admin-stat-val")
                    with ClickableStatCard(
                        id="card-stat-users",
                        classes="admin-stat-card admin-stat-card-clickable",
                    ):
                        yield Static("Users  [dim]▸[/]", classes="admin-stat-title")
                        yield Static("—", id="stat-users-count", classes="admin-stat-val")
                    with Vertical(classes="admin-stat-card"):
                        yield Static("Reviews", classes="admin-stat-title")
                        yield Static("—", id="stat-reviews-count", classes="admin-stat-val")

                yield Static(
                    "[bold #79c0ff]Quick Actions[/]",
                    classes="panel-heading",
                )
                with Horizontal(id="admin-quick-actions"):
                    yield Button(
                        "Requirements Inspector",
                        variant="primary",
                        id="btn-quick-inspector",
                    )
                    yield Button(
                        "Query Console",
                        variant="default",
                        id="btn-quick-console",
                    )
                    yield Button(
                        "TMDB Catalog",
                        variant="success",
                        id="btn-quick-seed",
                    )
                    yield Button(
                        "Switch to User View [F3]",
                        variant="warning",
                        id="btn-quick-user-view",
                    )


    def _refresh_panel_overview(self) -> None:
        statuses = get_databases_status()

        def _fmt(key: str, color: str) -> str:
            st = statuses.get(key, "UNINITIALIZED")
            if st == "INITIALIZED":
                return f"[bold {color}]● CONNECTED[/]"
            return "[bold #f85149]● OFFLINE[/]"

        self.query_one("#health-mongodb", Static).update(_fmt("mongodb", "#3fb950"))
        self.query_one("#health-cassandra", Static).update(_fmt("cassandra", "#58a6ff"))
        self.query_one("#health-dgraph", Static).update(_fmt("dgraph", "#d2a8ff"))
        tmdb_txt = (
            "[bold #3fb950]● CONFIGURED[/]"
            if TMDBService().is_configured
            else "[bold #d29922]● NO TOKEN[/]"
        )
        self.query_one("#health-tmdb", Static).update(tmdb_txt)
        self._load_catalog_stats_worker()

    @work(thread=True, exclusive=True, group="admin-stats")
    def _load_catalog_stats_worker(self) -> None:
        worker = get_current_worker()
        counts = {"movies": "—", "actors": "—", "directors": "—", "users": "—", "reviews": "—"}
        try:
            mongo = MongoConnection()
            if mongo.initialized and mongo.database is not None:
                db = mongo.database
                for col in counts:
                    counts[col] = f"{db[col].count_documents({}):,}"
        except Exception:
            pass
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_catalog_stats, counts)

    def _render_catalog_stats(self, counts: Dict[str, str]) -> None:
        self.query_one("#stat-movies-count", Static).update(f"[bold #e6edf3]{counts['movies']}[/]")
        self.query_one("#stat-actors-count", Static).update(f"[bold #e6edf3]{counts['actors']}[/]")
        self.query_one("#stat-directors-count", Static).update(f"[bold #e6edf3]{counts['directors']}[/]")
        self.query_one("#stat-users-count", Static).update(f"[bold #e6edf3]{counts['users']}[/]")
        self.query_one("#stat-reviews-count", Static).update(f"[bold #e6edf3]{counts['reviews']}[/]")

    @on(Button.Pressed, "#btn-admin-refresh-health")
    def _on_refresh_health(self) -> None:
        self._refresh_panel_overview()
        show_info_toast(self, "System status refreshed")

    @on(Button.Pressed, "#btn-quick-inspector")
    def _on_quick_inspector(self) -> None:
        self.action_goto_tab("tab-inspector")

    @on(Button.Pressed, "#btn-quick-console")
    def _on_quick_console(self) -> None:
        self.action_goto_tab("tab-console")

    @on(Button.Pressed, "#btn-quick-seed")
    def _on_quick_seed(self) -> None:
        self.action_goto_tab("tab-seed")

    @on(Button.Pressed, "#btn-quick-user-view")
    def _on_quick_user_view(self) -> None:
        self.action_switch_to_user_view()

    @on(ClickableStatCard.Pressed, "#card-health-mongodb")
    def _on_health_mongodb_pressed(self) -> None:
        self.app.push_screen(AdminConnectionScreen("mongodb"), lambda _: self._refresh_panel_overview())

    @on(ClickableStatCard.Pressed, "#card-health-cassandra")
    def _on_health_cassandra_pressed(self) -> None:
        self.app.push_screen(AdminConnectionScreen("cassandra"), lambda _: self._refresh_panel_overview())

    @on(ClickableStatCard.Pressed, "#card-health-dgraph")
    def _on_health_dgraph_pressed(self) -> None:
        self.app.push_screen(AdminConnectionScreen("dgraph"), lambda _: self._refresh_panel_overview())

    @on(ClickableStatCard.Pressed, "#card-health-tmdb")
    def _on_health_tmdb_pressed(self) -> None:
        self.app.push_screen(AdminConnectionScreen("tmdb"), lambda _: self._refresh_panel_overview())

    @on(ClickableStatCard.Pressed, "#card-stat-movies")
    def _on_movies_card_pressed(self) -> None:
        def _after(changed: Optional[bool]) -> None:
            if changed:
                self._load_catalog_stats_worker()

        self.app.push_screen(AdminMoviesScreen(), _after)

    @on(ClickableStatCard.Pressed, "#card-stat-actors")
    def _on_actors_card_pressed(self) -> None:
        def _after(changed: Optional[bool]) -> None:
            if changed:
                self._load_catalog_stats_worker()

        self.app.push_screen(AdminCatalogScreen("actor"), _after)

    @on(ClickableStatCard.Pressed, "#card-stat-directors")
    def _on_directors_card_pressed(self) -> None:
        def _after(changed: Optional[bool]) -> None:
            if changed:
                self._load_catalog_stats_worker()

        self.app.push_screen(AdminCatalogScreen("director"), _after)

    @on(ClickableStatCard.Pressed, "#card-stat-users")
    def _on_users_card_pressed(self) -> None:
        def _after(changed: Optional[bool]) -> None:
            if changed:
                self._load_catalog_stats_worker()

        self.app.push_screen(AdminCatalogScreen("user"), _after)
