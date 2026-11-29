"""
Admin Query Console tab mixin (`tui/features/admin/console/tab.py`).
"""

import json
from typing import Any, Dict, List, Optional, Tuple

from rich.markup import escape as rich_escape
from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, DataTable, Label, Select, Static, Switch, TabPane, TextArea, Tree
from textual.worker import get_current_worker

from services.query.QueryCatalogService import QueryResult
from services.query.QueryExecutorService import execute_raw_query
from services.query.QueryExplainService import explain_raw_query
from tui.features.admin.inspector.tab import (
    _dict_inline_preview,
    _format_readable_explanation_lines,
    _maybe_parse_json_container,
    _populate_json_node,
)
from tui.shared.widgets.loading_spinner import LoadingSpinner


DEFAULT_ADHOC_TEMPLATES: Dict[str, str] = {
    "MongoDB": json.dumps(
        {
            "collection": "movies",
            "filter": {},
            "projection": {"title": 1, "release_year": 1, "rating": 1, "impact_score": 1},
            "sort": [["impact_score", -1]],
            "limit": 10,
        },
        indent=2,
        ensure_ascii=False,
    ),
    "Cassandra": "SELECT release_version FROM system.local;",
    "Dgraph": "{\n  users(func: type(User), first: 10) {\n    uid\n    username\n    email\n  }\n}",
}


class AdminConsoleMixin(Screen):
    """Tab 3: Ad-hoc MongoDB (JSON), Cassandra (CQL), and Dgraph (DQL) Query Console."""

    def _compose_console_tab(self) -> ComposeResult:
        with TabPane("Query Console", id="tab-console"):
            with VerticalScroll(id="console-container"):
                with Horizontal(id="console-engine-bar"):
                    yield Label("Engine:", id="console-engine-label")
                    yield Select(
                        [
                            ("MongoDB — Catalog, Reviews & Analytics", "MongoDB"),
                            ("Cassandra — User Activity & History", "Cassandra"),
                            ("Dgraph — Social Graph & Recommendations", "Dgraph"),
                        ],
                        value="MongoDB",
                        allow_blank=False,
                        id="console-engine-select",
                    )

                with Vertical(id="console-split-body"):
                    with Vertical(id="console-editor-col"):
                        yield Static("[bold #58a6ff]QUERY EDITOR[/]", classes="panel-heading")
                        yield TextArea(
                            DEFAULT_ADHOC_TEMPLATES["MongoDB"],
                            language="json",
                            id="console-editor",
                        )
                        with Vertical(id="console-format-row"):
                            yield Label("Output Format:", classes="field-label")
                            yield Select(
                                [
                                    ("JSON (Interactive Tree)", "json"),
                                    ("Table (Interactive Table)", "table"),
                                ],
                                value="json",
                                allow_blank=False,
                                id="console-output-format-select",
                            )
                        with Horizontal(id="console-explain-toggle-row"):
                            yield Label("Explain Query", id="lbl-console-explain-query")
                            yield Switch(value=False, id="switch-console-explain-query")
                        with Horizontal(id="console-actions-row"):
                            yield Button("Reset Template", variant="default", id="btn-clear-adhoc")
                            run_btn = Button("▶ Run", variant="success", id="btn-run-adhoc")
                            run_btn.tooltip = "Shortcut: Ctrl+E"
                            yield run_btn

                    with Vertical(id="console-output-col"):
                        with Vertical(id="console-results-box"):
                            yield LoadingSpinner(
                                self._format_results_heading("MongoDB"),
                                id="console-status",
                                classes="panel-heading",
                            )
                            yield Tree(
                                "[dim]Edit the query and press Run to inspect output...[/]",
                                id="console-results-tree",
                            )
                            with VerticalScroll(id="console-results-table-wrap", classes="hidden"):
                                yield DataTable(id="console-results-table")
                                yield Static("", id="console-table-explain-body", classes="hidden")
                                yield Static("", id="console-table-subtable-heading", classes="hidden")
                                yield DataTable(id="console-table-subtable", classes="hidden")

    def _sync_console_layout(self) -> None:
        try:
            split = self.query_one("#console-split-body", Vertical)
        except Exception:
            return
        if self.size.width >= 120:
            split.add_class("split-wide")
        else:
            split.remove_class("split-wide")

    def _set_console_view_mode(self, mode: str) -> None:
        self._console_view_mode = mode
        tree = self.query_one("#console-results-tree", Tree)
        table_wrap = self.query_one("#console-results-table-wrap", VerticalScroll)

        if mode == "table":
            tree.add_class("hidden")
            table_wrap.remove_class("hidden")
            if self._console_last_rows is not None:
                self._rebuild_console_table()
        else:
            table_wrap.add_class("hidden")
            tree.remove_class("hidden")
            if self._console_last_rows is not None:
                self._rebuild_console_tree()

    @on(Select.Changed, "#console-output-format-select")
    def _on_console_output_format_changed(self, event: Select.Changed) -> None:
        if event.value is None or event.value == Select.BLANK:
            return
        fmt = str(event.value)
        if fmt != self._console_view_mode:
            self._set_console_view_mode(fmt)

    @on(Select.Changed, "#console-engine-select")
    def on_console_engine_changed(self, event: Select.Changed) -> None:
        if event.value is None or event.value == Select.BLANK:
            return
        engine = str(event.value)
        editor = self.query_one("#console-editor", TextArea)
        editor.load_text(DEFAULT_ADHOC_TEMPLATES.get(engine, ""))
        if engine == "MongoDB":
            editor.language = "json"
        elif engine == "Cassandra":
            editor.language = "sql"
        else:
            editor.language = None
        self.query_one("#console-status", LoadingSpinner).update(
            self._format_results_heading(engine)
        )

    @on(Button.Pressed, "#btn-clear-adhoc")
    def on_clear_adhoc_pressed(self) -> None:
        engine = str(self.query_one("#console-engine-select", Select).value)
        self.query_one("#console-editor", TextArea).load_text(
            DEFAULT_ADHOC_TEMPLATES.get(engine, "")
        )

    @on(Switch.Changed, "#switch-console-explain-query")
    def _on_console_explain_switch_changed(self, event: Switch.Changed) -> None:
        self._console_explain_enabled = bool(event.value)
        if self._console_last_rows is None:
            return
        if self._console_explain_enabled:
            if self._console_last_explain is not None:
                self._rebuild_console_active_view()
            else:
                engine = str(self.query_one("#console-engine-select", Select).value)
                query_text = self.query_one("#console-editor", TextArea).text
                self._run_console_explain_only_worker(engine, query_text)
        else:
            self._rebuild_console_active_view()

    @on(Button.Pressed, "#btn-run-adhoc")
    def on_run_adhoc_pressed(self) -> None:
        self._run_adhoc_query()

    @on(DataTable.RowSelected, "#console-results-table")
    def _on_console_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if self._console_last_rows is None:
            return
        row_idx = event.cursor_row
        if row_idx < 0 or row_idx >= len(self._console_last_rows):
            return
        if self._console_expanded_row_idx == row_idx:
            self._console_expanded_row_idx = None
        else:
            self._console_expanded_row_idx = row_idx
        self._rebuild_console_table_detail()

    def _run_adhoc_query(self) -> None:
        engine = str(self.query_one("#console-engine-select", Select).value)
        query_text = self.query_one("#console-editor", TextArea).text
        status_label = self.query_one("#console-status", LoadingSpinner)
        status_label.start_spinner(f"Executing ad-hoc query in {engine}...")
        self._execute_adhoc_worker(engine, query_text, self._console_explain_enabled)

    @work(thread=True, exclusive=True, group="admin-adhoc-explain")
    def _run_console_explain_only_worker(self, engine: str, query_text: str) -> None:
        worker = get_current_worker()
        exp = explain_raw_query(engine, query_text)
        if not worker.is_cancelled:
            self.app.call_from_thread(self._apply_console_explain_update, exp)

    def _apply_console_explain_update(self, exp: Dict[str, Any]) -> None:
        self._console_last_explain = exp
        if self._console_last_rows is not None:
            self._rebuild_console_active_view()

    @work(thread=True, exclusive=True, group="admin-adhoc")
    def _execute_adhoc_worker(
        self,
        engine: str,
        query_text: str,
        run_explain: bool = False,
    ) -> None:
        worker = get_current_worker()
        res = execute_raw_query(engine, query_text)
        exp = explain_raw_query(engine, query_text) if (run_explain and res.get("ok")) else None
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_adhoc_result, engine, res, exp)

    def _rebuild_console_active_view(self) -> None:
        if self._console_view_mode == "table":
            self._rebuild_console_table()
        else:
            self._rebuild_console_tree()

    def _rebuild_console_tree(self) -> None:
        rows = self._console_last_rows
        if rows is None:
            return
        tree = self.query_one("#console-results-tree", Tree)
        tree.clear()
        payload: Dict[str, Any] = {"results": rows}
        if self._console_explain_enabled and self._console_last_explain is not None:
            payload["explanation"] = self._console_last_explain
        root_preview = _dict_inline_preview(payload, max_keys=2)
        tree.root.set_label(f"[bold #e6edf3]{root_preview}[/]")
        for k, v in payload.items():
            _populate_json_node(tree.root, v, key_name=k, expand=False)
        tree.root.expand()

    def _rebuild_console_table(self) -> None:
        rows = self._console_last_rows
        if rows is None:
            return
        table = self.query_one("#console-results-table", DataTable)
        table.clear(columns=True)
        table.add_column("#")
        if rows and isinstance(rows[0], dict):
            cols = list(rows[0].keys())
            for col in cols:
                table.add_column(str(col))
            for idx, r in enumerate(rows):
                cells = [
                    self._format_table_cell(r.get(c)) if isinstance(r, dict) else self._format_table_cell(r)
                    for c in cols
                ]
                table.add_row(str(idx), *cells)
        else:
            table.add_column("Value")
            for idx, r in enumerate(rows):
                table.add_row(str(idx), self._format_table_cell(r))
        self._rebuild_console_table_detail()

    def _rebuild_console_table_detail(self) -> None:
        sub_heading = self.query_one("#console-table-subtable-heading", Static)
        sub_table = self.query_one("#console-table-subtable", DataTable)
        exp_body = self.query_one("#console-table-explain-body", Static)
        rows = self._console_last_rows

        if self._console_explain_enabled and self._console_last_explain is not None and rows is not None:
            dummy_result = QueryResult(
                query_id="ad_hoc",
                title="Ad-hoc Query",
                database=self._console_last_engine,
                module_id="console",
                columns=[],
                rows=rows,
                raw_query="",
                query_language="json",
                execution_ms=self._console_last_ms,
                explanation="",
            )
            exp_lines = _format_readable_explanation_lines(dummy_result, self._console_last_explain)
            exp_body.update("\n".join(exp_lines))
            exp_body.remove_class("hidden")
        else:
            exp_body.update("")
            exp_body.add_class("hidden")

        has_row = (
            rows is not None
            and self._console_expanded_row_idx is not None
            and 0 <= self._console_expanded_row_idx < len(rows)
        )
        if not has_row or rows is None or self._console_expanded_row_idx is None:
            sub_table.clear(columns=True)
            sub_heading.add_class("hidden")
            sub_table.add_class("hidden")
            return

        row_idx = self._console_expanded_row_idx
        row_data = rows[row_idx]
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

    def _render_adhoc_result(
        self,
        engine: str,
        res: Dict[str, Any],
        exp: Optional[Dict[str, Any]] = None,
    ) -> None:
        status_label = self.query_one("#console-status", LoadingSpinner)
        status_label.stop_spinner(hide=False)
        self._console_expanded_row_idx = None
        self._console_last_engine = engine
        self._console_last_ms = float(res.get("execution_ms") or 0.0)
        self._console_last_explain = exp

        if not res["ok"]:
            self._console_last_rows = None
            status_label.update(
                f"{self._format_results_heading(engine, res.get('execution_ms'))}  "
                f"[bold #f85149]✖ Error[/]"
            )
            tree = self.query_one("#console-results-tree", Tree)
            tree.clear()
            tree.root.set_label(f"[bold #f85149]✖ {rich_escape(str(res['error']))}[/]")
            self._set_console_view_mode("json")
            self.query_one("#console-output-format-select", Select).value = "json"
            return

        self._console_last_rows = list(res.get("rows") or [])
        status_label.update(self._format_results_heading(engine, res.get("execution_ms")))
        self._rebuild_console_active_view()
