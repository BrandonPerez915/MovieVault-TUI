"""
Main Textual Application for MovieVault (backend/tui/app.py).

Orchestrates the main application screens:
- `auth` (`AuthScreen`): Login, registration, and mode selector.
- `home` / `user` (`HomeScreen`): Letterboxd-style user experience with
  terminal posters, dedicated pages for movies, actors/directors, and reviews.
- `admin` (`AdminScreen`): Technical panel with inspector for all 24 requirements,
  interactive ad-hoc console, and recursive catalog population from TMDB.
"""

from pathlib import Path
import threading

from textual.app import App
from textual.binding import Binding

from databases import is_mongodb_reachable
from databases.cassandra import CassandraConnection
from databases.dgraph import DgraphConnection
from databases.mongodb import MongoConnection
from services.logger import log_info
from services.user.AuthService import AuthService
from services.movies.CatalogService import CatalogService
from services.movies.PosterService import PosterService
from services.user.SettingsService import SettingsService
from tui.features.admin import AdminScreen
from tui.features.auth import AuthScreen
from tui.features.user import HomeScreen


class MovieVaultApp(App):
    """MovieVault Interactive Terminal Application (User View + Admin Panel)."""

    TITLE = "MovieVault — Film & Reviews Platform"
    CSS_PATH = str(Path(__file__).resolve().parent / "styles.tcss")
    BINDINGS = [
        Binding("ctrl+c", "quit", "Quit", show=False, priority=True),
    ]
    SCREENS = {
        "auth": AuthScreen,
        "home": HomeScreen,
        "user": HomeScreen,
        "admin": AdminScreen,
    }

    def on_mount(self) -> None:
        log_info("MovieVault TUI started")
        settings = SettingsService()
        if settings.theme in self.available_themes:
            self.theme = settings.theme
        PosterService().set_enabled(settings.posters_enabled)

        mongo_ok = is_mongodb_reachable()
        # Attempt Cassandra and Dgraph connections once at startup in the background
        threading.Thread(
            target=self._init_secondary_databases,
            name="db-startup-init",
            daemon=True,
        ).start()
        if mongo_ok:
            try:
                mongo = MongoConnection()
                if mongo.initialized and mongo.database is not None:
                    CatalogService().ensure_indexes(mongo.database)
            except Exception:
                pass

            if settings.remember_session and settings.last_username:
                try:
                    ok, session, _ = AuthService().quick_switch_user(settings.last_username)
                    if ok and session is not None:
                        self.push_screen("admin" if session.is_admin else "home")
                        return
                except Exception:
                    pass

        self.push_screen("auth")

    @staticmethod
    def _init_secondary_databases() -> None:
        """Attempts one-time startup connections for Cassandra and Dgraph."""
        for conn_cls in (CassandraConnection, DgraphConnection):
            try:
                conn_cls()
            except Exception:
                pass
