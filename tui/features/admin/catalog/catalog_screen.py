"""
Dedicated Admin Catalog Inspector Screen (`AdminCatalogScreen`)
(tui/screens/admin_catalog.py).

Independent full-screen inspector for Actors, Directors, and Users sharing the
exact same master-detail layout and styling as `AdminMoviesScreen`:
- Top bar: `ADMIN ACTORS › Name` / `ADMIN DIRECTORS › Name` / `ADMIN USERS › @username`
- Left panel: integrated filter Input inside `ALL ACTORS` / `ALL DIRECTORS` / `ALL USERS`
- Right panel: Title ABOVE centered avatar/photo, IDs, Edit/Delete actions,
  metadata/bio, and (for Users) interactive carousels for Created Lists,
  Watched Movies, Liked Movies, and Reviews Written.
"""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from bson import ObjectId
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Center, Horizontal, Vertical, VerticalScroll
from textual.events import Resize
from textual.screen import Screen
from textual.widgets import Button, Input, Label, ListItem, ListView, Static
from textual.worker import get_current_worker

from databases.mongodb import MongoConnection
from services.user.AuthService import AuthService
from services.movies.CatalogService import MovieSummary
from services.movies.TMDBService import TMDBService
from tui.features.admin.modals import AdminEditModal
from tui.shared.modals import ConfirmModal
from tui.features.admin.catalog.entity_screen import AdminEntityScreen, ClickableReviewCard
from tui.shared.widgets.toast import show_error_toast, show_success_toast
from tui.shared.widgets.movie_card import MovieCard
from tui.shared.widgets.person_card import populate_carousel_bar
from tui.shared.widgets.poster import PosterImage


_KIND_META = {
    "actor": ("ADMIN ACTORS", "ALL ACTORS", "Filter actors by name...", "Actor"),
    "director": ("ADMIN DIRECTORS", "ALL DIRECTORS", "Filter directors by name...", "Director"),
    "user": ("ADMIN USERS", "ALL USERS", "Filter users by username...", "User"),
}


class AdminCatalogScreen(Screen[bool]):
    """Independent master-detail admin screen for Actors, Directors, or Users."""

    BINDINGS = [
        Binding("escape", "go_back", "Back", show=True, priority=True),
    ]

    def __init__(self, kind: Literal["actor", "director", "user"]) -> None:
        super().__init__()
        self._kind: Literal["actor", "director", "user"] = kind
        self._changed: bool = False
        self._items_cache: List[Dict[str, Any]] = []
        self._items_filtered: List[Dict[str, Any]] = []
        self._current_doc: Optional[Dict[str, Any]] = None

        # User-specific interactive relations
        self._user_lists: List[Dict[str, Any]] = []
        self._selected_list_movies: List[MovieSummary] = []
        self._watched_movies: List[MovieSummary] = []
        self._liked_movies: List[MovieSummary] = []
        self._reviews: List[Dict[str, Any]] = []
        self._list_offset: int = 0
        self._watched_offset: int = 0
        self._liked_offset: int = 0
        self._rev_offset: int = 0

    def compose(self) -> ComposeResult:
        topbar_prefix, list_heading, filter_placeholder, singular = _KIND_META[self._kind]

        yield Static(
            f"[bold #58a6ff]{topbar_prefix}[/]  ›  [bold]Catalog[/]",
            id="top-bar",
        )
        with Vertical(id="admin-movies-browser"):
            with Horizontal(classes="detail-top-actions"):
                yield Button("◀ Back [Esc]", variant="default", id="btn-admin-cat-back")

            with Horizontal(id="admin-movies-split"):
                with Vertical(id="admin-movies-list-pane"):
                    yield Static(list_heading, classes="panel-heading")
                    yield Input(
                        placeholder=filter_placeholder,
                        id="inp-admin-movies-filter",
                    )
                    yield ListView(id="admin-movies-listview")

                with VerticalScroll(id="admin-movies-preview-pane"):
                    with Vertical(id="admin-movie-hero-row"):
                        yield Static("", id="admin-movie-title-line")
                        with Center(id="admin-movie-poster-wrap"):
                            yield PosterImage(
                                poster_url="",
                                title=singular,
                                cells_width=18,
                                cells_height=12,
                                size="w185",
                                kind="person",
                                id="admin-movie-poster",
                            )
                        yield Static("", id="admin-movie-ids-line")
                        with Horizontal(id="admin-movie-actions-row"):
                            yield Button(f"Edit {singular}", variant="primary", id="btn-admin-cat-edit")
                            yield Button(f"Delete {singular}", variant="error", id="btn-admin-cat-delete")

                    yield Static(
                        f"[dim]Select a {singular.lower()} from the list to inspect details.[/]",
                        id="admin-movie-preview-body",
                    )

                    if self._kind == "user":
                        with Vertical(id="ae-lists-section"):
                            yield Static("CREATED LISTS", id="ac-lists-heading", classes="panel-heading")
                            with Horizontal(id="ae-lists-split"):
                                yield ListView(id="ac-lists-listview")
                                with Vertical(id="ae-list-movies-col"):
                                    yield Static("", id="ac-selected-list-info")
                                    with Horizontal(classes="carousel-row"):
                                        yield Button("<", id="btn-ac-listm-prev", classes="carousel-nav-btn")
                                        yield Horizontal(id="ac-listm-bar", classes="chips-bar")
                                        yield Button(">", id="btn-ac-listm-next", classes="carousel-nav-btn")

                        yield Static("WATCHED MOVIES", id="ac-watched-heading", classes="panel-heading")
                        with Horizontal(classes="carousel-row"):
                            yield Button("<", id="btn-ac-watched-prev", classes="carousel-nav-btn")
                            yield Horizontal(id="ac-watched-bar", classes="chips-bar")
                            yield Button(">", id="btn-ac-watched-next", classes="carousel-nav-btn")

                        yield Static("LIKED MOVIES", id="ac-liked-heading", classes="panel-heading")
                        with Horizontal(classes="carousel-row"):
                            yield Button("<", id="btn-ac-liked-prev", classes="carousel-nav-btn")
                            yield Horizontal(id="ac-liked-bar", classes="chips-bar")
                            yield Button(">", id="btn-ac-liked-next", classes="carousel-nav-btn")

                        yield Static("REVIEWS WRITTEN", id="ac-reviews-heading", classes="panel-heading")
                        with Horizontal(classes="carousel-row"):
                            yield Button("<", id="btn-ac-rev-prev", classes="carousel-nav-btn review-carousel-nav-btn")
                            yield Horizontal(id="ac-rev-bar", classes="chips-bar")
                            yield Button(">", id="btn-ac-rev-next", classes="carousel-nav-btn review-carousel-nav-btn")

    def on_mount(self) -> None:
        self._load_items_worker()

    @on(Button.Pressed, "#btn-admin-cat-back")
    def action_go_back(self) -> None:
        self.dismiss(self._changed)

    @on(Input.Changed, "#inp-admin-movies-filter")
    def _on_filter_changed(self, event: Input.Changed) -> None:
        self._apply_filter(event.value)

    def _get_db(self):
        mongo = MongoConnection()
        if mongo.initialized and mongo.database is not None:
            return mongo.database
        return None

    def _doc_to_summary(self, m: Dict[str, Any]) -> MovieSummary:
        return MovieSummary(
            movie_id=str(m.get("_id") or ""),
            title=str(m.get("title") or "Untitled"),
            release_year=int(m.get("release_year") or 0),
            rating=float(m.get("rating") or 0.0),
            poster_url=str(m.get("poster_url") or ""),
            genres=list(m.get("genres") or []),
            impact_score=float(m.get("impact_score") or 0.0),
        )

    @work(thread=True, exclusive=True, group="admin-cat-list")
    def _load_items_worker(self) -> None:
        worker = get_current_worker()
        docs: List[Dict[str, Any]] = []
        db = self._get_db()
        if db is not None:
            try:
                if self._kind in ("actor", "director"):
                    col = "actors" if self._kind == "actor" else "directors"
                    for doc in db[col].find({}, {"name": 1, "nationality": 1, "birth_year": 1}).sort("name", 1):
                        docs.append(
                            {
                                "id": str(doc["_id"]),
                                "label": str(doc.get("name") or "Unknown"),
                                "sub": str(doc.get("nationality") or ""),
                            }
                        )
                else:
                    for doc in db["users"].find({}, {"username": 1, "role": 1}).sort("username", 1):
                        docs.append(
                            {
                                "id": str(doc["_id"]),
                                "label": str(doc.get("username") or "user"),
                                "sub": str(doc.get("role") or "user"),
                            }
                        )
            except Exception:
                pass
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_items_list, docs)

    def _render_items_list(self, docs: List[Dict[str, Any]]) -> None:
        self._items_cache = docs
        self._apply_filter(self.query_one("#inp-admin-movies-filter", Input).value)

    def _apply_filter(self, query_text: str) -> None:
        needle = (query_text or "").strip().lstrip("@").lower()
        filtered = (
            [i for i in self._items_cache if needle in i["label"].lower()]
            if needle
            else list(self._items_cache)
        )
        self._items_filtered = filtered
        lv = self.query_one("#admin-movies-listview", ListView)
        lv.clear()

        for item in filtered:
            if self._kind == "user":
                role_badge = " [bold #d2a8ff]admin[/]" if item["sub"] == "admin" else ""
                lv.append(ListItem(Label(f"[bold]@{item['label']}[/]{role_badge}")))
            else:
                words = item["label"].split()
                short_name = " ".join(words[:2]) + ("..." if len(words) > 2 else "")
                nat = f" [dim]({item['sub']})[/]" if item["sub"] else ""
                lv.append(ListItem(Label(f"[bold]{short_name}[/]{nat}")))

        topbar_prefix = _KIND_META[self._kind][0]
        if filtered:
            lv.index = 0
            self._load_detail_worker(filtered[0]["id"])
        else:
            self._current_doc = None
            self.query_one("#top-bar", Static).update(
                f"[bold #58a6ff]{topbar_prefix}[/]  ›  [bold]No matches[/]"
            )
            self.query_one("#admin-movie-preview-body", Static).update(
                "[dim]No records match the current filter.[/]"
            )

    @on(ListView.Highlighted, "#admin-movies-listview")
    def _on_item_highlighted(self, _event: ListView.Highlighted) -> None:
        lv = self.query_one("#admin-movies-listview", ListView)
        if lv.index is not None and 0 <= lv.index < len(self._items_filtered):
            self._load_detail_worker(self._items_filtered[lv.index]["id"])

    @on(ListView.Selected, "#admin-movies-listview")
    def _on_item_selected(self, _event: ListView.Selected) -> None:
        lv = self.query_one("#admin-movies-listview", ListView)
        if lv.index is not None and 0 <= lv.index < len(self._items_filtered):
            self._load_detail_worker(self._items_filtered[lv.index]["id"])

    @work(thread=True, exclusive=True, group="admin-cat-detail")
    def _load_detail_worker(self, doc_id: str) -> None:
        worker = get_current_worker()
        db = self._get_db()
        doc: Optional[Dict[str, Any]] = None
        user_lists: List[Dict[str, Any]] = []
        watched_movies: List[MovieSummary] = []
        liked_movies: List[MovieSummary] = []
        reviews: List[Dict[str, Any]] = []

        if db is not None and ObjectId.is_valid(doc_id):
            try:
                oid = ObjectId(doc_id)
                if self._kind in ("actor", "director"):
                    col = "actors" if self._kind == "actor" else "directors"
                    doc = db[col].find_one({"_id": oid})
                else:
                    doc = db["users"].find_one({"_id": oid})
                    if doc is not None:
                        uname = str(doc.get("username") or "")
                        w_titles = [
                            str(w.get("title") or "")
                            for w in (doc.get("watched_movies") or [])
                            if isinstance(w, dict) and w.get("title")
                        ]
                        w_oids = [
                            w.get("id")
                            for w in (doc.get("watched_movies") or [])
                            if isinstance(w, dict) and w.get("id")
                        ]
                        if w_oids or w_titles:
                            for m in db["movies"].find(
                                {"$or": [{"_id": {"$in": w_oids}}, {"title": {"$in": w_titles}}]}
                            ).limit(30):
                                watched_movies.append(self._doc_to_summary(m))

                        for m in db["movies"].find({"liked_by": uname}).sort("impact_score", -1).limit(30):
                            liked_movies.append(self._doc_to_summary(m))

                        raw_lists = list(doc.get("lists") or [])
                        all_oids, all_titles = [], []
                        for lst in raw_lists:
                            for item in (lst.get("movies") or []):
                                if isinstance(item, dict):
                                    if item.get("id"):
                                        all_oids.append(item["id"])
                                    if item.get("title"):
                                        all_titles.append(item["title"])
                                elif item:
                                    all_titles.append(str(item))
                        by_id: Dict[str, MovieSummary] = {}
                        by_title: Dict[str, MovieSummary] = {}
                        if all_oids or all_titles:
                            for m in db["movies"].find(
                                {"$or": [{"_id": {"$in": all_oids}}, {"title": {"$in": all_titles}}]}
                            ):
                                ms = self._doc_to_summary(m)
                                by_id[ms.movie_id] = ms
                                by_title[ms.title.lower()] = ms
                        for lst in raw_lists:
                            resolved: List[MovieSummary] = []
                            for item in (lst.get("movies") or []):
                                if isinstance(item, dict):
                                    ms = by_id.get(str(item.get("id") or "")) or by_title.get(
                                        str(item.get("title") or "").lower()
                                    )
                                    if ms:
                                        resolved.append(ms)
                                elif item:
                                    ms = by_title.get(str(item).lower())
                                    if ms:
                                        resolved.append(ms)
                            user_lists.append(
                                {
                                    "name": str(lst.get("name") or "Untitled List"),
                                    "description": str(lst.get("description") or "").strip(),
                                    "movies": resolved,
                                }
                            )

                        reviews = list(
                            db["reviews"].find({"owner.username": uname}).sort("created_at", -1).limit(30)
                        )
            except Exception:
                pass

        if not worker.is_cancelled:
            self.app.call_from_thread(
                self._render_detail,
                doc,
                user_lists,
                watched_movies,
                liked_movies,
                reviews,
            )

    def _render_detail(
        self,
        doc: Optional[Dict[str, Any]],
        user_lists: List[Dict[str, Any]],
        watched_movies: List[MovieSummary],
        liked_movies: List[MovieSummary],
        reviews: List[Dict[str, Any]],
    ) -> None:
        self._current_doc = doc
        topbar_prefix, _, _, singular = _KIND_META[self._kind]
        title_line = self.query_one("#admin-movie-title-line", Static)
        ids_line = self.query_one("#admin-movie-ids-line", Static)
        poster = self.query_one("#admin-movie-poster", PosterImage)
        body = self.query_one("#admin-movie-preview-body", Static)

        if not doc:
            poster.set_poster("", singular)
            title_line.update("")
            ids_line.update("")
            body.update(f"[bold #f85149]Could not load {singular.lower()} details.[/]")
            return

        if self._kind in ("actor", "director"):
            name = str(doc.get("name") or "Unknown")
            purl = str(doc.get("poster_url") or doc.get("profile_url") or "")
            if not purl and doc.get("tmdb_profile_path"):
                purl = TMDBService().build_image_url(str(doc["tmdb_profile_path"]), "w185")
            self.query_one("#top-bar", Static).update(
                f"[bold #58a6ff]{topbar_prefix}[/]  ›  [bold]{name}[/]"
            )
            title_line.update(f"[bold #58a6ff]{name}[/] [dim]({singular})[/]")
            poster.set_poster(purl, name)
            ids_line.update(f"[dim]MongoDB _id: {doc.get('_id')}[/]")
            body.update(
                "[bold #79c0ff]Biography & Metadata[/]\n\n"
                f"  • [bold]Birth Year:[/] {doc.get('birth_year') or '—'}\n\n"
                f"  • [bold]Nationality:[/] {doc.get('nationality') or '—'}\n\n"
                f"  • [bold]Active:[/] {'Yes' if doc.get('is_active', True) else 'No'}\n\n"
                f"  • [bold]Bio:[/] {str(doc.get('bio') or 'No biography available.').strip()}"
            )
            return

        # User detail
        uname = str(doc.get("username") or "user")
        role = str(doc.get("role") or "user")
        self.query_one("#top-bar", Static).update(
            f"[bold #58a6ff]{topbar_prefix}[/]  ›  [bold]@{uname}[/]"
        )
        title_line.update(f"[bold #58a6ff]@{uname}[/] [dim]({role})[/]")
        poster.set_poster(str(doc.get("avatar_url") or ""), uname)
        ids_line.update(f"[dim]MongoDB _id: {doc.get('_id')}  │  Email: {doc.get('email') or '—'}[/]")
        created = doc.get("created_at")
        created_str = created.strftime("%Y-%m-%d %H:%M UTC") if isinstance(created, datetime) else "—"
        body.update(
            "[bold #79c0ff]Account Summary[/]\n\n"
            f"  • [bold]Role:[/] {role}   │   [bold]Joined:[/] {created_str}\n\n"
            f"  • [bold]Lists:[/] {len(user_lists)}   │   "
            f"[bold]Watched:[/] {len(watched_movies)}   │   "
            f"[bold]Liked:[/] {len(liked_movies)}   │   "
            f"[bold]Reviews:[/] {len(reviews)}\n\n"
            f"  • [bold]Bio:[/] {str(doc.get('bio') or 'No bio.').strip()}"
        )

        self._user_lists = user_lists
        self._watched_movies = watched_movies
        self._liked_movies = liked_movies
        self._reviews = reviews
        self._list_offset = 0
        self._watched_offset = 0
        self._liked_offset = 0
        self._rev_offset = 0

        self.query_one("#ac-lists-heading", Static).update(f"CREATED LISTS ({len(user_lists)})")
        self.query_one("#ac-watched-heading", Static).update(f"WATCHED MOVIES ({len(watched_movies)})")
        self.query_one("#ac-liked-heading", Static).update(f"LIKED MOVIES ({len(liked_movies)})")
        self.query_one("#ac-reviews-heading", Static).update(f"REVIEWS WRITTEN ({len(reviews)})")

        lv = self.query_one("#ac-lists-listview", ListView)
        lv.clear()
        for lst in user_lists:
            lv.append(ListItem(Label(f"[bold]{lst['name']}[/] [dim]({len(lst['movies'])})[/]")))
        if user_lists:
            lv.index = 0
            self._select_user_list(0)
        else:
            self._selected_list_movies = []
            self.query_one("#ac-selected-list-info", Static).update("[dim]User has no lists.[/]")
            self._render_user_carousels()

    def _select_user_list(self, idx: int) -> None:
        if 0 <= idx < len(self._user_lists):
            lst = self._user_lists[idx]
            desc = lst["description"] or "[dim]No description[/]"
            self.query_one("#ac-selected-list-info", Static).update(
                f"[bold #d2a8ff]{lst['name']}[/] — {desc}"
            )
            self._selected_list_movies = lst["movies"]
            self._list_offset = 0
            self._render_user_carousels()

    @on(ListView.Highlighted, "#ac-lists-listview")
    def _on_user_list_hl(self, _event: ListView.Highlighted) -> None:
        lv = self.query_one("#ac-lists-listview", ListView)
        if lv.index is not None:
            self._select_user_list(lv.index)

    @on(ListView.Selected, "#ac-lists-listview")
    def _on_user_list_sel(self, _event: ListView.Selected) -> None:
        lv = self.query_one("#ac-lists-listview", ListView)
        if lv.index is not None:
            self._select_user_list(lv.index)

    def _cards_per_row(self, card_w: int = 23) -> int:
        try:
            w = self.size.width or self.app.size.width
        except Exception:
            w = 0
        if not w:
            return 2
        return max(1, max(card_w, w - 62) // card_w)

    def _render_movie_bar(
        self,
        items: List[MovieSummary],
        offset: int,
        bar_id: str,
        prev_id: str,
        next_id: str,
        empty_msg: str,
    ) -> None:
        per_row = self._cards_per_row(23)
        bar = self.query_one(bar_id, Horizontal)
        prev_b = self.query_one(prev_id, Button)
        next_b = self.query_one(next_id, Button)
        if not items:
            bar.remove_children()
            bar.mount(Static(f"[dim]{empty_msg}[/]", classes="empty-inline-msg"))
            prev_b.display = False
            next_b.display = False
            return
        needs = len(items) > per_row
        prev_b.display = needs
        next_b.display = needs
        prev_b.disabled = offset <= 0
        next_b.disabled = offset + per_row >= len(items)
        cards = [MovieCard(m) for m in items[offset : offset + per_row]]
        populate_carousel_bar(bar, cards, per_row)

    def _render_user_carousels(self) -> None:
        if self._kind != "user":
            return
        self._render_movie_bar(
            self._selected_list_movies, self._list_offset,
            "#ac-listm-bar", "#btn-ac-listm-prev", "#btn-ac-listm-next",
            "This list has no movies.",
        )
        self._render_movie_bar(
            self._watched_movies, self._watched_offset,
            "#ac-watched-bar", "#btn-ac-watched-prev", "#btn-ac-watched-next",
            "No watched movies.",
        )
        self._render_movie_bar(
            self._liked_movies, self._liked_offset,
            "#ac-liked-bar", "#btn-ac-liked-prev", "#btn-ac-liked-next",
            "No liked movies.",
        )
        rev_per_row = self._cards_per_row(44)
        bar = self.query_one("#ac-rev-bar", Horizontal)
        prev_b = self.query_one("#btn-ac-rev-prev", Button)
        next_b = self.query_one("#btn-ac-rev-next", Button)
        if not self._reviews:
            bar.remove_children()
            bar.mount(Static("[dim]No reviews written.[/]", classes="empty-inline-msg"))
            prev_b.display = False
            next_b.display = False
            return
        needs = len(self._reviews) > rev_per_row
        prev_b.display = needs
        next_b.display = needs
        prev_b.disabled = self._rev_offset <= 0
        next_b.disabled = self._rev_offset + rev_per_row >= len(self._reviews)
        cards = []
        for rev in self._reviews[self._rev_offset : self._rev_offset + rev_per_row]:
            mtitle = str((rev.get("movie") or {}).get("title") or "Movie")
            rating = float(rev.get("rating") or 0.0)
            likes = int(rev.get("likes") or 0)
            content = str(rev.get("content") or "").strip() or "[dim](No text)[/]"
            if len(content) > 140:
                content = f"{content[:137]}..."
            cards.append(
                ClickableReviewCard(
                    str(rev.get("_id") or ""),
                    Horizontal(
                        Static(f"[bold #79c0ff]{mtitle}[/]", classes="review-movie-title-link"),
                        Static(
                            f"  [bold #f0883e]★ {rating:.1f}[/]  [bold #3fb950]♥ {likes}[/]",
                            classes="review-card-meta",
                        ),
                        classes="review-card-header",
                    ),
                    Static(content, classes="review-item-body"),
                    classes="review-item-card admin-clickable-card",
                )
            )
        populate_carousel_bar(bar, cards, rev_per_row, empty_slot_class="carousel-review-empty-slot")

    @on(Button.Pressed, "#btn-ac-listm-prev")
    def _on_listm_prev(self) -> None:
        if self._list_offset > 0:
            self._list_offset -= 1
            self._render_user_carousels()

    @on(Button.Pressed, "#btn-ac-listm-next")
    def _on_listm_next(self) -> None:
        if self._list_offset + self._cards_per_row(23) < len(self._selected_list_movies):
            self._list_offset += 1
            self._render_user_carousels()

    @on(Button.Pressed, "#btn-ac-watched-prev")
    def _on_watched_prev(self) -> None:
        if self._watched_offset > 0:
            self._watched_offset -= 1
            self._render_user_carousels()

    @on(Button.Pressed, "#btn-ac-watched-next")
    def _on_watched_next(self) -> None:
        if self._watched_offset + self._cards_per_row(23) < len(self._watched_movies):
            self._watched_offset += 1
            self._render_user_carousels()

    @on(Button.Pressed, "#btn-ac-liked-prev")
    def _on_liked_prev(self) -> None:
        if self._liked_offset > 0:
            self._liked_offset -= 1
            self._render_user_carousels()

    @on(Button.Pressed, "#btn-ac-liked-next")
    def _on_liked_next(self) -> None:
        if self._liked_offset + self._cards_per_row(23) < len(self._liked_movies):
            self._liked_offset += 1
            self._render_user_carousels()

    @on(Button.Pressed, "#btn-ac-rev-prev")
    def _on_rev_prev(self) -> None:
        if self._rev_offset > 0:
            self._rev_offset -= 1
            self._render_user_carousels()

    @on(Button.Pressed, "#btn-ac-rev-next")
    def _on_rev_next(self) -> None:
        if self._rev_offset + self._cards_per_row(44) < len(self._reviews):
            self._rev_offset += 1
            self._render_user_carousels()

    def on_resize(self, _event: Resize) -> None:
        if self._kind == "user" and self._current_doc is not None:
            self._render_user_carousels()

    @on(MovieCard.Selected)
    def _on_movie_selected(self, event: MovieCard.Selected) -> None:
        def _after(status: Optional[str]) -> None:
            if status in ("updated", "deleted") and self._current_doc is not None:
                self._changed = True
                self._load_detail_worker(str(self._current_doc["_id"]))

        self.app.push_screen(AdminEntityScreen("movie", event.movie_id, event.title), _after)

    @on(ClickableReviewCard.Selected)
    def _on_review_selected(self, event: ClickableReviewCard.Selected) -> None:
        def _after(status: Optional[str]) -> None:
            if status in ("updated", "deleted") and self._current_doc is not None:
                self._changed = True
                self._load_detail_worker(str(self._current_doc["_id"]))

        self.app.push_screen(AdminEntityScreen("review", event.review_id), _after)

    @on(Button.Pressed, "#btn-admin-cat-edit")
    def _on_edit(self) -> None:
        doc = self._current_doc
        if not doc:
            return
        if self._kind in ("actor", "director"):
            fields = [
                ("name", "Name", str(doc.get("name") or ""), False),
                ("birth_year", "Birth Year", str(doc.get("birth_year") or ""), False),
                ("nationality", "Nationality", str(doc.get("nationality") or ""), False),
                ("is_active", "Is Active (true/false)", "true" if doc.get("is_active", True) else "false", False),
                ("bio", "Biography", str(doc.get("bio") or ""), True),
            ]
        else:
            fields = [
                ("username", "Username", str(doc.get("username") or ""), False),
                ("email", "Email", str(doc.get("email") or ""), False),
                ("role", "Role (user / admin)", str(doc.get("role") or "user"), False),
                ("bio", "Bio", str(doc.get("bio") or ""), True),
            ]

        def _after_edit(vals: Optional[Dict[str, str]]) -> None:
            if not vals or self._current_doc is None:
                return
            db = self._get_db()
            if db is None:
                return
            try:
                if self._kind in ("actor", "director"):
                    col = "actors" if self._kind == "actor" else "directors"
                    old_name = str(self._current_doc.get("name") or "")
                    new_name = vals["name"].strip() or old_name
                    raw_yr = vals["birth_year"].strip()
                    byear = int(raw_yr) if raw_yr.isdigit() else None
                    is_active = vals["is_active"].strip().lower() in ("true", "1", "yes", "si")
                    db[col].update_one(
                        {"_id": self._current_doc["_id"]},
                        {
                            "$set": {
                                "name": new_name,
                                "birth_year": byear,
                                "nationality": vals["nationality"].strip() or "Unknown",
                                "is_active": is_active,
                                "bio": vals["bio"].strip(),
                            }
                        },
                    )
                    if new_name != old_name:
                        arr_field = "cast" if self._kind == "actor" else "directors"
                        db["movies"].update_many(
                            {f"{arr_field}.id": self._current_doc["_id"]},
                            {"$set": {f"{arr_field}.$[elem].name": new_name}},
                            array_filters=[{"elem.id": self._current_doc["_id"]}],
                        )
                else:
                    old_uname = str(self._current_doc.get("username") or "")
                    new_uname = vals["username"].strip() or old_uname
                    role = vals["role"].strip().lower()
                    if role not in ("user", "admin"):
                        role = "user"
                    db["users"].update_one(
                        {"_id": self._current_doc["_id"]},
                        {
                            "$set": {
                                "username": new_uname,
                                "email": vals["email"].strip(),
                                "role": role,
                                "bio": vals["bio"].strip(),
                            }
                        },
                    )
                    if new_uname != old_uname:
                        db["reviews"].update_many(
                            {"owner.username": old_uname},
                            {"$set": {"owner.username": new_uname}},
                        )
                self._changed = True
                show_success_toast(self, f"{self._kind.capitalize()} updated in MongoDB")
                self._load_items_worker()
            except Exception as exc:
                show_error_toast(self, f"Error updating {self._kind}: {exc}")

        self.app.push_screen(AdminEditModal(f"Edit {self._kind.capitalize()}", fields), _after_edit)

    @on(Button.Pressed, "#btn-admin-cat-delete")
    def _on_delete(self) -> None:
        doc = self._current_doc
        if not doc:
            return
        if self._kind == "user":
            session = AuthService().current_session
            if session and str(doc.get("username") or "") == session.username:
                show_error_toast(self, "Cannot delete the currently logged-in admin user.")
                return

        label = str(doc.get("username") if self._kind == "user" else doc.get("name") or "")

        def _after_confirm(confirmed: bool) -> None:
            if not confirmed or self._current_doc is None:
                return
            db = self._get_db()
            if db is None:
                return
            try:
                if self._kind in ("actor", "director"):
                    col = "actors" if self._kind == "actor" else "directors"
                    arr_field = "cast" if self._kind == "actor" else "directors"
                    db[col].delete_one({"_id": self._current_doc["_id"]})
                    db["movies"].update_many({}, {"$pull": {arr_field: {"id": self._current_doc["_id"]}}})
                else:
                    uname = str(self._current_doc.get("username") or "")
                    db["users"].delete_one({"_id": self._current_doc["_id"]})
                    db["reviews"].delete_many({"owner.username": uname})
                    db["movies"].update_many({}, {"$pull": {"liked_by": uname, "watched_by": uname}})
                self._current_doc = None
                self._changed = True
                show_success_toast(self, f"Deleted '{label}' from MongoDB")
                self._load_items_worker()
            except Exception as exc:
                show_error_toast(self, f"Error deleting {self._kind}: {exc}")

        self.app.push_screen(
            ConfirmModal(
                title=f"Delete {self._kind.capitalize()}",
                message=f"Permanently delete '{label}' from MongoDB?",
                confirm_label="Delete",
                confirm_variant="error",
            ),
            _after_confirm,
        )
