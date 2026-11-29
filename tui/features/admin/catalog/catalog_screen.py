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
from rich.markup import escape as rich_escape
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Center, Horizontal, Vertical, VerticalScroll
from textual.events import Click, Resize
from textual.message import Message
from textual.screen import Screen
from textual.widgets import Button, Input, Label, ListItem, ListView, Static
from textual.worker import get_current_worker

from databases.mongodb import MongoConnection
from services.user.AuthService import AuthService
from services.movies.CatalogService import MovieSummary
from services.movies.TMDBService import TMDBService
from tui.features.admin.modals import AdminEditModal, AdminUserListModal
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


class RemovableListRow(Horizontal):
    """Compact list row with a clickable label and a red '✕' delete button."""

    class RemoveRequested(Message):
        def __init__(self, action_kind: str, item_id: str, label: str) -> None:
            super().__init__()
            self.action_kind = action_kind
            self.item_id = item_id
            self.label = label

    class OpenRequested(Message):
        def __init__(self, action_kind: str, item_id: str, label: str) -> None:
            super().__init__()
            self.action_kind = action_kind
            self.item_id = item_id
            self.label = label

    def __init__(
        self,
        action_kind: str,
        item_id: str,
        plain_label: str,
        markup_label: str,
    ) -> None:
        super().__init__(classes="ac-removable-row")
        self._action_kind = action_kind
        self._item_id = item_id
        self._plain_label = plain_label
        self._markup_label = markup_label

    def compose(self) -> ComposeResult:
        yield Static(self._markup_label, classes="ac-row-label")
        rm = Static("[bold #f85149]✕[/]", classes="ac-row-remove")
        rm.tooltip = f"Remove {self._plain_label}"
        yield rm

    @on(Click, ".ac-row-remove")
    def _on_remove_clicked(self, event: Click) -> None:
        event.stop()
        self.post_message(
            self.RemoveRequested(self._action_kind, self._item_id, self._plain_label)
        )

    @on(Click, ".ac-row-label")
    def _on_label_clicked(self, event: Click) -> None:
        event.stop()
        self.post_message(
            self.OpenRequested(self._action_kind, self._item_id, self._plain_label)
        )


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
                        with Horizontal(classes="ac-user-lists-row"):
                            with Vertical(classes="ac-user-list-card"):
                                yield Static("CREATED LISTS", id="ac-lists-heading", classes="panel-heading")
                                yield VerticalScroll(id="ac-lists-scroll", classes="ac-user-list-scroll")
                            with Vertical(classes="ac-user-list-card ac-user-list-card-last"):
                                yield Static("WATCHED MOVIES", id="ac-watched-heading", classes="panel-heading")
                                yield VerticalScroll(id="ac-watched-scroll", classes="ac-user-list-scroll")

                        with Horizontal(classes="ac-user-lists-row"):
                            with Vertical(classes="ac-user-list-card"):
                                yield Static("LIKED MOVIES", id="ac-liked-heading", classes="panel-heading")
                                yield VerticalScroll(id="ac-liked-scroll", classes="ac-user-list-scroll")
                            with Vertical(classes="ac-user-list-card ac-user-list-card-last"):
                                yield Static("REVIEWS WRITTEN", id="ac-reviews-heading", classes="panel-heading")
                                yield VerticalScroll(id="ac-reviews-scroll", classes="ac-user-list-scroll")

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

        self.query_one("#ac-lists-heading", Static).update(f"CREATED LISTS ({len(user_lists)})")
        self.query_one("#ac-watched-heading", Static).update(f"WATCHED MOVIES ({len(watched_movies)})")
        self.query_one("#ac-liked-heading", Static).update(f"LIKED MOVIES ({len(liked_movies)})")
        self.query_one("#ac-reviews-heading", Static).update(f"REVIEWS WRITTEN ({len(reviews)})")

        self._render_user_action_lists()

    def _render_user_action_lists(self) -> None:
        if self._kind != "user":
            return

        # 1. CREATED LISTS
        lists_box = self.query_one("#ac-lists-scroll", VerticalScroll)
        lists_box.remove_children()
        if not self._user_lists:
            lists_box.mount(Static("[dim]User has no lists.[/]", classes="ac-list-empty"))
        else:
            for lst in self._user_lists:
                lname = str(lst.get("name") or "Untitled")
                cnt = len(lst.get("movies") or [])
                lists_box.mount(
                    RemovableListRow(
                        action_kind="list",
                        item_id=lname,
                        plain_label=lname,
                        markup_label=f"[bold]{rich_escape(lname)}[/] [dim]({cnt} movies)[/]",
                    )
                )

        # 2. WATCHED MOVIES
        watched_box = self.query_one("#ac-watched-scroll", VerticalScroll)
        watched_box.remove_children()
        if not self._watched_movies:
            watched_box.mount(Static("[dim]No watched movies.[/]", classes="ac-list-empty"))
        else:
            for m in self._watched_movies:
                yr = str(m.release_year) if m.release_year else "—"
                watched_box.mount(
                    RemovableListRow(
                        action_kind="watched",
                        item_id=m.movie_id or m.title,
                        plain_label=m.title,
                        markup_label=f"[bold]{rich_escape(m.title)}[/] [dim]({yr})[/]",
                    )
                )

        # 3. LIKED MOVIES
        liked_box = self.query_one("#ac-liked-scroll", VerticalScroll)
        liked_box.remove_children()
        if not self._liked_movies:
            liked_box.mount(Static("[dim]No liked movies.[/]", classes="ac-list-empty"))
        else:
            for m in self._liked_movies:
                yr = str(m.release_year) if m.release_year else "—"
                liked_box.mount(
                    RemovableListRow(
                        action_kind="liked",
                        item_id=m.movie_id or m.title,
                        plain_label=m.title,
                        markup_label=f"[bold]{rich_escape(m.title)}[/] [dim]({yr})[/]",
                    )
                )

        # 4. REVIEWS WRITTEN
        reviews_box = self.query_one("#ac-reviews-scroll", VerticalScroll)
        reviews_box.remove_children()
        if not self._reviews:
            reviews_box.mount(Static("[dim]No reviews written.[/]", classes="ac-list-empty"))
        else:
            for rev in self._reviews:
                rid = str(rev.get("_id") or "")
                mtitle = str((rev.get("movie") or {}).get("title") or "Movie")
                rating = float(rev.get("rating") or 0.0)
                reviews_box.mount(
                    RemovableListRow(
                        action_kind="review",
                        item_id=rid,
                        plain_label=mtitle,
                        markup_label=(
                            f"[bold #79c0ff]{rich_escape(mtitle)}[/] "
                            f"[bold #f0883e]★ {rating:.1f}[/]"
                        ),
                    )
                )

    @on(RemovableListRow.OpenRequested)
    def _on_action_row_open(self, event: RemovableListRow.OpenRequested) -> None:
        if event.action_kind == "list" and self._current_doc is not None:
            target_lst = next(
                (l for l in self._user_lists if str(l.get("name") or "") == event.item_id),
                None,
            )
            if target_lst is None:
                return
            movies_payload = [
                {
                    "id": ObjectId(m.movie_id) if ObjectId.is_valid(m.movie_id) else None,
                    "title": m.title,
                    "release_year": m.release_year,
                }
                for m in (target_lst.get("movies") or [])
            ]
            uname = str(self._current_doc.get("username") or "user")
            uid = self._current_doc["_id"]

            def _after_list(saved: bool) -> None:
                if saved:
                    self._changed = True
                    self._load_detail_worker(str(uid))

            self.app.push_screen(
                AdminUserListModal(
                    user_id=uid,
                    username=uname,
                    list_name=str(target_lst.get("name") or ""),
                    description=str(target_lst.get("description") or ""),
                    movies=movies_payload,
                ),
                _after_list,
            )
            return

        if event.action_kind in ("watched", "liked"):
            def _after(status: Optional[str]) -> None:
                if status in ("updated", "deleted") and self._current_doc is not None:
                    self._changed = True
                    self._load_detail_worker(str(self._current_doc["_id"]))

            self.app.push_screen(AdminEntityScreen("movie", event.item_id, event.label), _after)
        elif event.action_kind == "review":
            def _after_rev(status: Optional[str]) -> None:
                if status in ("updated", "deleted") and self._current_doc is not None:
                    self._changed = True
                    self._load_detail_worker(str(self._current_doc["_id"]))

            self.app.push_screen(AdminEntityScreen("review", event.item_id, "Review"), _after_rev)

    @on(RemovableListRow.RemoveRequested)
    def _on_action_row_remove(self, event: RemovableListRow.RemoveRequested) -> None:
        if self._current_doc is None:
            return
        uname = str(self._current_doc.get("username") or "user")
        uid = self._current_doc["_id"]

        prompts = {
            "list": (
                "Delete List",
                f"Permanently delete list '{event.label}' from @{uname}?",
            ),
            "watched": (
                "Remove Watched Movie",
                f"Remove '{event.label}' from @{uname}'s watched movies?",
            ),
            "liked": (
                "Remove Like",
                f"Remove @{uname}'s like from '{event.label}'?",
            ),
            "review": (
                "Delete Review",
                f"Permanently delete @{uname}'s review of '{event.label}'?",
            ),
        }
        modal_title, modal_msg = prompts.get(
            event.action_kind,
            ("Confirm Removal", f"Remove '{event.label}' from @{uname}?"),
        )

        def _after_confirm(confirmed: bool) -> None:
            if not confirmed:
                return
            db = self._get_db()
            if db is None:
                show_error_toast(self.app, "MongoDB is not connected.")
                return
            try:
                if event.action_kind == "list":
                    db["users"].update_one(
                        {"_id": uid},
                        {"$pull": {"lists": {"name": event.item_id}}},
                    )
                    show_success_toast(self.app, f"List '{event.label}' deleted.")
                elif event.action_kind == "watched":
                    pull_cond: Dict[str, Any] = {"title": event.label}
                    if ObjectId.is_valid(event.item_id):
                        db["users"].update_one(
                            {"_id": uid},
                            {
                                "$pull": {
                                    "watched_movies": {
                                        "$or": [
                                            {"id": ObjectId(event.item_id)},
                                            {"title": event.label},
                                        ]
                                    }
                                }
                            },
                        )
                    else:
                        db["users"].update_one(
                            {"_id": uid},
                            {"$pull": {"watched_movies": pull_cond}},
                        )
                    show_success_toast(self.app, f"Removed '{event.label}' from watched movies.")
                elif event.action_kind == "liked":
                    m_flt = (
                        {"_id": ObjectId(event.item_id)}
                        if ObjectId.is_valid(event.item_id)
                        else {"title": event.label}
                    )
                    db["movies"].update_one(m_flt, {"$pull": {"liked_by": uname}})
                    show_success_toast(self.app, f"Removed like on '{event.label}'.")
                elif event.action_kind == "review":
                    if ObjectId.is_valid(event.item_id):
                        db["reviews"].delete_one({"_id": ObjectId(event.item_id)})
                        show_success_toast(self.app, f"Review of '{event.label}' deleted.")
                self._changed = True
                self._load_detail_worker(str(uid))
            except Exception as exc:
                show_error_toast(self.app, f"Delete failed: {exc}")

        self.app.push_screen(
            ConfirmModal(
                modal_title,
                modal_msg,
                confirm_label="Delete",
                confirm_variant="error",
            ),
            _after_confirm,
        )

    def on_resize(self, _event: Resize) -> None:
        pass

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
