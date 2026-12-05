"""
Dedicated Query Results Screen (`QueryResultsScreen`)
(tui/screens/user/query_results_screen.py).

Executes Activity (Cassandra) and For You / Recommendations (Dgraph) queries
in the background (`@work(thread=True)`) and displays tabular results in a
dedicated screen, matching `SearchResultsScreen`'s navigation flow.
"""

from collections import Counter
from datetime import datetime
import math
from typing import Any, Dict, List, Optional

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.events import Resize
from textual.screen import Screen
from textual.widgets import Button, DataTable, Footer, Static
from textual.worker import get_current_worker
from textual_plotext import PlotextPlot

from services.movies.CatalogService import MovieSummary
from services.user.ActionService import ActionService
from services.user.AuthService import AuthService
from services.query.QueryCatalogService import (
    QueryResult,
    format_cell_value,
    get_column_label,
)
from services.query.QueryExecutorService import execute_query
from tui.features.user.movies.movie_detail_screen import MovieDetailScreen
from tui.shared.widgets.movie_card import MovieCard
from tui.shared.widgets.movie_grid import MovieGrid
from tui.shared.widgets.person_card import populate_carousel_bar
from tui.shared.widgets.poster import PosterImage
from tui.shared.widgets.state_message import StateMessage
from tui.shared.widgets.user_card import UserCard


class QueryResultsScreen(Screen):
    """Displays tabular query results (Activity / For You) in a dedicated view."""

    BINDINGS = [
        Binding("escape", "go_back", "Back", show=True, priority=True),
    ]

    def __init__(
        self,
        query_id: str,
        params: Dict[str, str],
        section_title: str,
        breadcrumb: str = "Results",
        back_label: str = "◀ Back [Esc]",
        loading_msg: str = "Running query...",
        empty_title: str = "No records found.",
        empty_hint: str = "Try adjusting your filters or verifying your records.",
    ) -> None:
        super().__init__()
        self._query_id = query_id
        self._params = dict(params)
        self._section_title = section_title
        self._breadcrumb = breadcrumb
        self._back_label = back_label
        self._loading_msg = loading_msg
        self._empty_title = empty_title
        self._empty_hint = empty_hint
        self._rows: List[Dict[str, Any]] = []
        self._last_result: Optional[QueryResult] = None
        self._yearly_chart_rows: Optional[List[Dict[str, Any]]] = None
        self._page: int = 1
        self._total_pages: int = 1

    def compose(self) -> ComposeResult:
        yield Static(
            f"[bold #58a6ff]{self._section_title}[/]  ›  [bold]{self._breadcrumb}[/]",
            id="top-bar",
        )
        with VerticalScroll(classes="detail-page-scroll"):
            with Horizontal(classes="detail-top-actions"):
                yield Button(self._back_label, variant="default", id="btn-query-back")
                yield Static("", id="query-summary-banner")

            yield StateMessage(id="query-state-msg")
            with Horizontal(id="query-chart-row"):
                yield PlotextPlot(id="query-activity-chart")
                yield Static("", id="query-chart-stats")
            with Horizontal(id="query-table-row"):
                yield DataTable(id="query-results-table")
                with VerticalScroll(id="query-detail-panel"):
                    yield PosterImage(
                        poster_url="",
                        title="",
                        cells_width=18,
                        cells_height=10,
                        size="w342",
                        id="query-detail-poster",
                    )
                    yield Static("", id="query-detail-info")
                    with Horizontal(id="query-detail-actions"):
                        yield Button("Open Movie", variant="primary", id="btn-qd-open-movie")
                        yield Button("Open Profile", variant="default", id="btn-qd-open-user")
                        yield Button("Like", variant="default", id="btn-qd-like-review")
                        yield Button("Edit Review", variant="warning", id="btn-qd-edit-review")
            yield MovieGrid(id="query-movies-grid", scrollable=False)
            with VerticalScroll(id="query-users-scroll", classes="movie-grid-scroll query-auto-scroll"):
                yield Grid(id="query-users-grid", classes="movie-grid-inner")
            yield VerticalScroll(id="query-cards-scroll", classes="movie-grid-scroll query-auto-scroll")
            with Horizontal(id="query-pagination-bar", classes="pagination-bar"):
                yield Button("<", id="btn-qr-prev", classes="page-btn")
                yield Static("Page 1 of 1", id="qr-page-info", classes="page-info")
                yield Button(">", id="btn-qr-next", classes="page-btn")

    def on_mount(self) -> None:
        self.query_one("#query-chart-row", Horizontal).display = False
        self.query_one("#query-table-row", Horizontal).display = False
        self.query_one("#query-detail-panel", VerticalScroll).display = False
        self.query_one("#query-movies-grid", MovieGrid).display = False
        self.query_one("#query-users-scroll", VerticalScroll).display = False
        self.query_one("#query-cards-scroll", VerticalScroll).display = False
        self.query_one("#query-pagination-bar", Horizontal).display = False
        table = self.query_one("#query-results-table", DataTable)
        table.cursor_type = "row"
        table.zebra_stripes = True

        state = self.query_one("#query-state-msg", StateMessage)
        state.show_loading(self._loading_msg)
        self._execute_worker(self._query_id, dict(self._params))

    def on_resize(self, event: Resize) -> None:
        self._update_user_grid_columns()

    def _update_user_grid_columns(self) -> None:
        try:
            width = self.size.width or self.app.size.width or 100
            available = max(22, width - 8)
            cols = max(1, (available + 2) // 24)
            self.query_one("#query-users-grid", Grid).styles.grid_size_columns = cols
        except Exception:
            pass

    @work(thread=True, exclusive=True)
    def _execute_worker(self, query_id: str, params: Dict[str, str]) -> None:
        worker = get_current_worker()
        res = execute_query(query_id, params)
        yearly_rows: Optional[List[Dict[str, Any]]] = None
        if (
            query_id in ("cassandra_req_1", "cassandra_req_2", "cassandra_req_3", "cassandra_req_4")
            and not (params.get("start_date") or "").strip()
            and not (params.get("end_date") or "").strip()
            and res.data_source == "cassandra"
        ):
            year_params = dict(params)
            year_params["start_date"] = f"{datetime.now().year}-01-01"
            year_res = execute_query(query_id, year_params)
            if year_res.rows:
                yearly_rows = year_res.rows
        if not worker.is_cancelled:
            self._yearly_chart_rows = yearly_rows
            self.app.call_from_thread(self._render_result, res)

    def _update_pagination(self, total: int, page_size: int, unit: str) -> None:
        bar = self.query_one("#query-pagination-bar", Horizontal)
        self._total_pages = max(1, math.ceil(total / max(1, page_size)))
        if self._total_pages <= 1:
            bar.display = False
            return
        bar.display = True
        self.query_one("#qr-page-info", Static).update(
            f"[bold #79c0ff]Page {self._page} of {self._total_pages}[/]  [dim]({total} {unit})[/]"
        )
        self.query_one("#btn-qr-prev", Button).disabled = self._page <= 1
        self.query_one("#btn-qr-next", Button).disabled = self._page >= self._total_pages

    @staticmethod
    def _int_yticks(max_val: int) -> tuple[int, List[int], List[str]]:
        """Computes clean integer Y-axis ticks from 0 up to a rounded upper bound."""
        top = max(2, int(math.ceil(max_val)))
        step = max(1, math.ceil(top / 5))
        upper = step * math.ceil(top / step)
        ticks = list(range(0, upper + 1, step))
        return upper, ticks, [str(t) for t in ticks]

    @staticmethod
    def _short_label(text: str, max_len: int = 12) -> str:
        clean = str(text or "").strip()
        return clean if len(clean) <= max_len else clean[: max_len - 1] + "…"

    def _plot_yearly_trend(
        self,
        plot_widget: PlotextPlot,
        rows: List[Dict[str, Any]],
        series_name: str,
        date_keys: tuple[str, ...] = ("watch_date", "timestamp", "created_at"),
    ) -> bool:
        """Plots an unfilled 12-month yearly trend line with integer Y-axis ticks."""
        month_counts: Counter[int] = Counter()
        years_seen: Counter[int] = Counter()
        for r in rows:
            raw_d = ""
            for k in date_keys:
                if r.get(k):
                    raw_d = str(r.get(k)).strip()
                    break
            day = raw_d[:10]
            if len(day) == 10 and day[4] == "-" and day[7] == "-":
                try:
                    dt = datetime.strptime(day, "%Y-%m-%d")
                    years_seen[dt.year] += 1
                    month_counts[dt.month] += 1
                except ValueError:
                    pass
        if not month_counts:
            return False

        target_year = years_seen.most_common(1)[0][0] if years_seen else datetime.now().year
        if len(years_seen) > 1:
            month_counts = Counter()
            for r in rows:
                raw_d = ""
                for k in date_keys:
                    if r.get(k):
                        raw_d = str(r.get(k)).strip()[:10]
                        break
                if len(raw_d) == 10 and raw_d.startswith(f"{target_year}-"):
                    try:
                        month_counts[int(raw_d[5:7])] += 1
                    except ValueError:
                        pass

        months_x = list(range(1, 13))
        month_labels = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        counts_y = [month_counts.get(m, 0) for m in months_x]
        total = sum(counts_y)
        peak = max(counts_y) if counts_y else 0
        upper, y_ticks, y_labels = self._int_yticks(peak)

        plt = plot_widget.plt
        plt.clear_figure()
        plt.theme("dark")
        plt.plot(
            months_x,
            counts_y,
            marker="braille",
            color="cyan+",
            fillx=False,
            label=series_name,
        )
        plt.xticks(months_x, labels=month_labels)
        plt.ylim(0, upper)
        plt.yticks(y_ticks, labels=y_labels)
        plt.title(f"{series_name} Trend — {target_year} ({total} total • peak {peak}/mo)")
        plt.ylabel("Count")
        plt.grid(False, True)
        plot_widget.refresh()
        return True

    def _plot_bar_chart(
        self,
        plot_widget: PlotextPlot,
        labels: List[str],
        values: List[float],
        title: str,
        ylabel: str,
        color: str = "cyan+",
        integer_y: bool = True,
    ) -> bool:
        """Plots a vertical bar chart with clean integer or score Y-axis ticks."""
        if not labels or not values:
            return False

        plt = plot_widget.plt
        plt.clear_figure()
        plt.theme("dark")
        plt.bar(labels, values, color=color, width=0.6)
        max_v = max(values) if values else 1
        if integer_y:
            upper, y_ticks, y_labels = self._int_yticks(int(math.ceil(max_v)))
            plt.ylim(0, upper)
            plt.yticks(y_ticks, labels=y_labels)
        else:
            upper_f = max(5.0, math.ceil(max_v))
            step_f = max(1, int(math.ceil(upper_f / 5)))
            y_ticks_f = list(range(0, int(upper_f) + 1, step_f))
            plt.ylim(0, upper_f)
            plt.yticks(y_ticks_f, labels=[str(t) for t in y_ticks_f])
        plt.title(title)
        plt.ylabel(ylabel)
        plt.grid(False, True)
        plot_widget.refresh()
        return True

    def _render_query_plot(
        self, plot_widget: PlotextPlot, rows: List[Dict[str, Any]], query_id: str
    ) -> bool:
        """Selects and renders the most relevant chart type for the active Explore query."""
        if not rows:
            return False

        # 1. Yearly unfilled trend line charts
        if query_id in ("cassandra_req_1", "cassandra_req_2"):
            return self._plot_yearly_trend(plot_widget, rows, "Movies Watched")
        if query_id in ("cassandra_req_3", "cassandra_req_4"):
            return self._plot_yearly_trend(plot_widget, rows, "Reviews Written")
        if query_id == "cassandra_req_5" and (self._params.get("history_type") or "reviews") != "reviews":
            htype = (self._params.get("history_type") or "watches").strip().lower()
            label_by_type = {
                "likes": "Review Likes",
                "watches": "Movie Watches",
                "lists": "List Events",
            }
            return self._plot_yearly_trend(plot_widget, rows, label_by_type.get(htype, "Movie Activity"))
        if query_id == "cassandra_req_6":
            return self._plot_yearly_trend(plot_widget, rows, "Reviews Liked")
        if query_id == "social_recent_activity":
            return self._plot_yearly_trend(plot_widget, rows, "Community Activity")

        # 2. Rating distribution bar charts (movie reviews, social reviews)
        if query_id in ("cassandra_req_5", "social_reviews"):
            bucket_counts: Counter[str] = Counter()
            for r in rows:
                try:
                    rv = round(float(r.get("rating") or 0.0) * 2) / 2
                except (TypeError, ValueError):
                    rv = 0.0
                if rv > 0:
                    bucket_counts[f"{rv:.1f}★"] += 1
            if not bucket_counts:
                return False
            ordered = sorted(bucket_counts.items(), key=lambda kv: float(kv[0].rstrip("★")))
            title_prefix = (
                "Movie Rating Distribution"
                if query_id == "cassandra_req_5"
                else "Review Rating Distribution"
            )
            return self._plot_bar_chart(
                plot_widget,
                [k for k, _ in ordered],
                [v for _, v in ordered],
                title=f"{title_prefix} ({len(rows)} reviews)",
                ylabel="Reviews",
                color="yellow+",
                integer_y=True,
            )

        # 4. List activity -> Bar chart by list name
        if query_id == "cassandra_req_7":
            list_counts: Counter[str] = Counter()
            for r in rows:
                lname = str(r.get("list_name") or r.get("action") or "List").strip()
                list_counts[lname] += 1
            top = list_counts.most_common(8)
            return self._plot_bar_chart(
                plot_widget,
                [self._short_label(k, 14) for k, _ in top],
                [v for _, v in top],
                title=f"List Activity Breakdown ({len(rows)} events)",
                ylabel="Events",
                color="magenta+",
                integer_y=True,
            )

        # 5. User charts (Followers or Shared Movies count)
        if query_id in ("cassandra_req_8", "dgraph_req_1", "dgraph_req_6", "social_users"):
            top_rows = rows[:8]
            if query_id == "dgraph_req_6":
                labels = [self._short_label(f"@{r.get('username', '')}", 13) for r in top_rows]
                vals = [int(r.get("shared_movies_count") or 0) for r in top_rows]
                return self._plot_bar_chart(
                    plot_widget,
                    labels,
                    vals,
                    title=f"Shared Favorite Movies per User ({len(rows)} matches)",
                    ylabel="Shared Movies",
                    color="magenta+",
                    integer_y=True,
                )
            labels = [
                self._short_label(f"@{r.get('followed_username') or r.get('username') or ''}", 13)
                for r in top_rows
            ]
            vals = [int(r.get("followers_count") or r.get("followers") or 0) for r in top_rows]
            return self._plot_bar_chart(
                plot_widget,
                labels,
                vals,
                title=f"Followers Comparison (Top {len(top_rows)} users)",
                ylabel="Followers",
                color="blue+",
                integer_y=True,
            )

        return False

    def _format_date_range_label(self) -> str:
        sd = (self._params.get("start_date") or "").strip()
        ed = (self._params.get("end_date") or "").strip()
        if sd and ed:
            return f"{sd} → {ed}"
        if sd:
            return f"From {sd} to today"
        if ed:
            return f"Up to {ed}"
        return "Last 30 days (default)"

    def _build_chart_stats(
        self, rows: List[Dict[str, Any]], query_id: str
    ) -> str:
        """Builds the inline summary card shown next to the PlotextPlot chart."""
        full_months = [
            "",
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ]
        date_range_str = self._format_date_range_label()

        # 1. Yearly trend summaries
        if query_id in (
            "cassandra_req_1",
            "cassandra_req_2",
            "cassandra_req_3",
            "cassandra_req_4",
            "cassandra_req_6",
            "social_recent_activity",
        ) or (
            query_id == "cassandra_req_5"
            and (self._params.get("history_type") or "reviews") != "reviews"
        ):
            month_counts: Counter[tuple[int, int]] = Counter()
            for r in rows:
                raw_d = str(r.get("watch_date") or r.get("timestamp") or r.get("created_at") or "").strip()[:10]
                if len(raw_d) == 10 and raw_d[4] == "-" and raw_d[7] == "-":
                    try:
                        dt = datetime.strptime(raw_d, "%Y-%m-%d")
                        month_counts[(dt.year, dt.month)] += 1
                    except ValueError:
                        pass
            if month_counts:
                (top_yr, top_mo), top_cnt = month_counts.most_common(1)[0]
                peak_str = f"{full_months[top_mo]} {top_yr} ({top_cnt})"
                active_months = len(month_counts)
                avg_mo = len(rows) / max(1, active_months)
            else:
                peak_str = "—"
                active_months = 0
                avg_mo = 0.0

            label_map = {
                "cassandra_req_1": "Movies watched",
                "cassandra_req_2": "Movies watched",
                "cassandra_req_3": "Reviews written",
                "cassandra_req_4": "Reviews written",
                "cassandra_req_6": "Reviews liked",
                "social_recent_activity": "Activity events",
            }
            lines = [
                "[bold #0d1117 on #58a6ff] CHART INSIGHTS [/]",
                "[#30363d]──────────────────────────[/]",
                "",
                f"[dim]{label_map.get(query_id, 'Total events')}[/]\n  [bold #f0f6fc]{len(rows)}[/]",
                "",
                f"[dim]Peak month[/]\n  [bold #3fb950]{peak_str}[/]",
                "",
                f"[dim]Active months[/]\n  [bold #79c0ff]{active_months}[/] [dim](avg {avg_mo:.1f}/mo)[/]",
            ]
            if query_id == "cassandra_req_1":
                plats = Counter(
                    str(r.get("viewed_on") or "").strip()
                    for r in rows
                    if str(r.get("viewed_on") or "").strip()
                )
                if plats:
                    top_p, top_pc = plats.most_common(1)[0]
                    lines.extend(
                        [
                            "",
                            f"[dim]Top platform[/]\n  [bold #f0883e]{top_p}[/] [dim]({top_pc}x)[/]",
                        ]
                    )
            if query_id in ("cassandra_req_1", "cassandra_req_2"):
                queried_g = str(self._params.get("genre") or "").strip()
                if queried_g:
                    lines.extend(["", f"[dim]Queried genre[/]\n  [bold #f0883e]{queried_g}[/]"])
            if query_id in ("cassandra_req_3", "cassandra_req_4"):
                lo = str(self._params.get("min_rating") or "").strip()
                hi = str(self._params.get("max_rating") or "").strip()
                if lo or hi:
                    lines.extend(["", f"[dim]Rating filter[/]\n  [bold #f0883e]{lo or '0.0'} to {hi or '5.0'}[/]"])
            if query_id.startswith("cassandra_"):
                lines.extend(["", f"[dim]Window[/]\n  [bold #d2a8ff]{date_range_str}[/]"])
            return "\n".join(lines)

        # 2. Rating distributions
        if query_id in ("cassandra_req_5", "social_reviews"):
            ratings = []
            for r in rows:
                try:
                    rv = float(r.get("rating") or 0.0)
                    if rv > 0:
                        ratings.append(rv)
                except (TypeError, ValueError):
                    pass
            avg_r = sum(ratings) / len(ratings) if ratings else 0.0
            mode_counts = Counter(f"{round(v * 2) / 2:.1f}" for v in ratings)
            mode_str = (
                f"{mode_counts.most_common(1)[0][0]} ({mode_counts.most_common(1)[0][1]})"
                if mode_counts
                else "—"
            )
            lines = [
                "[bold #0d1117 on #f0883e] RATING INSIGHTS [/]",
                "[#30363d]──────────────────────────[/]",
                "",
                f"[dim]Total reviews[/]\n  [bold #f0f6fc]{len(rows)}[/]",
                "",
                f"[dim]Average rating[/]\n  [bold #f0883e]{avg_r:.2f} / 5.0[/]",
                "",
                f"[dim]Most frequent[/]\n  [bold #3fb950]{mode_str}[/]",
            ]
            if ratings:
                lines.extend(
                    [
                        "",
                        f"[dim]Range[/]\n  [bold #79c0ff]{min(ratings):.1f} - {max(ratings):.1f}[/]",
                    ]
                )
            return "\n".join(lines)

        # 3. List activity
        if query_id == "cassandra_req_7":
            lists_c = Counter(str(r.get("list_name") or "").strip() for r in rows if r.get("list_name"))
            actions_c = Counter(str(r.get("action") or "").strip() for r in rows if r.get("action"))
            top_l = f"{lists_c.most_common(1)[0][0]} ({lists_c.most_common(1)[0][1]})" if lists_c else "—"
            top_a = f"{actions_c.most_common(1)[0][0]} ({actions_c.most_common(1)[0][1]})" if actions_c else "—"
            return "\n".join(
                [
                    "[bold #0d1117 on #d2a8ff] LIST INSIGHTS [/]",
                    "[#30363d]──────────────────────────[/]",
                    "",
                    f"[dim]Total list events[/]\n  [bold #f0f6fc]{len(rows)}[/]",
                    "",
                    f"[dim]Most active list[/]\n  [bold #3fb950]{top_l}[/]",
                    "",
                    f"[dim]Top action[/]\n  [bold #79c0ff]{top_a}[/]",
                    "",
                    f"[dim]Window[/]\n  [bold #d2a8ff]{date_range_str}[/]",
                ]
            )

        # 4. User charts
        if query_id in ("cassandra_req_8", "dgraph_req_1", "dgraph_req_6", "social_users"):
            if query_id == "dgraph_req_6":
                best = max(rows, key=lambda r: int(r.get("shared_movies_count") or 0))
                avg_sh = sum(int(r.get("shared_movies_count") or 0) for r in rows) / max(1, len(rows))
                return "\n".join(
                    [
                        "[bold #0d1117 on #d2a8ff] MATCH INSIGHTS [/]",
                        "[#30363d]──────────────────────────[/]",
                        "",
                        f"[dim]Matched users[/]\n  [bold #f0f6fc]{len(rows)}[/]",
                        "",
                        f"[dim]Closest match[/]\n  [bold #3fb950]@{best.get('username', '')}[/] [dim]({best.get('shared_movies_count', 0)} shared)[/]",
                        "",
                        f"[dim]Avg shared movies[/]\n  [bold #79c0ff]{avg_sh:.1f}[/]",
                        "",
                        "[dim]Engine[/]\n  [bold #f0883e]Dgraph + MongoDB[/]",
                    ]
                )
            best = max(rows, key=lambda r: int(r.get("followers_count") or r.get("followers") or 0))
            best_name = best.get("followed_username") or best.get("username") or ""
            best_fol = int(best.get("followers_count") or best.get("followers") or 0)
            avg_fol = sum(int(r.get("followers_count") or r.get("followers") or 0) for r in rows) / max(1, len(rows))
            lines = [
                "[bold #0d1117 on #58a6ff] USER INSIGHTS [/]",
                "[#30363d]──────────────────────────[/]",
                "",
                f"[dim]Total users[/]\n  [bold #f0f6fc]{len(rows)}[/]",
                "",
                f"[dim]Most followed[/]\n  [bold #3fb950]@{best_name}[/] [dim]({best_fol})[/]",
                "",
                f"[dim]Avg followers[/]\n  [bold #79c0ff]{avg_fol:.1f}[/]",
            ]
            if query_id == "cassandra_req_8":
                lines.extend(["", f"[dim]Window[/]\n  [bold #d2a8ff]{date_range_str}[/]"])
            return "\n".join(lines)

        # 5. Movie recommendations
        if query_id in ("dgraph_req_2", "dgraph_req_3", "dgraph_req_4", "dgraph_req_5", "dgraph_req_7", "dgraph_req_8"):
            if query_id == "dgraph_req_2":
                metric_k, metric_lbl = "friends_rating", "Friends' Rating"
            elif query_id == "dgraph_req_7":
                metric_k, metric_lbl = "avg_rating", "Avg Rating"
            else:
                metric_k, metric_lbl = "impact_score", "Impact Score"
            best = max(rows, key=lambda r: float(r.get(metric_k) or 0.0))
            avg_m = sum(float(r.get(metric_k) or 0.0) for r in rows) / max(1, len(rows))
            return "\n".join(
                [
                    "[bold #0d1117 on #d2a8ff] RECOMMENDATION INSIGHTS [/]",
                    "[#30363d]──────────────────────────[/]",
                    "",
                    f"[dim]Recommended[/]\n  [bold #f0f6fc]{len(rows)} movies[/]",
                    "",
                    f"[dim]Top pick[/]\n  [bold #3fb950]{self._short_label(str(best.get('movie_title') or ''), 22)}[/]",
                    "",
                    f"[dim]Top {metric_lbl}[/]\n  [bold #f0883e]{float(best.get(metric_k) or 0.0):.2f}[/] [dim](avg {avg_m:.2f})[/]",
                    "",
                    "[dim]Engine[/]\n  [bold #79c0ff]Dgraph + MongoDB[/]",
                ]
            )

        return ""

    def _render_result(self, result: QueryResult) -> None:
        self._last_result = result
        state = self.query_one("#query-state-msg", StateMessage)
        banner = self.query_one("#query-summary-banner", Static)
        chart_row = self.query_one("#query-chart-row", Horizontal)
        chart = self.query_one("#query-activity-chart", PlotextPlot)
        chart_stats = self.query_one("#query-chart-stats", Static)
        table_row = self.query_one("#query-table-row", Horizontal)
        table = self.query_one("#query-results-table", DataTable)
        detail_panel = self.query_one("#query-detail-panel", VerticalScroll)
        movies_grid = self.query_one("#query-movies-grid", MovieGrid)
        users_scroll = self.query_one("#query-users-scroll", VerticalScroll)
        users_grid = self.query_one("#query-users-grid", Grid)
        cards_scroll = self.query_one("#query-cards-scroll", VerticalScroll)
        pag_bar = self.query_one("#query-pagination-bar", Horizontal)
        table.clear(columns=True)
        users_grid.remove_children()
        cards_scroll.remove_children()
        movies_grid.display = False
        chart_row.display = False
        table_row.display = False
        detail_panel.display = False

        if result.data_source == "offline" and self._query_id.startswith("dgraph_"):
            empty_hint = (
                "Dgraph is currently offline. Start Dgraph and reconnect from the Admin Panel."
            )
        elif result.data_source == "offline" and self._query_id.startswith("cassandra_"):
            empty_hint = (
                "Cassandra is currently offline. Start Cassandra and reconnect from the Admin Panel."
            )
        else:
            empty_hint = self._empty_hint

        # Show tailored PlotextPlot chart + inline insights panel for Explore queries
        plot_rows = (
            self._yearly_chart_rows
            if (
                self._yearly_chart_rows
                and self._query_id
                in (
                    "cassandra_req_1",
                    "cassandra_req_2",
                    "cassandra_req_3",
                    "cassandra_req_4",
                )
            )
            else result.rows
        )
        if (
            plot_rows
            and self._section_title != "✨ FOR YOU"
            and self._query_id not in ("cassandra_req_5", "cassandra_req_6", "cassandra_req_8")
        ):
            if self._render_query_plot(chart, plot_rows, self._query_id):
                chart_stats.update(self._build_chart_stats(plot_rows, self._query_id))
                chart_row.display = True

        is_cassandra_movie_cards = (
            self._section_title == "📖 ACTIVITY"
            and self._query_id in ("cassandra_req_1", "cassandra_req_2")
        )
        is_social_user_cards = self._query_id == "social_users" or (
            self._query_id in ("dgraph_req_1", "dgraph_req_6", "cassandra_req_8")
        )
        is_dgraph_movie_cards = (
            self._section_title == "✨ FOR YOU"
            and self._query_id
            in (
                "dgraph_req_2",
                "dgraph_req_3",
                "dgraph_req_4",
                "dgraph_req_5",
                "dgraph_req_7",
                "dgraph_req_8",
            )
        )

        if is_cassandra_movie_cards:
            table.display = False
            cards_scroll.display = False
            if not result.rows:
                users_scroll.display = False
                pag_bar.display = False
                banner.update("")
                state.show_empty(self._empty_title, empty_hint)
                return

            state.clear_state()
            users_scroll.display = True
            width = self.size.width or self.app.size.width or 100
            cols = max(1, (max(22, width - 8) + 2) // 24)
            self._update_user_grid_columns()
            page_size = cols * 2
            total = len(result.rows)
            total_pages = max(1, math.ceil(total / page_size))
            self._page = max(1, min(self._page, total_pages))
            page_rows = result.rows[(self._page - 1) * page_size : self._page * page_size]
            self._rows = list(page_rows)

            m_cards: List[MovieCard] = []
            for r in page_rows:
                title = str(r.get("movie_title") or "").strip()
                if not title:
                    continue
                raw_rt = r.get("my_rating") or r.get("rating") or r.get("review_rating") or r.get("_rating") or 0.0
                try:
                    rating_f = float(raw_rt)
                except (TypeError, ValueError):
                    rating_f = float(r.get("_rating") or 0.0)
                summary = MovieSummary(
                    movie_id=str(r.get("_movie_id") or title),
                    title=title,
                    release_year=int(r.get("release_year") or r.get("_release_year") or 0),
                    rating=rating_f,
                    poster_url=str(r.get("_poster_url") or ""),
                    genres=[],
                    impact_score=0.0,
                )
                wdate = str(r.get("watch_date") or r.get("timestamp") or "")[:10]
                card_sub = f"[dim]Viewed on {wdate}[/]" if wdate else ""
                card = MovieCard(summary, subtitle=card_sub)
                m_cards.append(card)
                users_grid.mount(card)

            self._update_pagination(total, page_size, "movies")
            banner.update(
                f"[bold #58a6ff]{total} activity items[/]  "
                "[dim](Timeline via Cassandra • Details hydrated from MongoDB — click a card to open)[/]"
            )
            if m_cards:
                m_cards[0].focus()
            return

        if is_dgraph_movie_cards:
            table.display = False
            users_scroll.display = False
            cards_scroll.display = False
            pag_bar.display = False
            if not result.rows:
                movies_grid.display = False
                banner.update("")
                state.show_empty(self._empty_title, empty_hint)
                return

            state.clear_state()
            movies_grid.display = True
            summaries: List[MovieSummary] = []
            for r in result.rows:
                title = str(r.get("movie_title") or "").strip()
                if not title:
                    continue
                summaries.append(
                    MovieSummary(
                        movie_id=str(r.get("_movie_id") or title),
                        title=title,
                        release_year=int(r.get("release_year") or 0),
                        rating=float(
                            r.get("_rating")
                            or r.get("avg_rating")
                            or r.get("friends_rating")
                            or 0.0
                        ),
                        poster_url=str(r.get("_poster_url") or ""),
                        genres=list(r.get("_genres") or []),
                        impact_score=float(r.get("impact_score") or 0.0),
                    )
                )

            total = len(summaries)
            page_size = 10
            total_pages = max(1, math.ceil(total / page_size))
            self._page = max(1, min(self._page, total_pages))
            page_slice = summaries[(self._page - 1) * page_size : self._page * page_size]
            movies_grid.set_movies(
                page_slice,
                page=self._page,
                page_size=page_size,
                total=total,
            )
            banner.update(
                f"[bold #d2a8ff]{total} recommended movies[/]  "
                "[dim](Graph via Dgraph • Details hydrated from MongoDB — click a card to open)[/]"
            )
            return

        if is_social_user_cards:
            table.display = False
            cards_scroll.display = False
            if not result.rows:
                users_scroll.display = False
                pag_bar.display = False
                banner.update("")
                state.show_empty(self._empty_title, empty_hint)
                return

            state.clear_state()
            users_scroll.display = True
            width = self.size.width or self.app.size.width or 100
            cols = max(1, (max(22, width - 8) + 2) // 24)
            self._update_user_grid_columns()
            page_size = cols * 2
            total = len(result.rows)
            total_pages = max(1, math.ceil(total / page_size))
            self._page = max(1, min(self._page, total_pages))
            page_rows = result.rows[(self._page - 1) * page_size : self._page * page_size]
            self._rows = list(page_rows)

            cards: List[UserCard] = []
            for r in page_rows:
                uname = str(
                    r.get("followed_username")
                    or r.get("username")
                    or r.get("recommended_user")
                    or r.get("potential_friend")
                    or r.get("friend")
                    or ""
                )
                if not uname:
                    continue
                ts_u = str(r.get("timestamp") or r.get("followed_at") or "")[:10]
                user_sub = f"[dim]Followed on {ts_u}[/]" if ts_u else ""
                card = UserCard(
                    username=uname,
                    avatar_url=str(r.get("avatar_url") or ""),
                    reviews_count=int(r.get("reviews_count") or 0),
                    watched_count=int(r.get("watched_count") or 0),
                    lists_count=int(r.get("lists_count") or 0),
                    followers_count=int(r.get("followers_count") or r.get("followers") or 0),
                    subtitle=user_sub,
                )
                cards.append(card)
                users_grid.mount(card)

            self._update_pagination(total, page_size, "users")
            banner.update(
                f"[bold #79c0ff]{total} users found[/]  "
                "[dim](Press Enter or click a card to view profile)[/]"
            )
            if cards:
                cards[0].focus()
            return

        if self._query_id in (
            "social_reviews",
            "social_recent_activity",
            "cassandra_req_3",
            "cassandra_req_4",
            "cassandra_req_6",
        ):
            table.display = False
            users_scroll.display = False
            if not result.rows:
                cards_scroll.display = False
                pag_bar.display = False
                banner.update("")
                state.show_empty(self._empty_title, self._empty_hint)
                return

            state.clear_state()
            cards_scroll.display = True
            session = AuthService().current_session
            cur_user = session.username if session else ""
            per_row = max(1, (max(49, (self.size.width or self.app.size.width or 120) - 8)) // 49)
            page_size = per_row * 2
            total = len(result.rows)
            total_pages = max(1, math.ceil(total / page_size))
            self._page = max(1, min(self._page, total_pages))
            page_rows = result.rows[(self._page - 1) * page_size : self._page * page_size]
            self._rows = list(page_rows)
            card_widgets: List[Vertical] = []

            for r in page_rows:
                uname = str(r.get("review_owner") or r.get("username") or cur_user or "anonymous")
                m_title = str(r.get("movie_title") or "Untitled")
                created = str(r.get("created_at") or r.get("timestamp") or "")[:10]
                is_own = bool(cur_user and uname.lower() == cur_user.lower())
                author_label = "You" if is_own else f"@{uname}"
                if self._query_id in (
                    "social_reviews",
                    "cassandra_req_3",
                    "cassandra_req_4",
                    "cassandra_req_6",
                ):
                    rating = float(r.get("review_rating") or r.get("rating") or 0.0)
                    likes = int(r.get("likes") or r.get("_likes") or 0)
                    content = str(
                        r.get("content") or r.get("_content") or r.get("review_content") or ""
                    ).strip()
                    liked_by = {str(u).lower() for u in (r.get("_liked_by") or [])}
                    user_liked = (
                        True
                        if self._query_id == "cassandra_req_6" and not liked_by
                        else bool(cur_user and cur_user.lower() in liked_by)
                    )
                    action_buttons: List[Button] = [
                        Button(
                            f"Liked ({likes})" if user_liked else f"Like ({likes})",
                            variant="error" if user_liked else "default",
                            name=f"{uname}||{m_title}",
                            classes="btn-qr-like-review",
                        ),
                    ]
                    if is_own:
                        action_buttons.append(
                            Button(
                                "Edit Review",
                                variant="warning",
                                name=m_title,
                                classes="btn-qr-edit-review",
                            )
                        )
                    is_like_card = self._query_id == "cassandra_req_6" or (
                        self._query_id == "cassandra_req_5"
                        and (self._params.get("history_type") or "").strip().lower() == "likes"
                    )
                    date_verb = "Liked on" if is_like_card else "Wrote on"
                    card_children: List[Any] = [
                        Horizontal(
                            Button(
                                author_label,
                                name=uname,
                                classes="review-movie-title-link btn-qr-author-link",
                            ),
                            Static(
                                f"  [bold #f0883e]★ {rating:.1f}[/]  "
                                f"[bold #3fb950]♥ {likes}[/]  [dim]{created}[/]",
                                classes="review-card-meta",
                            ),
                            classes="review-card-header",
                        ),
                        Button(
                            m_title,
                            name=m_title,
                            classes="review-movie-title-link btn-qr-movie-link",
                        ),
                        Static(content, classes="review-item-body"),
                        Horizontal(
                            *action_buttons,
                            classes="review-card-actions",
                        ),
                    ]
                    if created:
                        card_children.append(
                            Static(f"[dim]{date_verb} {created}[/]", classes="review-card-date")
                        )
                    card_widgets.append(
                        Vertical(
                            *card_children,
                            classes="review-item-card",
                        )
                    )
                else:
                    action_lbl = str(r.get("action") or "Activity")
                    badge_color = "#3fb950" if action_lbl.lower() == "reviewed" else "#58a6ff"
                    detail = str(r.get("detail") or "")
                    card_widgets.append(
                        Vertical(
                            Horizontal(
                                Button(
                                    author_label,
                                    name=uname,
                                    classes="review-movie-title-link btn-qr-author-link",
                                ),
                                Static(
                                    f"  [bold {badge_color}]{action_lbl}[/]  [dim]{created}[/]",
                                    classes="review-card-meta",
                                ),
                                classes="review-card-header",
                            ),
                            Button(
                                m_title,
                                name=m_title,
                                classes="review-movie-title-link btn-qr-movie-link",
                            ),
                            Static(detail, classes="review-item-body"),
                            classes="review-item-card",
                        )
                    )

            for idx in range(0, len(card_widgets), per_row):
                row_bar = Horizontal(classes="reviews-row")
                cards_scroll.mount(row_bar)
                populate_carousel_bar(
                    row_bar,
                    card_widgets[idx : idx + per_row],
                    per_row,
                    empty_slot_class="carousel-review-empty-slot",
                )

            label_kind = "reviews" if self._query_id == "social_reviews" else "activity records"
            self._update_pagination(total, page_size, label_kind)
            banner.update(
                f"[bold #79c0ff]{total} {label_kind} found[/]  "
                "[dim](Click @username or movie title to open)[/]"
            )
            return

        users_scroll.display = False
        cards_scroll.display = False
        for col in result.columns:
            table.add_column(get_column_label(col))

        if not result.rows:
            table_row.display = False
            detail_panel.display = False
            table.display = False
            pag_bar.display = False
            banner.update("")
            state.show_empty(self._empty_title, empty_hint)
            return

        table_row.display = True
        table.display = True
        show_detail = self._section_title == "📖 ACTIVITY"
        detail_panel.display = show_detail
        state.clear_state()
        page_size = 12
        total = len(result.rows)
        total_pages = max(1, math.ceil(total / page_size))
        self._page = max(1, min(self._page, total_pages))
        page_rows = result.rows[(self._page - 1) * page_size : self._page * page_size]
        self._rows = list(page_rows)
        self._selected_row_idx = 0
        for r in page_rows:
            table.add_row(*[format_cell_value(c, r.get(c)) for c in result.columns])

        if show_detail and page_rows:
            self._update_detail_panel(0)

        self._update_pagination(total, page_size, "results")
        has_movie_titles = any(r.get("movie_title") or r.get("_movie_id") for r in page_rows)
        has_usernames = any(r.get("followed_username") or r.get("username") for r in page_rows)
        if has_movie_titles:
            hint = "  [dim](Select a row for details or press Enter to open)[/]"
        elif has_usernames:
            hint = "  [dim](Select a row for details or press Enter to open profile)[/]"
        else:
            hint = ""
        banner.update(f"[bold #79c0ff]{total} results found[/]{hint}")
        table.focus()

    def _update_detail_panel(self, idx: int) -> None:
        if not (0 <= idx < len(self._rows)):
            return
        self._selected_row_idx = idx
        row = self._rows[idx]
        poster = self.query_one("#query-detail-poster", PosterImage)
        info = self.query_one("#query-detail-info", Static)
        btn_movie = self.query_one("#btn-qd-open-movie", Button)
        btn_user = self.query_one("#btn-qd-open-user", Button)
        btn_like = self.query_one("#btn-qd-like-review", Button)
        btn_edit = self.query_one("#btn-qd-edit-review", Button)

        session = AuthService().current_session
        cur_user = session.username if session else ""

        m_title = str(row.get("movie_title") or row.get("_movie_title") or "").strip()
        m_key = str(row.get("_movie_id") or m_title).strip()
        poster_url = str(row.get("_poster_url") or row.get("poster_url") or "").strip()
        followed_u = str(row.get("followed_username") or "").strip()
        raw_user = str(row.get("review_owner") or row.get("username") or "").strip()
        target_user = followed_u or raw_user
        is_own = bool(cur_user and target_user and target_user.lower() == cur_user.lower())
        author_disp = "You" if is_own else (f"@{target_user}" if target_user else "")

        htype = (self._params.get("history_type") or "reviews").strip().lower()
        is_req5_review_detail = self._query_id == "cassandra_req_5" and htype in ("reviews", "likes")

        if is_req5_review_detail:
            poster.display = False
        elif m_title or poster_url:
            poster.kind = "movie"
            poster.display = True
            poster.set_poster(poster_url, title=m_title or "Movie")
        elif followed_u:
            poster.kind = "person"
            poster.display = True
            poster.set_poster(str(row.get("_avatar_url") or ""), title=f"@{followed_u}")
        else:
            poster.display = False

        lines: List[str] = []
        if m_title:
            yr = row.get("release_year") or row.get("_release_year")
            yr_str = f" ({yr})" if yr else ""
            lines.append(f"[bold #f0f6fc]{m_title}{yr_str}[/]")

        if followed_u:
            lines.append(f"[bold #58a6ff]@{followed_u}[/]")
            if row.get("followers_count") is not None:
                lines.append(f"[dim]Followers:[/] [bold #3fb950]{row.get('followers_count')}[/]")
            if row.get("timestamp"):
                lines.append(f"[dim]Followed:[/] {row.get('timestamp')}")

        if author_disp and not followed_u:
            lbl = "Author" if ("review_content" in row or "_content" in row or "review_owner" in row) else "User"
            lines.append(f"[dim]{lbl}:[/] [bold #58a6ff]{author_disp}[/]")

        if row.get("action"):
            lines.append(f"[dim]Action:[/] [bold #d2a8ff]{row.get('action')}[/]")
        if row.get("list_name"):
            lines.append(f"[dim]List:[/] [bold #79c0ff]{row.get('list_name')}[/]")
        if row.get("list_owner"):
            lines.append(f"[dim]List Owner:[/] @{row.get('list_owner')}")
        if row.get("film_count"):
            lines.append(f"[dim]Films:[/] {row.get('film_count')}")
        if row.get("watch_date"):
            lines.append(f"[dim]Watched:[/] {row.get('watch_date')}")
        elif row.get("timestamp") and not followed_u:
            lines.append(f"[dim]Date:[/] {str(row.get('timestamp'))[:16]}")
        if row.get("viewed_on"):
            lines.append(f"[dim]Platform:[/] [bold #79c0ff]{row.get('viewed_on')}[/]")
        if row.get("_genres"):
            lines.append(f"[dim]Genres:[/] {', '.join(str(g) for g in (row.get('_genres') or [])[:4])}")

        rating_val = row.get("rating") if row.get("rating") is not None else row.get("review_rating")
        if rating_val is None:
            rating_val = row.get("my_rating")
        if rating_val not in (None, "", "—"):
            lines.append(f"[dim]Rating:[/] [bold #f0883e]★ {rating_val}[/]")

        if row.get("liked") and row.get("liked") != "—":
            lines.append("[bold #f85149]Liked ♥[/]")
        elif row.get("like") and row.get("like") != "—":
            lines.append("[bold #f85149]Liked ♥[/]")

        if row.get("detail"):
            lines.append(f"\n{row.get('detail')}")
        elif row.get("content") and not row.get("review_content"):
            lines.append(f"\n{row.get('content')}")

        rev_text = str(row.get("review_content") or row.get("_content") or "").strip()
        if rev_text:
            likes_cnt = int(row.get("_likes") or row.get("likes") or 0)
            lines.append(f"[dim]Likes:[/] [bold #3fb950]{likes_cnt}[/]")
            lines.append(f"\n[italic]{rev_text}[/]")

        info.update("\n".join(lines))

        btn_movie.display = bool(m_key)
        self._qd_movie_key = m_key

        can_open_user = bool(target_user and target_user.lower() != "unknown")
        btn_user.display = can_open_user
        self._qd_user_name = target_user

        is_review_row = bool(
            rev_text
            or "review_content" in row
            or "review_owner" in row
            or self._query_id in ("cassandra_req_3", "cassandra_req_4", "cassandra_req_6")
            or is_req5_review_detail
        )
        btn_like.display = is_review_row and bool(m_title and target_user)
        if btn_like.display:
            likes_cnt = int(row.get("_likes") or row.get("likes") or 0)
            liked_by = {str(u).lower() for u in (row.get("_liked_by") or [])}
            user_liked = (
                True
                if self._query_id == "cassandra_req_6" and not liked_by
                else bool(cur_user and cur_user.lower() in liked_by)
            )
            btn_like.label = f"Liked ({likes_cnt})" if user_liked else f"Like ({likes_cnt})"
            btn_like.variant = "error" if user_liked else "default"
            self._qd_like_owner = target_user
            self._qd_like_title = m_title
        else:
            self._qd_like_owner = ""
            self._qd_like_title = ""

        btn_edit.display = is_review_row and is_own and bool(m_title)
        self._qd_edit_title = m_title

    @on(DataTable.RowHighlighted, "#query-results-table")
    def _on_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if self._section_title == "📖 ACTIVITY":
            self._update_detail_panel(event.cursor_row)

    @on(Button.Pressed, "#btn-qd-open-movie")
    def _on_qd_open_movie(self) -> None:
        key = getattr(self, "_qd_movie_key", "")
        if key:
            self.app.push_screen(MovieDetailScreen(key))

    @on(Button.Pressed, "#btn-qd-open-user")
    def _on_qd_open_user(self) -> None:
        uname = getattr(self, "_qd_user_name", "")
        if uname:
            from tui.features.user.profile.profile_screen import ProfileScreen

            self.app.push_screen(ProfileScreen(uname))

    @on(Button.Pressed, "#btn-qd-like-review")
    def _on_qd_like_review(self) -> None:
        owner = getattr(self, "_qd_like_owner", "")
        title = getattr(self, "_qd_like_title", "")
        if not owner or not title:
            return
        session = AuthService().current_session
        state = self.query_one("#query-state-msg", StateMessage)
        if session is None:
            state.show_error("Sign in to like reviews.")
            return
        ok, msg = ActionService().like_review(session, title, owner)
        if ok:
            state.show_success(msg)
            self._execute_worker(self._query_id, dict(self._params))
        else:
            state.show_error(msg)

    @on(Button.Pressed, "#btn-qd-edit-review")
    def _on_qd_edit_review(self) -> None:
        movie_title = getattr(self, "_qd_edit_title", "")
        if not movie_title:
            return
        from tui.features.user.movies.modals import ReviewMovieModal

        def _after(msg: Optional[str]) -> None:
            if msg:
                self.query_one("#query-state-msg", StateMessage).show_success(msg)
                self._execute_worker(self._query_id, dict(self._params))

        self.app.push_screen(ReviewMovieModal(movie_title=movie_title), _after)

    @on(DataTable.RowSelected, "#query-results-table")
    def _on_row_selected(self, event: DataTable.RowSelected) -> None:
        idx = event.cursor_row
        if 0 <= idx < len(self._rows):
            if self._section_title == "📖 ACTIVITY":
                self._update_detail_panel(idx)
            row = self._rows[idx]
            movie_key = row.get("_movie_id") or row.get("movie_title") or row.get("_movie_title")
            if movie_key:
                self.app.push_screen(MovieDetailScreen(str(movie_key)))
                return
            uname = row.get("followed_username") or row.get("username")
            if uname:
                from tui.features.user.profile.profile_screen import ProfileScreen

                self.app.push_screen(ProfileScreen(str(uname)))

    @on(MovieCard.Selected)
    def _on_movie_card_selected(self, event: MovieCard.Selected) -> None:
        key = event.movie_id or event.title
        if key:
            self.app.push_screen(MovieDetailScreen(key))

    @on(MovieGrid.PageRequested, "#query-movies-grid")
    def _on_movies_grid_page(self, event: MovieGrid.PageRequested) -> None:
        if self._last_result is not None:
            self._page = event.page
            self._render_result(self._last_result)

    @on(UserCard.Selected)
    def _on_user_card_selected(self, event: UserCard.Selected) -> None:
        if event.username:
            from tui.features.user.profile.profile_screen import ProfileScreen

            self.app.push_screen(ProfileScreen(event.username))

    @on(Button.Pressed, ".btn-qr-author-link")
    def _on_qr_author_link(self, event: Button.Pressed) -> None:
        uname = (event.button.name or "").strip()
        if uname:
            from tui.features.user.profile.profile_screen import ProfileScreen

            self.app.push_screen(ProfileScreen(uname))

    @on(Button.Pressed, ".btn-qr-movie-link")
    def _on_qr_movie_link(self, event: Button.Pressed) -> None:
        title = (event.button.name or "").strip()
        if title:
            self.app.push_screen(MovieDetailScreen(title))

    @on(Button.Pressed, ".btn-qr-like-review")
    def _on_qr_like_review(self, event: Button.Pressed) -> None:
        raw = str(event.button.name or "")
        if "||" not in raw:
            return
        owner, title = raw.split("||", 1)
        session = AuthService().current_session
        state = self.query_one("#query-state-msg", StateMessage)
        if session is None:
            state.show_error("Sign in to like reviews.")
            return
        ok, msg = ActionService().like_review(session, title, owner)
        if ok:
            state.show_success(msg)
            self._execute_worker(self._query_id, dict(self._params))
        else:
            state.show_error(msg)

    @on(Button.Pressed, ".btn-qr-edit-review")
    def _on_qr_edit_review(self, event: Button.Pressed) -> None:
        movie_title = (event.button.name or "").strip()
        if not movie_title:
            return
        from tui.features.user.movies.modals import ReviewMovieModal

        def _after(msg: Optional[str]) -> None:
            if msg:
                self.query_one("#query-state-msg", StateMessage).show_success(msg)
                self._execute_worker(self._query_id, dict(self._params))

        self.app.push_screen(ReviewMovieModal(movie_title=movie_title), _after)

    @on(Button.Pressed, "#btn-qr-prev")
    def _on_qr_prev(self) -> None:
        if self._page > 1 and self._last_result is not None:
            self._page -= 1
            self._render_result(self._last_result)

    @on(Button.Pressed, "#btn-qr-next")
    def _on_qr_next(self) -> None:
        if self._page < self._total_pages and self._last_result is not None:
            self._page += 1
            self._render_result(self._last_result)

    @on(Button.Pressed, "#btn-query-back")
    def _on_back(self) -> None:
        self.action_go_back()

    def action_go_back(self) -> None:
        self.app.pop_screen()
