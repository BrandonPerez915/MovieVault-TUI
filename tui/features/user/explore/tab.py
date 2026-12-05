"""
Explore tab mixin (`tui/screens/user/home/explore_tab.py`).
"""

import re
from typing import Dict, List, Tuple

from textual import events, on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Input, Label, ListItem, ListView, Select, Static, TabPane
from textual.worker import get_current_worker

from databases.mongodb import MongoConnection
from services.user.AuthService import AuthService
from services.movies.CatalogService import CatalogService
from services.query.QueryCatalogService import get_query_by_id
from tui.features.user.feed.modals import _truncate_movie_title, _truncate_person_name
from tui.features.user.constants import (
    DIARY_MODES,
    REC_MODES,
    SEARCH_MODES,
    SOCIAL_FIELDS,
    SOCIAL_MODES,
    _EXPLORE_DEBOUNCE_FIELDS,
)
from tui.features.user.movies.person_screen import PersonScreen
from tui.features.user.explore.query_results_screen import QueryResultsScreen
from tui.features.user.movies.reviews_screen import ReviewsScreen
from tui.features.user.home.search_results_screen import SearchResultsScreen
from tui.shared.widgets.figlet_header import FigletHeader


class HomeExploreMixin(Screen):
    """Tab 4: Movies, Activity, Recommendations, and Social forms with debounced overlays."""

    def _compose_explore_tab(self) -> ComposeResult:
        with TabPane("Explore", id="tab-explore"):
            with VerticalScroll(classes="tab-page-scroll"):
                with Vertical(id="explore-container"):
                    with Horizontal(id="explore-selector-bar"):
                        yield Label("Section:")
                        yield Select(
                            [
                                ("Movies", "movies"),
                                ("Activity", "activity"),
                                ("Recommendations", "recs"),
                                ("Social", "social"),
                            ],
                            value="movies",
                            allow_blank=False,
                            id="explore-section-select",
                        )

                    with Vertical(id="search-form-card", classes="query-form-card"):
                        yield FigletHeader(
                            "Movies",
                            font="slant",
                            color="#58a6ff",
                            subtitle="Choose how to search. If a movie is not in your local catalog, it will automatically be fetched from TMDB.",
                        )
                        yield Label("Search criteria:", classes="field-label")
                        yield Select(
                            SEARCH_MODES,
                            value="mongo_req_1",
                            allow_blank=False,
                            id="search-mode-select",
                            classes="form-mode-select",
                        )
                        yield Vertical(id="search-dynamic-fields")
                        with Horizontal(classes="form-submit-row"):
                            yield Button(
                                "🔍 Search [Enter]",
                                variant="success",
                                id="btn-submit-search",
                            )

                    with Vertical(id="diary-form-card", classes="query-form-card"):
                        yield FigletHeader(
                            "Activity",
                            font="slant",
                            color="#58a6ff",
                            subtitle="Choose an activity query for your active session. Results open in a dedicated view.",
                        )
                        yield Label("Activity to query:", classes="field-label")
                        yield Select(
                            DIARY_MODES,
                            value="cassandra_req_1",
                            allow_blank=False,
                            id="diary-mode-select",
                            classes="form-mode-select",
                        )
                        yield Vertical(id="diary-dynamic-fields")
                        with Horizontal(classes="form-submit-row"):
                            yield Button(
                                "🔍 Search [Enter]",
                                variant="success",
                                id="btn-run-diary",
                            )

                    with Vertical(id="rec-form-card", classes="query-form-card"):
                        yield FigletHeader(
                            "Recommendations",
                            font="smslant",
                            color="#58a6ff",
                            subtitle="Choose a recommendation criterion based on your profile and friends. Results open in a dedicated view.",
                        )
                        yield Label("Recommendation type:", classes="field-label")
                        yield Select(
                            REC_MODES,
                            value="dgraph_req_2",
                            allow_blank=False,
                            id="rec-mode-select",
                            classes="form-mode-select",
                        )
                        yield Vertical(id="rec-dynamic-fields")
                        with Horizontal(classes="form-submit-row"):
                            yield Button(
                                "🔍 Search [Enter]",
                                variant="success",
                                id="btn-run-recs",
                            )

                    with Vertical(id="social-form-card", classes="query-form-card"):
                        yield FigletHeader(
                            "Social",
                            font="slant",
                            color="#d2a8ff",
                            subtitle="Discover users, search community reviews, and explore recent social activity.",
                        )
                        yield Label("Social query:", classes="field-label")
                        yield Select(
                            SOCIAL_MODES,
                            value="social_users",
                            allow_blank=False,
                            id="social-mode-select",
                            classes="form-mode-select",
                        )
                        yield Vertical(id="social-dynamic-fields")
                        with Horizontal(classes="form-submit-row"):
                            yield Button(
                                "🔍 Search [Enter]",
                                variant="success",
                                id="btn-run-social",
                            )


    def _hide_explore_suggestions(self) -> None:
        try:
            lv = self.query_one("#explore-suggestions-list", ListView)
            lv.display = False
        except Exception:
            pass

    @on(events.DescendantFocus)
    def _on_explore_descendant_focus(self, event: events.DescendantFocus) -> None:
        lv = self.query_one("#explore-suggestions-list", ListView)
        if not lv.display:
            return
        widget = event.widget
        if (
            widget is self._explore_active_input
            or widget is lv
            or lv in widget.ancestors
        ):
            return
        lv.display = False

    @on(Input.Changed, ".query-field-input")
    def _on_explore_field_changed(self, event: Input.Changed) -> None:
        if self._explore_suppress_debounce:
            return
        inp = event.input
        if self.focused is not inp:
            return
        kind = _EXPLORE_DEBOUNCE_FIELDS.get(inp.name or "")
        if not kind:
            self._hide_explore_suggestions()
            return
        if self._explore_debounce_timer is not None:
            self._explore_debounce_timer.stop()
        q = event.value.strip()
        if not q:
            lv = self.query_one("#explore-suggestions-list", ListView)
            lv.clear()
            lv.display = False
            return
        self._explore_active_input = inp
        self._explore_debounce_timer = self.set_timer(
            0.4,
            lambda: self._explore_debounce_worker(kind, q),
        )

    @work(thread=True, exclusive=True, group="explore-debounce")
    def _explore_debounce_worker(self, kind: str, query: str) -> None:
        worker = get_current_worker()
        items: List[Tuple[str, str]] = []  # (full_value, display_markup)
        try:
            mongo = MongoConnection()
            db = mongo.database if mongo.initialized else None
            if db is not None:
                if kind == "movie":
                    movies = CatalogService().search_movies_local(db, query, limit=8)
                    for m in movies:
                        yr = str(m.release_year) if m.release_year else "—"
                        rt = f"★ {m.rating:.1f}" if m.rating else "★ —"
                        short_t = _truncate_movie_title(m.title)
                        items.append(
                            (m.title, f"{short_t} [dim]({yr})[/]  [bold #f0883e]{rt}[/]")
                        )
                elif kind in ("director", "actor"):
                    col = "directors" if kind == "director" else "actors"
                    rx = {"$regex": re.escape(query), "$options": "i"}
                    for doc in db[col].find(
                        {"name": rx},
                        {"name": 1, "nationality": 1, "birth_year": 1},
                    ).limit(8):
                        n = str(doc.get("name") or "").strip()
                        if n:
                            short_n = _truncate_person_name(n)
                            nat = str(doc.get("nationality") or "").strip()
                            byear = str(doc.get("birth_year") or "").strip()
                            meta_parts = [p for p in (nat, byear) if p]
                            meta_str = f" [dim]({' · '.join(meta_parts)})[/]" if meta_parts else ""
                            items.append((n, f"{short_n}{meta_str}"))
                elif kind == "user":
                    clean_u = query.lstrip("@")
                    rx = {"$regex": re.escape(clean_u), "$options": "i"}
                    for doc in db["users"].find({"username": rx}, {"username": 1}).limit(8):
                        un = str(doc.get("username") or "").strip()
                        if un:
                            items.append((un, f"@{un}"))
                elif kind == "list":
                    session = AuthService().current_session
                    if session is not None:
                        udoc = db["users"].find_one(
                            {"username": session.username}, {"lists": 1}
                        )
                        ql = query.lower()
                        for lst in (udoc or {}).get("lists") or []:
                            lname = str(lst.get("name") or "").strip()
                            if lname and ql in lname.lower():
                                cnt = len(lst.get("movies") or [])
                                items.append((lname, f"{lname} [dim]({cnt} movies)[/]"))
        except Exception:
            pass
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_explore_suggestions, items)

    def _render_explore_suggestions(self, items: List[Tuple[str, str]]) -> None:
        lv = self.query_one("#explore-suggestions-list", ListView)
        inp = self._explore_active_input
        lv.clear()
        if not items or inp is None or self.focused is not inp:
            lv.display = False
            return
        for full_val, markup in items:
            lv.append(ListItem(Label(markup), name=full_val))
        reg = inp.region
        lv.styles.width = max(24, reg.width)
        lv.styles.offset = (reg.x, reg.y + reg.height)
        lv.display = True

    @on(ListView.Selected, "#explore-suggestions-list")
    def _on_explore_suggestion_selected(self, event: ListView.Selected) -> None:
        chosen = event.item.name or ""
        inp = self._explore_active_input
        if chosen and inp is not None:
            self._explore_suppress_debounce = True
            try:
                inp.value = chosen
            finally:
                self._explore_suppress_debounce = False
            inp.focus()
        self._hide_explore_suggestions()

    def _rebuild_query_fields(
        self,
        container_id: str,
        query_id: str,
        input_class: str,
    ) -> None:
        container = self.query_one(container_id, Vertical)
        container.remove_children()
        spec = get_query_by_id(query_id)
        if spec is None:
            return

        inline_pairs = {
            ("start_date", "end_date"),
            ("start_decade", "end_decade"),
            ("genre", "country"),
            ("actor", "director"),
            ("min_rating", "director"),
            ("min_rating", "max_rating"),
        }
        pair_hints = {
            ("start_date", "end_date"): "Leave both empty to ignore (default: last 30 days, YYYY-MM-DD)",
            ("min_rating", "max_rating"): "Leave both empty to ignore (show all ratings 0.0 - 5.0)",
        }
        single_hints = {
            "genre": "Leave empty to ignore (show all watched movies)",
            "movie_title": "Exact movie title (ignored when My List Activity is selected)",
            "history_type": "Choose which type of activity history to query",
        }

        visible_params = [p for p in spec.params if p.name not in ("page", "username")]
        idx = 0
        while idx < len(visible_params):
            p = visible_params[idx]
            if (
                idx + 1 < len(visible_params)
                and (p.name, visible_params[idx + 1].name) in inline_pairs
            ):
                end_p = visible_params[idx + 1]
                row = Horizontal(classes="inline-fields-row")
                container.mount(row)
                for col_param, col_cls in (
                    (p, "inline-field-col"),
                    (end_p, "inline-field-col inline-field-col-last"),
                ):
                    col = Vertical(classes=col_cls)
                    row.mount(col)
                    col.mount(Label(f"{col_param.label}:", classes="field-label"))
                    col.mount(
                        Input(
                            value=col_param.default,
                            placeholder=col_param.placeholder,
                            name=col_param.name,
                            classes=f"query-field-input {input_class}",
                        )
                    )
                if input_class == "diary-field-input":
                    hint = pair_hints.get((p.name, end_p.name))
                    if hint:
                        container.mount(Static(f"[dim]{hint}[/]", classes="field-hint"))
                idx += 2
                continue

            container.mount(Label(f"{p.label}:", classes="field-label"))
            if p.options:
                container.mount(
                    Select(
                        p.options,
                        value=p.default or p.options[0][1],
                        allow_blank=False,
                        name=p.name,
                        classes=f"query-field-input {input_class}",
                    )
                )
            else:
                container.mount(
                    Input(
                        value=p.default,
                        placeholder=p.placeholder,
                        name=p.name,
                        classes=f"query-field-input {input_class}",
                    )
                )
            if input_class == "diary-field-input":
                hint = single_hints.get(p.name)
                if hint:
                    container.mount(Static(f"[dim]{hint}[/]", classes="field-hint"))
            idx += 1

    def _collect_query_params(
        self,
        query_id: str,
        input_class: str,
    ) -> Dict[str, str]:
        spec = get_query_by_id(query_id)
        defaults = {p.name: p.default for p in spec.params} if spec else {}
        params: Dict[str, str] = {}
        for inp in self.query(f".{input_class}"):
            if isinstance(inp, Input) and inp.name:
                val = inp.value.strip()
                if not val and defaults.get(inp.name):
                    val = defaults[inp.name]
                params[inp.name] = val
            elif isinstance(inp, Select) and inp.name:
                val = str(inp.value)
                if (not val or val == "Select.BLANK") and defaults.get(inp.name):
                    val = defaults[inp.name]
                params[inp.name] = val
        return params

    @staticmethod
    def _build_breadcrumb(
        modes: List[Tuple[str, str]],
        query_id: str,
        params: Dict[str, str],
        fallback: str,
    ) -> str:
        mode_label = next((label for label, qid in modes if qid == query_id), fallback)
        summary_parts = [f"{k}={v}" for k, v in params.items() if k != "page" and v]
        return f"{mode_label} ({', '.join(summary_parts)})" if summary_parts else mode_label

    # =========================================================================
    # TAB 2: EXPLORE (MOVIES, ACTIVITY, RECOMMENDATIONS)
    # =========================================================================

    @on(Select.Changed, "#explore-section-select")
    def _on_explore_section_changed(self, event: Select.Changed) -> None:
        self._set_explore_section(str(event.value))

    def _set_explore_section(self, section: str) -> None:
        self.query_one("#search-form-card", Vertical).display = section == "movies"
        self.query_one("#diary-form-card", Vertical).display = section == "activity"
        self.query_one("#rec-form-card", Vertical).display = section == "recs"
        self.query_one("#social-form-card", Vertical).display = section == "social"

    @on(Select.Changed, "#search-mode-select")
    def _on_search_mode_changed(self, event: Select.Changed) -> None:
        self._rebuild_search_fields(str(event.value))

    def _rebuild_search_fields(self, query_id: str) -> None:
        self._rebuild_query_fields("#search-dynamic-fields", query_id, "search-field-input")

    @on(Button.Pressed, "#btn-submit-search")
    def _on_submit_search_btn(self) -> None:
        self._trigger_search()

    @on(Input.Submitted, ".search-field-input")
    def _on_submit_search_input(self) -> None:
        self._trigger_search()

    def _trigger_search(self) -> None:
        query_id = str(self.query_one("#search-mode-select", Select).value)
        params = self._collect_query_params(query_id, "search-field-input")
        params["page"] = "1"

        if query_id == "mongo_req_7":
            actor_name = params.get("actor_name", "") or "Leonardo DiCaprio"
            self.app.push_screen(
                PersonScreen(actor_name, kind="actor", display_name=actor_name)
            )
            return

        if query_id == "mongo_req_5":
            m_title = params.get("movie_title", "") or "Inception"
            kw = params.get("keywords", "")
            self.app.push_screen(ReviewsScreen(m_title, initial_keywords=kw))
            return

        breadcrumb = self._build_breadcrumb(SEARCH_MODES, query_id, params, "Movie Search")
        self.app.push_screen(SearchResultsScreen(query_id, params, breadcrumb=breadcrumb))

    # =========================================================================
    # TAB 3: MY DIARY AND ACTIVITY (CASSANDRA)
    # =========================================================================

    @on(Select.Changed, "#diary-mode-select")
    def _on_diary_mode_changed(self, event: Select.Changed) -> None:
        self._rebuild_diary_fields(str(event.value))

    def _rebuild_diary_fields(self, query_id: str) -> None:
        self._rebuild_query_fields("#diary-dynamic-fields", query_id, "diary-field-input")

    @on(Button.Pressed, "#btn-run-diary")
    def _on_run_diary_btn(self) -> None:
        self._trigger_diary()

    @on(Input.Submitted, ".diary-field-input")
    def _on_submit_diary_input(self) -> None:
        self._trigger_diary()

    def _trigger_diary(self) -> None:
        query_id = str(self.query_one("#diary-mode-select", Select).value)
        params = self._collect_query_params(query_id, "diary-field-input")
        breadcrumb = self._build_breadcrumb(DIARY_MODES, query_id, params, "Activity")
        self.app.push_screen(
            QueryResultsScreen(
                query_id=query_id,
                params=params,
                section_title="📖 ACTIVITY",
                breadcrumb=breadcrumb,
                back_label="◀ Back to Activity [Esc]",
                loading_msg="Querying your activity history...",
                empty_title="No activity records found for this period.",
                empty_hint="Log watched movies or reviews, or adjust your date filters.",
            )
        )

    # =========================================================================
    # TAB 4: FOR YOU / RECOMMENDATIONS (DGRAPH)
    # =========================================================================

    @on(Select.Changed, "#rec-mode-select")
    def _on_rec_mode_changed(self, event: Select.Changed) -> None:
        self._rebuild_rec_fields(str(event.value))

    def _rebuild_rec_fields(self, query_id: str) -> None:
        self._rebuild_query_fields("#rec-dynamic-fields", query_id, "rec-field-input")

    @on(Button.Pressed, "#btn-run-recs")
    def _on_run_recs_btn(self) -> None:
        self._trigger_recs()

    @on(Input.Submitted, ".rec-field-input")
    def _on_submit_recs_input(self) -> None:
        self._trigger_recs()

    def _trigger_recs(self) -> None:
        query_id = str(self.query_one("#rec-mode-select", Select).value)
        params = self._collect_query_params(query_id, "rec-field-input")
        breadcrumb = self._build_breadcrumb(REC_MODES, query_id, params, "For You")
        self.app.push_screen(
            QueryResultsScreen(
                query_id=query_id,
                params=params,
                section_title="✨ FOR YOU",
                breadcrumb=breadcrumb,
                back_label="◀ Back to For You [Esc]",
                loading_msg="Computing personalized recommendations...",
                empty_title="No recommendations available for this criterion yet.",
                empty_hint="Rate movies, create lists, or follow other users to trigger suggestions.",
            )
        )

    # =========================================================================
    # EXPLORE: SOCIAL (USERS, REVIEWS, RECENT ACTIVITY)
    # =========================================================================

    @on(Select.Changed, "#social-mode-select")
    def _on_social_mode_changed(self, event: Select.Changed) -> None:
        self._rebuild_social_fields(str(event.value))

    def _rebuild_social_fields(self, query_id: str) -> None:
        if query_id in SOCIAL_FIELDS:
            container = self.query_one("#social-dynamic-fields", Vertical)
            container.remove_children()
            for name, label_text, placeholder in SOCIAL_FIELDS[query_id]:
                container.mount(Label(label_text, classes="field-label"))
                container.mount(
                    Input(
                        placeholder=placeholder,
                        name=name,
                        classes="query-field-input social-field-input",
                    )
                )
        else:
            self._rebuild_query_fields("#social-dynamic-fields", query_id, "social-field-input")

    @on(Button.Pressed, "#btn-run-social")
    def _on_run_social_btn(self) -> None:
        self._trigger_social()

    @on(Input.Submitted, ".social-field-input")
    def _on_submit_social_input(self) -> None:
        self._trigger_social()

    def _trigger_social(self) -> None:
        query_id = str(self.query_one("#social-mode-select", Select).value)
        if query_id in SOCIAL_FIELDS:
            params: Dict[str, str] = {}
            for inp in self.query(".social-field-input"):
                if isinstance(inp, Input) and inp.name:
                    params[inp.name] = inp.value.strip()
        else:
            params = self._collect_query_params(query_id, "social-field-input")

        breadcrumb = self._build_breadcrumb(SOCIAL_MODES, query_id, params, "Social")
        self.app.push_screen(
            QueryResultsScreen(
                query_id=query_id,
                params=params,
                section_title="👥 SOCIAL",
                breadcrumb=breadcrumb,
                back_label="◀ Back to Social [Esc]",
                loading_msg="Searching social records...",
                empty_title="No social records found.",
                empty_hint="Try another username, movie title, or keyword.",
            )
        )

