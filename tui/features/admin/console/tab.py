"""
Admin Query Console tab mixin (`tui/screens/admin/console.py`).
"""

import json
from typing import Any, Dict

from rich.syntax import Syntax
from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, DataTable, Label, Select, Static, TabPane, TextArea
from textual.worker import get_current_worker

from services.query.QueryExecutorService import execute_raw_query
from tui.shared.widgets.loading_spinner import LoadingSpinner


from tui.shared.widgets.user_card import UserCard

MAX_PARAM_SLOTS = 5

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
            with Vertical(id="console-container"):
                with Horizontal(id="console-toolbar"):
                    yield Label("Engine:")
                    yield Select(
                        [
                            ("MongoDB (JSON find / aggregate)", "MongoDB"),
                            ("Apache Cassandra (CQL)", "Cassandra"),
                            ("Dgraph (DQL)", "Dgraph"),
                        ],
                        value="MongoDB",
                        allow_blank=False,
                        id="console-engine-select",
                    )
                    yield Button("▶ Run [Ctrl+E]", variant="primary", id="btn-run-adhoc")
                    yield Button("Reset Template", variant="default", id="btn-clear-adhoc")
                    yield Static("", id="console-toolbar-spacer")
                    yield Button("Table View", variant="success", id="btn-console-view-table")
                    yield Button("JSON View", variant="default", id="btn-console-view-json")

                yield TextArea(
                    DEFAULT_ADHOC_TEMPLATES["MongoDB"],
                    language="json",
                    id="console-editor",
                )

                yield LoadingSpinner(
                    "[dim]Select an engine, edit the query, and press 'Run [Ctrl+E]'.[/]",
                    id="console-status",
                )

                with Vertical(id="console-table-box"):
                    yield DataTable(id="console-results-table")
                with VerticalScroll(id="console-json-box"):
                    yield Static("", id="console-json-output")


    def _set_console_view_mode(self, mode: str) -> None:
        self._console_view_mode = mode
        table_box = self.query_one("#console-table-box", Vertical)
        json_box = self.query_one("#console-json-box", VerticalScroll)
        btn_table = self.query_one("#btn-console-view-table", Button)
        btn_json = self.query_one("#btn-console-view-json", Button)

        if mode == "json":
            table_box.display = False
            json_box.display = True
            btn_table.variant = "default"
            btn_json.variant = "success"
        else:
            table_box.display = True
            json_box.display = False
            btn_table.variant = "success"
            btn_json.variant = "default"

    @on(Button.Pressed, "#btn-console-view-table")
    def _on_console_table_view(self) -> None:
        self._set_console_view_mode("table")

    @on(Button.Pressed, "#btn-console-view-json")
    def _on_console_json_view(self) -> None:
        self._set_console_view_mode("json")

    @on(Select.Changed, "#console-engine-select")
    def on_console_engine_changed(self, event: Select.Changed) -> None:
        engine = str(event.value)
        editor = self.query_one("#console-editor", TextArea)
        editor.load_text(DEFAULT_ADHOC_TEMPLATES.get(engine, ""))
        if engine == "MongoDB":
            editor.language = "json"
        elif engine == "Cassandra":
            editor.language = "sql"
        else:
            editor.language = None

    @on(Button.Pressed, "#btn-clear-adhoc")
    def on_clear_adhoc_pressed(self) -> None:
        engine = str(self.query_one("#console-engine-select", Select).value)
        self.query_one("#console-editor", TextArea).load_text(
            DEFAULT_ADHOC_TEMPLATES.get(engine, "")
        )

    @on(Button.Pressed, "#btn-run-adhoc")
    def on_run_adhoc_pressed(self) -> None:
        self._run_adhoc_query()

    def _run_adhoc_query(self) -> None:
        engine = str(self.query_one("#console-engine-select", Select).value)
        query_text = self.query_one("#console-editor", TextArea).text
        status_label = self.query_one("#console-status", LoadingSpinner)
        status_label.start_spinner(f"Executing ad-hoc query in {engine}...")
        self._execute_adhoc_worker(engine, query_text)

    @work(thread=True, exclusive=True, group="admin-adhoc")
    def _execute_adhoc_worker(self, engine: str, query_text: str) -> None:
        worker = get_current_worker()
        res = execute_raw_query(engine, query_text)
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_adhoc_result, engine, res)

    def _render_adhoc_result(self, engine: str, res: Dict[str, Any]) -> None:
        status_label = self.query_one("#console-status", LoadingSpinner)
        status_label.stop_spinner(hide=False)
        table = self.query_one("#console-results-table", DataTable)
        json_out = self.query_one("#console-json-output", Static)
        table.clear(columns=True)

        if not res["ok"]:
            status_label.update(
                f"[bold #f85149]✖ Error in {engine} ({res['execution_ms']:.2f} ms): {res['error']}[/]"
            )
            json_out.update(f"[bold #f85149]{res['error']}[/]")
            self._set_console_view_mode("json")
            return

        rows = res["rows"]
        status_label.update(
            f"[bold #3fb950]✔ Query executed in {engine} — {len(rows)} records "
            f"in {res['execution_ms']:.2f} ms[/]"
        )

        if rows and isinstance(rows[0], dict):
            cols = list(rows[0].keys())
            for col in cols:
                table.add_column(str(col))
            for r in rows:
                table.add_row(*[str(r.get(c, "")) for c in cols])

        pretty = json.dumps(rows, indent=2, default=str, ensure_ascii=False)
        json_out.update(Syntax(pretty, "json", theme="monokai", word_wrap=True))

