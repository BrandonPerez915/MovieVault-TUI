"""
Admin Requirements Inspector tab mixin and modals (`tui/screens/admin/inspector.py`).
"""

import json
import re
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from rich.markup import escape as rich_escape
from rich.syntax import Syntax
from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Click
from textual.screen import ModalScreen, Screen
from textual.timer import Timer
from textual.widgets import (
    Button,
    DataTable,
    Input,
    Label,
    ListItem,
    ListView,
    Select,
    Static,
    Switch,
    TabbedContent,
    TabPane,
    Tree,
)
from textual.widgets.tree import TreeNode
from textual.worker import get_current_worker

from databases.mongodb import MongoConnection
from services.user.AuthService import AuthService
from services.movies.CatalogService import CatalogService
from services.query.QueryCatalogService import (
    QueryResult,
    QuerySpec,
    get_queries_by_database,
    get_query_by_id,
)
from services.query.QueryExecutorService import execute_query
from services.query.QueryExplainService import build_exact_query_snippets, explain_query
from tui.features.user.feed.modals import _truncate_movie_title, _truncate_person_name
from tui.features.admin.helpers import format_engine_badge, format_source_badge
from tui.shared.widgets.toast import show_success_toast
from tui.shared.widgets.loading_spinner import LoadingSpinner


_INSPECTOR_DEBOUNCE_FIELDS: Dict[str, str] = {
    "title": "movie",
    "movie_title": "movie",
    "favorite_movie_title": "movie",
    "selected_movie_title": "movie",
    "director": "director",
    "director_name": "director",
    "actor": "actor",
    "actor_name": "actor",
    "username": "user",
    "list_name": "list",
}

_INSPECTOR_LONG_FIELDS = {
    "title",
    "movie_title",
    "favorite_movie_title",
    "selected_movie_title",
    "actor_name",
    "actor",
    "director_name",
    "director",
    "keywords",
    "username",
    "list_name",
}


def _clean_req_title(qspec: QuerySpec) -> str:
    """Strip engine prefix ('Mongo Req N: ') from a QuerySpec title."""
    if ":" in qspec.title:
        return qspec.title.split(":", 1)[1].strip()
    return qspec.title


def _format_scalar_preview(val: Any, key_name: Optional[str] = None) -> str:
    """Format a scalar value in Chrome DevTools console style."""
    if val is None:
        return "[dim #8b949e]null[/]"
    if isinstance(val, bool):
        return f"[bold #ff7b72]{'true' if val else 'false'}[/]"
    if isinstance(val, (int, float)):
        return f"[#b5cea8]{val}[/]"
    s = str(val)
    if key_name == "scan_type":
        if s in ("IXSCAN", "TEXT_INDEX", "PARTITION_KEY_LOOKUP") or s.startswith("UID_INDEX_LOOKUP"):
            return f'[bold #3fb950]"{rich_escape(s)}"[/]'
        if s in ("COLLSCAN", "TABLE_SCAN"):
            return f'[bold #f85149]"{rich_escape(s)}"[/]'
        return f'[bold #f0883e]"{rich_escape(s)}"[/]'
    return f'[#a5d6ff]"{rich_escape(s)}"[/]'


def _dict_inline_preview(d: Dict[str, Any], max_keys: int = 3) -> str:
    """Build a compact DevTools-style collapsed object summary: { k1: v1, k2: v2, … }."""
    if not d:
        return "[dim]{}[/]"
    parts: List[str] = []
    keys = list(d.keys())
    for k in keys[:max_keys]:
        v = d[k]
        if isinstance(v, dict):
            v_str = "{…}"
        elif isinstance(v, (list, tuple)):
            v_str = f"Array({len(v)})"
        elif isinstance(v, str):
            short = v if len(v) <= 22 else v[:19] + "…"
            v_str = _format_scalar_preview(short, key_name=str(k))
        else:
            v_str = _format_scalar_preview(v, key_name=str(k))
        parts.append(f"[dim]{rich_escape(str(k))}:[/] {v_str}")
    ellipsis = ", [dim]…[/]" if len(keys) > max_keys else ""
    return "[dim]{[/] " + ", ".join(parts) + ellipsis + " [dim]}[/]"


def _maybe_parse_json_container(val: Any) -> Any:
    """If a string holds a JSON object/array, parse it so it expands recursively."""
    if isinstance(val, str):
        stripped = val.strip()
        if (stripped.startswith("{") and stripped.endswith("}")) or (
            stripped.startswith("[") and stripped.endswith("]")
        ):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, (dict, list)):
                    return parsed
            except Exception:
                pass
    return val


def _populate_json_node(
    parent: TreeNode[Any],
    value: Any,
    key_name: Optional[str] = None,
    expand: bool = False,
) -> None:
    """Recursively populate a Textual TreeNode with DevTools-style collapsible JSON."""
    value = _maybe_parse_json_container(value)
    key_prefix = f"[bold #79c0ff]{rich_escape(str(key_name))}[/][dim]:[/] " if key_name is not None else ""

    if isinstance(value, dict):
        label = f"{key_prefix}{_dict_inline_preview(value)}"
        if not value:
            parent.add_leaf(label)
            return
        branch = parent.add(label, expand=expand)
        for k, v in value.items():
            _populate_json_node(branch, v, key_name=str(k), expand=False)
        return

    if isinstance(value, (list, tuple)):
        label = f"{key_prefix}[#d2a8ff]Array({len(value)})[/]"
        if not value:
            parent.add_leaf(f"{key_prefix}[dim][][/]")
            return
        branch = parent.add(label, expand=expand)
        for idx, item in enumerate(value):
            _populate_json_node(branch, item, key_name=str(idx), expand=False)
        return

    parent.add_leaf(f"{key_prefix}{_format_scalar_preview(value, key_name=key_name)}")


def _format_readable_explanation_lines(
    result: QueryResult,
    exp: Dict[str, Any],
) -> List[str]:
    """Format query execution plan in clean human-readable lines."""
    engine = str(exp.get("engine") or result.database)
    if not exp.get("ok"):
        return [
            f"[bold #f85149]Explain query unavailable in {rich_escape(engine)}.[/]",
            f"[dim]Reason:[/] {rich_escape(str(exp.get('error', 'Unknown error')))}",
        ]

    n_rows = len(result.rows)
    scan = str(exp.get("scan_type") or "UNKNOWN")
    if scan in ("IXSCAN", "TEXT_INDEX", "PARTITION_KEY_LOOKUP") or scan.startswith("UID_INDEX_LOOKUP"):
        scan_markup = f"[bold #3fb950]{rich_escape(scan)}[/]"
    elif scan in ("COLLSCAN", "TABLE_SCAN"):
        scan_markup = f"[bold #f85149]{rich_escape(scan)}[/]"
    else:
        scan_markup = f"[bold #f0883e]{rich_escape(scan)}[/]"

    if engine == "MongoDB":
        col = str(exp.get("collection") or "movies")
        idxs = ", ".join(exp.get("indexes_used") or []) or "None (full collection scan)"
        stages = " → ".join(exp.get("stages") or []) or "—"
        return [
            f"[bold #3fb950]Query completed successfully in MongoDB[/] [dim]({result.execution_ms:.2f} ms).[/]",
            f"Returned [bold]{n_rows}[/] result(s) from [bold #79c0ff]{rich_escape(col)}[/] collection.",
            "[bold]More details:[/]",
            f"    [dim]Scan type:[/] {scan_markup}",
            f"    [dim]Index used:[/] [bold #79c0ff]{rich_escape(idxs)}[/]",
            f"    [dim]Winning stages:[/] {rich_escape(stages)}",
            f"    [dim]Docs examined:[/] {exp.get('docs_examined')} ({exp.get('docs_per_returned')} docs/row)",
            f"    [dim]Keys examined:[/] {exp.get('keys_examined')}",
            f"    [dim]Rejected plans:[/] {exp.get('rejected_plans')}",
            f"    [dim]Engine time:[/] {exp.get('execution_ms')} ms",
            f"    [dim]Filter:[/] {rich_escape(json.dumps(exp.get('filter') or {}, ensure_ascii=False))}",
            f"    [dim]Sort:[/] {rich_escape(json.dumps(exp.get('sort') or {}, ensure_ascii=False))}",
        ]

    if engine == "Cassandra":
        tbl = str(exp.get("table") or "—")
        pks = ", ".join(exp.get("partition_keys") or []) or "—"
        cks = ", ".join(exp.get("clustering_keys") or []) or "—"
        idxs = ", ".join(exp.get("secondary_indexes") or []) or "None"
        return [
            f"[bold #58a6ff]Query completed successfully in Cassandra[/] [dim]({result.execution_ms:.2f} ms).[/]",
            f"Returned [bold]{n_rows}[/] result(s) from [bold #79c0ff]{rich_escape(tbl)}[/] table.",
            "[bold]More details:[/]",
            f"    [dim]Access pattern:[/] {scan_markup}",
            f"    [dim]Partition key:[/] ({rich_escape(pks)})",
            f"    [dim]Clustering keys:[/] ({rich_escape(cks)})",
            f"    [dim]Secondary indexes:[/] {rich_escape(idxs)}",
            f"    [dim]Columns:[/] {exp.get('columns_count')}",
        ]

    preds = ", ".join(exp.get("indexed_predicates") or []) or "None"
    return [
        f"[bold #d2a8ff]Query completed successfully in Dgraph[/] [dim]({result.execution_ms:.2f} ms).[/]",
        f"Returned [bold]{n_rows}[/] result(s) from [bold #d2a8ff]Dgraph[/] graph.",
        "[bold]More details:[/]",
        f"    [dim]Access pattern:[/] {scan_markup}",
        f"    [dim]Traversal plan:[/] {rich_escape(str(exp.get('traversal_plan') or '—'))}",
        f"    [dim]Indexed predicates:[/] {rich_escape(preds)}",
    ]


class RequirementPickerModal(ModalScreen[Optional[str]]):
    """Modal displaying the 8 requirements for the currently selected engine."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(
        self,
        engine: str,
        queries: List[QuerySpec],
        active_query_id: str = "",
    ) -> None:
        super().__init__()
        self._engine = engine
        self._queries = queries
        self._active_query_id = active_query_id

    def compose(self) -> ComposeResult:
        with Vertical(id="req-picker-dialog", classes="modal-card"):
            yield Static(
                f"[bold #58a6ff]Select Requirement[/]  {format_engine_badge(self._engine)}",
                classes="modal-title",
            )
            yield Static(
                f"[dim]Choose one of the {len(self._queries)} official {self._engine} requirements:[/]",
                classes="modal-subtitle",
            )
            items: List[ListItem] = []
            for q in self._queries:
                clean_title = _clean_req_title(q)
                active_mark = " [bold #3fb950]●[/]" if q.id == self._active_query_id else ""
                user_tag = " [bold #d2a8ff]👤[/]" if q.requires_active_user else ""
                markup = (
                    f"[bold #79c0ff]Requirement {q.req_number}:[/] [bold]{clean_title}[/]"
                    f"{user_tag}{active_mark}"
                )
                items.append(ListItem(Label(markup), name=q.id))
            yield ListView(*items, id="req-picker-list")
            with Horizontal(classes="modal-actions"):
                yield Button("Cancel [Esc]", variant="default", id="btn-req-picker-cancel")

    def on_mount(self) -> None:
        lv = self.query_one("#req-picker-list", ListView)
        for idx, q in enumerate(self._queries):
            if q.id == self._active_query_id:
                lv.index = idx
                break
        lv.focus()

    @on(ListView.Selected, "#req-picker-list")
    def _on_selected(self, event: ListView.Selected) -> None:
        self.dismiss(event.item.name or None)

    @on(Button.Pressed, "#btn-req-picker-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class ExactQueryModal(ModalScreen[None]):
    """Modal displaying exact executable query snippets with JSON / native format switcher and Copy."""

    BINDINGS = [
        Binding("escape", "close_modal", "Close", show=False),
    ]

    def __init__(self, payload: Dict[str, Any]) -> None:
        super().__init__()
        self._payload = payload
        self._format: str = "native"
        self._current_code: str = ""

    def compose(self) -> ComposeResult:
        engine = str(self._payload.get("engine") or "")
        title = str(self._payload.get("title") or "Exact Query")
        native_label = str(self._payload.get("native_label") or "Query")
        python_label = str(self._payload.get("python_label") or "Python Driver")
        with Vertical(id="exact-query-dialog", classes="modal-card"):
            yield Static(
                f"[bold #58a6ff]Exact Query[/]  {format_engine_badge(engine)}",
                classes="modal-title",
            )
            yield Static(
                f"[dim]{rich_escape(title)}[/]",
                classes="modal-subtitle",
            )
            yield Label("Format:", classes="field-label")
            yield Select(
                [
                    (native_label, "native"),
                    (python_label, "python"),
                ],
                value="native",
                allow_blank=False,
                id="exact-query-format-select",
            )
            with VerticalScroll(id="exact-query-scroll"):
                yield Static("", id="exact-query-code", classes="exact-query-code")
            with Horizontal(id="exact-query-actions", classes="modal-actions"):
                yield Button("Copy Query", variant="success", id="btn-exact-query-copy")
                yield Button("Close [Esc]", variant="default", id="btn-exact-query-close")

    def on_mount(self) -> None:
        self._render_code()

    def _render_code(self) -> None:
        formats: Dict[str, Tuple[str, str]] = self._payload.get("formats") or {}
        lang, code = formats.get(self._format) or formats.get("native") or ("text", "")
        self._current_code = code
        self.query_one("#exact-query-code", Static).update(
            Syntax(
                code,
                lang,
                theme="monokai",
                line_numbers=True,
                word_wrap=True,
            )
        )

    @on(Select.Changed, "#exact-query-format-select")
    def _on_format_changed(self, event: Select.Changed) -> None:
        if event.value is None or event.value == Select.BLANK:
            return
        self._format = str(event.value)
        self._render_code()

    @on(Button.Pressed, "#btn-exact-query-copy")
    def _on_copy_pressed(self) -> None:
        if not self._current_code:
            return
        try:
            self.app.copy_to_clipboard(self._current_code)
        except Exception:
            pass
        try:
            subprocess.run(
                ["pbcopy"],
                input=self._current_code.encode("utf-8"),
                check=False,
            )
        except Exception:
            pass
        show_success_toast(self.app, "Query copied to clipboard.")

    @on(Button.Pressed, "#btn-exact-query-close")
    def action_close_modal(self) -> None:
        self.dismiss(None)




class AdminInspectorMixin(Screen):
    """Tab 2: Requirements Inspector with JSON Tree, Interactive Table, Explain Query & Exact Query."""

    def _compose_inspector_tab(self) -> ComposeResult:
        with TabPane("Requirements Inspector", id="tab-inspector"):
            with Vertical(id="main-workspace"):
                with Horizontal(id="inspector-engine-bar"):
                    yield Label("Engine:", id="inspector-engine-label")
                    yield Select(
                        [
                            ("MongoDB — Catalog, Reviews & Analytics", "MongoDB"),
                            ("Apache Cassandra — User Activity & History", "Cassandra"),
                            ("Dgraph — Social Graph & Recommendations", "Dgraph"),
                        ],
                        value="MongoDB",
                        allow_blank=False,
                        id="inspector-engine-select",
                    )

                with Vertical(id="inspector-split-body"):
                    with Vertical(id="params-box"):
                        with Horizontal(id="inspector-req-header-row"):
                            yield Static("", id="inspector-req-title")
                            yield Static(
                                "[bold #58a6ff underline]Change requirement[/]",
                                id="inspector-change-req-link",
                            )
                        yield Static("", id="inspector-req-subtitle")
                        yield Vertical(id="inspector-dynamic-fields")
                        with Horizontal(id="inspector-params-actions"):
                            yield Static("", id="admin-param-context-label")
                            run_btn = Button("▶ Run", variant="success", id="btn-admin-execute")
                            run_btn.tooltip = "Shortcut: Ctrl+E"
                            yield run_btn
                            with Horizontal(id="inspector-explain-toggle-row"):
                                yield Label("Explain Query", id="lbl-explain-query")
                                yield Switch(value=False, id="switch-explain-query")

                        with Vertical(id="inspector-format-row"):
                            yield Label("Output Format:", classes="field-label")
                            yield Select(
                                [
                                    ("JSON (Interactive Tree)", "json"),
                                    ("Table (Interactive Table)", "table"),
                                ],
                                value="json",
                                allow_blank=False,
                                id="inspector-output-format-select",
                            )

                        with Horizontal(id="inspector-clear-row"):
                            yield Button("Clear", variant="default", id="btn-inspector-clear")

                    with Vertical(id="inspector-results-col"):
                        with Vertical(id="results-box"):
                            yield LoadingSpinner(
                                "RESULTS",
                                id="admin-results-heading",
                                classes="panel-heading",
                            )
                            yield Tree(
                                "[dim]Run a requirement to inspect results...[/]",
                                id="admin-results-tree",
                            )
                            with VerticalScroll(id="admin-results-table-wrap", classes="hidden"):
                                yield DataTable(id="admin-results-table")
                                yield Static("", id="admin-table-explain-body", classes="hidden")
                                yield Static("", id="admin-table-subtable-heading", classes="hidden")
                                yield DataTable(id="admin-table-subtable", classes="hidden")
                            with Horizontal(id="inspector-exact-query-row"):
                                yield Static(
                                    "[bold #58a6ff underline]View exact query[/]",
                                    id="inspector-view-exact-query-link",
                                )


    def _sync_inspector_layout(self) -> None:
        try:
            split = self.query_one("#inspector-split-body", Vertical)
        except Exception:
            return
        if self.size.width >= 120:
            split.add_class("split-wide")
        else:
            split.remove_class("split-wide")
        self._hide_inspector_suggestions()


    def _hide_inspector_suggestions(self) -> None:
        try:
            lv = self.query_one("#inspector-suggestions-list", ListView)
            lv.display = False
        except Exception:
            pass

    @on(TabbedContent.TabActivated, "#admin-tabs")
    def _on_admin_tab_changed(self, event: TabbedContent.TabActivated) -> None:
        self._hide_inspector_suggestions()

    @on(events.DescendantFocus)
    def _on_inspector_descendant_focus(self, event: events.DescendantFocus) -> None:
        try:
            lv = self.query_one("#inspector-suggestions-list", ListView)
        except Exception:
            return
        if not lv.display:
            return
        widget = event.widget
        if (
            widget is self._inspector_active_input
            or widget is lv
            or lv in widget.ancestors
        ):
            return
        lv.display = False

    @on(Select.Changed, "#inspector-engine-select")
    def _on_inspector_engine_changed(self, event: Select.Changed) -> None:
        if event.value is None or event.value == Select.BLANK:
            return
        engine = str(event.value)
        if engine != self._active_engine:
            self._hide_inspector_suggestions()
            self._load_engine(engine, run_initial=False)

    @on(Click, "#inspector-view-exact-query-link")
    def _on_view_exact_query_clicked(self, event: Click) -> None:
        event.stop()
        self._hide_inspector_suggestions()
        if self._active_query is None:
            return
        payload = build_exact_query_snippets(
            self._active_query.id,
            self._collect_params(),
            include_explain=self._explain_enabled,
        )
        self.app.push_screen(ExactQueryModal(payload))

    @on(Click, "#inspector-change-req-link")
    def _on_change_requirement_clicked(self, event: Click) -> None:
        event.stop()
        self._hide_inspector_suggestions()
        if not self._current_queries:
            return
        active_id = self._active_query.id if self._active_query else ""

        def _after_pick(chosen_id: Optional[str]) -> None:
            if not chosen_id:
                return
            qspec = get_query_by_id(chosen_id)
            if qspec is not None:
                self._prepare_query_inputs(qspec, execute_now=False)

        self.app.push_screen(
            RequirementPickerModal(self._active_engine, self._current_queries, active_id),
            _after_pick,
        )

    @staticmethod
    def _format_results_heading(engine: str, execution_ms: Optional[float] = None) -> str:
        color_map = {
            "MongoDB": "#3fb950",
            "Cassandra": "#58a6ff",
            "Dgraph": "#d2a8ff",
        }
        color = color_map.get(engine, "#79c0ff")
        base = f"[bold #58a6ff]RESULTS[/]  [dim]•[/]  [bold #0d1117 on {color}] {rich_escape(engine)} [/]"
        if execution_ms is not None:
            return f"{base}  [dim]•[/]  [bold #3fb950]{execution_ms:.2f} ms[/]"
        return base

    def _load_engine(self, engine: str, run_initial: bool = False) -> None:
        self._active_engine = engine
        self._current_queries = get_queries_by_database(engine)
        self.query_one("#admin-results-heading", LoadingSpinner).update(
            self._format_results_heading(engine)
        )
        if self._current_queries:
            self._prepare_query_inputs(self._current_queries[0], execute_now=run_initial)

    def _prepare_query_inputs(self, qspec: QuerySpec, execute_now: bool = False) -> None:
        self._hide_inspector_suggestions()
        self._active_query = qspec
        self._inspector_active_input = None

        clean_title = _clean_req_title(qspec)
        subtitle_text = clean_title if clean_title.endswith(".") else f"{clean_title}."
        user_tag = " [bold #d2a8ff]👤[/]" if qspec.requires_active_user else ""
        self.query_one("#inspector-req-title", Static).update(
            f"[bold #79c0ff]Requirement {qspec.req_number}[/]{user_tag}  [dim]•[/]"
        )
        self.query_one("#inspector-req-subtitle", Static).update(
            f"[dim]{rich_escape(subtitle_text)}[/]"
        )

        ctx_label = self.query_one("#admin-param-context-label", Static)
        session = AuthService().current_session
        active_uname = session.username if session else ""

        container = self.query_one("#inspector-dynamic-fields", Vertical)
        container.remove_children()

        params = list(qspec.params)
        idx = 0
        while idx < len(params):
            p = params[idx]
            if p.name in _INSPECTOR_LONG_FIELDS:
                default_val = p.default
                if p.name == "username" and not default_val and active_uname:
                    default_val = active_uname
                group = Vertical(classes="inspector-field-group")
                container.mount(group)
                group.mount(Label(f"{p.label}:", classes="field-label"))
                group.mount(
                    Input(
                        value=default_val,
                        placeholder=p.placeholder,
                        name=p.name,
                        classes="param-input inspector-param-input inspector-param-full",
                    )
                )
                idx += 1
                continue

            if idx + 1 < len(params) and params[idx + 1].name not in _INSPECTOR_LONG_FIELDS:
                p2 = params[idx + 1]
                row = Horizontal(classes="inline-fields-row inspector-param-row")
                container.mount(row)
                for col_p, col_cls in (
                    (p, "inline-field-col"),
                    (p2, "inline-field-col inline-field-col-last"),
                ):
                    col = Vertical(classes=col_cls)
                    row.mount(col)
                    col.mount(Label(f"{col_p.label}:", classes="field-label"))
                    col.mount(
                        Input(
                            value=col_p.default,
                            placeholder=col_p.placeholder,
                            name=col_p.name,
                            classes="param-input inspector-param-input",
                        )
                    )
                idx += 2
                continue

            group = Vertical(classes="inspector-field-group")
            container.mount(group)
            group.mount(Label(f"{p.label}:", classes="field-label"))
            group.mount(
                Input(
                    value=p.default,
                    placeholder=p.placeholder,
                    name=p.name,
                    classes="param-input inspector-param-input inspector-param-full",
                )
            )
            idx += 1

        if qspec.params:
            ctx_label.display = False
        else:
            ctx_label.display = True
            ctx_label.update(f"[dim]Active user: @{active_uname or 'guest'}  [/]")

        if execute_now:
            self._run_current_query()

    @on(Input.Changed, ".inspector-param-input")
    def _on_inspector_param_changed(self, event: Input.Changed) -> None:
        if self._inspector_suppress_debounce:
            return
        inp = event.input
        if self.focused is not inp:
            return
        kind = _INSPECTOR_DEBOUNCE_FIELDS.get(inp.name or "")
        if not kind:
            self._hide_inspector_suggestions()
            return
        if self._inspector_debounce_timer is not None:
            self._inspector_debounce_timer.stop()
        q = event.value.strip()
        if not q:
            lv = self.query_one("#inspector-suggestions-list", ListView)
            lv.clear()
            lv.display = False
            return
        self._inspector_active_input = inp
        self._inspector_debounce_timer = self.set_timer(
            0.4,
            lambda: self._inspector_debounce_worker(kind, q),
        )

    @work(thread=True, exclusive=True, group="inspector-debounce")
    def _inspector_debounce_worker(self, kind: str, query: str) -> None:
        worker = get_current_worker()
        items: List[Tuple[str, str]] = []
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
                    target_user = ""
                    for inp in self.query(".inspector-param-input"):
                        if isinstance(inp, Input) and inp.name == "username":
                            target_user = inp.value.strip().lstrip("@")
                            break
                    if not target_user:
                        session = AuthService().current_session
                        target_user = session.username if session else ""
                    if target_user:
                        udoc = db["users"].find_one(
                            {"username": target_user}, {"lists": 1}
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
            self.app.call_from_thread(self._render_inspector_suggestions, items)

    def _render_inspector_suggestions(self, items: List[Tuple[str, str]]) -> None:
        lv = self.query_one("#inspector-suggestions-list", ListView)
        inp = self._inspector_active_input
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

    @on(ListView.Selected, "#inspector-suggestions-list")
    def _on_inspector_suggestion_selected(self, event: ListView.Selected) -> None:
        chosen = event.item.name or ""
        inp = self._inspector_active_input
        if chosen and inp is not None:
            self._inspector_suppress_debounce = True
            try:
                inp.value = chosen
            finally:
                self._inspector_suppress_debounce = False
            inp.focus()
        self._hide_inspector_suggestions()

    @on(Select.Changed, "#inspector-output-format-select")
    def _on_output_format_changed(self, event: Select.Changed) -> None:
        if event.value is None or event.value == Select.BLANK:
            return
        fmt = str(event.value)
        if fmt != self._results_format:
            self._results_format = fmt
            self._apply_results_format()

    def _apply_results_format(self) -> None:
        tree = self.query_one("#admin-results-tree", Tree)
        table_wrap = self.query_one("#admin-results-table-wrap", VerticalScroll)
        if self._results_format == "table":
            tree.add_class("hidden")
            table_wrap.remove_class("hidden")
            if self._last_req_result is not None:
                self._rebuild_results_table()
        else:
            table_wrap.add_class("hidden")
            tree.remove_class("hidden")
            if self._last_req_result is not None:
                self._rebuild_results_tree()

    @on(Switch.Changed, "#switch-explain-query")
    def _on_explain_switch_changed(self, event: Switch.Changed) -> None:
        self._explain_enabled = bool(event.value)
        if self._last_req_result is None:
            return
        if self._explain_enabled:
            if self._last_req_explain is not None:
                self._rebuild_active_results_view()
            elif self._active_query is not None:
                self._run_explain_only_worker(self._active_query.id, self._collect_params())
        else:
            self._rebuild_active_results_view()

    @on(DataTable.RowSelected, "#admin-results-table")
    def _on_results_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if self._last_req_result is None:
            return
        row_idx = event.cursor_row
        if row_idx < 0 or row_idx >= len(self._last_req_result.rows):
            return
        if self._expanded_table_row_idx == row_idx:
            self._expanded_table_row_idx = None
        else:
            self._expanded_table_row_idx = row_idx
        self._rebuild_table_detail()

    @on(Button.Pressed, "#btn-inspector-clear")
    def _on_inspector_clear_pressed(self) -> None:
        self._hide_inspector_suggestions()
        self._last_req_result = None
        self._last_req_explain = None
        self._expanded_table_row_idx = None

        tree = self.query_one("#admin-results-tree", Tree)
        tree.clear()
        tree.root.set_label("[dim]Run a requirement to inspect results...[/]")

        self.query_one("#admin-results-table", DataTable).clear(columns=True)
        self.query_one("#admin-table-subtable", DataTable).clear(columns=True)
        self.query_one("#admin-table-subtable-heading", Static).add_class("hidden")
        self.query_one("#admin-table-subtable", DataTable).add_class("hidden")
        exp_body = self.query_one("#admin-table-explain-body", Static)
        exp_body.update("")
        exp_body.add_class("hidden")

        res_heading = self.query_one("#admin-results-heading", LoadingSpinner)
        res_heading.stop_spinner(hide=False)
        res_heading.update(self._format_results_heading(self._active_engine))

    @on(Button.Pressed, "#btn-admin-execute")
    def on_execute_pressed(self) -> None:
        self._hide_inspector_suggestions()
        self._run_current_query()

    @on(Input.Submitted)
    def on_param_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "inp-seed-count":
            self._start_seed_process()
            return
        if self.query_one("#admin-tabs", TabbedContent).active == "tab-inspector":
            self._hide_inspector_suggestions()
            self._run_current_query()

    def action_execute_active_query(self) -> None:
        active_tab = self.query_one("#admin-tabs", TabbedContent).active
        if active_tab == "tab-console":
            self._run_adhoc_query()
        elif active_tab == "tab-seed":
            self._start_seed_process()
        elif active_tab == "tab-inspector":
            self._hide_inspector_suggestions()
            self._run_current_query()

    def _collect_params(self) -> Dict[str, str]:
        if not self._active_query:
            return {}
        collected: Dict[str, str] = {}
        for inp in self.query(".inspector-param-input"):
            if isinstance(inp, Input) and inp.name:
                collected[inp.name] = inp.value
        return collected

    def _run_current_query(self) -> None:
        if not self._active_query:
            return
        params = self._collect_params()
        self.query_one("#admin-results-heading", LoadingSpinner).start_spinner(
            f"Running {self._active_query.title}..."
        )
        self._execute_req_worker(self._active_query.id, params, self._explain_enabled)

    @work(thread=True, exclusive=True, group="admin-explain")
    def _run_explain_only_worker(self, query_id: str, params: Dict[str, str]) -> None:
        worker = get_current_worker()
        exp = explain_query(query_id, params)
        if not worker.is_cancelled:
            self.app.call_from_thread(self._apply_explain_update, exp)

    def _apply_explain_update(self, exp: Dict[str, Any]) -> None:
        self._last_req_explain = exp
        if self._last_req_result is not None:
            self._rebuild_active_results_view()

    @work(thread=True, exclusive=True, group="admin-req")
    def _execute_req_worker(
        self,
        query_id: str,
        params: Dict[str, str],
        run_explain: bool = False,
    ) -> None:
        worker = get_current_worker()
        result: QueryResult = execute_query(query_id, params)
        exp = explain_query(query_id, params) if run_explain else None
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_result, result, exp)

    def _rebuild_active_results_view(self) -> None:
        if self._results_format == "table":
            self._rebuild_results_table()
        else:
            self._rebuild_results_tree()

    def _rebuild_results_tree(self) -> None:
        result = self._last_req_result
        if result is None:
            return
        tree = self.query_one("#admin-results-tree", Tree)
        tree.clear()

        payload: Dict[str, Any] = {
            "results": result.rows,
        }
        if self._explain_enabled and self._last_req_explain is not None:
            payload["explanation"] = self._last_req_explain

        root_preview = _dict_inline_preview(payload, max_keys=2)
        tree.root.set_label(f"[bold #e6edf3]{root_preview}[/]")
        for k, v in payload.items():
            _populate_json_node(tree.root, v, key_name=k, expand=False)
        tree.root.expand()

    @staticmethod
    def _format_table_cell(val: Any) -> str:
        val = _maybe_parse_json_container(val)
        if val is None:
            return "—"
        if isinstance(val, dict):
            return f"{{… ({len(val)} fields)}} ▸"
        if isinstance(val, (list, tuple)):
            if not val:
                return "—"
            if any(isinstance(_maybe_parse_json_container(item), (dict, list)) for item in val):
                return f"[{len(val)} docs] ▸"
            return ", ".join(str(item) for item in val)
        return str(val)

    def _rebuild_results_table(self) -> None:
        result = self._last_req_result
        if result is None:
            return
        table = self.query_one("#admin-results-table", DataTable)
        table.clear(columns=True)
        table.add_column("#")
        for col in result.columns:
            table.add_column(str(col))
        for idx, row in enumerate(result.rows):
            if isinstance(row, dict):
                cells = [self._format_table_cell(row.get(col)) for col in result.columns]
            elif isinstance(row, (list, tuple)):
                cells = [self._format_table_cell(cell) for cell in row]
            else:
                cells = [self._format_table_cell(row)]
            table.add_row(str(idx), *cells)
        self._rebuild_table_detail()

    def _rebuild_table_detail(self) -> None:
        sub_heading = self.query_one("#admin-table-subtable-heading", Static)
        sub_table = self.query_one("#admin-table-subtable", DataTable)
        exp_body = self.query_one("#admin-table-explain-body", Static)

        result = self._last_req_result
        has_row = (
            result is not None
            and self._expanded_table_row_idx is not None
            and 0 <= self._expanded_table_row_idx < len(result.rows)
        )

        if has_row and result is not None and self._expanded_table_row_idx is not None:
            row_idx = self._expanded_table_row_idx
            row_data = result.rows[row_idx]
            sub_table.clear(columns=True)

            nested_docs: List[Tuple[str, Any]] = []
            if isinstance(row_data, dict):
                for k, v in row_data.items():
                    parsed_v = _maybe_parse_json_container(v)
                    if isinstance(parsed_v, dict):
                        nested_docs.append((str(k), [parsed_v]))
                    elif isinstance(parsed_v, list) and any(
                        isinstance(_maybe_parse_json_container(it), dict) for it in parsed_v
                    ):
                        nested_docs.append((str(k), [_maybe_parse_json_container(it) for it in parsed_v]))

            if nested_docs:
                field_name, docs = nested_docs[0]
                sub_heading.update(
                    f"[bold #79c0ff]ROW #{row_idx} › {rich_escape(field_name)}[/] "
                    f"[dim]({len(docs)} nested document(s) — click row again to collapse)[/]"
                )
                all_cols: List[str] = []
                for d in docs:
                    if isinstance(d, dict):
                        for ck in d.keys():
                            if str(ck) not in all_cols:
                                all_cols.append(str(ck))
                for col in all_cols:
                    sub_table.add_column(col)
                for d in docs:
                    if isinstance(d, dict):
                        sub_table.add_row(*[self._format_table_cell(d.get(c)) for c in all_cols])
            elif isinstance(row_data, dict):
                sub_heading.update(
                    f"[bold #79c0ff]ROW #{row_idx} DETAILS[/] [dim](click row again to collapse)[/]"
                )
                sub_table.add_column("Field")
                sub_table.add_column("Value")
                for k, v in row_data.items():
                    sub_table.add_row(str(k), self._format_table_cell(v))
            else:
                sub_heading.update(
                    f"[bold #79c0ff]ROW #{row_idx} DETAILS[/] [dim](click row again to collapse)[/]"
                )
                sub_table.add_column("Value")
                sub_table.add_row(self._format_table_cell(row_data))

            sub_heading.remove_class("hidden")
            sub_table.remove_class("hidden")
        else:
            sub_table.clear(columns=True)
            sub_heading.add_class("hidden")
            sub_table.add_class("hidden")

        if self._explain_enabled and self._last_req_explain is not None and result is not None:
            exp_lines = _format_readable_explanation_lines(result, self._last_req_explain)
            exp_body.update("\n".join(exp_lines))
            exp_body.remove_class("hidden")
        else:
            exp_body.update("")
            exp_body.add_class("hidden")

    def _render_result(
        self,
        result: QueryResult,
        exp: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._last_req_result = result
        self._last_req_explain = exp
        self._expanded_table_row_idx = None

        res_heading = self.query_one("#admin-results-heading", LoadingSpinner)
        res_heading.stop_spinner(hide=False)
        res_heading.update(self._format_results_heading(result.database, result.execution_ms))

        self._rebuild_active_results_view()

