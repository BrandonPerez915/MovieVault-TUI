"""
Shared badge formatters and clickable stat card widget for Admin screens
(`tui/screens/admin/helpers.py`).
"""

from typing import Optional

from textual.binding import Binding
from textual.containers import Vertical
from textual.events import Click
from textual.message import Message

from services.user.AuthService import UserSession


def format_engine_badge(engine: str) -> str:
    """Return Rich markup with colored badge according to the engine."""
    if engine == "MongoDB":
        return "[bold black on #3fb950] MONGODB [/]"
    if engine == "Cassandra":
        return "[bold black on #58a6ff] CASSANDRA [/]"
    if engine == "Dgraph":
        return "[bold black on #d2a8ff] DGRAPH [/]"
    return f"[bold reverse] {engine} [/]"


def format_source_badge(data_source: str) -> str:
    """Return accessible badge (symbol + text) for the data source."""
    mapping = {
        "mongodb": "[bold #3fb950]✔ LOCAL MONGODB[/]",
        "tmdb_cached": "[bold #d29922]★ TMDB FALLBACK → SAVED TO MONGODB[/]",
        "cassandra": "[bold #58a6ff]✔ CASSANDRA LIVE[/]",
        "dgraph": "[bold #d2a8ff]✔ DGRAPH LIVE[/]",
        "offline": "[bold #f85149]✖ OFFLINE[/]",
    }
    return mapping.get(data_source, f"[dim]{data_source}[/]")


def _format_user_menu_label(session: Optional[UserSession]) -> str:
    if session is not None:
        return f"@{session.username} ▾"
    return "@admin ▾"



class ClickableStatCard(Vertical, can_focus=True):
    """Clickable stat card on the Admin Panel overview."""

    BINDINGS = [
        Binding("enter", "activate", "Open", show=False),
        Binding("space", "activate", "Open", show=False),
    ]

    class Pressed(Message):
        def __init__(self, card: "ClickableStatCard") -> None:
            super().__init__()
            self.card = card

        @property
        def control(self) -> "ClickableStatCard":
            return self.card

    def on_click(self, event: Click) -> None:
        event.stop()
        self.post_message(self.Pressed(self))

    def action_activate(self) -> None:
        self.post_message(self.Pressed(self))

