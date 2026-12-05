"""
Letterboxd-style interactive movie card (`MovieCard`)
(backend/tui/widgets/movie_card.py).
"""

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.events import Click
from textual.message import Message
from textual.widgets import Button, Static

from services.movies.CatalogService import MovieSummary
from tui.shared.widgets.poster import PosterImage


class MovieCard(Vertical, can_focus=True):
    """Focusable card with poster, title, year, and rating."""

    BINDINGS = [
        Binding("enter", "select_card", "View Details", show=True),
        Binding("space", "select_card", "View Details", show=False),
    ]

    class Selected(Message):
        """Message emitted when the user opens the card with Enter or click."""

        def __init__(self, card: "MovieCard", movie_id: str, title: str) -> None:
            super().__init__()
            self.card = card
            self.movie_id = movie_id
            self.title = title

        @property
        def control(self) -> "MovieCard":
            return self.card

    class RemoveRequested(Message):
        """Message emitted when the user clicks the remove (✖) button on the card."""

        def __init__(self, card: "MovieCard", movie_id: str, title: str) -> None:
            super().__init__()
            self.card = card
            self.movie_id = movie_id
            self.title = title

        @property
        def control(self) -> "MovieCard":
            return self.card

    def __init__(
        self,
        movie: MovieSummary,
        id: str | None = None,
        removable: bool = False,
        subtitle: str = "",
    ) -> None:
        cls_parts = ["movie-card"]
        if removable:
            cls_parts.append("movie-card-removable")
        if subtitle:
            cls_parts.append("movie-card-activity")
        super().__init__(id=id, classes=" ".join(cls_parts))
        self.movie = movie
        self._removable = removable
        self._subtitle = subtitle

    def compose(self) -> ComposeResult:
        yield PosterImage(
            poster_url=self.movie.poster_url,
            title=self.movie.title,
            cells_width=16,
            cells_height=10,
            size="w185",
            classes="card-poster",
        )
        short_title = (
            self.movie.title
            if len(self.movie.title) <= 20
            else f"{self.movie.title[:18]}…"
        )
        year_str = str(self.movie.release_year) if self.movie.release_year else "—"
        rating_str = f"★ {self.movie.rating:.1f}" if self.movie.rating else "★ —"
        yield Static(
            f"[bold #e6edf3]{short_title}[/]\n"
            f"[dim]{year_str}[/]  [bold #f0883e]{rating_str}[/]",
            classes="card-caption",
        )
        if self._subtitle:
            yield Static(self._subtitle, classes="card-activity-meta")
        if self._removable:
            yield Button("✖", variant="error", classes="movie-card-remove-btn")

    @on(Button.Pressed, ".movie-card-remove-btn")
    def _on_remove_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.post_message(
            self.RemoveRequested(
                card=self,
                movie_id=self.movie.movie_id or self.movie.title,
                title=self.movie.title,
            )
        )

    def action_select_card(self) -> None:
        self.post_message(
            self.Selected(
                card=self,
                movie_id=self.movie.movie_id or self.movie.title,
                title=self.movie.title,
            )
        )

    def on_click(self, event: Click) -> None:
        event.stop()
        self.focus()
        self.action_select_card()
