"""
Dedicated Admin Connection Diagnostics Screen (`AdminConnectionScreen`)
(tui/screens/admin_connection.py).

Independent full-screen view opened when clicking MongoDB, Cassandra, Dgraph,
or TMDB API cards on `AdminScreen`:
- Displays connection parameters (host, port, database/keyspace, endpoint, status)
- Interactive Ping / Latency test
- Deep Diagnostics (server version, collections/tables/schema/API check)
- Reconnect action and live color-coded RichLog output
"""

from datetime import datetime
import json
import socket
import time
from typing import Any, Dict, Literal, Tuple

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, RichLog, Static
from textual.worker import get_current_worker

from config import (
    CASSANDRA_HOST,
    CASSANDRA_KEYSPACE,
    CASSANDRA_PORT,
    DGRAPH_HOST,
    DGRAPH_PORT,
    DGRAPH_URL,
    MONGO_DATABASE_NAME,
    MONGO_HOST,
    MONGO_PORT,
    MONGO_URL,
    TMDB_API_URL,
    TMDB_IMAGE_URL,
)
from databases.cassandra import CassandraConnection
from databases.dgraph import DgraphConnection
from databases.mongodb import MongoConnection
from services.movies.TMDBService import TMDBService
from tui.shared.widgets.figlet_header import FigletHeader


_SERVICE_TITLES = {
    "mongodb": ("MongoDB", "#3fb950", "Document Store — Movies, Actors, Directors, Users, Reviews"),
    "cassandra": ("Cassandra", "#58a6ff", "Wide-Column Store — Activity Logs & Watch History"),
    "dgraph": ("Dgraph", "#d2a8ff", "Graph Database — Follows, Likes & Recommendations"),
    "tmdb": ("TMDB API", "#79c0ff", "External REST API — Metadata & Poster Enrichment"),
}


class AdminConnectionScreen(Screen[None]):
    """Independent connection details and diagnostics screen for a backend service."""

    BINDINGS = [
        Binding("escape", "go_back", "Back", show=True, priority=True),
    ]

    def __init__(self, service: Literal["mongodb", "cassandra", "dgraph", "tmdb"]) -> None:
        super().__init__()
        self._service: Literal["mongodb", "cassandra", "dgraph", "tmdb"] = service
        self._has_log_output: bool = False

    def compose(self) -> ComposeResult:
        title, color, subtitle = _SERVICE_TITLES[self._service]
        yield Static(
            f"[bold #58a6ff]SYSTEM CONNECTION[/]  ›  [bold]{title}[/]",
            id="top-bar",
        )
        with Vertical(id="admin-conn-container"):
            with Horizontal(classes="detail-top-actions"):
                yield Button("◀ Back [Esc]", variant="default", id="btn-conn-back")

            yield FigletHeader(
                title,
                font="slant",
                color=color,
                subtitle=subtitle,
                id="admin-conn-figlet",
            )

            with Vertical(id="conn-console-box"):
                yield Static("[dim]Loading connection status...[/]", id="conn-console-header")
                yield RichLog(highlight=True, markup=True, id="conn-diag-log")

            with Horizontal(id="admin-conn-actions"):
                yield Button("⚡ Ping", variant="success", id="btn-conn-ping")
                yield Button("📊 Diagnostics", variant="primary", id="btn-conn-diag")
                yield Button("Reconnect", variant="warning", id="btn-conn-reconnect")
                yield Button("Clear", variant="default", id="btn-conn-clear-log")

    def on_mount(self) -> None:
        self._refresh_details_worker()

    @on(Button.Pressed, "#btn-conn-back")
    def action_go_back(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-conn-clear-log")
    def _on_clear_log(self) -> None:
        self.query_one("#conn-diag-log", RichLog).clear()
        self._has_log_output = False

    @on(Button.Pressed, "#btn-conn-ping")
    def _on_ping_pressed(self) -> None:
        self._run_ping_worker()

    @on(Button.Pressed, "#btn-conn-diag")
    def _on_diag_pressed(self) -> None:
        self._run_diagnostics_worker()

    @on(Button.Pressed, "#btn-conn-reconnect")
    def _on_reconnect_pressed(self) -> None:
        self._run_reconnect_worker()

    def _ts(self) -> str:
        return datetime.now().strftime("%H:%M:%S")

    def _log_block(self, lines: list[str]) -> None:
        if not lines:
            return
        log = self.query_one("#conn-diag-log", RichLog)
        if self._has_log_output:
            log.write("")
        ts = self._ts()
        for line in lines:
            log.write(f"[dim]{ts}[/]  {line}")
        self._has_log_output = True

    def _probe_tcp(self, host: str, port: int, timeout: float = 1.5) -> Tuple[bool, float, str]:
        t0 = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                ms = (time.perf_counter() - t0) * 1000.0
                return True, ms, "TCP reachable"
        except Exception as exc:
            ms = (time.perf_counter() - t0) * 1000.0
            return False, ms, str(exc)

    @work(thread=True, exclusive=True, group="conn-details")
    def _refresh_details_worker(self) -> None:
        worker = get_current_worker()
        info = self._gather_connection_info()
        if not worker.is_cancelled:
            self.app.call_from_thread(self._render_details, info)

    def _gather_connection_info(self) -> Dict[str, Any]:
        if self._service == "mongodb":
            tcp_ok, tcp_ms, tcp_msg = self._probe_tcp(MONGO_HOST, MONGO_PORT)
            connected = False
            version = "—"
            if tcp_ok:
                try:
                    mongo = MongoConnection()
                    if mongo.initialized and mongo.client is not None:
                        mongo.client.admin.command("ping")
                        version = str(mongo.client.server_info().get("version") or "—")
                        connected = True
                except Exception:
                    connected = False
            return {
                "status": "CONNECTED" if connected else "OFFLINE",
                "ok": connected,
                "version": version,
                "rows": [
                    ("Host", f"{MONGO_HOST}:{MONGO_PORT}"),
                    ("URI", MONGO_URL),
                    ("Database", MONGO_DATABASE_NAME),
                ],
            }

        if self._service == "cassandra":
            tcp_ok, tcp_ms, tcp_msg = self._probe_tcp(CASSANDRA_HOST, CASSANDRA_PORT)
            connected = False
            version = "—"
            if tcp_ok:
                try:
                    cass = CassandraConnection()
                    if cass.initialized and cass.session is not None:
                        row = cass.session.execute("SELECT release_version FROM system.local").one()
                        version = str(getattr(row, "release_version", "—")) if row else "—"
                        connected = True
                except Exception:
                    connected = False
            return {
                "status": "CONNECTED" if connected else "OFFLINE",
                "ok": connected,
                "version": version,
                "rows": [
                    ("Host", f"{CASSANDRA_HOST}:{CASSANDRA_PORT}"),
                    ("Keyspace", CASSANDRA_KEYSPACE),
                ],
            }

        if self._service == "dgraph":
            tcp_ok, tcp_ms, tcp_msg = self._probe_tcp(DGRAPH_HOST, DGRAPH_PORT)
            connected = False
            version = "—"
            if tcp_ok:
                try:
                    dg = DgraphConnection()
                    if dg.initialized and dg.client is not None:
                        ver = dg.client.check_version()
                        version = str(getattr(ver, "tag", ver) or "—")
                        connected = True
                except Exception:
                    connected = False
            return {
                "status": "CONNECTED" if connected else "OFFLINE",
                "ok": connected,
                "version": version,
                "rows": [
                    ("Host", f"{DGRAPH_HOST}:{DGRAPH_PORT}"),
                    ("gRPC Endpoint", DGRAPH_URL),
                ],
            }

        # TMDB
        tmdb = TMDBService()
        configured = tmdb.is_configured
        return {
            "status": "CONNECTED" if configured else "NO TOKEN",
            "ok": configured,
            "version": "v3",
            "rows": [
                ("API Base URL", TMDB_API_URL),
                ("Image Base URL", TMDB_IMAGE_URL),
                ("Read Access Token", "Configured (.env)" if configured else "Missing in .env"),
            ],
        }

    def _render_details(self, info: Dict[str, Any]) -> None:
        title, color, _ = _SERVICE_TITLES[self._service]
        badge = (
            f"[bold #3fb950]{info['status']} ●[/]"
            if info["ok"]
            else f"[bold #f85149]{info['status']} ●[/]"
        )
        version = info.get("version") or "—"
        header_lines = [f"[dim]{self._ts()}:[/] [bold {color}]{title}[/] ({version}) {badge}"]
        for k, v in info["rows"]:
            header_lines.append(f"[dim]{k}:[/] {v}")
        self.query_one("#conn-console-header", Static).update("\n".join(header_lines))

    @work(thread=True, exclusive=True, group="conn-ping")
    def _run_ping_worker(self) -> None:
        worker = get_current_worker()
        t0 = time.perf_counter()
        ok = False
        detail = ""
        try:
            if self._service == "mongodb":
                mongo = MongoConnection()
                res = mongo.client.admin.command("ping")
                ok = bool(res.get("ok"))
                detail = f"MongoDB admin.command('ping') -> {res}"
            elif self._service == "cassandra":
                cass = CassandraConnection()
                row = cass.session.execute("SELECT release_version FROM system.local").one()
                ok = row is not None
                detail = f"Cassandra system.local -> release_version={getattr(row, 'release_version', '—')}"
            elif self._service == "dgraph":
                tcp_ok, _, tcp_msg = self._probe_tcp(DGRAPH_HOST, DGRAPH_PORT)
                if not tcp_ok:
                    raise ConnectionError(f"TCP {DGRAPH_HOST}:{DGRAPH_PORT} unreachable: {tcp_msg}")
                dg = DgraphConnection()
                ver = dg.client.check_version()
                ok = True
                detail = f"Dgraph check_version() -> {getattr(ver, 'tag', ver)}"
            else:
                tmdb = TMDBService()
                if not tmdb.is_configured:
                    raise RuntimeError("TMDB_READ_ACCESS_TOKEN is not configured in .env")
                data = tmdb.get_json("/configuration")
                ok = bool(data.get("images"))
                detail = f"TMDB /configuration -> secure_base_url={data.get('images', {}).get('secure_base_url', '—')}"
        except Exception as exc:
            ok = False
            detail = str(exc)

        ms = (time.perf_counter() - t0) * 1000.0
        if not worker.is_cancelled:
            tag = "[bold #3fb950]✔ PING OK[/]" if ok else "[bold #f85149]✖ PING FAILED[/]"
            self.app.call_from_thread(self._log_block, [f"{tag} ({ms:.2f} ms) — {detail}"])

    @work(thread=True, exclusive=True, group="conn-diag")
    def _run_diagnostics_worker(self) -> None:
        worker = get_current_worker()
        lines: list[str] = []
        try:
            if self._service == "mongodb":
                mongo = MongoConnection()
                db = mongo.database
                stats = db.command("dbStats")
                lines.append(
                    f"[bold #3fb950]MongoDB dbStats ({MONGO_DATABASE_NAME})[/]: "
                    f"collections={stats.get('collections')}, objects={stats.get('objects')}, "
                    f"dataSize={stats.get('dataSize', 0) / 1024:.1f} KB, "
                    f"storageSize={stats.get('storageSize', 0) / 1024:.1f} KB, "
                    f"indexSize={stats.get('indexSize', 0) / 1024:.1f} KB"
                )
                for col in sorted(db.list_collection_names()):
                    cnt = db[col].count_documents({})
                    idx_info = db[col].index_information()
                    lines.append(
                        f"  • [bold #79c0ff]{col}[/]: {cnt:,} docs — [bold]{len(idx_info)} index(es)[/]"
                    )
                    for idx_name, idx_meta in idx_info.items():
                        keys_str = ", ".join(f"{k}:{v}" for k, v in (idx_meta.get("key") or []))
                        uniq = " [bold #f0883e](unique)[/]" if idx_meta.get("unique") else ""
                        lines.append(f"      - [bold]{idx_name}[/]: ({keys_str}){uniq}")

            elif self._service == "cassandra":
                cass = CassandraConnection()
                local = cass.session.execute(
                    "SELECT cluster_name, data_center, rack, release_version, cql_version FROM system.local"
                ).one()
                if local:
                    lines.append(
                        f"[bold #58a6ff]Cassandra Cluster[/]: {local.cluster_name} "
                        f"(DC={local.data_center}, rack={local.rack}, v={local.release_version}, CQL={local.cql_version})"
                    )
                ks_row = cass.session.execute(
                    "SELECT replication FROM system_schema.keyspaces WHERE keyspace_name = %s",
                    (CASSANDRA_KEYSPACE,),
                ).one()
                if ks_row:
                    lines.append(f"  • [bold]Keyspace '{CASSANDRA_KEYSPACE}' replication:[/] {dict(ks_row.replication)}")

                table_rows = list(
                    cass.session.execute(
                        "SELECT table_name FROM system_schema.tables WHERE keyspace_name = %s",
                        (CASSANDRA_KEYSPACE,),
                    )
                )
                idx_rows = list(
                    cass.session.execute(
                        "SELECT table_name, index_name, options FROM system_schema.indexes WHERE keyspace_name = %s",
                        (CASSANDRA_KEYSPACE,),
                    )
                )
                idx_by_table: Dict[str, list[str]] = {}
                for ir in idx_rows:
                    target = (dict(ir.options) if ir.options else {}).get("target", "")
                    idx_by_table.setdefault(ir.table_name, []).append(f"{ir.index_name} ({target})")

                lines.append(f"  • [bold]Tables ({len(table_rows)}):[/]")
                for tr in sorted(table_rows, key=lambda r: r.table_name):
                    cols = list(
                        cass.session.execute(
                            "SELECT column_name, kind, type FROM system_schema.columns "
                            "WHERE keyspace_name = %s AND table_name = %s",
                            (CASSANDRA_KEYSPACE, tr.table_name),
                        )
                    )
                    pks = [c.column_name for c in cols if c.kind == "partition_key"]
                    cks = [c.column_name for c in cols if c.kind == "clustering"]
                    t_idxs = idx_by_table.get(tr.table_name, [])
                    lines.append(
                        f"      - [bold #79c0ff]{tr.table_name}[/]: PK=({', '.join(pks)}) "
                        f"CK=({', '.join(cks) or '—'}) | cols={len(cols)}"
                    )
                    if t_idxs:
                        lines.append(f"        indexes: {', '.join(t_idxs)}")

            elif self._service == "dgraph":
                tcp_ok, tcp_ms, tcp_msg = self._probe_tcp(DGRAPH_HOST, DGRAPH_PORT)
                if not tcp_ok:
                    raise ConnectionError(f"TCP {DGRAPH_HOST}:{DGRAPH_PORT} unreachable ({tcp_ms:.1f} ms): {tcp_msg}")
                dg = DgraphConnection()
                ver = dg.client.check_version()
                lines.append(
                    f"[bold #d2a8ff]Dgraph Server[/]: version={getattr(ver, 'tag', ver)} (TCP {tcp_ms:.1f} ms)"
                )
                txn = dg.client.txn(read_only=True)
                try:
                    resp = txn.query("schema {}")
                    parsed = json.loads(resp.json.decode("utf-8"))
                    preds = [p for p in parsed.get("schema", []) if not str(p.get("predicate", "")).startswith("dgraph.")]
                    types = [t for t in parsed.get("types", []) if not str(t.get("name", "")).startswith("dgraph.")]
                    type_names = ", ".join(str(t.get("name")) for t in types) or "None"
                    lines.append(f"  • [bold]Custom Types ({len(types)}):[/] {type_names}")
                    lines.append(f"  • [bold]Custom Predicates ({len(preds)}):[/]")
                    for p in preds[:30]:
                        pname = p.get("predicate")
                        ptype = p.get("type")
                        tokens = p.get("tokenizer") or []
                        idx_tag = f" [bold #f0883e]indexes={tokens}[/]" if tokens else ""
                        lines.append(f"      - [bold #79c0ff]{pname}[/]: {ptype}{idx_tag}")
                finally:
                    txn.discard()

            else:
                tmdb = TMDBService()
                if not tmdb.is_configured:
                    raise RuntimeError("TMDB_READ_ACCESS_TOKEN is not configured in .env")
                t0 = time.perf_counter()
                cfg = tmdb.get_json("/configuration")
                cfg_ms = (time.perf_counter() - t0) * 1000.0
                imgs = cfg.get("images") or {}
                lines.append(
                    f"[bold #79c0ff]TMDB /configuration[/] ({cfg_ms:.1f} ms): "
                    f"base={imgs.get('secure_base_url', '—')}"
                )
                lines.append(f"  • [bold]Poster sizes:[/] {', '.join(imgs.get('poster_sizes') or [])}")
                lines.append(f"  • [bold]Profile sizes:[/] {', '.join(imgs.get('profile_sizes') or [])}")
                t1 = time.perf_counter()
                genres_data = tmdb.get_json("/genre/movie/list")
                g_ms = (time.perf_counter() - t1) * 1000.0
                g_list = [g.get("name", "") for g in (genres_data.get("genres") or []) if g.get("name")]
                lines.append(f"  • [bold]Genres ({len(g_list)}, {g_ms:.1f} ms):[/] {', '.join(g_list[:10])}")
                t2 = time.perf_counter()
                pop = tmdb.popular(page=1)
                p_ms = (time.perf_counter() - t2) * 1000.0
                sample = ", ".join(str(m.get("title") or "") for m in pop[:5])
                lines.append(f"  • [bold]/movie/popular ({len(pop)} items, {p_ms:.1f} ms):[/] {sample}")
        except Exception as exc:
            lines.append(f"[bold #f85149]✖ Diagnostics error:[/] {exc}")

        if not worker.is_cancelled:
            self.app.call_from_thread(self._log_block, lines)

    @work(thread=True, exclusive=True, group="conn-reconnect")
    def _run_reconnect_worker(self) -> None:
        worker = get_current_worker()
        try:
            if self._service == "mongodb":
                MongoConnection._instances.pop(MongoConnection, None)
                MongoConnection()
                msg = "[bold #3fb950]✔ Reconnected to MongoDB[/]"
            elif self._service == "cassandra":
                CassandraConnection._instances.pop(CassandraConnection, None)
                CassandraConnection()
                msg = "[bold #58a6ff]✔ Reconnected to Cassandra[/]"
            elif self._service == "dgraph":
                DgraphConnection._instances.pop(DgraphConnection, None)
                DgraphConnection()
                msg = "[bold #d2a8ff]✔ Reconnected to Dgraph[/]"
            else:
                ok = TMDBService().is_configured
                msg = (
                    "[bold #79c0ff]✔ TMDB token verified[/]"
                    if ok
                    else "[bold #f85149]✖ TMDB token missing in .env[/]"
                )
        except Exception as exc:
            msg = f"[bold #f85149]✖ Reconnect failed:[/] {exc}"

        if not worker.is_cancelled:
            self.app.call_from_thread(self._log_block, [msg])
            self._refresh_details_worker()
