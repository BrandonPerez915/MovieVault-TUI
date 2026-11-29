"""
Feed & Home Filters Modals (`FeedFiltersModal`, `HomeFiltersModal`) (`tui/modals/feed.py`).

Features:
- Uniform vertical spacing across all rows.
- 400ms debounced local MongoDB suggestions floating over the modal (`overlay: screen`)
  without shifting the modal layout, styled like `AddMovieToListModal`.
- Genre dropdown (`Select`) in Home filters.
"""

import re
from typing import Dict, List, Optional, Tuple

from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.timer import Timer
from textual.widgets import Button, Input, Label, ListItem, ListView, Select, Static
from textual.worker import get_current_worker

from databases.mongodb import MongoConnection
from services.movies.CatalogService import CatalogService, MovieSummary
from tui.shared.modals.base import BaseModal

def _truncate_person_name(name: str) -> str:
    """Shows up to 2 words for actor/director names, appending '...' if longer."""
    words = (name or "").strip().split()
    if len(words) <= 2:
        return " ".join(words)
    return " ".join(words[:2]) + "..."


def _truncate_movie_title(title: str) -> str:
    """Shows 2 words (or 3 if one of the first 2 has length <= 4), appending '...' if longer."""
    words = (title or "").strip().split()
    if len(words) <= 2:
        return " ".join(words)
    limit = 3 if any(len(w) <= 4 for w in words[:2]) else 2
    if len(words) <= limit:
        return " ".join(words)
    return " ".join(words[:limit]) + "..."


GENRE_FILTER_OPTIONS = [
    ("All Genres", ""),
    ("Action", "Action"),
    ("Adventure", "Adventure"),
    ("Animation", "Animation"),
    ("Comedy", "Comedy"),
    ("Crime", "Crime"),
    ("Documentary", "Documentary"),
    ("Drama", "Drama"),
    ("Family", "Family"),
    ("Fantasy", "Fantasy"),
    ("History", "History"),
    ("Horror", "Horror"),
    ("Music", "Music"),
    ("Mystery", "Mystery"),
    ("Romance", "Romance"),
    ("Sci-Fi", "Sci-Fi"),
    ("Thriller", "Thriller"),
    ("War", "War"),
    ("Western", "Western"),
]


class FeedFiltersModal(BaseModal[Optional[Dict[str, str]]]):
    """Modal dialog for configuring Feed filters with floating debounced movie suggestions."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=True),
    ]

    def __init__(
        self,
        *,
        scope: str = "all",
        movie_title: str = "",
        start_date: str = "",
        end_date: str = "",
    ) -> None:
        super().__init__()
        self._scope = scope or "all"
        self._movie_title = movie_title or ""
        self._start_date = start_date or ""
        self._end_date = end_date or ""
        self._debounce_timer: Optional[Timer] = None
        self._suppress_debounce: bool = False

    def compose(self) -> ComposeResult:
        with Vertical(id="feed-filters-modal-card", classes="modal-card"):
            yield Static("[bold #58a6ff]⚙️ FEED FILTERS[/]", classes="panel-heading")

            yield Label("Activity Scope:")
            yield Select(
                [
                    ("All Activity", "all"),
                    ("Following Only", "following"),
                    ("Community Only", "general"),
                ],
                value=self._scope,
                allow_blank=False,
                id="modal-feed-scope",
            )

            yield Label("Movie Title:")
            yield Input(
                value=self._movie_title,
                placeholder="Type to search movie title...",
                id="modal-feed-movie-title",
            )

            with Horizontal(classes="inline-fields-row filter-modal-row"):
                with Vertical(classes="inline-field-col"):
                    yield Label("Start Date (YYYY-MM-DD):")
                    yield Input(
                        value=self._start_date,
                        placeholder="e.g. 2026-01-01",
                        id="modal-feed-start-date",
                    )
                with Vertical(classes="inline-field-col inline-field-col-last"):
                    yield Label("End Date (YYYY-MM-DD):")
                    yield Input(
                        value=self._end_date,
                        placeholder="e.g. 2026-12-31",
                        id="modal-feed-end-date",
                    )

            with Horizontal(id="feed-filters-actions", classes="modal-actions"):
                yield Button("Apply Filters", variant="success", id="btn-feed-filters-apply")
                yield Button("Reset", variant="warning", id="btn-feed-filters-reset")
                yield Button("Cancel [Esc]", variant="default", id="btn-feed-filters-cancel")

        # Floating overlay list (outside modal layout)
        yield ListView(id="feed-movie-suggestions", classes="filter-suggestions-list")

    def on_mount(self) -> None:
        self.query_one("#feed-movie-suggestions", ListView).display = False
        self.query_one("#modal-feed-movie-title", Input).focus()

    def _position_overlay(self, lv: ListView, inp: Input) -> None:
        reg = inp.region
        lv.styles.width = max(24, reg.width)
        lv.styles.offset = (reg.x, reg.y + reg.height)

    @on(events.DescendantFocus)
    def _on_descendant_focus(self, event: events.DescendantFocus) -> None:
        lv = self.query_one("#feed-movie-suggestions", ListView)
        if not lv.display:
            return
        widget = event.widget
        if widget.id == "modal-feed-movie-title" or widget is lv or lv in widget.ancestors:
            return
        lv.display = False

    @on(Input.Changed, "#modal-feed-movie-title")
    def _on_movie_input_changed(self, event: Input.Changed) -> None:
        if self._suppress_debounce:
            return
        if self._debounce_timer is not None:
            self._debounce_timer.stop()
        q = event.value.strip()
        if not q:
            lv = self.query_one("#feed-movie-suggestions", ListView)
            lv.clear()
            lv.display = False
            return
        self._debounce_timer = self.set_timer(0.4, lambda: self._search_movies_worker(q))

    @work(thread=True, exclusive=True, group="feed-movie-debounce")
    def _search_movies_worker(self, query: str) -> None:
        worker = get_current_worker()
        try:
            mongo = MongoConnection()
            db = mongo.database if mongo.initialized else None
        except Exception:
            db = None
        movies = CatalogService().search_movies_local(db, query, limit=8)
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_movie_suggestions, movies)

    def _render_movie_suggestions(self, movies: List[MovieSummary]) -> None:
        lv = self.query_one("#feed-movie-suggestions", ListView)
        inp = self.query_one("#modal-feed-movie-title", Input)
        lv.clear()
        if not movies:
            lv.display = False
            return
        for m in movies:
            year_str = str(m.release_year) if m.release_year else "—"
            rating_str = f"★ {m.rating:.1f}" if m.rating else "★ —"
            short_title = _truncate_movie_title(m.title)
            lv.append(
                ListItem(
                    Label(f"{short_title} [dim]({year_str})[/]  [bold #f0883e]{rating_str}[/]"),
                    name=m.title,
                )
            )
        self._position_overlay(lv, inp)
        lv.display = True

    @on(ListView.Selected, "#feed-movie-suggestions")
    def _on_movie_suggestion_selected(self, event: ListView.Selected) -> None:
        chosen = event.item.name or ""
        if chosen:
            self._suppress_debounce = True
            try:
                self.query_one("#modal-feed-movie-title", Input).value = chosen
            finally:
                self._suppress_debounce = False
        self.query_one("#feed-movie-suggestions", ListView).display = False
        self.query_one("#modal-feed-movie-title", Input).focus()

    @on(Button.Pressed, "#btn-feed-filters-apply")
    @on(Input.Submitted)
    def _on_apply(self) -> None:
        scope_val = self.query_one("#modal-feed-scope", Select).value
        self.dismiss(
            {
                "scope": str(scope_val) if scope_val is not Select.BLANK else "all",
                "movie_title": self.query_one("#modal-feed-movie-title", Input).value.strip(),
                "start_date": self.query_one("#modal-feed-start-date", Input).value.strip(),
                "end_date": self.query_one("#modal-feed-end-date", Input).value.strip(),
            }
        )

    @on(Button.Pressed, "#btn-feed-filters-reset")
    def _on_reset(self) -> None:
        self.dismiss(
            {
                "scope": "all",
                "movie_title": "",
                "start_date": "",
                "end_date": "",
            }
        )

    @on(Button.Pressed, "#btn-feed-filters-cancel")
    def action_cancel(self) -> None:
        lv = self.query_one("#feed-movie-suggestions", ListView)
        if lv.display:
            lv.display = False
            return
        self.dismiss(None)


class HomeFiltersModal(BaseModal[Optional[Dict[str, str]]]):
    """Modal dialog for filtering Home movies with Genre Select and floating debounced Actor/Director search."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=True),
    ]

    def __init__(self, filters: Optional[Dict[str, str]] = None) -> None:
        super().__init__()
        self._filters = dict(filters or {})
        self._actor_timer: Optional[Timer] = None
        self._director_timer: Optional[Timer] = None
        self._suppress_debounce: bool = False

    def compose(self) -> ComposeResult:
        f = self._filters
        valid_genres = {val for _, val in GENRE_FILTER_OPTIONS}
        cur_genre = f.get("genre", "")
        if cur_genre not in valid_genres:
            cur_genre = ""

        with Vertical(id="home-filters-modal-card", classes="modal-card"):
            yield Static("[bold #58a6ff]⚙️ HOME CATALOG FILTERS[/]", classes="panel-heading")

            with Horizontal(classes="inline-fields-row filter-modal-row"):
                with Vertical(classes="inline-field-col"):
                    yield Label("Genre:")
                    yield Select(
                        GENRE_FILTER_OPTIONS,
                        value=cur_genre,
                        allow_blank=False,
                        id="modal-home-genre",
                    )
                with Vertical(classes="inline-field-col inline-field-col-last"):
                    yield Label("Min Rating (0.5 - 5.0):")
                    yield Input(
                        value=f.get("min_rating", ""),
                        placeholder="e.g. 4.0",
                        id="modal-home-min-rating",
                    )

            with Horizontal(classes="inline-fields-row filter-modal-row"):
                with Vertical(classes="inline-field-col"):
                    yield Label("Actor:")
                    yield Input(
                        value=f.get("actor", ""),
                        placeholder="Type to search actor...",
                        id="modal-home-actor",
                    )
                with Vertical(classes="inline-field-col inline-field-col-last"):
                    yield Label("Director:")
                    yield Input(
                        value=f.get("director", ""),
                        placeholder="Type to search director...",
                        id="modal-home-director",
                    )

            with Horizontal(classes="inline-fields-row filter-modal-row"):
                with Vertical(classes="inline-field-col"):
                    yield Label("Year From:")
                    yield Input(
                        value=f.get("year_from", ""),
                        placeholder="e.g. 1995",
                        id="modal-home-year-from",
                    )
                with Vertical(classes="inline-field-col inline-field-col-last"):
                    yield Label("Year To:")
                    yield Input(
                        value=f.get("year_to", ""),
                        placeholder="e.g. 2025",
                        id="modal-home-year-to",
                    )

            with Horizontal(classes="inline-fields-row filter-modal-row"):
                with Vertical(classes="inline-field-col"):
                    yield Label("Country:")
                    yield Input(
                        value=f.get("country", ""),
                        placeholder="e.g. USA, Mexico",
                        id="modal-home-country",
                    )
                with Vertical(classes="inline-field-col inline-field-col-last"):
                    yield Label("Language:")
                    yield Input(
                        value=f.get("language", ""),
                        placeholder="e.g. en, es",
                        id="modal-home-language",
                    )

            with Horizontal(id="home-filters-actions", classes="modal-actions"):
                yield Button("Apply Filters", variant="success", id="btn-home-filters-apply")
                yield Button("Reset", variant="warning", id="btn-home-filters-reset")
                yield Button("Cancel [Esc]", variant="default", id="btn-home-filters-cancel")

        # Floating overlay suggestion lists (outside modal layout)
        yield ListView(id="home-actor-suggestions", classes="filter-suggestions-list")
        yield ListView(id="home-director-suggestions", classes="filter-suggestions-list")

    def on_mount(self) -> None:
        self.query_one("#home-actor-suggestions", ListView).display = False
        self.query_one("#home-director-suggestions", ListView).display = False
        self.query_one("#modal-home-genre", Select).focus()

    def _position_overlay(self, lv: ListView, inp: Input) -> None:
        reg = inp.region
        lv.styles.width = max(24, reg.width)
        lv.styles.offset = (reg.x, reg.y + reg.height)

    @on(events.DescendantFocus)
    def _on_descendant_focus(self, event: events.DescendantFocus) -> None:
        widget = event.widget
        actor_lv = self.query_one("#home-actor-suggestions", ListView)
        if actor_lv.display and not (
            widget.id == "modal-home-actor"
            or widget is actor_lv
            or actor_lv in widget.ancestors
        ):
            actor_lv.display = False

        dir_lv = self.query_one("#home-director-suggestions", ListView)
        if dir_lv.display and not (
            widget.id == "modal-home-director"
            or widget is dir_lv
            or dir_lv in widget.ancestors
        ):
            dir_lv.display = False

    @on(Input.Changed, "#modal-home-actor")
    def _on_actor_changed(self, event: Input.Changed) -> None:
        if self._suppress_debounce:
            return
        self.query_one("#home-director-suggestions", ListView).display = False
        if self._actor_timer is not None:
            self._actor_timer.stop()
        q = event.value.strip()
        if not q:
            lv = self.query_one("#home-actor-suggestions", ListView)
            lv.clear()
            lv.display = False
            return
        self._actor_timer = self.set_timer(
            0.4,
            lambda: self._search_people_worker(
                "actors", "#home-actor-suggestions", "#modal-home-actor", q
            ),
        )

    @on(Input.Changed, "#modal-home-director")
    def _on_director_changed(self, event: Input.Changed) -> None:
        if self._suppress_debounce:
            return
        self.query_one("#home-actor-suggestions", ListView).display = False
        if self._director_timer is not None:
            self._director_timer.stop()
        q = event.value.strip()
        if not q:
            lv = self.query_one("#home-director-suggestions", ListView)
            lv.clear()
            lv.display = False
            return
        self._director_timer = self.set_timer(
            0.4,
            lambda: self._search_people_worker(
                "directors", "#home-director-suggestions", "#modal-home-director", q
            ),
        )

    @work(thread=True, exclusive=False)
    def _search_people_worker(
        self,
        collection: str,
        list_id: str,
        input_id: str,
        query: str,
    ) -> None:
        worker = get_current_worker()
        results: List[Tuple[str, str, str]] = []
        try:
            mongo = MongoConnection()
            if mongo.initialized and mongo.database is not None:
                rx = {"$regex": re.escape(query), "$options": "i"}
                for doc in mongo.database[collection].find(
                    {"name": rx},
                    {"name": 1, "nationality": 1, "birth_year": 1},
                ).limit(8):
                    n = str(doc.get("name") or "").strip()
                    if n:
                        nat = str(doc.get("nationality") or "").strip()
                        byear = str(doc.get("birth_year") or "").strip()
                        results.append((n, nat, byear))
        except Exception:
            pass
        if not worker.is_cancelled:
            self.app.call_from_thread(
                self._render_person_suggestions, list_id, input_id, results
            )

    def _render_person_suggestions(
        self,
        list_id: str,
        input_id: str,
        results: List[Tuple[str, str, str]],
    ) -> None:
        lv = self.query_one(list_id, ListView)
        inp = self.query_one(input_id, Input)
        lv.clear()
        if not results:
            lv.display = False
            return
        for name, nat, byear in results:
            short_name = _truncate_person_name(name)
            meta_parts = [p for p in (nat, byear) if p]
            meta_str = f" [dim]({' · '.join(meta_parts)})[/]" if meta_parts else ""
            lv.append(ListItem(Label(f"{short_name}{meta_str}"), name=name))
        self._position_overlay(lv, inp)
        lv.display = True

    @on(ListView.Selected, "#home-actor-suggestions")
    def _on_actor_selected(self, event: ListView.Selected) -> None:
        chosen = event.item.name or ""
        if chosen:
            self._suppress_debounce = True
            try:
                self.query_one("#modal-home-actor", Input).value = chosen
            finally:
                self._suppress_debounce = False
        self.query_one("#home-actor-suggestions", ListView).display = False
        self.query_one("#modal-home-actor", Input).focus()

    @on(ListView.Selected, "#home-director-suggestions")
    def _on_director_selected(self, event: ListView.Selected) -> None:
        chosen = event.item.name or ""
        if chosen:
            self._suppress_debounce = True
            try:
                self.query_one("#modal-home-director", Input).value = chosen
            finally:
                self._suppress_debounce = False
        self.query_one("#home-director-suggestions", ListView).display = False
        self.query_one("#modal-home-director", Input).focus()

    @on(Button.Pressed, "#btn-home-filters-apply")
    @on(Input.Submitted)
    def _on_apply(self) -> None:
        genre_val = self.query_one("#modal-home-genre", Select).value
        self.dismiss(
            {
                "genre": str(genre_val) if genre_val is not Select.BLANK else "",
                "min_rating": self.query_one("#modal-home-min-rating", Input).value.strip(),
                "actor": self.query_one("#modal-home-actor", Input).value.strip(),
                "director": self.query_one("#modal-home-director", Input).value.strip(),
                "year_from": self.query_one("#modal-home-year-from", Input).value.strip(),
                "year_to": self.query_one("#modal-home-year-to", Input).value.strip(),
                "country": self.query_one("#modal-home-country", Input).value.strip(),
                "language": self.query_one("#modal-home-language", Input).value.strip(),
            }
        )

    @on(Button.Pressed, "#btn-home-filters-reset")
    def _on_reset(self) -> None:
        self.dismiss({})

    @on(Button.Pressed, "#btn-home-filters-cancel")
    def action_cancel(self) -> None:
        for lid in ("#home-actor-suggestions", "#home-director-suggestions"):
            lv = self.query_one(lid, ListView)
            if lv.display:
                lv.display = False
                return
        self.dismiss(None)
