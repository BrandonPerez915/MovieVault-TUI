"""
Admin CRUD & Entity Detail Modals (`tui/modals/admin_crud.py`).

Provides:
- `AdminEditModal`: Generic field editor modal for movies, directors, actors, users, and reviews.
- `AdminEntityDetailModal`: Inspects, edits, and deletes a director, actor, user, or review in MongoDB.
"""

from datetime import datetime
import re
from typing import Any, Dict, List, Literal, Optional, Tuple

from bson import ObjectId
from rich.markup import escape as rich_escape
from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Click
from textual.message import Message
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import Button, Input, Label, ListItem, ListView, Static, TextArea
from textual.worker import get_current_worker

from databases.mongodb import MongoConnection
from services.movies.CatalogService import CatalogService
from services.user.AuthService import AuthService
from tui.features.user.feed.modals import _truncate_movie_title
from tui.shared.modals.common import ConfirmModal
from tui.shared.widgets.toast import show_error_toast, show_success_toast
from tui.shared.widgets.poster import PosterImage


class AdminEditModal(ModalScreen[Optional[Dict[str, str]]]):
    """Reusable modal form for editing entity fields in MongoDB."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=True),
    ]

    def __init__(
        self,
        title: str,
        fields: List[Tuple[str, str, str, bool]],
    ) -> None:
        """
        `fields`: list of `(field_key, label, initial_value, is_multiline)`.
        """
        super().__init__()
        self._title = title
        self._fields = fields

    def compose(self) -> ComposeResult:
        wide_keys = {"title", "email", "synopsis", "bio", "content"}
        with Vertical(id="admin-edit-modal-card", classes="modal-card"):
            yield Static(f"[bold #58a6ff]{self._title}[/]", classes="panel-heading")
            with VerticalScroll(id="admin-edit-scroll"):
                idx = 0
                while idx < len(self._fields):
                    key, label, val, multiline = self._fields[idx]
                    is_wide = multiline or key in wide_keys
                    if not is_wide and idx + 1 < len(self._fields):
                        next_key, next_label, next_val, next_multi = self._fields[idx + 1]
                        next_wide = next_multi or next_key in wide_keys
                        if not next_wide:
                            with Horizontal(classes="inline-fields-row"):
                                with Vertical(classes="inline-field-col"):
                                    yield Label(label)
                                    yield Input(value=val, id=f"admin-edit-{key}")
                                with Vertical(classes="inline-field-col inline-field-col-last"):
                                    yield Label(next_label)
                                    yield Input(value=next_val, id=f"admin-edit-{next_key}")
                            idx += 2
                            continue

                    yield Label(label)
                    if multiline:
                        yield TextArea(val, id=f"admin-edit-{key}", classes="admin-edit-textarea")
                    else:
                        yield Input(value=val, id=f"admin-edit-{key}")
                    idx += 1
            with Horizontal(id="admin-edit-actions", classes="modal-actions"):
                yield Button("Save Changes", variant="success", id="btn-admin-edit-save")
                yield Button("Cancel [Esc]", variant="default", id="btn-admin-edit-cancel")

    @on(Button.Pressed, "#btn-admin-edit-save")
    def _on_save(self) -> None:
        result: Dict[str, str] = {}
        for key, _label, _val, multiline in self._fields:
            if multiline:
                result[key] = self.query_one(f"#admin-edit-{key}", TextArea).text
            else:
                result[key] = self.query_one(f"#admin-edit-{key}", Input).value
        self.dismiss(result)

    @on(Button.Pressed, "#btn-admin-edit-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class AdminEntityDetailModal(ModalScreen[Optional[str]]):
    """Modal showing full DB details + Edit/Delete actions for a Director, Actor, User, or Review."""

    BINDINGS = [
        Binding("escape", "close", "Close", show=True),
    ]

    def __init__(
        self,
        entity_kind: Literal["director", "actor", "user", "review"],
        identifier: str,
        fallback_name: str = "",
    ) -> None:
        super().__init__()
        self._kind = entity_kind
        self._identifier = identifier
        self._fallback_name = fallback_name
        self._doc: Optional[Dict[str, Any]] = None
        self._extra: Dict[str, Any] = {}

    def compose(self) -> ComposeResult:
        with Vertical(id="admin-entity-modal-card", classes="modal-card"):
            yield Static(
                f"[bold #58a6ff]ADMIN INSPECTOR — {self._kind.upper()}[/]",
                id="admin-entity-modal-title",
                classes="panel-heading",
            )
            with VerticalScroll(id="admin-entity-scroll"):
                with Horizontal(id="admin-entity-hero"):
                    yield PosterImage(
                        poster_url="",
                        title=self._fallback_name or self._identifier,
                        cells_width=16,
                        cells_height=10,
                        size="w185",
                        kind="person",
                        id="admin-entity-poster",
                    )
                    yield Static("Loading...", id="admin-entity-body")
            with Horizontal(classes="modal-actions"):
                yield Button("Edit", variant="primary", id="btn-admin-entity-edit")
                yield Button("Delete", variant="error", id="btn-admin-entity-delete")
                yield Button("Close [Esc]", variant="default", id="btn-admin-entity-close")

    def on_mount(self) -> None:
        self._load_entity()

    def _get_db(self):
        mongo = MongoConnection()
        if mongo.initialized and mongo.database is not None:
            return mongo.database
        return None

    def _load_entity(self) -> None:
        db = self._get_db()
        if db is None:
            self.query_one("#admin-entity-body", Static).update(
                "[bold #f85149]MongoDB is not connected.[/]"
            )
            return

        doc: Optional[Dict[str, Any]] = None
        extra: Dict[str, Any] = {}

        if self._kind in ("director", "actor"):
            col = "directors" if self._kind == "director" else "actors"
            if ObjectId.is_valid(self._identifier):
                doc = db[col].find_one({"_id": ObjectId(self._identifier)})
            if doc is None and (self._fallback_name or self._identifier):
                doc = db[col].find_one({"name": self._fallback_name or self._identifier})
            if doc is not None:
                field_key = "directors.name" if self._kind == "director" else "cast.name"
                movies = list(
                    db["movies"].find({field_key: doc.get("name", "")}, {"title": 1, "release_year": 1}).limit(15)
                )
                extra["movies"] = [
                    f"{m.get('title', 'Untitled')} ({m.get('release_year') or '—'})"
                    for m in movies
                ]

        elif self._kind == "user":
            doc = db["users"].find_one({"username": self._identifier})
            if doc is not None:
                extra["reviews_count"] = db["reviews"].count_documents(
                    {"owner.username": doc.get("username", "")}
                )

        elif self._kind == "review":
            if ObjectId.is_valid(self._identifier):
                doc = db["reviews"].find_one({"_id": ObjectId(self._identifier)})

        self._doc = doc
        self._extra = extra
        self._render_entity()

    def _render_entity(self) -> None:
        poster = self.query_one("#admin-entity-poster", PosterImage)
        body = self.query_one("#admin-entity-body", Static)

        if self._doc is None:
            poster.display = False
            body.update(f"[bold #f85149]{self._kind.capitalize()} record not found in MongoDB.[/]")
            self.query_one("#btn-admin-entity-edit", Button).disabled = True
            self.query_one("#btn-admin-entity-delete", Button).disabled = True
            return

        doc = self._doc
        if self._kind in ("director", "actor"):
            poster.display = True
            purl = str(doc.get("poster_url") or doc.get("profile_url") or "")
            name = str(doc.get("name") or "Unknown")
            poster.set_poster(purl, name)
            movies_list = ", ".join(self._extra.get("movies") or []) or "None linked"
            body.update(
                f"[bold #79c0ff]{name}[/]\n"
                f"[dim]_id: {doc.get('_id')}[/]\n\n"
                f"• [bold]Birth Year:[/] {doc.get('birth_year') or '—'}\n"
                f"• [bold]Nationality:[/] {doc.get('nationality') or '—'}\n"
                f"• [bold]Active:[/] {'Yes' if doc.get('is_active', True) else 'No'}\n"
                f"• [bold]Bio:[/] {str(doc.get('bio') or 'No biography available.').strip()}\n\n"
                f"• [bold]Filmography ({len(self._extra.get('movies') or [])}):[/] {movies_list}"
            )

        elif self._kind == "user":
            poster.display = True
            uname = str(doc.get("username") or "")
            poster.set_poster(str(doc.get("avatar_url") or ""), uname)
            created = doc.get("created_at")
            created_str = created.strftime("%Y-%m-%d %H:%M UTC") if isinstance(created, datetime) else "—"
            body.update(
                f"[bold #79c0ff]@{uname}[/]  [dim]({doc.get('role', 'user')})[/]\n"
                f"[dim]_id: {doc.get('_id')}[/]\n\n"
                f"• [bold]Email:[/] {doc.get('email') or '—'}\n"
                f"• [bold]Role:[/] {doc.get('role') or 'user'}\n"
                f"• [bold]Created:[/] {created_str}\n"
                f"• [bold]Lists:[/] {len(doc.get('lists') or [])}  │  "
                f"[bold]Watched:[/] {len(doc.get('watched_movies') or [])}  │  "
                f"[bold]Reviews:[/] {self._extra.get('reviews_count', 0)}\n"
                f"• [bold]Bio:[/] {str(doc.get('bio') or 'No bio.').strip()}"
            )

        elif self._kind == "review":
            poster.display = False
            owner = (doc.get("owner") or {}).get("username") or "unknown"
            movie_title = (doc.get("movie") or {}).get("title") or "Unknown"
            created = doc.get("created_at")
            created_str = created.strftime("%Y-%m-%d %H:%M UTC") if isinstance(created, datetime) else "—"
            liked_by = ", ".join(f"@{u}" for u in (doc.get("liked_by") or [])) or "None"
            body.update(
                f"[bold #79c0ff]Review on {movie_title}[/] by [bold]@{owner}[/]\n"
                f"[dim]_id: {doc.get('_id')}[/]\n\n"
                f"• [bold]Rating:[/] ★ {doc.get('rating', '—')}  │  "
                f"[bold]Likes:[/] ♥ {int(doc.get('likes') or 0)}  │  "
                f"[bold]Created:[/] {created_str}\n"
                f"• [bold]Liked by:[/] {liked_by}\n\n"
                f"• [bold]Content:[/]\n  {str(doc.get('content') or '').strip()}"
            )

    @on(Button.Pressed, "#btn-admin-entity-edit")
    def _on_edit(self) -> None:
        if self._doc is None:
            return
        doc = self._doc
        if self._kind in ("director", "actor"):
            fields = [
                ("name", "Name", str(doc.get("name") or ""), False),
                ("birth_year", "Birth Year", str(doc.get("birth_year") or ""), False),
                ("nationality", "Nationality", str(doc.get("nationality") or ""), False),
                ("is_active", "Is Active (true/false)", "true" if doc.get("is_active", True) else "false", False),
                ("bio", "Biography", str(doc.get("bio") or ""), True),
            ]
        elif self._kind == "user":
            fields = [
                ("username", "Username", str(doc.get("username") or ""), False),
                ("email", "Email", str(doc.get("email") or ""), False),
                ("role", "Role (user / admin)", str(doc.get("role") or "user"), False),
                ("bio", "Bio", str(doc.get("bio") or ""), True),
            ]
        else:
            fields = [
                ("rating", "Rating (0.5 - 5.0)", str(doc.get("rating") or "4.0"), False),
                ("content", "Review Content", str(doc.get("content") or ""), True),
            ]

        def _after_edit(vals: Optional[Dict[str, str]]) -> None:
            if not vals:
                return
            self._apply_edit(vals)

        self.app.push_screen(AdminEditModal(f"Edit {self._kind.capitalize()}", fields), _after_edit)

    def _apply_edit(self, vals: Dict[str, str]) -> None:
        db = self._get_db()
        if db is None or self._doc is None:
            return
        try:
            if self._kind in ("director", "actor"):
                col = "directors" if self._kind == "director" else "actors"
                old_name = str(self._doc.get("name") or "")
                new_name = vals["name"].strip() or old_name
                raw_year = vals["birth_year"].strip()
                birth_year = int(raw_year) if raw_year.isdigit() else None
                is_active = vals["is_active"].strip().lower() in ("true", "1", "yes", "si")
                db[col].update_one(
                    {"_id": self._doc["_id"]},
                    {
                        "$set": {
                            "name": new_name,
                            "birth_year": birth_year,
                            "nationality": vals["nationality"].strip() or "Unknown",
                            "is_active": is_active,
                            "bio": vals["bio"].strip(),
                        }
                    },
                )
                if new_name != old_name:
                    arr_field = "directors" if self._kind == "director" else "cast"
                    db["movies"].update_many(
                        {f"{arr_field}.id": self._doc["_id"]},
                        {"$set": {f"{arr_field}.$[elem].name": new_name}},
                        array_filters=[{"elem.id": self._doc["_id"]}],
                    )
            elif self._kind == "user":
                old_uname = str(self._doc.get("username") or "")
                new_uname = vals["username"].strip() or old_uname
                role = vals["role"].strip().lower()
                if role not in ("user", "admin"):
                    role = "user"
                db["users"].update_one(
                    {"_id": self._doc["_id"]},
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
                self._identifier = new_uname
            elif self._kind == "review":
                rating = max(0.5, min(5.0, float(vals["rating"].strip())))
                db["reviews"].update_one(
                    {"_id": self._doc["_id"]},
                    {"$set": {"rating": rating, "content": vals["content"].strip()}},
                )
            show_success_toast(self, f"{self._kind.capitalize()} updated in MongoDB")
            self.dismiss("updated")
        except Exception as exc:
            show_error_toast(self, f"Error updating {self._kind}: {exc}")

    @on(Button.Pressed, "#btn-admin-entity-delete")
    def _on_delete(self) -> None:
        if self._doc is None:
            return
        if self._kind == "user":
            session = AuthService().current_session
            if session and str(self._doc.get("username") or "") == session.username:
                show_error_toast(self, "Cannot delete the currently logged-in admin user.")
                return

        def _after_confirm(confirmed: bool) -> None:
            if not confirmed or self._doc is None:
                return
            db = self._get_db()
            if db is None:
                return
            try:
                if self._kind in ("director", "actor"):
                    col = "directors" if self._kind == "director" else "actors"
                    arr_field = "directors" if self._kind == "director" else "cast"
                    db[col].delete_one({"_id": self._doc["_id"]})
                    db["movies"].update_many(
                        {},
                        {"$pull": {arr_field: {"id": self._doc["_id"]}}},
                    )
                elif self._kind == "user":
                    uname = str(self._doc.get("username") or "")
                    db["users"].delete_one({"_id": self._doc["_id"]})
                    db["reviews"].delete_many({"owner.username": uname})
                    db["movies"].update_many(
                        {},
                        {"$pull": {"liked_by": uname, "watched_by": uname}},
                    )
                elif self._kind == "review":
                    db["reviews"].delete_one({"_id": self._doc["_id"]})
                show_success_toast(self, f"{self._kind.capitalize()} deleted from MongoDB")
                self.dismiss("deleted")
            except Exception as exc:
                show_error_toast(self, f"Error deleting {self._kind}: {exc}")

        self.app.push_screen(
            ConfirmModal(
                title=f"Delete {self._kind.capitalize()}",
                message=f"Permanently delete this {self._kind} from MongoDB?",
                confirm_label="Delete",
                confirm_variant="error",
            ),
            _after_confirm,
        )

    @on(Button.Pressed, "#btn-admin-entity-close")
    def action_close(self) -> None:
        self.dismiss(None)


class _AdminListMovieRow(Horizontal):
    """Row inside AdminUserListModal with movie title and red '✕' remove button."""

    class RemoveMovie(Message):
        def __init__(self, idx: int) -> None:
            super().__init__()
            self.idx = idx

    def __init__(self, idx: int, title: str, year: int) -> None:
        super().__init__(classes="ac-removable-row")
        self._idx = idx
        self._title = title
        self._year = year

    def compose(self) -> ComposeResult:
        yr = str(self._year) if self._year else "—"
        yield Static(f"[bold]{rich_escape(self._title)}[/] [dim]({yr})[/]", classes="ac-row-label")
        rm = Static("[bold #f85149]✕[/]", classes="ac-row-remove")
        rm.tooltip = f"Remove {self._title} from list"
        yield rm

    @on(Click, ".ac-row-remove")
    def _on_remove_clicked(self, event: Click) -> None:
        event.stop()
        self.post_message(self.RemoveMovie(self._idx))


class AdminUserListModal(ModalScreen[bool]):
    """Modal for admins to inspect and edit a user's list (name, description, add/remove movies)."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=True),
    ]

    def __init__(
        self,
        user_id: ObjectId,
        username: str,
        list_name: str,
        description: str,
        movies: List[Dict[str, Any]],
    ) -> None:
        super().__init__()
        self._user_id = user_id
        self._username = username
        self._orig_name = list_name
        self._description = description
        # Each entry: {"id": ObjectId|None, "title": str, "release_year": int}
        self._movies: List[Dict[str, Any]] = list(movies)
        self._debounce_timer: Optional[Timer] = None
        self._suppress_debounce: bool = False

    def compose(self) -> ComposeResult:
        with Vertical(id="admin-user-list-modal-card", classes="modal-card"):
            yield Static(
                f"[bold #58a6ff]EDIT LIST[/]  [dim]•[/]  [bold #d2a8ff]@{rich_escape(self._username)}[/]",
                classes="panel-heading",
            )
            with VerticalScroll(id="admin-list-modal-body"):
                yield Label("List Name:", classes="field-label")
                yield Input(value=self._orig_name, placeholder="List name...", id="inp-admin-list-name")

                yield Label("Description:", classes="field-label")
                yield Input(
                    value=self._description,
                    placeholder="Optional description...",
                    id="inp-admin-list-desc",
                )

                yield Label("Add Movie to List:", classes="field-label")
                with Horizontal(id="admin-list-add-row"):
                    yield Input(
                        placeholder="Type movie title to search & add...",
                        id="inp-admin-list-add-movie",
                    )
                    yield Button("+ Add", variant="primary", id="btn-admin-list-add-movie")

                yield Static(
                    f"MOVIES IN LIST ({len(self._movies)})",
                    id="admin-list-movies-heading",
                    classes="panel-heading",
                )
                yield VerticalScroll(id="admin-list-movies-scroll")

            with Horizontal(id="admin-list-modal-actions", classes="modal-actions"):
                yield Button("Save Changes", variant="success", id="btn-admin-list-save")
                yield Button("Cancel [Esc]", variant="default", id="btn-admin-list-cancel")

        yield ListView(id="admin-list-suggestions", classes="filter-suggestions-list")

    def on_mount(self) -> None:
        self.query_one("#admin-list-suggestions", ListView).display = False
        self._render_movies()

    def _hide_suggestions(self) -> None:
        try:
            self.query_one("#admin-list-suggestions", ListView).display = False
        except Exception:
            pass

    @on(events.DescendantFocus)
    def _on_descendant_focus(self, event: events.DescendantFocus) -> None:
        lv = self.query_one("#admin-list-suggestions", ListView)
        if not lv.display:
            return
        add_inp = self.query_one("#inp-admin-list-add-movie", Input)
        if event.widget is add_inp or event.widget is lv or lv in event.widget.ancestors:
            return
        lv.display = False

    @on(Input.Changed, "#inp-admin-list-add-movie")
    def _on_add_movie_changed(self, event: Input.Changed) -> None:
        if self._suppress_debounce:
            return
        if self.focused is not event.input:
            return
        if self._debounce_timer is not None:
            self._debounce_timer.stop()
        q = event.value.strip()
        if not q:
            self._hide_suggestions()
            return
        self._debounce_timer = self.set_timer(0.4, lambda: self._search_movies_worker(q))

    @work(thread=True, exclusive=True, group="admin-list-movie-search")
    def _search_movies_worker(self, query: str) -> None:
        worker = get_current_worker()
        items: List[Tuple[str, str]] = []
        try:
            mongo = MongoConnection()
            db = mongo.database if mongo.initialized else None
            if db is not None:
                for m in CatalogService().search_movies_local(db, query, limit=8):
                    yr = str(m.release_year) if m.release_year else "—"
                    rt = f"★ {m.rating:.1f}" if m.rating else "★ —"
                    short_t = _truncate_movie_title(m.title)
                    items.append((m.title, f"{short_t} [dim]({yr})[/]  [bold #f0883e]{rt}[/]"))
        except Exception:
            pass
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_suggestions, items)

    def _render_suggestions(self, items: List[Tuple[str, str]]) -> None:
        lv = self.query_one("#admin-list-suggestions", ListView)
        inp = self.query_one("#inp-admin-list-add-movie", Input)
        lv.clear()
        if not items or self.focused is not inp:
            lv.display = False
            return
        for full_val, markup in items:
            lv.append(ListItem(Label(markup), name=full_val))
        reg = inp.region
        lv.styles.width = max(24, reg.width)
        lv.styles.offset = (reg.x, reg.y + reg.height)
        lv.display = True

    @on(ListView.Selected, "#admin-list-suggestions")
    def _on_suggestion_selected(self, event: ListView.Selected) -> None:
        chosen = event.item.name or ""
        inp = self.query_one("#inp-admin-list-add-movie", Input)
        if chosen:
            self._suppress_debounce = True
            try:
                inp.value = chosen
            finally:
                self._suppress_debounce = False
            inp.focus()
        self._hide_suggestions()

    def _render_movies(self) -> None:
        self.query_one("#admin-list-movies-heading", Static).update(
            f"MOVIES IN LIST ({len(self._movies)})"
        )
        box = self.query_one("#admin-list-movies-scroll", VerticalScroll)
        box.remove_children()
        if not self._movies:
            box.mount(Static("[dim]No movies in this list yet.[/]", classes="ac-list-empty"))
            return
        for idx, m in enumerate(self._movies):
            box.mount(
                _AdminListMovieRow(
                    idx=idx,
                    title=str(m.get("title") or "Untitled"),
                    year=int(m.get("release_year") or 0),
                )
            )

    @on(_AdminListMovieRow.RemoveMovie)
    def _on_remove_movie(self, event: _AdminListMovieRow.RemoveMovie) -> None:
        if 0 <= event.idx < len(self._movies):
            removed = self._movies.pop(event.idx)
            self._render_movies()
            show_success_toast(self.app, f"Removed '{removed.get('title')}' (click Save to apply).")

    @on(Button.Pressed, "#btn-admin-list-add-movie")
    def _on_add_movie_pressed(self) -> None:
        self._hide_suggestions()
        inp = self.query_one("#inp-admin-list-add-movie", Input)
        title_q = inp.value.strip()
        if not title_q:
            show_error_toast(self.app, "Enter a movie title to add.")
            return
        mongo = MongoConnection()
        db = mongo.database if mongo.initialized else None
        if db is None:
            show_error_toast(self.app, "MongoDB is not connected.")
            return
        doc = db["movies"].find_one(
            {"title": {"$regex": f"^{re.escape(title_q)}$", "$options": "i"}},
            {"_id": 1, "title": 1, "release_year": 1},
        )
        if doc is None:
            doc = db["movies"].find_one(
                {"title": {"$regex": re.escape(title_q), "$options": "i"}},
                {"_id": 1, "title": 1, "release_year": 1},
            )
        if doc is None:
            show_error_toast(self.app, f"Movie '{title_q}' not found in MongoDB.")
            return
        existing_titles = {str(m.get("title") or "").lower() for m in self._movies}
        if str(doc.get("title") or "").lower() in existing_titles:
            show_error_toast(self.app, f"'{doc.get('title')}' is already in this list.")
            return
        self._movies.append(
            {
                "id": doc["_id"],
                "title": str(doc.get("title") or ""),
                "release_year": int(doc.get("release_year") or 0),
            }
        )
        self._suppress_debounce = True
        try:
            inp.value = ""
        finally:
            self._suppress_debounce = False
        self._render_movies()
        show_success_toast(self.app, f"Added '{doc.get('title')}' (click Save to apply).")

    @on(Button.Pressed, "#btn-admin-list-save")
    def _on_save_pressed(self) -> None:
        new_name = self.query_one("#inp-admin-list-name", Input).value.strip()
        new_desc = self.query_one("#inp-admin-list-desc", Input).value.strip()
        if not new_name:
            show_error_toast(self.app, "List name cannot be empty.")
            return
        mongo = MongoConnection()
        db = mongo.database if mongo.initialized else None
        if db is None:
            show_error_toast(self.app, "MongoDB is not connected.")
            return
        movies_payload = [
            {
                "id": m["id"],
                "title": m["title"],
            }
            if m.get("id") is not None
            else {"title": m["title"]}
            for m in self._movies
        ]
        try:
            db["users"].update_one(
                {"_id": self._user_id, "lists.name": self._orig_name},
                {
                    "$set": {
                        "lists.$.name": new_name,
                        "lists.$.description": new_desc,
                        "lists.$.movies": movies_payload,
                        "lists.$.updated_at": datetime.utcnow(),
                    }
                },
            )
            show_success_toast(self.app, f"List '{new_name}' updated.")
            self.dismiss(True)
        except Exception as exc:
            show_error_toast(self.app, f"Failed to save list: {exc}")

    @on(Button.Pressed, "#btn-admin-list-cancel")
    def action_cancel(self) -> None:
        self.dismiss(False)
