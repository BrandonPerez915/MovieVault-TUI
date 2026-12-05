"""
Letterboxd-style interactive modals for MovieVault (backend/tui/modals.py).
"""

from typing import Optional

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from tui.shared.modals.base import BaseModal
from textual.widgets import (
    Button,
    Checkbox,
    Input,
    Label,
    Select,
    Static,
    TextArea,
)

from services.user.ActionService import ActionService
from services.user.AuthService import AuthService
from services.user.ProfileService import ProfileService
from tui.shared.widgets.toast import show_error_toast, show_info_toast

RATING_OPTIONS = [
    ("★★★★★ (5.0) — Masterpiece", "5.0"),
    ("★★★★½ (4.5) — Excellent", "4.5"),
    ("★★★★ (4.0) — Great", "4.0"),
    ("★★★½ (3.5) — Good", "3.5"),
    ("★★★ (3.0) — Entertaining", "3.0"),
    ("★★½ (2.5) — Average", "2.5"),
    ("★★ (2.0) — Mediocre", "2.0"),
    ("★½ (1.5) — Poor", "1.5"),
    ("★ (1.0) — Terrible", "1.0"),
    ("½ (0.5) — Awful", "0.5"),
]


class ReviewMovieModal(BaseModal[Optional[str]]):
    """Streamlined modal to publish or edit a review for the current movie."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=True),
    ]

    def __init__(self, movie_title: str = "", release_year: int = 2024) -> None:
        super().__init__()
        self._initial_title = (movie_title or "").strip()
        self._initial_year = int(release_year) if release_year else 2024
        self._is_editing = False
        self._existing_liked = False
        self._existing_viewed_on = "Streaming"

    def compose(self) -> ComposeResult:
        movie_label = (
            f" for [bold #79c0ff]{self._initial_title}[/] [dim]({self._initial_year})[/]"
            if self._initial_title
            else ""
        )
        with Vertical(id="review-modal-card", classes="modal-card"):
            yield Static(
                f"[bold #3fb950]✍ REVIEW MOVIE[/]\n"
                f"[dim]Share your rating and thoughts{movie_label}.[/]",
                id="rev-modal-header",
            )
            yield Static("", id="review-modal-feedback", classes="modal-feedback")

            yield Label("Rating:")
            yield Select(
                RATING_OPTIONS,
                value="4.5",
                allow_blank=False,
                id="rev-rating-select",
            )

            yield Label("Your review:")
            yield TextArea("", id="rev-content-area")

            with Horizontal(classes="modal-buttons"):
                yield Button("Publish Review", variant="success", id="btn-save-review")
                yield Button("Cancel [Esc]", variant="default", id="btn-cancel-review")

    def on_mount(self) -> None:
        if self._initial_title:
            self._load_existing_review_if_any(self._initial_title, replace_text=True)
        self.query_one("#rev-content-area", TextArea).focus()

    def _load_existing_review_if_any(self, movie_title: str, replace_text: bool = False) -> None:
        session = AuthService().current_session
        clean_title = (movie_title or "").strip()
        header = self.query_one("#rev-modal-header", Static)
        save_btn = self.query_one("#btn-save-review", Button)
        if session is None or not clean_title:
            return

        status = ProfileService().get_user_movie_status(session.username, clean_title)
        existing = status.get("existing_review")
        self._existing_liked = bool(status.get("liked", False))
        self._existing_viewed_on = str(status.get("viewed_on") or "Streaming")

        if existing:
            self._is_editing = True
            header.update(
                f"[bold #f0883e]✎ EDIT YOUR REVIEW[/]\n"
                f"[dim]Updating your review for [bold #79c0ff]{clean_title}[/]:[/]"
            )
            save_btn.label = "Update Review"

            rating_str = f"{float(existing.get('rating') or 4.5):.1f}"
            valid_ratings = {val for _, val in RATING_OPTIONS}
            if rating_str in valid_ratings:
                self.query_one("#rev-rating-select", Select).value = rating_str
            area = self.query_one("#rev-content-area", TextArea)
            if replace_text or not area.text.strip():
                area.load_text(str(existing.get("content") or ""))
        else:
            self._is_editing = False
            header.update(
                f"[bold #3fb950]✍ REVIEW MOVIE[/]\n"
                f"[dim]Share your rating and thoughts for [bold #79c0ff]{clean_title}[/]:[/]"
            )
            save_btn.label = "Publish Review"

    @on(Button.Pressed, "#btn-cancel-review")
    def on_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-save-review")
    def on_save(self) -> None:
        session = AuthService().current_session
        feedback = self.query_one("#review-modal-feedback", Static)
        if session is None:
            msg = "You must be logged in to publish a review."
            feedback.update(f"[bold #f85149]✖ {msg}[/]")
            show_error_toast(self, msg)
            return

        rating_val = str(self.query_one("#rev-rating-select", Select).value)
        content = self.query_one("#rev-content-area", TextArea).text

        try:
            rating = float(rating_val)
        except ValueError:
            rating = 4.0

        ok, msg = ActionService().create_review(
            user=session,
            movie_title=self._initial_title,
            release_year=self._initial_year,
            rating=rating,
            content=content,
            liked=self._existing_liked,
            viewed_on=self._existing_viewed_on,
        )
        if ok:
            self.dismiss(msg)
        elif "already in list" in msg.lower():
            feedback.update(f"[bold #58a6ff]ℹ {msg}[/]")
            show_info_toast(self, msg)
        else:
            feedback.update(f"[bold #f85149]✖ {msg}[/]")
            show_error_toast(self, msg)

    def action_cancel(self) -> None:
        self.dismiss(None)


class SearchReviewsModal(BaseModal[Optional[str]]):
    """Modal to search a movie's reviews by keywords (MongoDB Req 5)."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=True),
    ]

    def __init__(self, movie_title: str = "") -> None:
        super().__init__()
        self._movie_title = (movie_title or "").strip()

    def compose(self) -> ComposeResult:
        title_line = (
            f" for [bold #79c0ff]{self._movie_title}[/]" if self._movie_title else ""
        )
        with Vertical(id="search-reviews-modal-card", classes="modal-card"):
            yield Static(
                f"[bold #58a6ff]🔍 SEARCH REVIEWS BY KEYWORD[/]\n"
                f"[dim]Filter community reviews{title_line} by keywords.[/]"
            )
            yield Static("", id="search-reviews-feedback", classes="modal-feedback")
            yield Label("Keywords:")
            yield Input(
                placeholder="e.g. masterpiece, cinematography, ending...",
                id="inp-search-review-keywords",
            )
            with Horizontal(classes="modal-buttons"):
                yield Button(
                    "🔍 Search Reviews",
                    variant="primary",
                    id="btn-confirm-search-reviews",
                )
                yield Button(
                    "Cancel [Esc]",
                    variant="default",
                    id="btn-cancel-search-reviews",
                )

    def on_mount(self) -> None:
        self.query_one("#inp-search-review-keywords", Input).focus()

    @on(Button.Pressed, "#btn-cancel-search-reviews")
    def _on_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-confirm-search-reviews")
    def _on_confirm(self) -> None:
        self._submit()

    @on(Input.Submitted, "#inp-search-review-keywords")
    def _on_submit_input(self) -> None:
        self._submit()

    def _submit(self) -> None:
        keywords = self.query_one("#inp-search-review-keywords", Input).value.strip()
        self.dismiss(keywords)

    def action_cancel(self) -> None:
        self.dismiss(None)


WATCH_PLATFORM_OPTIONS = [
    ("Netflix", "Netflix"),
    ("HBO Max", "HBO Max"),
    ("Disney+", "Disney+"),
    ("Prime Video", "Prime Video"),
    ("Apple TV+", "Apple TV+"),
    ("MUBI", "MUBI"),
    ("Movie Theater", "Movie Theater"),
    ("IMAX", "IMAX"),
    ("Blu-ray / DVD", "Blu-ray / DVD"),
    ("Streaming", "Streaming"),
    ("Other (specify)...", "__other__"),
]


class WatchPlatformModal(BaseModal[Optional[str]]):
    """Small modal asking where the user watched the movie before logging it."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=True),
    ]

    def __init__(self, movie_title: str = "") -> None:
        super().__init__()
        self._movie_title = (movie_title or "").strip()

    def compose(self) -> ComposeResult:
        title_part = f" [bold #79c0ff]{self._movie_title}[/]" if self._movie_title else ""
        with Vertical(id="watch-platform-modal-card", classes="modal-card"):
            yield Static(
                f"[bold #3fb950]✓ MARK AS WATCHED[/]\n"
                f"[dim]Where did you watch{title_part}?[/]"
            )
            yield Static("", id="watch-platform-feedback", classes="modal-feedback")
            yield Label("Platform / Venue:")
            yield Select(
                WATCH_PLATFORM_OPTIONS,
                value="Netflix",
                allow_blank=False,
                id="sel-watch-platform",
            )
            yield Input(
                placeholder="e.g. Cineteca, Crunchyroll, Paramount+...",
                id="inp-watch-platform-custom",
            )
            with Horizontal(classes="modal-buttons"):
                yield Button(
                    "✓ Confirm",
                    variant="success",
                    id="btn-confirm-watch-platform",
                )
                yield Button(
                    "Cancel [Esc]",
                    variant="default",
                    id="btn-cancel-watch-platform",
                )

    def on_mount(self) -> None:
        self.query_one("#inp-watch-platform-custom", Input).display = False
        self.query_one("#sel-watch-platform", Select).focus()

    @on(Select.Changed, "#sel-watch-platform")
    def _on_platform_changed(self, event: Select.Changed) -> None:
        custom_inp = self.query_one("#inp-watch-platform-custom", Input)
        is_other = str(event.value) == "__other__"
        custom_inp.display = is_other
        if is_other:
            custom_inp.focus()

    @on(Button.Pressed, "#btn-cancel-watch-platform")
    def _on_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-confirm-watch-platform")
    def _on_confirm(self) -> None:
        self._submit()

    @on(Input.Submitted, "#inp-watch-platform-custom")
    def _on_custom_submit(self) -> None:
        self._submit()

    def _submit(self) -> None:
        val = str(self.query_one("#sel-watch-platform", Select).value)
        if val == "__other__":
            custom = self.query_one("#inp-watch-platform-custom", Input).value.strip()
            if not custom:
                self.query_one("#watch-platform-feedback", Static).update(
                    "[bold #f85149]Please enter a platform or venue name.[/]"
                )
                return
            self.dismiss(custom)
            return
        self.dismiss(val)

    def action_cancel(self) -> None:
        self.dismiss(None)


