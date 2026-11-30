"""
My Lists tab mixin (`tui/screens/user/home/lists_tab.py`).
"""

from typing import List, Optional

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Label, ListItem, ListView, Static, TabPane
from textual.worker import get_current_worker

from services.user.ActionService import ActionService
from services.user.AuthService import AuthService
from services.user.ProfileService import ProfileService, UserListSummary
from tui.features.user.lists.modals import AddMovieToListModal, CreateListModal
from tui.shared.modals import ConfirmModal
from tui.shared.widgets.toast import show_success_toast
from tui.shared.widgets.figlet_header import FigletHeader
from tui.shared.widgets.movie_card import MovieCard
from tui.shared.widgets.movie_grid import MovieGrid
from tui.shared.widgets.state_message import StateMessage


class HomeListsMixin(Screen):
    """Tab 3: User movie lists management and detail view."""

    def _compose_lists_tab(self) -> ComposeResult:
        with TabPane("Lists", id="tab-lists"):
            with Vertical(classes="tab-page-container"):
                with Vertical(id="lists-guest-box", classes="guest-gate-box"):
                    with Vertical(classes="guest-gate-card"):
                        yield Static(
                            "[bold #58a6ff]You haven't signed up yet[/]",
                            classes="guest-gate-title",
                        )
                        yield Static(
                            "[dim]Sign in or create an account to create and manage your personal movie lists.[/]",
                            classes="guest-gate-subtitle",
                        )
                        with Horizontal(classes="guest-gate-actions"):
                            yield Button(
                                "Sign Up",
                                variant="primary",
                                classes="btn-guest-signup",
                            )
                            yield Button(
                                "Back to Home",
                                variant="default",
                                classes="btn-guest-home",
                            )

                with Vertical(id="lists-empty-box", classes="guest-gate-box"):
                    with Vertical(classes="guest-gate-card"):
                        yield Static(
                            "[bold #58a6ff]You don't have any lists yet[/]",
                            classes="guest-gate-title",
                        )
                        yield Static(
                            "[dim]Create your first personal movie list to organize and curate your favorite films.[/]",
                            classes="guest-gate-subtitle",
                        )
                        with Horizontal(classes="guest-gate-actions"):
                            yield Button(
                                "＋ Create List",
                                variant="success",
                                id="btn-lists-empty-create",
                            )
                            yield Button(
                                "Back to Home",
                                variant="default",
                                classes="btn-guest-home",
                            )

                yield StateMessage(id="lists-state-msg")

                with Horizontal(id="lists-workspace"):
                    with Vertical(id="lists-sidebar"):
                        yield Static("Your Lists:", classes="panel-heading")
                        yield ListView(id="my-lists-listview")
                        yield Button("＋ New List", variant="success", id="btn-lists-create")
                    with Vertical(id="lists-detail-panel"):
                        yield FigletHeader(
                            "Select a list",
                            font="smslant",
                            color="#d2a8ff",
                            subtitle="Select a list on the left",
                            id="lists-selected-heading",
                        )
                        yield Static("", id="lists-selected-description")
                        with Horizontal(id="lists-detail-actions"):
                            yield Button("＋ Add Movie", variant="primary", id="btn-lists-add-movie")
                            yield Button("Delete List", variant="error", id="btn-lists-delete")
                        yield MovieGrid(
                            page_size=12,
                            id="my-lists-movie-grid",
                            removable=True,
                        )


    def _load_my_lists(self) -> None:
        session = AuthService().current_session
        state = self.query_one("#lists-state-msg", StateMessage)
        guest_box = self.query_one("#lists-guest-box", Vertical)
        empty_box = self.query_one("#lists-empty-box", Vertical)
        workspace = self.query_one("#lists-workspace", Horizontal)
        if session is None:
            self._user_lists = []
            state.clear_state()
            workspace.display = False
            empty_box.display = False
            guest_box.display = True
            return

        guest_box.display = False
        empty_box.display = False
        workspace.display = False
        state.show_loading(f"Loading lists for @{session.username}...")
        self._fetch_my_lists_worker(session.username)

    @work(thread=True, exclusive=True, group="home-lists")
    def _fetch_my_lists_worker(self, username: str) -> None:
        worker = get_current_worker()
        lists = ProfileService().get_user_lists(username)
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_my_lists, lists)

    def _render_my_lists(self, lists: List[UserListSummary]) -> None:
        self._user_lists = lists
        state = self.query_one("#lists-state-msg", StateMessage)
        empty_box = self.query_one("#lists-empty-box", Vertical)
        workspace = self.query_one("#lists-workspace", Horizontal)
        lv = self.query_one("#my-lists-listview", ListView)
        lv.clear()

        if not lists:
            self._selected_list_name = ""
            state.clear_state()
            workspace.display = False
            empty_box.display = True
            return

        empty_box.display = False
        workspace.display = True
        state.clear_state()
        for lst in lists:
            lv.append(
                ListItem(
                    Label(f"{lst.name} [dim]({lst.movies_count})[/]"),
                    name=lst.name,
                )
            )

        selected = next(
            (l for l in lists if l.name == self._selected_list_name),
            lists[0],
        )
        self._selected_list_name = selected.name
        self._render_selected_list_detail(selected)

    def _render_selected_list_detail(self, lst: Optional[UserListSummary]) -> None:
        heading = self.query_one("#lists-selected-heading", FigletHeader)
        desc_widget = self.query_one("#lists-selected-description", Static)
        grid = self.query_one("#my-lists-movie-grid", MovieGrid)

        if lst is None:
            heading.set_header("No list", subtitle="No list selected.")
            desc_widget.display = False
            desc_widget.update("")
            grid.set_movies([], page=1, total=0, page_size=12)
            return

        heading.set_header(
            lst.name,
            subtitle=f"{lst.movies_count} movies — click a poster to view details",
            single_word_max_len=10,
        )
        desc_widget.display = True
        if lst.description:
            desc_widget.update(f"[bold #58a6ff]Description:[/] {lst.description}")
        else:
            desc_widget.update("[bold #58a6ff]Description:[/] [dim italic]Not provided[/]")
        grid.set_movies(
            lst.movies,
            page=1,
            total=lst.movies_count,
            page_size=max(1, lst.movies_count),
        )

    @on(ListView.Selected, "#my-lists-listview")
    def _on_select_my_list(self, event: ListView.Selected) -> None:
        name = str(event.item.name or "")
        self._selected_list_name = name
        matched = next((l for l in self._user_lists if l.name == name), None)
        self._render_selected_list_detail(matched)

    @on(Button.Pressed, "#btn-lists-empty-create")
    def _on_lists_empty_create(self) -> None:
        self._on_lists_create()

    @on(Button.Pressed, "#btn-lists-create")
    def _on_lists_create(self) -> None:
        def _after(msg: Optional[str]) -> None:
            if msg:
                show_success_toast(self, msg)
                self._load_my_lists()
                self._refresh_my_profile()

        self.app.push_screen(CreateListModal(), _after)

    @on(Button.Pressed, "#btn-lists-add-movie")
    def _on_lists_add_movie(self) -> None:
        session = AuthService().current_session
        state = self.query_one("#lists-state-msg", StateMessage)
        if session is None:
            state.show_error("Sign in to add movies to lists.")
            return
        if not self._selected_list_name:
            state.show_error("Select or create a list first.")
            return

        def _after(msg: Optional[str]) -> None:
            if msg:
                show_success_toast(self, msg)
                self._load_my_lists()
                self._refresh_my_profile()

        self.app.push_screen(AddMovieToListModal(self._selected_list_name), _after)

    @on(Button.Pressed, "#btn-lists-delete")
    def _on_lists_delete(self) -> None:
        session = AuthService().current_session
        state = self.query_one("#lists-state-msg", StateMessage)
        if session is None:
            state.show_error("Sign in to delete lists.")
            return
        if not self._selected_list_name:
            state.show_error("Select a list first.")
            return

        list_name = self._selected_list_name

        def _after_confirm(confirmed: bool) -> None:
            if not confirmed:
                return
            ok, msg = ActionService().delete_list(session, list_name)
            if ok:
                state.show_success(msg)
                show_success_toast(self, msg)
                self._selected_list_name = ""
                self._load_my_lists()
                self._refresh_my_profile()
            else:
                state.show_error(msg)

        self.app.push_screen(
            ConfirmModal(
                title="Delete List",
                message=f"Delete list '{list_name}' and all its movies?",
                confirm_label="Accept",
                confirm_variant="error",
            ),
            _after_confirm,
        )

    @on(MovieCard.RemoveRequested)
    def _on_lists_remove_movie(self, event: MovieCard.RemoveRequested) -> None:
        session = AuthService().current_session
        state = self.query_one("#lists-state-msg", StateMessage)
        if session is None:
            state.show_error("Sign in to modify lists.")
            return
        if not self._selected_list_name:
            state.show_error("Select a list first.")
            return

        list_name = self._selected_list_name
        movie_title = event.title

        def _after_confirm(confirmed: bool) -> None:
            if not confirmed:
                return
            ok, msg = ActionService().remove_movie_from_list(
                session,
                list_name,
                movie_title,
            )
            if ok:
                state.show_success(msg)
                show_success_toast(self, msg)
                self._load_my_lists()
                self._refresh_my_profile()
            else:
                state.show_error(msg)

        self.app.push_screen(
            ConfirmModal(
                title="Remove Movie",
                message=f"Remove '{movie_title}' from '{list_name}'?",
                confirm_label="Accept",
                confirm_variant="error",
            ),
            _after_confirm,
        )

