"""
Dedicated Admin Movies Inspector Screen (`AdminMoviesScreen`)
(tui/screens/admin_movies.py).

Independent full-screen view opened when clicking the Movies card on AdminScreen:
- Top bar: `ADMIN MOVIES  ›  Title (Year)` (no admin navbar tabs)
- Left panel (`ALL MOVIES`): integrated title filter input + 2-word truncated movie list
- Right panel: Title (Year) ABOVE centered poster, IDs, Edit/Delete actions,
  Synopsis, Metadata, and interactive carousels for Directors, Cast, Liked By,
  Watched By, and Reviews.
- Full cascading movie delete across `movies`, `reviews`, `users.watched_movies`,
  `users.liked_movies`, and `users.lists[].movies`.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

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
from services.movies.TMDBService import TMDBService
from tui.features.admin.modals import AdminEditModal
from tui.shared.modals import ConfirmModal
from tui.features.admin.catalog.entity_screen import AdminEntityScreen, ClickableReviewCard
from tui.shared.widgets.toast import show_error_toast, show_success_toast
from tui.shared.widgets.person_card import PersonCard, populate_carousel_bar
from tui.shared.widgets.poster import PosterImage
from tui.shared.widgets.user_card import UserCard


def delete_movie_cascade(db: Any, oid: ObjectId, title: str) -> None:
    """
    Deletes a movie from MongoDB and cascades removal to:
    - `reviews` (by movie.id or movie.title)
    - `users.watched_movies`
    - `users.liked_movies`
    - `users.lists[].movies` (both dict entries and legacy string entries)
    """
    db["movies"].delete_one({"_id": oid})
    db["reviews"].delete_many({"$or": [{"movie.id": oid}, {"movie.title": title}]})
    db["users"].update_many(
        {},
        {
            "$pull": {
                "watched_movies": {"$or": [{"id": oid}, {"title": title}]},
                "liked_movies": {"$or": [{"id": oid}, {"title": title}]},
            }
        },
    )
    db["users"].update_many(
        {"lists": {"$exists": True, "$ne": []}},
        {
            "$pull": {
                "lists.$[].movies": {"$or": [{"id": oid}, {"title": title}]},
            }
        },
    )
    # Also clean any legacy plain-string entries in lists.$[].movies
    db["users"].update_many(
        {"lists": {"$exists": True, "$ne": []}},
        {"$pull": {"lists.$[].movies": title}},
    )


class AdminMoviesScreen(Screen[bool]):
    """Independent full-screen Movies Inspector for AdminScreen."""

    BINDINGS = [
        Binding("escape", "go_back", "Back", show=True, priority=True),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._changed: bool = False
        self._movies_cache: List[Dict[str, Any]] = []
        self._movies_filtered: List[Dict[str, Any]] = []
        self._current_movie_doc: Optional[Dict[str, Any]] = None
        self._preview_directors: List[Dict[str, Any]] = []
        self._preview_cast: List[Dict[str, Any]] = []
        self._preview_liked_users: List[Dict[str, Any]] = []
        self._preview_watched_users: List[Dict[str, Any]] = []
        self._preview_reviews: List[Dict[str, Any]] = []
        self._dir_offset: int = 0
        self._cast_offset: int = 0
        self._liked_offset: int = 0
        self._watched_offset: int = 0
        self._rev_offset: int = 0

    def compose(self) -> ComposeResult:
        yield Static(
            "[bold #58a6ff]ADMIN MOVIES[/]  ›  [bold]Catalog[/]",
            id="top-bar",
        )
        with Vertical(id="admin-movies-browser"):
            with Horizontal(classes="detail-top-actions"):
                yield Button("◀ Back [Esc]", variant="default", id="btn-admin-movies-back")

            with Horizontal(id="admin-movies-split"):
                with Vertical(id="admin-movies-list-pane"):
                    yield Static("ALL MOVIES", classes="panel-heading")
                    yield Input(
                        placeholder="Filter movies by title...",
                        id="inp-admin-movies-filter",
                    )
                    yield ListView(id="admin-movies-listview")

                with VerticalScroll(id="admin-movies-preview-pane"):
                    with Vertical(id="admin-movie-hero-row"):
                        yield Static("", id="admin-movie-title-line")
                        with Center(id="admin-movie-poster-wrap"):
                            yield PosterImage(
                                poster_url="",
                                title="Movie",
                                cells_width=20,
                                cells_height=13,
                                size="w342",
                                id="admin-movie-poster",
                            )
                        yield Static("", id="admin-movie-ids-line")
                        with Horizontal(id="admin-movie-actions-row"):
                            yield Button("Edit Movie", variant="primary", id="btn-admin-edit-movie")
                            yield Button("Delete Movie", variant="error", id="btn-admin-delete-movie")

                    yield Static(
                        "[dim]Select a movie from the list to inspect its metadata, likes, and reviews.[/]",
                        id="admin-movie-preview-body",
                    )

                    yield Static("DIRECTORS", id="admin-dir-heading", classes="panel-heading")
                    with Horizontal(classes="carousel-row"):
                        yield Button("<", id="btn-admin-dir-prev", classes="carousel-nav-btn")
                        yield Horizontal(id="admin-movie-dir-bar", classes="chips-bar")
                        yield Button(">", id="btn-admin-dir-next", classes="carousel-nav-btn")

                    yield Static("CAST", id="admin-cast-heading", classes="panel-heading")
                    with Horizontal(classes="carousel-row"):
                        yield Button("<", id="btn-admin-cast-prev", classes="carousel-nav-btn")
                        yield Horizontal(id="admin-movie-cast-bar", classes="chips-bar")
                        yield Button(">", id="btn-admin-cast-next", classes="carousel-nav-btn")

                    yield Static("LIKED BY", id="admin-liked-heading", classes="panel-heading")
                    with Horizontal(classes="carousel-row"):
                        yield Button("<", id="btn-admin-liked-prev", classes="carousel-nav-btn")
                        yield Horizontal(id="admin-movie-liked-bar", classes="chips-bar")
                        yield Button(">", id="btn-admin-liked-next", classes="carousel-nav-btn")

                    yield Static("WATCHED BY", id="admin-watched-heading", classes="panel-heading")
                    with Horizontal(classes="carousel-row"):
                        yield Button("<", id="btn-admin-watched-prev", classes="carousel-nav-btn")
                        yield Horizontal(id="admin-movie-watched-bar", classes="chips-bar")
                        yield Button(">", id="btn-admin-watched-next", classes="carousel-nav-btn")

                    yield Static("REVIEWS", id="admin-reviews-heading", classes="panel-heading")
                    with Horizontal(classes="carousel-row"):
                        yield Button("<", id="btn-admin-rev-prev", classes="carousel-nav-btn review-carousel-nav-btn")
                        yield Horizontal(id="admin-movie-reviews-bar", classes="chips-bar")
                        yield Button(">", id="btn-admin-rev-next", classes="carousel-nav-btn review-carousel-nav-btn")

    def on_mount(self) -> None:
        self._load_movies_worker()

    @on(Button.Pressed, "#btn-admin-movies-back")
    def action_go_back(self) -> None:
        self.dismiss(self._changed)

    @on(Input.Changed, "#inp-admin-movies-filter")
    def _on_filter_changed(self, event: Input.Changed) -> None:
        self._apply_filter(event.value)

    @work(thread=True, exclusive=True, group="admin-movies-list")
    def _load_movies_worker(self) -> None:
        worker = get_current_worker()
        docs: List[Dict[str, Any]] = []
        try:
            mongo = MongoConnection()
            if mongo.initialized and mongo.database is not None:
                cursor = (
                    mongo.database["movies"]
                    .find(
                        {},
                        {"title": 1, "release_year": 1, "rating": 1, "impact_score": 1},
                    )
                    .sort([("impact_score", -1), ("title", 1)])
                )
                for doc in cursor:
                    docs.append(
                        {
                            "id": str(doc["_id"]),
                            "title": str(doc.get("title") or "Untitled"),
                            "release_year": int(doc.get("release_year") or 0),
                            "rating": float(doc.get("rating") or 0.0),
                        }
                    )
        except Exception:
            pass
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_movies_list, docs)

    def _render_movies_list(self, docs: List[Dict[str, Any]]) -> None:
        self._movies_cache = docs
        self._apply_filter(self.query_one("#inp-admin-movies-filter", Input).value)

    def _apply_filter(self, query_text: str) -> None:
        needle = (query_text or "").strip().lower()
        filtered = (
            [m for m in self._movies_cache if needle in m["title"].lower()]
            if needle
            else list(self._movies_cache)
        )
        self._movies_filtered = filtered

        lv = self.query_one("#admin-movies-listview", ListView)
        lv.clear()
        for m in filtered:
            yr = f" ({m['release_year']})" if m["release_year"] else ""
            rt = f"★ {m['rating']:.1f}" if m["rating"] else "★ —"
            words = m["title"].split()
            short_title = " ".join(words[:2]) + ("..." if len(words) > 2 else "")
            lv.append(
                ListItem(
                    Label(f"[bold]{short_title}[/][dim]{yr}[/]  [bold #f0883e]{rt}[/]"),
                )
            )

        if filtered:
            lv.index = 0
            self._load_movie_preview(filtered[0]["id"])
        else:
            self._current_movie_doc = None
            self.query_one("#top-bar", Static).update(
                "[bold #58a6ff]ADMIN MOVIES[/]  ›  [bold]No matches[/]"
            )
            self.query_one("#admin-movie-preview-body", Static).update(
                "[dim]No movies match the current filter.[/]"
            )

    @on(ListView.Highlighted, "#admin-movies-listview")
    def _on_movie_highlighted(self, _event: ListView.Highlighted) -> None:
        lv = self.query_one("#admin-movies-listview", ListView)
        if lv.index is not None and 0 <= lv.index < len(self._movies_filtered):
            self._load_movie_preview(self._movies_filtered[lv.index]["id"])

    @on(ListView.Selected, "#admin-movies-listview")
    def _on_movie_selected(self, _event: ListView.Selected) -> None:
        lv = self.query_one("#admin-movies-listview", ListView)
        if lv.index is not None and 0 <= lv.index < len(self._movies_filtered):
            self._load_movie_preview(self._movies_filtered[lv.index]["id"])

    @work(thread=True, exclusive=True, group="admin-movie-preview")
    def _load_movie_preview(self, movie_id: str) -> None:
        worker = get_current_worker()
        movie_doc: Optional[Dict[str, Any]] = None
        reviews_docs: List[Dict[str, Any]] = []
        user_profiles: Dict[str, Dict[str, Any]] = {}
        person_posters: Dict[str, str] = {}
        person_posters_by_name: Dict[str, str] = {}
        try:
            mongo = MongoConnection()
            if mongo.initialized and mongo.database is not None:
                db = mongo.database
                oid = ObjectId(movie_id)
                movie_doc = db["movies"].find_one({"_id": oid})
                if movie_doc is not None:
                    reviews_docs = list(
                        db["reviews"]
                        .find(
                            {
                                "$or": [
                                    {"movie.id": oid},
                                    {"movie.title": movie_doc.get("title", "")},
                                ]
                            }
                        )
                        .sort("created_at", -1)
                        .limit(25)
                    )
                    dir_ids = [d.get("id") for d in (movie_doc.get("directors") or []) if d.get("id")]
                    dir_names = [d.get("name") for d in (movie_doc.get("directors") or []) if d.get("name")]
                    if dir_ids or dir_names:
                        for ddoc in db["directors"].find(
                            {"$or": [{"_id": {"$in": dir_ids}}, {"name": {"$in": dir_names}}]},
                            {"name": 1, "poster_url": 1, "profile_url": 1, "tmdb_profile_path": 1},
                        ):
                            purl = str(ddoc.get("poster_url") or ddoc.get("profile_url") or "")
                            if not purl and ddoc.get("tmdb_profile_path"):
                                purl = TMDBService().build_image_url(str(ddoc["tmdb_profile_path"]), "w185")
                            if purl:
                                person_posters[str(ddoc["_id"])] = purl
                                if ddoc.get("name"):
                                    person_posters_by_name[str(ddoc["name"]).lower()] = purl
                    cast_ids = [c.get("id") for c in (movie_doc.get("cast") or [])[:10] if c.get("id")]
                    cast_names = [c.get("name") for c in (movie_doc.get("cast") or [])[:10] if c.get("name")]
                    if cast_ids or cast_names:
                        for adoc in db["actors"].find(
                            {"$or": [{"_id": {"$in": cast_ids}}, {"name": {"$in": cast_names}}]},
                            {"name": 1, "poster_url": 1, "profile_url": 1, "tmdb_profile_path": 1},
                        ):
                            purl = str(adoc.get("poster_url") or adoc.get("profile_url") or "")
                            if not purl and adoc.get("tmdb_profile_path"):
                                purl = TMDBService().build_image_url(str(adoc["tmdb_profile_path"]), "w185")
                            if purl:
                                person_posters[str(adoc["_id"])] = purl
                                if adoc.get("name"):
                                    person_posters_by_name[str(adoc["name"]).lower()] = purl
                    usernames = sorted(
                        {
                            str(u)
                            for u in (
                                list(movie_doc.get("liked_by") or [])
                                + list(movie_doc.get("watched_by") or [])
                            )
                            if u
                        }
                    )
                    if usernames:
                        for udoc in db["users"].find(
                            {"username": {"$in": usernames}},
                            {"username": 1, "avatar_url": 1, "lists": 1, "followers_count": 1},
                        ):
                            uname = str(udoc.get("username") or "")
                            if uname:
                                rev_cnt = db["reviews"].count_documents({"owner.username": uname})
                                user_profiles[uname.lower()] = {
                                    "username": uname,
                                    "avatar_url": str(udoc.get("avatar_url") or ""),
                                    "reviews_count": rev_cnt,
                                    "lists_count": len(udoc.get("lists") or []),
                                    "followers_count": int(udoc.get("followers_count") or 0),
                                }
        except Exception:
            pass
        if not worker.is_cancelled:
            self.app.call_from_thread(
                self._render_movie_preview,
                movie_doc,
                reviews_docs,
                user_profiles,
                person_posters,
                person_posters_by_name,
            )

    def _calc_user_cards_per_row(self) -> int:
        try:
            term_width = self.size.width or self.app.size.width
        except Exception:
            term_width = 0
        if not term_width or term_width <= 0:
            return 2
        return max(1, max(23, term_width - 62) // 23)

    def _calc_review_cards_per_row(self) -> int:
        try:
            term_width = self.size.width or self.app.size.width
        except Exception:
            term_width = 0
        if not term_width or term_width <= 0:
            return 2
        return max(1, max(44, term_width - 62) // 44)

    def _render_movie_preview(
        self,
        doc: Optional[Dict[str, Any]],
        reviews: List[Dict[str, Any]],
        user_profiles: Dict[str, Dict[str, Any]],
        person_posters: Dict[str, str],
        person_posters_by_name: Dict[str, str],
    ) -> None:
        self._current_movie_doc = doc
        preview = self.query_one("#admin-movie-preview-body", Static)
        title_line = self.query_one("#admin-movie-title-line", Static)
        ids_line = self.query_one("#admin-movie-ids-line", Static)
        poster = self.query_one("#admin-movie-poster", PosterImage)

        if not doc:
            poster.set_poster("", "Movie")
            title_line.update("")
            ids_line.update("")
            preview.update("[bold #f85149]Could not load movie details.[/]")
            self._preview_directors = []
            self._preview_cast = []
            self._preview_liked_users = []
            self._preview_watched_users = []
            self._preview_reviews = []
            self._render_carousels()
            return

        title = str(doc.get("title") or "Untitled")
        year = doc.get("release_year") or "—"
        decade = doc.get("decade") or "—"
        runtime = f"{doc.get('runtime')} min" if doc.get("runtime") else "—"
        tmdb_id = doc.get("tmdb_id") or "—"
        mongo_id = str(doc.get("_id") or "—")

        self.query_one("#top-bar", Static).update(
            f"[bold #58a6ff]ADMIN MOVIES[/]  ›  [bold]{title} ({year})[/]"
        )
        title_line.update(f"[bold #58a6ff]{title}[/] [dim]({year})[/]")
        poster.set_poster(str(doc.get("poster_url") or ""), title)
        ids_line.update(f"[dim]MongoDB _id: {mongo_id}  │  TMDB ID: {tmdb_id}[/]")

        added_dt = doc.get("added_date")
        if isinstance(added_dt, datetime):
            added_str = added_dt.strftime("%Y-%m-%d %H:%M UTC")
        elif isinstance(doc.get("_id"), ObjectId):
            added_str = (
                f"{doc['_id'].generation_time.strftime('%Y-%m-%d %H:%M UTC')} "
                "[dim](from ObjectId)[/]"
            )
        else:
            added_str = "Not recorded"

        rating = float(doc.get("rating") or 0.0)
        ratings_count = int(doc.get("ratings_count") or 0)
        impact_score = float(doc.get("impact_score") or 0.0)
        likes_count = int(doc.get("likes") or 0)

        genres = ", ".join(doc.get("genres") or []) or "—"
        countries = ", ".join(doc.get("countries") or []) or "—"
        lang_obj = doc.get("language") or {}
        orig_lang = lang_obj.get("original") or "—"
        avail_langs = ", ".join(lang_obj.get("availables") or []) or orig_lang
        streaming = ", ".join(doc.get("available_streaming") or []) or "None listed"
        synopsis = str(doc.get("synopsis") or "").strip() or "No synopsis available."

        lines: List[str] = [
            "[bold #79c0ff]Synopsis[/]",
            "",
            f"  {synopsis}",
            "",
            "",
            "[bold #79c0ff]Database & Catalog Metadata[/]",
            "",
            f"  • [bold]Added to DB:[/] {added_str}",
            "",
            f"  • [bold]Rating:[/] ★ {rating:.2f} ({ratings_count:,} votes)   │   "
            f"[bold]Impact:[/] {impact_score:.4f}   │   [bold]Likes:[/] {likes_count}",
            "",
            f"  • [bold]Decade:[/] {decade}   │   [bold]Runtime:[/] {runtime}",
            "",
            f"  • [bold]Genres:[/] {genres}",
            "",
            f"  • [bold]Countries:[/] {countries}",
            "",
            f"  • [bold]Languages:[/] {orig_lang} (available: {avail_langs})",
            "",
            f"  • [bold]Streaming:[/] {streaming}",
        ]
        preview.update("\n".join(lines))

        self._preview_directors = [
            {
                "id": str(d.get("id") or ""),
                "name": str(d.get("name") or "Unknown"),
                "poster_url": str(
                    d.get("poster_url")
                    or person_posters.get(str(d.get("id") or ""))
                    or person_posters_by_name.get(str(d.get("name") or "").lower(), "")
                ),
                "character": "Director",
            }
            for d in (doc.get("directors") or [])
            if d.get("name")
        ]
        self._preview_cast = [
            {
                "id": str(c.get("id") or ""),
                "name": str(c.get("name") or "Unknown"),
                "poster_url": str(
                    c.get("poster_url")
                    or person_posters.get(str(c.get("id") or ""))
                    or person_posters_by_name.get(str(c.get("name") or "").lower(), "")
                ),
                "character": str(c.get("character") or "Actor"),
            }
            for c in (doc.get("cast") or [])[:10]
            if c.get("name")
        ]

        def _build_user_list(names: List[Any]) -> List[Dict[str, Any]]:
            result: List[Dict[str, Any]] = []
            for raw_u in names:
                uname = str(raw_u or "").strip()
                if not uname:
                    continue
                prof = user_profiles.get(uname.lower())
                result.append(
                    prof
                    if prof
                    else {
                        "username": uname,
                        "avatar_url": "",
                        "reviews_count": 0,
                        "lists_count": 0,
                        "followers_count": 0,
                    }
                )
            return result

        self._preview_liked_users = _build_user_list(doc.get("liked_by") or [])
        self._preview_watched_users = _build_user_list(doc.get("watched_by") or [])
        self._preview_reviews = list(reviews)
        self._dir_offset = 0
        self._cast_offset = 0
        self._liked_offset = 0
        self._watched_offset = 0
        self._rev_offset = 0
        self._render_carousels()

    def _render_carousels(self) -> None:
        user_per_row = self._calc_user_cards_per_row()
        rev_per_row = self._calc_review_cards_per_row()

        # Directors
        self.query_one("#admin-dir-heading", Static).update(f"DIRECTORS ({len(self._preview_directors)})")
        dir_bar = self.query_one("#admin-movie-dir-bar", Horizontal)
        dir_prev = self.query_one("#btn-admin-dir-prev", Button)
        dir_next = self.query_one("#btn-admin-dir-next", Button)
        if not self._preview_directors:
            dir_bar.remove_children()
            dir_bar.mount(Static("[dim]No directors recorded.[/]", classes="empty-inline-msg"))
            dir_prev.display = False
            dir_next.display = False
        else:
            needs = len(self._preview_directors) > user_per_row
            dir_prev.display = needs
            dir_next.display = needs
            dir_prev.disabled = self._dir_offset <= 0
            dir_next.disabled = self._dir_offset + user_per_row >= len(self._preview_directors)
            cards = [
                PersonCard(
                    person_id=d["id"],
                    person_name=d["name"],
                    kind="director",
                    poster_url=d["poster_url"],
                    character=d["character"],
                )
                for d in self._preview_directors[self._dir_offset : self._dir_offset + user_per_row]
            ]
            populate_carousel_bar(dir_bar, cards, user_per_row)

        # Cast
        self.query_one("#admin-cast-heading", Static).update(f"CAST ({len(self._preview_cast)})")
        cast_bar = self.query_one("#admin-movie-cast-bar", Horizontal)
        cast_prev = self.query_one("#btn-admin-cast-prev", Button)
        cast_next = self.query_one("#btn-admin-cast-next", Button)
        if not self._preview_cast:
            cast_bar.remove_children()
            cast_bar.mount(Static("[dim]No cast recorded.[/]", classes="empty-inline-msg"))
            cast_prev.display = False
            cast_next.display = False
        else:
            needs = len(self._preview_cast) > user_per_row
            cast_prev.display = needs
            cast_next.display = needs
            cast_prev.disabled = self._cast_offset <= 0
            cast_next.disabled = self._cast_offset + user_per_row >= len(self._preview_cast)
            cards = [
                PersonCard(
                    person_id=c["id"],
                    person_name=c["name"],
                    kind="actor",
                    poster_url=c["poster_url"],
                    character=c["character"],
                )
                for c in self._preview_cast[self._cast_offset : self._cast_offset + user_per_row]
            ]
            populate_carousel_bar(cast_bar, cards, user_per_row)

        # Liked By
        self.query_one("#admin-liked-heading", Static).update(f"LIKED BY ({len(self._preview_liked_users)})")
        liked_bar = self.query_one("#admin-movie-liked-bar", Horizontal)
        liked_prev = self.query_one("#btn-admin-liked-prev", Button)
        liked_next = self.query_one("#btn-admin-liked-next", Button)
        if not self._preview_liked_users:
            liked_bar.remove_children()
            liked_bar.mount(Static("[dim]No users have liked this movie yet.[/]", classes="empty-inline-msg"))
            liked_prev.display = False
            liked_next.display = False
        else:
            needs = len(self._preview_liked_users) > user_per_row
            liked_prev.display = needs
            liked_next.display = needs
            liked_prev.disabled = self._liked_offset <= 0
            liked_next.disabled = self._liked_offset + user_per_row >= len(self._preview_liked_users)
            cards = [
                UserCard(
                    username=u["username"],
                    avatar_url=u["avatar_url"],
                    reviews_count=u["reviews_count"],
                    lists_count=u["lists_count"],
                    followers_count=u["followers_count"],
                )
                for u in self._preview_liked_users[self._liked_offset : self._liked_offset + user_per_row]
            ]
            populate_carousel_bar(liked_bar, cards, user_per_row)

        # Watched By
        self.query_one("#admin-watched-heading", Static).update(f"WATCHED BY ({len(self._preview_watched_users)})")
        watched_bar = self.query_one("#admin-movie-watched-bar", Horizontal)
        watched_prev = self.query_one("#btn-admin-watched-prev", Button)
        watched_next = self.query_one("#btn-admin-watched-next", Button)
        if not self._preview_watched_users:
            watched_bar.remove_children()
            watched_bar.mount(Static("[dim]No users have marked this movie as watched yet.[/]", classes="empty-inline-msg"))
            watched_prev.display = False
            watched_next.display = False
        else:
            needs = len(self._preview_watched_users) > user_per_row
            watched_prev.display = needs
            watched_next.display = needs
            watched_prev.disabled = self._watched_offset <= 0
            watched_next.disabled = self._watched_offset + user_per_row >= len(self._preview_watched_users)
            cards = [
                UserCard(
                    username=u["username"],
                    avatar_url=u["avatar_url"],
                    reviews_count=u["reviews_count"],
                    lists_count=u["lists_count"],
                    followers_count=u["followers_count"],
                )
                for u in self._preview_watched_users[self._watched_offset : self._watched_offset + user_per_row]
            ]
            populate_carousel_bar(watched_bar, cards, user_per_row)

        # Reviews
        self.query_one("#admin-reviews-heading", Static).update(f"REVIEWS ({len(self._preview_reviews)})")
        rev_bar = self.query_one("#admin-movie-reviews-bar", Horizontal)
        rev_prev = self.query_one("#btn-admin-rev-prev", Button)
        rev_next = self.query_one("#btn-admin-rev-next", Button)
        if not self._preview_reviews:
            rev_bar.remove_children()
            rev_bar.mount(Static("[dim]No user reviews yet.[/]", classes="empty-inline-msg"))
            rev_prev.display = False
            rev_next.display = False
        else:
            needs = len(self._preview_reviews) > rev_per_row
            rev_prev.display = needs
            rev_next.display = needs
            rev_prev.disabled = self._rev_offset <= 0
            rev_next.disabled = self._rev_offset + rev_per_row >= len(self._preview_reviews)
            rev_cards: List[ClickableReviewCard] = []
            for rev in self._preview_reviews[self._rev_offset : self._rev_offset + rev_per_row]:
                owner = str((rev.get("owner") or {}).get("username") or "unknown")
                rev_rating = float(rev.get("rating") or 0.0)
                rev_likes = int(rev.get("likes") or 0)
                created = rev.get("created_at")
                created_str = created.strftime("%Y-%m-%d") if isinstance(created, datetime) else ""
                content = str(rev.get("content") or "").strip() or "[dim](No review text)[/]"
                if len(content) > 150:
                    content = f"{content[:147]}..."
                rev_cards.append(
                    ClickableReviewCard(
                        str(rev.get("_id") or ""),
                        Horizontal(
                            Static(f"[bold #79c0ff]@{owner}[/]", classes="review-movie-title-link"),
                            Static(
                                f"  [bold #f0883e]★ {rev_rating:.1f}[/]  "
                                f"[bold #3fb950]♥ {rev_likes}[/]  [dim]{created_str}[/]",
                                classes="review-card-meta",
                            ),
                            classes="review-card-header",
                        ),
                        Static(content, classes="review-item-body"),
                        classes="review-item-card admin-clickable-card",
                    )
                )
            populate_carousel_bar(rev_bar, rev_cards, rev_per_row, empty_slot_class="carousel-review-empty-slot")

    @on(Button.Pressed, "#btn-admin-dir-prev")
    def _on_dir_prev(self) -> None:
        if self._dir_offset > 0:
            self._dir_offset -= 1
            self._render_carousels()

    @on(Button.Pressed, "#btn-admin-dir-next")
    def _on_dir_next(self) -> None:
        if self._dir_offset + self._calc_user_cards_per_row() < len(self._preview_directors):
            self._dir_offset += 1
            self._render_carousels()

    @on(Button.Pressed, "#btn-admin-cast-prev")
    def _on_cast_prev(self) -> None:
        if self._cast_offset > 0:
            self._cast_offset -= 1
            self._render_carousels()

    @on(Button.Pressed, "#btn-admin-cast-next")
    def _on_cast_next(self) -> None:
        if self._cast_offset + self._calc_user_cards_per_row() < len(self._preview_cast):
            self._cast_offset += 1
            self._render_carousels()

    @on(Button.Pressed, "#btn-admin-liked-prev")
    def _on_liked_prev(self) -> None:
        if self._liked_offset > 0:
            self._liked_offset -= 1
            self._render_carousels()

    @on(Button.Pressed, "#btn-admin-liked-next")
    def _on_liked_next(self) -> None:
        if self._liked_offset + self._calc_user_cards_per_row() < len(self._preview_liked_users):
            self._liked_offset += 1
            self._render_carousels()

    @on(Button.Pressed, "#btn-admin-watched-prev")
    def _on_watched_prev(self) -> None:
        if self._watched_offset > 0:
            self._watched_offset -= 1
            self._render_carousels()

    @on(Button.Pressed, "#btn-admin-watched-next")
    def _on_watched_next(self) -> None:
        if self._watched_offset + self._calc_user_cards_per_row() < len(self._preview_watched_users):
            self._watched_offset += 1
            self._render_carousels()

    @on(Button.Pressed, "#btn-admin-rev-prev")
    def _on_rev_prev(self) -> None:
        if self._rev_offset > 0:
            self._rev_offset -= 1
            self._render_carousels()

    @on(Button.Pressed, "#btn-admin-rev-next")
    def _on_rev_next(self) -> None:
        if self._rev_offset + self._calc_review_cards_per_row() < len(self._preview_reviews):
            self._rev_offset += 1
            self._render_carousels()

    def on_resize(self, _event: Resize) -> None:
        if self._current_movie_doc is not None:
            self._render_carousels()

    @on(Button.Pressed, "#btn-admin-edit-movie")
    def _on_edit_movie(self) -> None:
        doc = self._current_movie_doc
        if not doc:
            return
        fields = [
            ("title", "Title", str(doc.get("title") or ""), False),
            ("release_year", "Release Year", str(doc.get("release_year") or ""), False),
            ("runtime", "Runtime (minutes)", str(doc.get("runtime") or "0"), False),
            ("rating", "Rating (0.0 - 5.0)", str(doc.get("rating") or "0.0"), False),
            ("genres", "Genres (comma-separated)", ", ".join(doc.get("genres") or []), False),
            ("countries", "Countries (comma-separated)", ", ".join(doc.get("countries") or []), False),
            ("synopsis", "Synopsis", str(doc.get("synopsis") or ""), True),
        ]

        def _after_edit(vals: Optional[Dict[str, str]]) -> None:
            if not vals or self._current_movie_doc is None:
                return
            try:
                mongo = MongoConnection()
                if not mongo.initialized or mongo.database is None:
                    show_error_toast(self, "MongoDB is not connected.")
                    return
                db = mongo.database
                year = int(vals["release_year"].strip() or 0)
                runtime = max(0, int(vals["runtime"].strip() or 0))
                rating = max(0.0, min(5.0, float(vals["rating"].strip() or 0.0)))
                genres = [g.strip() for g in vals["genres"].split(",") if g.strip()]
                countries = [c.strip() for c in vals["countries"].split(",") if c.strip()]
                title = vals["title"].strip() or str(self._current_movie_doc.get("title") or "Untitled")
                decade = (year // 10) * 10 if year else int(self._current_movie_doc.get("decade") or 0)
                db["movies"].update_one(
                    {"_id": self._current_movie_doc["_id"]},
                    {
                        "$set": {
                            "title": title,
                            "release_year": year,
                            "decade": decade,
                            "runtime": runtime,
                            "rating": rating,
                            "genres": genres,
                            "countries": countries,
                            "synopsis": vals["synopsis"].strip(),
                        }
                    },
                )
                self._changed = True
                show_success_toast(self, f"Updated '{title}' in MongoDB")
                self._load_movies_worker()
            except Exception as exc:
                show_error_toast(self, f"Error updating movie: {exc}")

        self.app.push_screen(AdminEditModal("Edit Movie", fields), _after_edit)

    @on(Button.Pressed, "#btn-admin-delete-movie")
    def _on_delete_movie(self) -> None:
        doc = self._current_movie_doc
        if not doc:
            return
        title = str(doc.get("title") or "Untitled")

        def _after_confirm(confirmed: bool) -> None:
            if not confirmed or self._current_movie_doc is None:
                return
            try:
                mongo = MongoConnection()
                if not mongo.initialized or mongo.database is None:
                    show_error_toast(self, "MongoDB is not connected.")
                    return
                delete_movie_cascade(mongo.database, self._current_movie_doc["_id"], title)
                self._current_movie_doc = None
                self._changed = True
                show_success_toast(self, f"Deleted '{title}' and all related data from MongoDB")
                self._load_movies_worker()
            except Exception as exc:
                show_error_toast(self, f"Error deleting movie: {exc}")

        self.app.push_screen(
            ConfirmModal(
                title="Delete Movie",
                message=(
                    f"Permanently delete '{title}' from MongoDB? This action will also remove "
                    "all the reviews, likes, watches and it will be remove from every lists that include it"
                ),
                confirm_label="Delete",
                confirm_variant="error",
            ),
            _after_confirm,
        )

    @on(PersonCard.Selected)
    def _on_person_selected(self, event: PersonCard.Selected) -> None:
        def _after(status: Optional[str]) -> None:
            if status in ("updated", "deleted") and self._current_movie_doc is not None:
                self._changed = True
                self._load_movie_preview(str(self._current_movie_doc["_id"]))

        self.app.push_screen(
            AdminEntityScreen(event.kind, event.person_id, event.person_name),
            _after,
        )

    @on(UserCard.Selected)
    def _on_user_selected(self, event: UserCard.Selected) -> None:
        def _after(status: Optional[str]) -> None:
            if status in ("updated", "deleted") and self._current_movie_doc is not None:
                self._changed = True
                self._load_movie_preview(str(self._current_movie_doc["_id"]))

        self.app.push_screen(AdminEntityScreen("user", event.username), _after)

    @on(ClickableReviewCard.Selected)
    def _on_review_selected(self, event: ClickableReviewCard.Selected) -> None:
        def _after(status: Optional[str]) -> None:
            if status in ("updated", "deleted") and self._current_movie_doc is not None:
                self._changed = True
                self._load_movie_preview(str(self._current_movie_doc["_id"]))

        self.app.push_screen(AdminEntityScreen("review", event.review_id), _after)
