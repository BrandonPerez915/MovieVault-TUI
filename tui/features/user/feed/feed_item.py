"""
Feed activity card component (`FeedItemCard`) (`tui/widgets/feed_item.py`).

Social post-style card layout:
- Header row: user avatar (8x4) + right stack with:
    Clickable `@username` + `on` + clickable movie title
    Colored action label (`Viewed`, `Reviewed`, `Liked`, `Rated`) + regular-color relative time
- Review text body (rendered ONLY when action is `reviewed` and detail is non-empty)
- Centered movie poster (clickable to open movie details)
- Star rating below the movie poster (rendered ONLY when action is `rated` and rating > 0)
"""

from textual import on
from textual.app import ComposeResult
from textual.containers import Center, Horizontal, Vertical
from textual.events import Click
from textual.message import Message
from textual.widgets import Button, Static

from services.user.AuthService import AuthService
from tui.shared.widgets.poster import PosterImage


_ACTION_STYLES = {
    "viewed": ("Viewed", "#58a6ff", "feed-card-watched"),
    "watched": ("Viewed", "#58a6ff", "feed-card-watched"),
    "reviewed": ("Reviewed", "#3fb950", "feed-card-reviewed"),
    "liked": ("Liked", "#f85149", "feed-card-liked"),
    "rated": ("Rated", "#f0883e", "feed-card-rated"),
}


class FeedItemCard(Vertical):
    """Social post-style feed card showing a user's recent movie activity."""

    class UserSelected(Message):
        """Emitted when the user clicks the @username link."""

        def __init__(self, card: "FeedItemCard", username: str) -> None:
            super().__init__()
            self.card = card
            self.username = username

        @property
        def control(self) -> "FeedItemCard":
            return self.card

    class MovieSelected(Message):
        """Emitted when the user clicks the movie title link or poster."""

        def __init__(self, card: "FeedItemCard", movie_title: str) -> None:
            super().__init__()
            self.card = card
            self.movie_title = movie_title

        @property
        def control(self) -> "FeedItemCard":
            return self.card

    def __init__(
        self,
        username: str,
        action: str,
        description: str,
        movie_title: str,
        *,
        avatar_url: str = "",
        movie_poster_url: str = "",
        rating: float = 0.0,
        detail: str = "",
        created_at: str = "",
        time_ago: str = "",
        id: str | None = None,
    ) -> None:
        _, _, action_cls = _ACTION_STYLES.get(
            (action or "").lower(),
            ("Activity", "#d2a8ff", "feed-card-watched"),
        )
        super().__init__(id=id, classes=f"feed-item-card {action_cls}")
        self.username = username
        self.action = (action or "viewed").lower()
        self.description = description
        self.movie_title = movie_title
        self.avatar_url = avatar_url
        self.movie_poster_url = movie_poster_url
        self.rating = float(rating or 0.0)
        self.detail = (detail or "").strip()
        self.created_at = created_at
        self.time_ago = (time_ago or created_at or "").strip()

    def compose(self) -> ComposeResult:
        action_label, action_color, _ = _ACTION_STYLES.get(
            self.action,
            ("Activity", "#d2a8ff", "feed-card-watched"),
        )
        time_part = f" [#e6edf3]{self.time_ago}[/]" if self.time_ago else ""

        # Top header: Avatar on left, Username on Movie + Action & time on right
        with Horizontal(classes="feed-card-top"):
            yield PosterImage(
                poster_url=self.avatar_url,
                title=self.username,
                cells_width=8,
                cells_height=4,
                size="w185",
                kind="person",
                classes="feed-avatar",
            )
            with Vertical(classes="feed-header-meta"):
                session = AuthService().current_session
                cur_user = session.username if session else ""
                is_own = bool(cur_user and self.username.lower() == cur_user.lower())
                with Horizontal(classes="feed-item-header"):
                    yield Button(
                        "You" if is_own else f"@{self.username}",
                        name=self.username,
                        classes="review-movie-title-link feed-user-link",
                    )
                    yield Static(" on ", classes="feed-action-text")
                    if self.movie_title:
                        yield Button(
                            self.movie_title,
                            name=self.movie_title,
                            classes="review-movie-title-link feed-movie-link",
                        )
                yield Static(
                    f"[bold {action_color}]{action_label}[/]{time_part}",
                    classes="feed-action-line",
                )

        # Review text (ONLY when action is reviewed)
        if self.action == "reviewed" and self.detail:
            yield Static(self.detail, classes="feed-detail")

        # Movie poster below
        with Center(classes="feed-poster-wrap"):
            yield PosterImage(
                poster_url=self.movie_poster_url,
                title=self.movie_title,
                cells_width=24,
                cells_height=14,
                size="w342",
                kind="movie",
                classes="feed-movie-poster",
            )

        # Rating below the poster (ONLY when action is rated)
        if self.action == "rated" and self.rating > 0:
            full_stars = int(self.rating)
            half_star = "½" if (self.rating - full_stars) >= 0.5 else ""
            stars = "★" * full_stars + half_star
            yield Static(
                f"[bold #f0883e]{stars}  {self.rating:.1f} / 5.0[/]",
                classes="feed-rating-below",
            )

    @on(Button.Pressed, ".feed-user-link")
    def _on_user_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self.username:
            self.post_message(self.UserSelected(self, self.username))

    @on(Button.Pressed, ".feed-movie-link")
    def _on_movie_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self.movie_title:
            self.post_message(self.MovieSelected(self, self.movie_title))

    @on(Click, ".feed-movie-poster")
    def _on_poster_clicked(self, event: Click) -> None:
        event.stop()
        if self.movie_title:
            self.post_message(self.MovieSelected(self, self.movie_title))
