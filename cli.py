"""
MovieVault — Interactive Numbered-Menu REPL CLI (`cli.py`).

Run with:
    python cli.py
or:
    python main.py --cli

Features:
- Numbered-menu `while`-loop navigation across MongoDB, Cassandra, and Dgraph requirement queries.
- Displays query results using the same 2-object JSON Tree (`results` + `explanation`)
  and DevTools-style formatting as the Admin Query Inspector in the TUI.
- Includes all user actions that feed the requirement queries (watch, like movie,
  write/edit review, like review, follow/unfollow user, and list management).
"""

from __future__ import annotations

from dataclasses import replace as dataclass_replace
import getpass
import json
import os
import re
import select
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - non-POSIX fallback
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]

from rich.align import Align
from rich.console import Console, Group
from rich.markup import escape as rich_escape
from rich.padding import Padding
from rich.panel import Panel
from rich.segment import Segment, Segments
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from rich.tree import Tree

from databases import MongoConnection, close_all_connections, get_databases_status
from services.movies.CatalogService import CatalogService
from services.query.QueryCatalogService import QUERIES, QueryResult, QuerySpec, get_query_by_id
from services.query.QueryExecutorService import execute_query
from services.query.QueryExplainService import build_exact_query_snippets, explain_query
from services.user.ActionService import ActionService
from services.user.AuthService import AuthService, UserSession
from services.user.SettingsService import SettingsService
from tui.shared.widgets.figlet_header import render_figlet_markup


_CLI_DEBOUNCE_FIELDS: Dict[str, str] = {
    "title": "movie",
    "movie_title": "movie",
    "favorite_movie_title": "movie",
    "selected_movie_title": "movie",
    "director": "director",
    "director_name": "director",
    "actor": "actor",
    "actor_name": "actor",
    "username": "user",
    "target_username": "user",
    "review_owner": "user",
    "list_name": "list",
}

_DEBOUNCE_SECONDS = 0.4

_CLI_CYCLE_FIELDS: Dict[str, str] = {
    "genre": "genre",
    "country": "country",
    "language": "language",
    "original_language": "language",
    "viewed_on": "viewed_on",
}

_CLI_STEP_FIELDS: Dict[str, Dict[str, Any]] = {
    "decade": {"step": 10, "min_val": 1920, "max_val": 2020, "is_int": True, "start_val": 2010},
    "start_decade": {"step": 10, "min_val": 1920, "max_val": 2020, "is_int": True, "start_val": 1970},
    "end_decade": {"step": 10, "min_val": 1920, "max_val": 2020, "is_int": True, "start_val": 2020},
    "page": {"step": 1, "min_val": 1, "max_val": 999, "is_int": True, "start_val": 1},
    "min_rating": {"step": 0.5, "min_val": 0.5, "max_val": 5.0, "is_int": False, "start_val": 3.5},
    "max_rating": {"step": 0.5, "min_val": 0.5, "max_val": 5.0, "is_int": False, "start_val": 5.0},
    "rating": {"step": 0.5, "min_val": 0.5, "max_val": 5.0, "is_int": False, "start_val": 4.0},
    "min_shared_movies": {"step": 1, "min_val": 1, "max_val": 100, "is_int": True, "start_val": 5},
}

_FALLBACK_CYCLE_VALUES: Dict[str, List[str]] = {
    "genre": [
        "Action",
        "Adventure",
        "Animation",
        "Comedy",
        "Crime",
        "Documentary",
        "Drama",
        "Fantasy",
        "Horror",
        "Mystery",
        "Romance",
        "Sci-Fi",
        "Thriller",
    ],
    "country": [
        "Canada",
        "France",
        "Germany",
        "India",
        "Italy",
        "Japan",
        "Mexico",
        "South Korea",
        "Spain",
        "United Kingdom",
        "United States",
    ],
    "language": ["de", "en", "es", "fr", "hi", "it", "ja", "ko", "pt", "zh"],
    "viewed_on": ["Blu-ray", "Cinema", "DVD", "Streaming", "Theater", "TV"],
}


def _fetch_distinct_values(kind: str) -> List[str]:
    """Fetch alphabetically sorted distinct values from MongoDB (with fallback list)."""
    if kind == "viewed_on":
        return list(_FALLBACK_CYCLE_VALUES["viewed_on"])

    field_map = {
        "genre": "genres",
        "country": "country",
        "language": "original_language",
    }
    mongo_field = field_map.get(kind)
    if mongo_field:
        try:
            mongo = MongoConnection()
            db = mongo.database if mongo.initialized else None
            if db is not None:
                raw_vals = db["movies"].distinct(mongo_field)
                cleaned = sorted(
                    {str(v).strip() for v in raw_vals if isinstance(v, str) and v.strip()},
                    key=lambda s: s.lower(),
                )
                if cleaned:
                    return cleaned
        except Exception:
            pass
    return list(_FALLBACK_CYCLE_VALUES.get(kind, []))


def _fetch_user_reviewed_movies(username: str) -> List[str]:
    """Fetch alphabetically sorted distinct movie titles reviewed by `username` in MongoDB."""
    clean_u = (username or "").strip().lstrip("@")
    if not clean_u:
        return []
    try:
        mongo = MongoConnection()
        db = mongo.database if mongo.initialized else None
    except Exception:
        db = None
    if db is None:
        return []

    titles: set[str] = set()
    try:
        rx_user = {"$regex": f"^{re.escape(clean_u)}$", "$options": "i"}
        for rdoc in db["reviews"].find({"owner.username": rx_user}, {"movie": 1, "movie_title": 1}):
            movie_obj = rdoc.get("movie")
            title = ""
            if isinstance(movie_obj, dict):
                title = str(movie_obj.get("title") or "").strip()
            if not title:
                title = str(rdoc.get("movie_title") or "").strip()
            if title:
                titles.add(title)
    except Exception:
        return []
    return sorted(titles, key=lambda s: s.lower())


def _fetch_user_lists(username: str) -> List[str]:
    """Fetch alphabetically sorted list names owned by `username` in MongoDB."""
    clean_u = (username or "").strip().lstrip("@")
    if not clean_u:
        return []
    try:
        mongo = MongoConnection()
        db = mongo.database if mongo.initialized else None
    except Exception:
        db = None
    if db is None:
        return []

    names: set[str] = set()
    try:
        rx_user = {"$regex": f"^{re.escape(clean_u)}$", "$options": "i"}
        udoc = db["users"].find_one({"username": rx_user}, {"lists": 1}) or {}
        for lst in udoc.get("lists") or []:
            if isinstance(lst, dict):
                ln = str(lst.get("name") or "").strip()
                if ln:
                    names.add(ln)
    except Exception:
        return []
    return sorted(names, key=lambda s: s.lower())


def _fetch_movies_in_user_list(username: str, list_name: str) -> List[str]:
    """Fetch alphabetically sorted movie titles inside `username`'s `list_name`."""
    clean_u = (username or "").strip().lstrip("@")
    clean_l = (list_name or "").strip().lower()
    if not clean_u or not clean_l:
        return []
    try:
        mongo = MongoConnection()
        db = mongo.database if mongo.initialized else None
    except Exception:
        db = None
    if db is None:
        return []

    titles: set[str] = set()
    try:
        rx_user = {"$regex": f"^{re.escape(clean_u)}$", "$options": "i"}
        udoc = db["users"].find_one({"username": rx_user}, {"lists": 1}) or {}
        for lst in udoc.get("lists") or []:
            if isinstance(lst, dict) and str(lst.get("name") or "").strip().lower() == clean_l:
                for mv in lst.get("movies") or []:
                    if isinstance(mv, dict):
                        t = str(mv.get("title") or "").strip()
                    else:
                        t = str(mv or "").strip()
                    if t:
                        titles.add(t)
    except Exception:
        return []
    return sorted(titles, key=lambda s: s.lower())


def _fetch_dgraph_req1_context(username: str, movie_title: str) -> Dict[str, Any]:
    """
    Inspect MongoDB for `username`'s review on `movie_title` so `dgraph_req_1`
    can show a clear summary of the review, whether the movie was rated at all,
    and which likers are already followed (and therefore excluded from Dgraph recs).
    """
    clean_u = (username or "").strip().lstrip("@")
    clean_m = (movie_title or "").strip()
    if not clean_u or not clean_m:
        return {"has_review": False, "movie_title": clean_m}

    try:
        mongo = MongoConnection()
        db = mongo.database if mongo.initialized else None
    except Exception:
        db = None
    if db is None:
        return {"has_review": False, "movie_title": clean_m, "db_offline": True}

    try:
        rx_user = {"$regex": f"^{re.escape(clean_u)}$", "$options": "i"}
        rx_movie = {"$regex": f"^{re.escape(clean_m)}$", "$options": "i"}
        rev = db["reviews"].find_one(
            {
                "owner.username": rx_user,
                "$or": [{"movie.title": rx_movie}, {"movie_title": rx_movie}],
            }
        )
        if not rev:
            return {"has_review": False, "movie_title": clean_m}

        u_doc = db["users"].find_one({"username": rx_user}, {"following": 1}) or {}
        following_set = {str(u).strip().lower() for u in (u_doc.get("following") or []) if u}
        liked_by = [str(u).strip() for u in (rev.get("liked_by") or []) if u]
        already_friends = [
            u for u in liked_by if u.lower() in following_set and u.lower() != clean_u.lower()
        ]
        self_liked = any(u.lower() == clean_u.lower() for u in liked_by)
        other_likers = [u for u in liked_by if u.lower() != clean_u.lower()]
        m_obj = rev.get("movie") if isinstance(rev.get("movie"), dict) else {}
        resolved_title = str(m_obj.get("title") or rev.get("movie_title") or clean_m)
        raw_dt = rev.get("created_at")
        date_str = str(raw_dt)[:10] if raw_dt else ""
        return {
            "has_review": True,
            "movie_title": resolved_title,
            "rating": float(rev.get("rating") or 0.0),
            "likes": int(rev.get("likes") or len(liked_by)),
            "created_at": date_str,
            "content": str(rev.get("content") or "").strip(),
            "already_friends": already_friends,
            "self_liked": self_liked,
            "total_other_likers": len(other_likers),
        }
    except Exception:
        return {"has_review": False, "movie_title": clean_m}


def _fetch_cli_suggestions(
    kind: str,
    query: str,
    active_username: str = "",
    limit: int = 6,
) -> List[Tuple[str, str]]:
    """
    Query MongoDB locally for autocomplete suggestions (`(value, display_label)`).
    Matches the same lookup logic as ExploreTab's debounced autocomplete.
    """
    q = (query or "").strip()
    if not q:
        return []
    try:
        mongo = MongoConnection()
        db = mongo.database if mongo.initialized else None
    except Exception:
        db = None
    if db is None:
        return []

    items: List[Tuple[str, str]] = []
    try:
        if kind == "movie":
            movies = CatalogService().search_movies_local(db, q, limit=limit)
            for m in movies:
                yr = str(m.release_year) if m.release_year else "—"
                rt = f"★ {m.rating:.1f}" if m.rating else "★ —"
                items.append((m.title, f"{m.title} ({yr})  {rt}"))
        elif kind in ("director", "actor"):
            col = "directors" if kind == "director" else "actors"
            rx = {"$regex": re.escape(q), "$options": "i"}
            for doc in db[col].find(
                {"name": rx},
                {"name": 1, "nationality": 1, "birth_year": 1},
            ).limit(limit):
                n = str(doc.get("name") or "").strip()
                if n:
                    meta = [
                        p
                        for p in (
                            str(doc.get("nationality") or "").strip(),
                            str(doc.get("birth_year") or "").strip(),
                        )
                        if p
                    ]
                    suffix = f" ({' · '.join(meta)})" if meta else ""
                    items.append((n, f"{n}{suffix}"))
        elif kind == "user":
            clean_u = q.lstrip("@")
            rx = {"$regex": re.escape(clean_u), "$options": "i"}
            for doc in db["users"].find({"username": rx}, {"username": 1}).limit(limit):
                un = str(doc.get("username") or "").strip()
                if un:
                    items.append((un, f"@{un}"))
        elif kind == "list" and active_username:
            udoc = db["users"].find_one({"username": active_username}, {"lists": 1})
            ql = q.lower()
            for lst in (udoc or {}).get("lists") or []:
                if isinstance(lst, dict):
                    ln = str(lst.get("name") or "").strip()
                    if ln and ql in ln.lower():
                        cnt = len(lst.get("movies") or [])
                        items.append((ln, f"{ln} ({cnt} movies)"))
                        if len(items) >= limit:
                            break
    except Exception:
        return []
    return items


FEATURE_SECTIONS: Dict[str, Dict[str, Any]] = {
    "movies": {
        "title": "Movies",
        "color": "#58a6ff",
        "subtitle": "Catalog search, cast & director impact, and movie activity logs",
        "queries": [
            ("Search movies by title, decade, and language", "mongo_req_1"),
            ("Search movies by genre, country, and director", "mongo_req_2"),
            ("Search movies by rating, director, and decade", "mongo_req_3"),
            ("Search movies by keywords in synopsis", "mongo_req_4"),
            ("Search movies by actor and/or director", "mongo_req_6"),
            ("Actor impact analysis and filmography", "mongo_req_7"),
            ("Movie & general activity logs", "cassandra_req_5"),
        ],
    },
    "reviews": {
        "title": "Reviews",
        "color": "#f0883e",
        "subtitle": "Search community reviews, view your published reviews, and liked reviews",
        "queries": [
            ("Search reviews by keywords in text", "mongo_req_5"),
            ("My reviews", "cassandra_req_3"),
            ("My reviews by rating range", "cassandra_req_4"),
            ("Liked reviews history", "cassandra_req_6"),
        ],
    },
    "activity": {
        "title": "Activity",
        "color": "#3fb950",
        "subtitle": "Watch history, list logs, followed accounts, and user statistics",
        "queries": [
            ("My watches", "cassandra_req_1"),
            ("My watches by genre", "cassandra_req_2"),
            ("My movie list activity", "cassandra_req_7"),
            ("Followed accounts history", "cassandra_req_8"),
            ("User statistics (Wrapped style)", "mongo_req_8"),
        ],
    },
    "recommendations": {
        "title": "For You",
        "color": "#d2a8ff",
        "subtitle": "Graph-powered movie recommendations and friend discovery",
        "queries": [
            ("Users who liked my review", "dgraph_req_1"),
            ("Movies watched by friends (last 7 days)", "dgraph_req_2"),
            ("Same-genre movies not in personal list", "dgraph_req_3"),
            ("Movies liked by friends (same director)", "dgraph_req_4"),
            ("Movies with actors from films I liked", "dgraph_req_5"),
            ("Potential friends with shared tastes (>=5 movies)", "dgraph_req_6"),
            ("Unwatched movies in my list liked by friends", "dgraph_req_7"),
            ("Movies by recent Actor + Director combo", "dgraph_req_8"),
        ],
    },
}


# =============================================================================
# JSON TREE RENDERING (matches Admin Query Inspector style & 2-object payload)
# =============================================================================


_DQL_TOKEN_RE = re.compile(
    r"(?P<comment>#[^\n]*)"
    r"|(?P<string>\"(?:\\.|[^\"\\])*\")"
    r"|(?P<directive>@[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<dollar>\$[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<reverse>~[A-Za-z_][A-Za-z0-9_.]*)"
    r"|(?P<keyword>\b(?:query|var|as|func|eq|ge|le|gt|lt|uid_in|uid|has|type|count|"
    r"orderdesc|orderasc|first|offset|AND|OR|NOT|val|avg|sum|min|max|math|string|int|float|bool)\b)"
    r"|(?P<number>\b\d+(?:\.\d+)?\b)"
    r"|(?P<ident>\b[A-Za-z_][A-Za-z0-9_]*\b(?=\s+as\b))"
)


def _highlight_dql(code: str) -> Text:
    """Clean DQL syntax highlighter without Pygments GraphQL error underlines."""
    text = Text()
    pos = 0
    for m in _DQL_TOKEN_RE.finditer(code):
        if m.start() > pos:
            text.append(code[pos : m.start()], style="#c9d1d9")
        tok = m.group(0)
        kind = m.lastgroup
        if kind == "comment":
            text.append(tok, style="dim #8b949e")
        elif kind == "string":
            text.append(tok, style="#a5d6ff")
        elif kind == "directive":
            text.append(tok, style="bold #d2a8ff")
        elif kind == "dollar":
            text.append(tok, style="bold #f0883e")
        elif kind == "reverse":
            text.append(tok, style="#f2cc60")
        elif kind == "keyword":
            if tok in ("query", "var", "as", "AND", "OR", "NOT"):
                text.append(tok, style="bold #ff7b72")
            else:
                text.append(tok, style="bold #79c0ff")
        elif kind == "ident":
            text.append(tok, style="bold #f2cc60")
        elif kind == "number":
            text.append(tok, style="#b5cea8")
        else:
            text.append(tok, style="#c9d1d9")
        pos = m.end()
    if pos < len(code):
        text.append(code[pos:], style="#c9d1d9")
    return text


def _clean_req_title(qspec: QuerySpec) -> str:
    """Strip engine prefix ('Mongo Req N: ') from a QuerySpec title."""
    if ":" in qspec.title:
        return qspec.title.split(":", 1)[1].strip()
    return qspec.title


def _format_scalar_preview(val: Any, key_name: Optional[str] = None) -> str:
    """Format a scalar value in Chrome DevTools console style (same as Admin Inspector)."""
    if val is None:
        return "[dim #8b949e]null[/]"
    if isinstance(val, bool):
        return f"[bold #ff7b72]{'true' if val else 'false'}[/]"
    if isinstance(val, (int, float)):
        return f"[#b5cea8]{val}[/]"
    s = str(val)
    if key_name == "scan_type":
        if s in ("IXSCAN", "TEXT_INDEX", "PARTITION_KEY_LOOKUP") or s.startswith(
            "UID_INDEX_LOOKUP"
        ):
            return f'[bold #3fb950]"{rich_escape(s)}"[/]'
        if s in ("COLLSCAN", "TABLE_SCAN"):
            return f'[bold #f85149]"{rich_escape(s)}"[/]'
        return f'[bold #f0883e]"{rich_escape(s)}"[/]'
    return f'[#a5d6ff]"{rich_escape(s)}"[/]'


def _dict_inline_preview(d: Dict[str, Any], max_keys: int = 3) -> str:
    """Build a compact DevTools-style object summary: { k1: v1, k2: v2, … }."""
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


def _populate_rich_json_tree(
    parent: Tree,
    value: Any,
    key_name: Optional[str] = None,
) -> None:
    """Recursively populate a Rich Tree with DevTools-style JSON nodes."""
    value = _maybe_parse_json_container(value)
    key_prefix = (
        f"[bold #79c0ff]{rich_escape(str(key_name))}[/][dim]:[/] "
        if key_name is not None
        else ""
    )

    if isinstance(value, dict):
        filtered_items = [(k, v) for k, v in value.items() if str(k) != "_reason"]
        if not filtered_items:
            parent.add(f"{key_prefix}[dim]{{}}[/]")
            return
        label = (
            f"[bold #79c0ff]{rich_escape(str(key_name))}[/]"
            if key_name is not None
            else "[dim]Object[/]"
        )
        branch = parent.add(label)
        for k, v in filtered_items:
            _populate_rich_json_tree(branch, v, key_name=str(k))
        return

    if isinstance(value, (list, tuple)):
        if not value:
            parent.add(f"{key_prefix}[dim][][/]")
            return
        branch = parent.add(f"{key_prefix}[#d2a8ff]Array({len(value)})[/]")
        for idx, item in enumerate(value):
            _populate_rich_json_tree(branch, item, key_name=str(idx))
        return

    parent.add(f"{key_prefix}{_format_scalar_preview(value, key_name=key_name)}")


def build_query_json_tree(
    result: QueryResult,
    explanation: Optional[Dict[str, Any]],
    *,
    max_rows: Optional[int] = None,
) -> Tree:
    """
    Construct the 2-object JSON Tree (`results` + `explanation`) matching
    Admin Requirements Inspector (`tui/features/admin/inspector/tab.py`).
    """
    rows = result.rows if max_rows is None else result.rows[:max_rows]
    payload: Dict[str, Any] = {
        "results": rows,
    }
    if explanation is not None:
        payload["explanation"] = explanation

    root = Tree("[bold #e6edf3]Response[/]")
    for k, v in payload.items():
        _populate_rich_json_tree(root, v, key_name=k)
    return root


def build_single_doc_json_tree(
    doc: Any,
    doc_index: int,
    total_docs: int,
) -> Tree:
    """
    Construct a focused JSON Tree showing the fields of `doc` directly under
    `Document {doc_index + 1} / {total_docs}`.
    """
    root = Tree(f"[bold #e6edf3]Document {doc_index + 1} / {total_docs}[/]")
    parsed = _maybe_parse_json_container(doc)
    if isinstance(parsed, dict):
        for k, v in parsed.items():
            if str(k) == "_reason":
                continue
            _populate_rich_json_tree(root, v, key_name=str(k))
    else:
        _populate_rich_json_tree(root, parsed)
    return root


def build_explanation_json_tree(explanation: Optional[Dict[str, Any]]) -> Tree:
    """Construct a full JSON Tree for the `explanation` object."""
    exp_obj = explanation or {"ok": False, "error": "No explanation available"}
    root = Tree("[bold #3fb950]explanation[/]")
    for k, v in exp_obj.items():
        _populate_rich_json_tree(root, v, key_name=str(k))
    return root


class _InputCancelled(Exception):
    """Raised when the user presses Esc to cancel a query parameter prompt."""


def _copy_to_clipboard(text: str) -> bool:
    """Copy `text` to the system clipboard. Returns True on success."""
    if not text:
        return False
    commands: List[List[str]]
    if sys.platform == "darwin":
        commands = [["pbcopy"]]
    elif sys.platform.startswith("win"):
        commands = [["clip"]]
    else:
        commands = [["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    for cmd in commands:
        try:
            subprocess.run(cmd, input=text.encode("utf-8"), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            continue
    return False


def _read_shortcut_key() -> str:
    """
    Read a single keypress shortcut in raw TTY mode (Tab, Shift+Tab, Ctrl+E, Ctrl+A,
    Ctrl+Q, Ctrl+R, arrows, Esc, g, j, q, 0). Uses unbuffered `os.read` so multi-byte
    escape sequences like Shift+Tab (`\\x1b[Z`) are never swallowed by Python's buffer.
    Falls back to line input when non-TTY.
    """
    if termios is None or tty is None or not sys.stdin.isatty():
        raw = input("\nShortcut (tab/shift+tab/ctrl+e/ctrl+a/ctrl+q/ctrl+r/ctrl+j/ctrl+g/q): ").strip().lower()
        mapping = {
            "tab": "TAB",
            "shift+tab": "SHIFT_TAB",
            "up": "UP",
            "down": "DOWN",
            "pgup": "PGUP",
            "pgdn": "PGDN",
            "ctrl+e": "CTRL_E",
            "ctrl+a": "CTRL_A",
            "ctrl+q": "CTRL_Q",
            "ctrl+r": "CTRL_R",
            "ctrl+j": "CTRL_J",
            "ctrl+g": "CTRL_G",
            "c": "c",
            "copy": "c",
            "esc": "ESC",
            "0": "ESC",
            "q": "ESC",
        }
        return mapping.get(raw, raw)

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        raw_b = os.read(fd, 1)
        if not raw_b:
            raise EOFError
        ch = raw_b.decode("utf-8", errors="ignore")
        if ch == "\x03":
            raise KeyboardInterrupt
        if ch == "\t":
            return "TAB"
        if ch == "\x05":
            return "CTRL_E"
        if ch == "\x01":
            return "CTRL_A"
        if ch == "\x11":
            return "CTRL_Q"
        if ch == "\x12":
            return "CTRL_R"
        if ch == "\x0a":
            return "CTRL_J"
        if ch == "\x07":
            return "CTRL_G"
        if ch == "\x1b":
            seq_bytes = b""
            while select.select([fd], [], [], 0.05)[0]:
                part = os.read(fd, 1)
                if not part:
                    break
                seq_bytes += part
                if len(seq_bytes) >= 8:
                    break
            seq = seq_bytes.decode("utf-8", errors="ignore")
            if seq in ("[Z", "OZ", "[1;2Z"):
                return "SHIFT_TAB"
            if seq in ("[C", "OC"):
                return "TAB"
            if seq in ("[D", "OD"):
                return "SHIFT_TAB"
            if seq in ("[A", "OA"):
                return "UP"
            if seq in ("[B", "OB"):
                return "DOWN"
            if seq == "[5~":
                return "PGUP"
            if seq == "[6~":
                return "PGDN"
            return "ESC"
        if ch in ("0", "q", "Q"):
            return "ESC"
        return ch.lower()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


# =============================================================================
# INTERACTIVE NUMBERED-MENU REPL
# =============================================================================


class MovieVaultCLI:
    """Numbered-menu `while`-loop REPL for MovieVault queries and user actions."""

    def __init__(self, console: Optional[Console] = None) -> None:
        self.console = console or Console()
        self.auth = AuthService()
        self.actions = ActionService()

    # ------------------------------------------------------------------
    # Input helpers
    # ------------------------------------------------------------------

    def _ask(self, prompt: str, default: str = "", *, allow_cancel: bool = False) -> str:
        clean_p = prompt.lstrip("\n ")
        suffix = f" [Default: {default}]" if default else ""
        if not allow_cancel or termios is None or tty is None or not sys.stdin.isatty():
            raw = input(f"\n    {clean_p}{suffix}: ").strip()
            return raw if raw else default

        prompt_prefix = f"    {clean_p}{suffix}: "
        self.console.print()
        buf = ""

        def _redraw() -> None:
            sys.stdout.write(f"\r\x1b[K{prompt_prefix}{buf}")
            sys.stdout.flush()

        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            _redraw()
            while True:
                raw_b = os.read(fd, 1)
                if not raw_b:
                    raise EOFError
                ch = raw_b.decode("utf-8", errors="ignore")

                if ch == "\x03":
                    sys.stdout.write("\r\x1b[K\r\n")
                    sys.stdout.flush()
                    raise KeyboardInterrupt

                if ch in ("\r", "\n"):
                    chosen = buf.strip() or default
                    sys.stdout.write(f"\r\x1b[K{prompt_prefix}{chosen}\r\n")
                    sys.stdout.flush()
                    return chosen

                if ch in ("\x7f", "\x08"):
                    if buf:
                        buf = buf[:-1]
                        _redraw()
                    continue

                if ch == "\x1b":
                    seq_bytes = b""
                    while select.select([fd], [], [], 0.03)[0]:
                        part = os.read(fd, 1)
                        if not part:
                            break
                        seq_bytes += part
                        if len(seq_bytes) >= 8:
                            break
                    if not seq_bytes:
                        sys.stdout.write("\r\x1b[K\r\n")
                        sys.stdout.flush()
                        raise _InputCancelled
                    continue

                if ch.isprintable():
                    buf += ch
                    _redraw()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

    def _ask_with_debounce(
        self,
        prompt: str,
        kind: str,
        default: str = "",
        debounce_seconds: float = _DEBOUNCE_SECONDS,
        local_values: Optional[List[str]] = None,
        required: bool = False,
        allow_cancel: bool = False,
    ) -> str:
        """
        Interactive input with 400ms debounced database autocomplete shown below the input.
        When `local_values` is provided, filters only within that sorted list and allows
        Up/Down cycling through `local_values` even before typing.
        When `required=True`, empty submission is rejected until a value is entered.
        Falls back to standard `_ask` when stdin is not a TTY.
        """
        if termios is None or tty is None or not sys.stdin.isatty():
            while True:
                val = self._ask(prompt, default=default)
                if val or not required:
                    return val
                self.console.print(Padding("[bold #f85149]This field is required.[/]", (0, 4)))

        active_user = self.auth.current_session.username if self.auth.current_session else ""
        clean_p = prompt.lstrip()
        suffix = f" [Default: {default}]" if default else ""
        prompt_prefix = f"    {clean_p}{suffix}: "
        self.console.print()
        buf = ""
        suggestions: List[Tuple[str, str]] = []
        selected_idx = -1
        pending_search = False
        last_typed_at = 0.0
        error_hint = ""

        def _redraw() -> None:
            sys.stdout.write(f"\r\x1b[J{prompt_prefix}{buf}")
            extra_lines = 0
            if error_hint:
                sys.stdout.write(f"\r\n      \x1b[1;31m{error_hint}\x1b[0m")
                extra_lines += 1
            if suggestions:
                for i, (_val, lbl) in enumerate(suggestions):
                    short_lbl = lbl if len(lbl) <= 72 else lbl[:69] + "..."
                    if i == selected_idx:
                        sys.stdout.write(f"\r\n      \x1b[1;36m▸ {short_lbl}\x1b[0m")
                    else:
                        sys.stdout.write(f"\r\n        \x1b[2m{short_lbl}\x1b[0m")
                extra_lines += len(suggestions)
            if extra_lines > 0:
                col = len(prompt_prefix) + len(buf)
                sys.stdout.write(f"\x1b[{extra_lines}A\r")
                if col > 0:
                    sys.stdout.write(f"\x1b[{col}C")
            sys.stdout.flush()

        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            _redraw()
            while True:
                if pending_search:
                    elapsed = time.monotonic() - last_typed_at
                    timeout = max(0.0, debounce_seconds - elapsed)
                else:
                    timeout = None

                ready, _, _ = select.select([fd], [], [], timeout)
                if not ready:
                    # 400ms debounce timer fired -> compute suggestions
                    pending_search = False
                    q = buf.strip()
                    if q:
                        if local_values is not None:
                            ql = q.lower()
                            suggestions = [
                                (v, v) for v in local_values if ql in v.lower()
                            ][:6]
                        else:
                            suggestions = _fetch_cli_suggestions(kind, q, active_username=active_user)
                    else:
                        suggestions = []
                    selected_idx = -1
                    _redraw()
                    continue

                raw_b = os.read(fd, 1)
                if not raw_b:
                    raise EOFError
                ch = raw_b.decode("utf-8", errors="ignore")

                if ch == "\x03":
                    sys.stdout.write("\r\x1b[J\r\n")
                    sys.stdout.flush()
                    raise KeyboardInterrupt

                if ch in ("\r", "\n"):
                    chosen = (
                        suggestions[selected_idx][0]
                        if 0 <= selected_idx < len(suggestions)
                        else (buf.strip() or default)
                    )
                    if required and not chosen:
                        error_hint = "This field is required."
                        _redraw()
                        continue
                    sys.stdout.write(f"\r\x1b[J{prompt_prefix}{chosen}\r\n")
                    sys.stdout.flush()
                    return chosen

                if ch == "\t":
                    if suggestions:
                        selected_idx = (selected_idx + 1) % len(suggestions)
                        _redraw()
                    continue

                if ch in ("\x7f", "\x08"):
                    if buf:
                        buf = buf[:-1]
                        selected_idx = -1
                        error_hint = ""
                        if not buf.strip():
                            suggestions = []
                            pending_search = False
                        else:
                            pending_search = True
                            last_typed_at = time.monotonic()
                        _redraw()
                    continue

                if ch == "\x1b":
                    seq_bytes = b""
                    while select.select([fd], [], [], 0.03)[0]:
                        part = os.read(fd, 1)
                        if not part:
                            break
                        seq_bytes += part
                        if len(seq_bytes) >= 8:
                            break
                    seq = seq_bytes.decode("utf-8", errors="ignore")
                    if seq in ("[B", "OB"):
                        error_hint = ""
                        if suggestions:
                            selected_idx = (selected_idx + 1) % len(suggestions)
                            _redraw()
                        elif local_values:
                            lower_vals = [v.lower() for v in local_values]
                            cur = buf.strip().lower()
                            if cur in lower_vals:
                                nxt = (lower_vals.index(cur) + 1) % len(local_values)
                            else:
                                nxt = 0
                            buf = local_values[nxt]
                            pending_search = False
                            _redraw()
                    elif seq in ("[A", "OA", "[Z", "OZ", "[1;2Z"):
                        error_hint = ""
                        if suggestions:
                            selected_idx = (selected_idx - 1) % len(suggestions)
                            _redraw()
                        elif local_values:
                            lower_vals = [v.lower() for v in local_values]
                            cur = buf.strip().lower()
                            if cur in lower_vals:
                                nxt = (lower_vals.index(cur) - 1) % len(local_values)
                            else:
                                nxt = len(local_values) - 1
                            buf = local_values[nxt]
                            pending_search = False
                            _redraw()
                    elif not seq:
                        if allow_cancel:
                            sys.stdout.write("\r\x1b[J\r\n")
                            sys.stdout.flush()
                            raise _InputCancelled
                        suggestions = []
                        selected_idx = -1
                        pending_search = False
                        error_hint = ""
                        _redraw()
                    continue

                if ch.isprintable():
                    buf += ch
                    selected_idx = -1
                    error_hint = ""
                    pending_search = True
                    last_typed_at = time.monotonic()
                    _redraw()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

    def _ask_with_cycle(
        self,
        prompt: str,
        values: List[str],
        default: str = "",
        allow_cancel: bool = False,
    ) -> str:
        """
        Interactive input supporting Up/Down to cycle alphabetically through `values`,
        manual typing, and Tab prefix autocomplete (e.g. 'act' + Tab -> 'Action').
        """
        if termios is None or tty is None or not sys.stdin.isatty() or not values:
            return self._ask(prompt, default=default, allow_cancel=allow_cancel)

        clean_p = prompt.lstrip()
        suffix = f" [Default: {default}]" if default else ""
        prompt_prefix = f"    {clean_p}{suffix}: "
        self.console.print()
        buf = ""
        tab_prefix = ""
        tab_matches: List[str] = []
        tab_idx = -1

        def _redraw() -> None:
            sys.stdout.write(f"\r\x1b[K{prompt_prefix}{buf}")
            sys.stdout.flush()

        def _reset_tab() -> None:
            nonlocal tab_prefix, tab_matches, tab_idx
            tab_prefix = ""
            tab_matches = []
            tab_idx = -1

        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            _redraw()
            while True:
                raw_b = os.read(fd, 1)
                if not raw_b:
                    raise EOFError
                ch = raw_b.decode("utf-8", errors="ignore")

                if ch == "\x03":
                    sys.stdout.write("\r\x1b[K\r\n")
                    sys.stdout.flush()
                    raise KeyboardInterrupt

                if ch in ("\r", "\n"):
                    chosen = buf.strip() or default
                    sys.stdout.write(f"\r\x1b[K{prompt_prefix}{chosen}\r\n")
                    sys.stdout.flush()
                    return chosen

                if ch == "\t":
                    q = (tab_prefix if tab_matches else buf).strip().lower()
                    if not q:
                        continue
                    if not tab_matches:
                        prefix_hits = [v for v in values if v.lower().startswith(q)]
                        tab_matches = prefix_hits or [v for v in values if q in v.lower()]
                        tab_prefix = q
                        tab_idx = -1
                    if tab_matches:
                        tab_idx = (tab_idx + 1) % len(tab_matches)
                        buf = tab_matches[tab_idx]
                        _redraw()
                    continue

                if ch in ("\x7f", "\x08"):
                    if buf:
                        buf = buf[:-1]
                        _reset_tab()
                        _redraw()
                    continue

                if ch == "\x1b":
                    seq_bytes = b""
                    while select.select([fd], [], [], 0.03)[0]:
                        part = os.read(fd, 1)
                        if not part:
                            break
                        seq_bytes += part
                        if len(seq_bytes) >= 8:
                            break
                    seq = seq_bytes.decode("utf-8", errors="ignore")
                    if seq in ("[B", "OB", "[A", "OA"):
                        _reset_tab()
                        lower_vals = [v.lower() for v in values]
                        cur = buf.strip().lower()
                        if cur in lower_vals:
                            cur_idx = lower_vals.index(cur)
                            nxt = (cur_idx + 1) % len(values) if seq in ("[B", "OB") else (cur_idx - 1) % len(values)
                        else:
                            nxt = 0 if seq in ("[B", "OB") else len(values) - 1
                        buf = values[nxt]
                        _redraw()
                    elif not seq and allow_cancel:
                        sys.stdout.write("\r\x1b[K\r\n")
                        sys.stdout.flush()
                        raise _InputCancelled
                    continue

                if ch.isprintable():
                    buf += ch
                    _reset_tab()
                    _redraw()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

    def _ask_numeric_step(
        self,
        prompt: str,
        *,
        step: float,
        min_val: float,
        max_val: float,
        is_int: bool = True,
        default: str = "",
        start_val: Optional[float] = None,
        allow_cancel: bool = False,
    ) -> str:
        """
        Interactive numeric input supporting manual typing and Up/Down arrows
        to increment/decrement by `step` (no Tab autocomplete).
        """
        if termios is None or tty is None or not sys.stdin.isatty():
            return self._ask(prompt, default=default, allow_cancel=allow_cancel)

        clean_p = prompt.lstrip()
        suffix = f" [Default: {default}]" if default else ""
        prompt_prefix = f"    {clean_p}{suffix}: "
        self.console.print()
        buf = ""

        def _fmt(v: float) -> str:
            return str(int(round(v))) if is_int else f"{v:.1f}"

        def _redraw() -> None:
            sys.stdout.write(f"\r\x1b[K{prompt_prefix}{buf}")
            sys.stdout.flush()

        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            _redraw()
            while True:
                raw_b = os.read(fd, 1)
                if not raw_b:
                    raise EOFError
                ch = raw_b.decode("utf-8", errors="ignore")

                if ch == "\x03":
                    sys.stdout.write("\r\x1b[K\r\n")
                    sys.stdout.flush()
                    raise KeyboardInterrupt

                if ch in ("\r", "\n"):
                    chosen = buf.strip() or default
                    sys.stdout.write(f"\r\x1b[K{prompt_prefix}{chosen}\r\n")
                    sys.stdout.flush()
                    return chosen

                if ch in ("\x7f", "\x08"):
                    if buf:
                        buf = buf[:-1]
                        _redraw()
                    continue

                if ch == "\x1b":
                    seq_bytes = b""
                    while select.select([fd], [], [], 0.03)[0]:
                        part = os.read(fd, 1)
                        if not part:
                            break
                        seq_bytes += part
                        if len(seq_bytes) >= 8:
                            break
                    seq = seq_bytes.decode("utf-8", errors="ignore")
                    if seq in ("[A", "OA", "[B", "OB"):
                        delta = step if seq in ("[A", "OA") else -step
                        raw_cur = buf.strip() or default.strip()
                        try:
                            base = float(raw_cur)
                            nxt = base + delta
                        except ValueError:
                            nxt = start_val if start_val is not None else min_val
                        nxt = max(min_val, min(max_val, nxt))
                        buf = _fmt(nxt)
                        _redraw()
                    elif not seq and allow_cancel:
                        sys.stdout.write("\r\x1b[K\r\n")
                        sys.stdout.flush()
                        raise _InputCancelled
                    continue

                if ch.isdigit() or (not is_int and ch == "." and "." not in buf):
                    buf += ch
                    _redraw()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

    def _ask_choice(self, max_option: int, prompt: str = "Select an option") -> int:
        while True:
            raw = input(f"\n    {prompt} (0-{max_option}): ").strip()
            if raw.isdigit():
                val = int(raw)
                if 0 <= val <= max_option:
                    return val
            self.console.print(
                Padding(
                    f"[bold #f85149]Invalid option.[/] Enter a number between 0 and {max_option}.",
                    (0, 4),
                )
            )

    def _ask_bool(self, prompt: str, default: bool = False) -> bool:
        hint = "Y/n" if default else "y/N"
        raw = input(f"    {prompt} [{hint}]: ").strip().lower()
        if not raw:
            return default
        return raw in ("y", "yes", "s", "si", "sí", "1", "true")

    def _session_banner(self) -> str:
        sess = self.auth.current_session
        if sess is not None:
            return f"[bold #3fb950]@{rich_escape(sess.username)}[/] [dim]({sess.role})[/]"
        return "[bold #f0883e]Not signed in[/]"

    def _require_session(self) -> Optional[UserSession]:
        if self.auth.current_session is not None:
            return self.auth.current_session
        self.console.print(
            Align.center(
                "\n[bold #f0883e]This action requires an active user session.[/] Please sign in first."
            )
        )
        self._flow_login()
        return self.auth.current_session

    def _clear_screen(self) -> None:
        self.console.clear()

    def _print_section_header(
        self,
        title: str,
        *,
        subtitle: str = "",
        color: str = "#58a6ff",
        font: str = "smslant",
        clear: bool = True,
    ) -> None:
        if clear:
            self._clear_screen()
        figlet_text = render_figlet_markup(title, font=font, color=color, subtitle="")
        self.console.print(Padding(Align.center(figlet_text), (0, 4)))
        if subtitle:
            self.console.print(Padding(Align.center(f"\n[dim]{rich_escape(subtitle)}[/]"), (0, 4)))
        self.console.print()

    def _print_menu_box(
        self,
        title: str,
        options: List[str],
        *,
        border_style: str = "#30363d",
        subtitle: str = "",
    ) -> None:
        panel = Panel.fit(
            "\n".join(options),
            title=f"[bold #e6edf3]{rich_escape(title)}[/]",
            subtitle=subtitle or None,
            border_style=border_style,
            padding=(1, 3),
        )
        self.console.print()
        self.console.print(Padding(Align.center(panel), (0, 4)))

    def _try_restore_session(self) -> None:
        """Automatically restore the persisted user session from SettingsService if available."""
        if self.auth.current_session is not None:
            return
        try:
            saved_user = str(SettingsService().get("last_username", "") or "").strip()
            if saved_user:
                self.auth.quick_switch_user(saved_user)
        except Exception:
            pass

    def _ensure_initial_login(self) -> bool:
        """Require user authentication at startup before entering the Main Menu."""
        while self.auth.current_session is None:
            self._print_section_header(
                "MovieVault",
                subtitle="Sign in to run queries and actions for your account",
                color="#58a6ff",
                font="slant",
            )
            self._show_db_status()
            self._print_menu_box(
                "Sign In",
                [
                    "[bold #3fb950]1.[/] Login",
                    "[bold #58a6ff]2.[/] Register new account",
                    "[dim]0.[/] Exit",
                ],
                border_style="#58a6ff",
            )

            choice = self._ask_choice(2)
            if choice == 0:
                return False
            if choice == 1:
                self._clear_screen()
                self._flow_login()
            elif choice == 2:
                self._clear_screen()
                self._flow_register()
        return True

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    def run(self) -> None:
        self._try_restore_session()
        if not self._ensure_initial_login():
            self.console.print(Align.center("\n[dim]Goodbye![/]"))
            return

        while True:
            if self.auth.current_session is None:
                if not self._ensure_initial_login():
                    self.console.print(Align.center("\n[dim]Goodbye![/]"))
                    return

            self._print_section_header(
                "MovieVault",
                subtitle="Interactive CLI — Feature Queries & User Actions",
                color="#58a6ff",
                font="slant",
            )
            self._show_db_status()
            self._print_menu_box(
                "Main Menu",
                [
                    "[bold #58a6ff]1.[/] Movies (Search, Cast Impact & Movie Activity Logs)",
                    "[bold #f0883e]2.[/] Reviews (Search Reviews, My Reviews & Liked Reviews)",
                    "[bold #3fb950]3.[/] Activity & Stats (Watch History, Lists, Follows & Wrapped)",
                    "[bold #d2a8ff]4.[/] Recommendations & Social Discovery",
                    "[bold #79c0ff]5.[/] User Actions (Watch, Like, Review, Lists, Follow)",
                    "[bold #e6edf3]6.[/] Session & Database Status",
                    "[dim]0.[/] Exit",
                ],
                border_style="#58a6ff",
                subtitle=f"Session: {self._session_banner()}",
            )

            choice = self._ask_choice(6)
            if choice == 0:
                self.console.print(Align.center("\n[dim]Goodbye![/]"))
                return
            if choice == 1:
                self._menu_feature_queries("movies")
            elif choice == 2:
                self._menu_feature_queries("reviews")
            elif choice == 3:
                self._menu_feature_queries("activity")
            elif choice == 4:
                self._menu_feature_queries("recommendations")
            elif choice == 5:
                self._menu_user_actions()
            elif choice == 6:
                self._menu_session()

    # ------------------------------------------------------------------
    # Feature Queries Submenu
    # ------------------------------------------------------------------

    def _menu_feature_queries(self, section_key: str) -> None:
        section = FEATURE_SECTIONS[section_key]
        items = section["queries"]
        while True:
            self._print_section_header(
                section["title"],
                subtitle=section["subtitle"],
                color=section["color"],
            )
            menu_lines: List[str] = []
            for idx, (label, qid) in enumerate(items, start=1):
                spec = get_query_by_id(qid)
                db_badge = f" [dim]({spec.database})[/]" if spec else ""
                menu_lines.append(
                    f"[bold #79c0ff]{idx}.[/] {rich_escape(label)}{db_badge}"
                )
            menu_lines.append("[dim]0.[/] Back")
            self._print_menu_box(
                section["title"],
                menu_lines,
                border_style=section["color"],
                subtitle=f"Session: {self._session_banner()}",
            )

            choice = self._ask_choice(len(items))
            if choice == 0:
                return
            _, qid = items[choice - 1]
            spec = get_query_by_id(qid)
            if spec is not None:
                self._run_query_spec(spec)

    def _collect_params_for_spec(self, spec: QuerySpec) -> Dict[str, str]:
        self._clear_screen()
        params: Dict[str, str] = {}
        active_user = self.auth.current_session.username if self.auth.current_session else ""

        self.console.print(
            Padding(
                Align.center(
                    Panel.fit(
                        f"[bold #e6edf3]{rich_escape(spec.title)}[/]\n"
                        f"[dim]{rich_escape(spec.description)}[/]",
                        border_style="#30363d",
                    )
                ),
                (0, 4),
            )
        )
        visible_params = [
            p for p in spec.params
            if not (p.name == "username" and spec.requires_active_user and active_user)
            and not (spec.id == "cassandra_req_1" and p.name == "genre")
            and not (spec.id == "cassandra_req_3" and p.name in ("min_rating", "max_rating"))
        ]
        if spec.requires_active_user and active_user:
            params["username"] = active_user
            self.console.print(
                Padding(
                    f"\n[dim]Active user:[/] [bold #3fb950]@{rich_escape(active_user)}[/]",
                    (0, 4),
                )
            )
        if visible_params:
            self.console.print(
                Padding(
                    "[dim]Enter parameters (press Enter for default, Esc to cancel).[/]\n"
                    "[dim]In some inputs you can navigate into the options with ↑/↓ arrows or type it manually.[/]",
                    (0, 4),
                )
            )

        for p in visible_params:
            if p.options:
                self.console.print(Padding(f"\n[bold #79c0ff]{rich_escape(p.label)}:[/]", (0, 4)))
                default_idx = 1
                for i, (opt_label, opt_val) in enumerate(p.options, start=1):
                    marker = " [dim](default)[/]" if opt_val == p.default else ""
                    if opt_val == p.default:
                        default_idx = i
                    self.console.print(Padding(f"  {i}. {rich_escape(opt_label)}{marker}", (0, 4)))
                raw = self._ask(
                    f"Select {p.label} (1-{len(p.options)})",
                    default=str(default_idx),
                    allow_cancel=True,
                )
                if raw.isdigit() and 1 <= int(raw) <= len(p.options):
                    params[p.name] = p.options[int(raw) - 1][1]
                else:
                    params[p.name] = p.options[default_idx - 1][1]
                continue

            default_val = p.default
            if p.name == "username" and not default_val and active_user:
                default_val = active_user

            if spec.id == "dgraph_req_1" and p.name == "favorite_movie_title":
                reviewed_movies = _fetch_user_reviewed_movies(active_user)
                params[p.name] = self._ask_with_debounce(
                    "Movie reviewed title",
                    kind="movie",
                    default="",
                    local_values=reviewed_movies,
                    required=True,
                    allow_cancel=True,
                )
                continue

            if spec.id == "dgraph_req_3" and p.name == "list_name":
                user_lists = _fetch_user_lists(active_user)
                params[p.name] = self._ask_with_debounce(
                    f"  {p.label}",
                    kind="list",
                    default=default_val,
                    local_values=user_lists,
                    allow_cancel=True,
                )
                continue

            if spec.id == "dgraph_req_3" and p.name == "selected_movie_title":
                list_movies = _fetch_movies_in_user_list(active_user, params.get("list_name", ""))
                params[p.name] = self._ask_with_debounce(
                    f"  {p.label}",
                    kind="movie",
                    default=default_val,
                    local_values=list_movies,
                    allow_cancel=True,
                )
                continue

            debounce_kind = _CLI_DEBOUNCE_FIELDS.get(p.name)
            cycle_kind = _CLI_CYCLE_FIELDS.get(p.name)
            step_cfg = _CLI_STEP_FIELDS.get(p.name)
            if debounce_kind:
                params[p.name] = self._ask_with_debounce(
                    p.label,
                    kind=debounce_kind,
                    default=default_val,
                    allow_cancel=True,
                )
            elif cycle_kind:
                params[p.name] = self._ask_with_cycle(
                    p.label,
                    values=_fetch_distinct_values(cycle_kind),
                    default=default_val,
                    allow_cancel=True,
                )
            elif step_cfg:
                params[p.name] = self._ask_numeric_step(
                    p.label,
                    step=step_cfg["step"],
                    min_val=step_cfg["min_val"],
                    max_val=step_cfg["max_val"],
                    is_int=step_cfg["is_int"],
                    default=default_val,
                    start_val=step_cfg.get("start_val"),
                    allow_cancel=True,
                )
            else:
                params[p.name] = self._ask(p.label, default=default_val, allow_cancel=True)

        return params

    def _run_query_spec(self, spec: QuerySpec) -> None:
        while True:
            try:
                params = self._collect_params_for_spec(spec)
            except _InputCancelled:
                return
            self.console.print(Align.center("\n[dim]Executing query and gathering execution plan...[/]"))
            result = execute_query(spec.id, params)
            exp = explain_query(spec.id, params)
            exact_snippets = build_exact_query_snippets(spec.id, params)
            extra_ctx: Optional[Dict[str, Any]] = None
            if spec.id == "dgraph_req_1":
                active_u = params.get("username") or (
                    self.auth.current_session.username if self.auth.current_session else ""
                )
                extra_ctx = _fetch_dgraph_req1_context(
                    active_u,
                    params.get("favorite_movie_title", ""),
                )

            view_mode = "doc"  # "doc" | "explain" | "all" | "raw_query" | "raw_json"
            doc_idx = 0
            scroll_offset = 0
            status_message = ""
            has_pagination = any(p.name == "page" for p in spec.params)
            exhausted_pages = False
            try:
                current_page = max(1, int((params.get("page") or "1").strip()))
            except ValueError:
                current_page = 1

            while True:
                rows = result.rows
                total_rows = len(rows)
                if total_rows > 0:
                    doc_idx = max(0, min(doc_idx, total_rows - 1))
                else:
                    doc_idx = 0

                max_scroll = self._render_query_view(
                    result,
                    exp,
                    exact_snippets=exact_snippets,
                    extra_ctx=extra_ctx,
                    doc_idx=doc_idx,
                    view_mode=view_mode,
                    scroll_offset=scroll_offset,
                    current_page=current_page if has_pagination else None,
                    status_message=status_message,
                )
                scroll_offset = max(0, min(scroll_offset, max_scroll))

                key = _read_shortcut_key()
                status_message = ""
                if key == "ESC":
                    return
                if key == "CTRL_R":
                    break
                if key == "UP":
                    scroll_offset = max(0, scroll_offset - 1)
                elif key == "DOWN":
                    scroll_offset = min(max_scroll, scroll_offset + 1)
                elif key == "PGUP":
                    scroll_offset = max(0, scroll_offset - 10)
                elif key == "PGDN":
                    scroll_offset = min(max_scroll, scroll_offset + 10)
                elif key == "TAB":
                    if total_rows > 0:
                        if doc_idx == total_rows - 1 and has_pagination and not exhausted_pages:
                            next_page = current_page + 1
                            next_params = dict(params)
                            next_params["page"] = str(next_page)
                            next_res = execute_query(spec.id, next_params)
                            if next_res.rows:
                                prev_len = len(result.rows)
                                combined_rows = list(result.rows) + list(next_res.rows)
                                current_page = next_page
                                params = next_params
                                result = dataclass_replace(
                                    next_res,
                                    rows=combined_rows,
                                    total_count=max(
                                        result.total_count or 0,
                                        next_res.total_count or 0,
                                        len(combined_rows),
                                    ),
                                )
                                exp = explain_query(spec.id, params)
                                exact_snippets = build_exact_query_snippets(spec.id, params)
                                doc_idx = prev_len
                            else:
                                exhausted_pages = True
                                doc_idx = 0
                        else:
                            doc_idx = (doc_idx + 1) % total_rows
                    view_mode = "doc"
                    scroll_offset = 0
                elif key == "SHIFT_TAB":
                    if total_rows > 0:
                        doc_idx = (doc_idx - 1) % total_rows
                    view_mode = "doc"
                    scroll_offset = 0
                elif key == "CTRL_E":
                    view_mode = "doc" if view_mode == "explain" else "explain"
                    scroll_offset = 0
                elif key == "CTRL_A":
                    view_mode = "doc" if view_mode == "all" else "all"
                    scroll_offset = 0
                elif key == "CTRL_Q":
                    view_mode = "doc" if view_mode == "raw_query" else "raw_query"
                    scroll_offset = 0
                elif key == "CTRL_J":
                    view_mode = "doc" if view_mode == "raw_json" else "raw_json"
                    scroll_offset = 0
                elif key == "c" and view_mode == "raw_query":
                    formats = (exact_snippets or {}).get("formats") or {}
                    native_pair = formats.get("native")
                    if isinstance(native_pair, tuple) and len(native_pair) == 2:
                        q_code = native_pair[1]
                    else:
                        q_code = result.raw_query or ""
                    if _copy_to_clipboard(q_code):
                        status_message = "[bold #3fb950]✓ Raw query copied to clipboard![/]"
                    else:
                        status_message = "[bold #f0883e]Could not copy to clipboard (no clipboard utility found).[/]"
                elif key == "CTRL_G" and total_rows > 0:
                    try:
                        raw_num = self._ask(
                            f"\nJump to document (1-{total_rows})",
                            default=str(doc_idx + 1),
                            allow_cancel=True,
                        )
                    except _InputCancelled:
                        raw_num = ""
                    if raw_num.isdigit():
                        target = int(raw_num) - 1
                        if 0 <= target < total_rows:
                            doc_idx = target
                            view_mode = "doc"
                            scroll_offset = 0

    def _render_query_view(
        self,
        result: QueryResult,
        exp: Optional[Dict[str, Any]],
        *,
        exact_snippets: Optional[Dict[str, Any]] = None,
        extra_ctx: Optional[Dict[str, Any]] = None,
        doc_idx: int,
        view_mode: str,
        scroll_offset: int = 0,
        current_page: Optional[int] = None,
        status_message: str = "",
    ) -> int:
        self._clear_screen()
        rows = result.rows
        total_all = len(rows)
        rows_label = (
            f"{total_all}/{result.total_count}"
            if result.total_count and result.total_count > total_all
            else str(total_all)
        )
        page_badge = f"  •  [dim]Page:[/] [bold #79c0ff]{current_page}[/]" if current_page is not None else ""

        header_renderable = Padding(
            Align.center(
                Panel.fit(
                    f"[bold #58a6ff]{rich_escape(result.database)}[/]  •  "
                    f"[bold]{rich_escape(result.title)}[/]\n"
                    f"[dim]Rows:[/] [bold #3fb950]{rows_label}[/]{page_badge}  •  "
                    f"[dim]Time:[/] [bold #f0883e]{result.execution_ms:.2f} ms[/]  •  "
                    f"[dim]Source:[/] {rich_escape(result.data_source)}",
                    border_style="#30363d",
                )
            ),
            (0, 4),
        )

        body_parts: List[Any] = []
        if view_mode == "explain":
            body_parts.append(Padding(build_explanation_json_tree(exp), (0, 4)))
        elif view_mode == "all":
            body_parts.append(Padding(build_query_json_tree(result, exp, max_rows=None), (0, 4)))
        elif view_mode == "raw_query":
            formats = (exact_snippets or {}).get("formats") or {}
            native_pair = formats.get("native")
            if isinstance(native_pair, tuple) and len(native_pair) == 2:
                q_lang, q_code = native_pair
            else:
                q_lang = result.query_language or "text"
                q_code = result.raw_query or "(no raw query)"
            native_label = str((exact_snippets or {}).get("native_label") or result.database)
            if result.database == "Dgraph" or (q_lang or "").lower() in ("graphql", "dql"):
                query_renderable: Any = _highlight_dql(q_code or "(no raw query)")
            else:
                query_renderable = Syntax(
                    q_code or "(no raw query)",
                    q_lang or "text",
                    theme="monokai",
                    word_wrap=True,
                )
            body_parts.append(
                Padding(
                    Panel(
                        query_renderable,
                        title=f"Raw Query — {native_label}",
                        border_style="#30363d",
                    ),
                    (0, 4),
                )
            )
        elif view_mode == "raw_json":
            target_obj: Any = rows[doc_idx] if rows else {}
            body_parts.append(
                Padding(
                    Panel(
                        Syntax(
                            json.dumps(target_obj, indent=2, ensure_ascii=False, default=str),
                            "json",
                            theme="monokai",
                            word_wrap=True,
                        ),
                        title=f"Raw JSON — Document {doc_idx + 1}/{total_all}" if total_all else "Raw JSON",
                        border_style="#30363d",
                    ),
                    (0, 4),
                )
            )
        else:
            if result.query_id == "dgraph_req_1" and extra_ctx is not None and not extra_ctx.get("db_offline"):
                if not extra_ctx.get("has_review"):
                    m_name = rich_escape(str(extra_ctx.get("movie_title") or ""))
                    body_parts.append(
                        Padding(
                            Align.center(
                                Panel.fit(
                                    f"[bold #f0883e]You haven't rated the movie '{m_name}' yet.[/]",
                                    border_style="#f0883e",
                                    padding=(0, 2),
                                )
                            ),
                            (0, 4),
                        )
                    )
                else:
                    rev_lines = [
                        f"[bold #e6edf3]{rich_escape(str(extra_ctx.get('movie_title') or ''))}[/]  "
                        f"[bold #f0883e]★ {float(extra_ctx.get('rating') or 0.0):.1f}[/]  "
                        f"[bold #3fb950]♥ {int(extra_ctx.get('likes') or 0)} likes[/]"
                        + (f"  [dim]({rich_escape(str(extra_ctx.get('created_at')))})[/]" if extra_ctx.get("created_at") else ""),
                    ]
                    if extra_ctx.get("content"):
                        rev_lines.append(f"[italic]{rich_escape(str(extra_ctx['content']))}[/]")
                    note_lines: List[str] = []
                    if extra_ctx.get("self_liked"):
                        note_lines.append(
                            "[dim]Note:[/] [bold #58a6ff]You have liked your own review[/] "
                            "[dim](excluded from recommendations).[/]"
                        )
                    already = extra_ctx.get("already_friends") or []
                    if already:
                        friends_str = ", ".join(f"@{rich_escape(u)}" for u in already)
                        note_lines.append(
                            f"[dim]Liked by users you already follow (excluded from new recommendations):[/] "
                            f"[bold #3fb950]{friends_str}[/]"
                        )
                    if note_lines:
                        rev_lines.append("")
                        rev_lines.extend(note_lines)
                    body_parts.append(
                        Padding(
                            Panel(
                                "\n".join(rev_lines),
                                title="[bold #79c0ff]Your Review[/]",
                                border_style="#30363d",
                            ),
                            (0, 4),
                        )
                    )
                    body_parts.append(Text(""))

            if not rows:
                if result.query_id == "dgraph_req_1" and extra_ctx and not extra_ctx.get("has_review"):
                    pass
                elif result.query_id == "dgraph_req_1" and extra_ctx and extra_ctx.get("already_friends"):
                    body_parts.append(
                        Align.center(
                            "[dim]No new users to recommend — the users who liked this review are already in your following list.[/]"
                        )
                    )
                else:
                    body_parts.append(
                        Align.center("[bold #f0883e]No documents returned for this query.[/]")
                    )
            else:
                body_parts.append(
                    Padding(
                        build_single_doc_json_tree(
                            rows[doc_idx],
                            doc_idx,
                            total_all,
                        ),
                        (0, 4),
                    )
                )

        shortcuts_grid = Table.grid(padding=(0, 3))
        num_cols = 6 if view_mode == "raw_query" else 5
        for _ in range(num_cols):
            shortcuts_grid.add_column(justify="left")
        row1 = [
            "[bold #58a6ff]Tab[/]        Next Doc",
            "[bold #3fb950]Ctrl+E[/]  Explanation",
            "[bold #f0883e]Ctrl+Q[/]  Raw Query",
            "[bold #79c0ff]Ctrl+G[/]  Jump to #",
            "[bold #79c0ff]↑ / ↓[/]    Scroll",
        ]
        row2 = [
            "[bold #58a6ff]Shift+Tab[/]  Prev Doc",
            "[bold #d2a8ff]Ctrl+A[/]  All Results",
            "[bold #79c0ff]Ctrl+J[/]  Raw JSON",
            "[bold #f0883e]Ctrl+R[/]  Re-run",
            "[bold #f85149]Esc / q[/]  Back",
        ]
        if view_mode == "raw_query":
            row1.append("[bold #3fb950]c[/]  Copy Query")
            row2.append("")
        shortcuts_grid.add_row(*row1)
        shortcuts_grid.add_row(*row2)
        footer_renderable = Align.center(
            Panel.fit(
                shortcuts_grid,
                title="[bold #e6edf3]Shortcuts[/]",
                border_style="#30363d",
                padding=(0, 2),
            )
        )

        # Render fixed header + scrollable viewport body + fixed centered shortcuts footer at bottom
        opts = self.console.options
        header_lines = self.console.render_lines(header_renderable, opts, pad=False)
        footer_lines = self.console.render_lines(footer_renderable, opts, pad=False)
        body_group = Group(*body_parts) if body_parts else Text("")
        body_lines = self.console.render_lines(body_group, opts, pad=False)

        term_h = max(16, self.console.size.height or 30)
        # Reserve space for: header_lines + 1 blank line + 1 status/scroll line + footer_lines
        available_h = max(3, term_h - len(header_lines) - len(footer_lines) - 2)
        total_body_lines = len(body_lines)
        max_scroll = max(0, total_body_lines - available_h)
        clamped_offset = max(0, min(scroll_offset, max_scroll))
        visible_lines = body_lines[clamped_offset : clamped_offset + available_h]

        self.console.print(header_renderable)
        self.console.print()

        flat_segs: List[Segment] = []
        for idx_ln, seg_line in enumerate(visible_lines):
            flat_segs.extend(seg_line)
            if idx_ln < len(visible_lines) - 1:
                flat_segs.append(Segment.line())
        if flat_segs:
            self.console.print(Segments(flat_segs))

        # Pad remaining viewport rows so the shortcuts panel is ALWAYS pinned at the bottom
        pad_lines = max(0, available_h - len(visible_lines))
        for _ in range(pad_lines):
            self.console.print()

        if status_message:
            self.console.print(Align.center(status_message))
        elif max_scroll > 0:
            end_line = min(total_body_lines, clamped_offset + available_h)
            self.console.print(
                Align.center(
                    f"[dim]Lines {clamped_offset + 1}-{end_line} of {total_body_lines}  (↑/↓ to scroll)[/]"
                )
            )
        else:
            self.console.print()

        self.console.print(footer_renderable, end="")
        return max_scroll

    # ------------------------------------------------------------------
    # User Actions Submenu
    # ------------------------------------------------------------------

    def _menu_user_actions(self) -> None:
        session = self._require_session()
        if session is None:
            return

        while True:
            session = self.auth.current_session
            if session is None:
                return
            self._print_section_header(
                "Actions",
                subtitle="User interactions that feed MovieVault queries across all engines",
                color="#79c0ff",
            )
            self._print_menu_box(
                "User Actions",
                [
                    "[bold #79c0ff]1.[/] Mark / Unmark movie as watched",
                    "[bold #79c0ff]2.[/] Like / Unlike a movie",
                    "[bold #79c0ff]3.[/] Write / Edit a movie review",
                    "[bold #79c0ff]4.[/] Like / Unlike a review",
                    "[bold #79c0ff]5.[/] Follow / Unfollow a user",
                    "[bold #79c0ff]6.[/] Create a movie list",
                    "[bold #79c0ff]7.[/] Delete a movie list",
                    "[bold #79c0ff]8.[/] Add movie to a list",
                    "[bold #79c0ff]9.[/] Remove movie from a list",
                    "[dim]0.[/] Back",
                ],
                border_style="#79c0ff",
                subtitle=f"Session: {self._session_banner()}",
            )

            choice = self._ask_choice(9)
            if choice == 0:
                return
            self._clear_screen()
            if choice == 1:
                self._act_watch_movie(session)
            elif choice == 2:
                self._act_like_movie(session)
            elif choice == 3:
                self._act_create_review(session)
            elif choice == 4:
                self._act_like_review(session)
            elif choice == 5:
                self._act_follow_user(session)
            elif choice == 6:
                self._act_create_list(session)
            elif choice == 7:
                self._act_delete_list(session)
            elif choice == 8:
                self._act_add_movie_to_list(session)
            elif choice == 9:
                self._act_remove_movie_from_list(session)

    def _print_action_result(self, ok: bool, msg: str) -> None:
        style = "bold #3fb950" if ok else "bold #f85149"
        prefix = "OK" if ok else "ERROR"
        self.console.print(Padding(f"\n[{style}][{prefix}][/] {rich_escape(msg)}", (0, 4)))
        input("\n    Press Enter to continue...")

    def _act_watch_movie(self, session: UserSession) -> None:
        title = self._ask_with_debounce("Movie title", kind="movie")
        if not title:
            return
        viewed_on = self._ask_with_cycle(
            "Viewed on",
            values=_fetch_distinct_values("viewed_on"),
            default="Streaming",
        )
        ok, msg = self.actions.mark_movie_watched(session, title, viewed_on=viewed_on)
        self._print_action_result(ok, msg)

    def _act_like_movie(self, session: UserSession) -> None:
        title = self._ask_with_debounce("Movie title", kind="movie")
        if not title:
            return
        ok, msg = self.actions.like_movie(session, title)
        self._print_action_result(ok, msg)

    def _act_create_review(self, session: UserSession) -> None:
        title = self._ask_with_debounce("Movie title", kind="movie")
        if not title:
            return
        raw_year = self._ask("Release year (0 if unknown)", default="0")
        try:
            year = int(raw_year)
        except ValueError:
            year = 0
        raw_rating = self._ask_numeric_step(
            "Rating (0.5 - 5.0)",
            step=0.5,
            min_val=0.5,
            max_val=5.0,
            is_int=False,
            default="4.0",
            start_val=4.0,
        )
        try:
            rating = float(raw_rating)
        except ValueError:
            rating = 4.0
        content = self._ask("Review text")
        liked = self._ask_bool("Mark movie as liked?", default=False)
        viewed_on = self._ask("Viewed on", default="Streaming")
        ok, msg = self.actions.create_review(
            session,
            movie_title=title,
            release_year=year,
            rating=rating,
            content=content,
            liked=liked,
            viewed_on=viewed_on,
        )
        self._print_action_result(ok, msg)

    def _act_like_review(self, session: UserSession) -> None:
        title = self._ask_with_debounce("Movie title", kind="movie")
        owner = self._ask_with_debounce("Review author username", kind="user")
        if not title or not owner:
            return
        ok, msg = self.actions.like_review(session, movie_title=title, review_owner=owner)
        self._print_action_result(ok, msg)

    def _act_follow_user(self, session: UserSession) -> None:
        target = self._ask_with_debounce("Username to follow / unfollow", kind="user")
        if not target:
            return
        ok, msg = self.actions.follow_user(session, target_username=target)
        self._print_action_result(ok, msg)

    def _act_create_list(self, session: UserSession) -> None:
        name = self._ask("New list name")
        if not name:
            return
        desc = self._ask("Description (optional)", default="")
        ok, msg = self.actions.create_list(session, list_name=name, description=desc)
        self._print_action_result(ok, msg)

    def _act_delete_list(self, session: UserSession) -> None:
        name = self._ask_with_debounce("List name to delete", kind="list")
        if not name:
            return
        if not self._ask_bool(f"Confirm deleting list '{name}'?", default=False):
            self.console.print(Padding("[dim]Cancelled.[/]", (0, 4)))
            return
        ok, msg = self.actions.delete_list(session, list_name=name)
        self._print_action_result(ok, msg)

    def _act_add_movie_to_list(self, session: UserSession) -> None:
        list_name = self._ask_with_debounce("List name", kind="list")
        movie_title = self._ask_with_debounce("Movie title", kind="movie")
        if not list_name or not movie_title:
            return
        ok, msg = self.actions.add_movie_to_list(
            session, list_name=list_name, movie_title=movie_title
        )
        self._print_action_result(ok, msg)

    def _act_remove_movie_from_list(self, session: UserSession) -> None:
        list_name = self._ask_with_debounce("List name", kind="list")
        movie_title = self._ask_with_debounce("Movie title", kind="movie")
        if not list_name or not movie_title:
            return
        ok, msg = self.actions.remove_movie_from_list(
            session, list_name=list_name, movie_title=movie_title
        )
        self._print_action_result(ok, msg)

    # ------------------------------------------------------------------
    # Session & Status Submenu
    # ------------------------------------------------------------------

    def _menu_session(self) -> None:
        while True:
            self._print_section_header(
                "Session",
                subtitle="Authentication and database connectivity diagnostics",
                color="#d2a8ff",
            )
            self._print_menu_box(
                "Session & Status",
                [
                    "[bold #3fb950]1.[/] Login",
                    "[bold #58a6ff]2.[/] Register new account",
                    "[bold #f0883e]3.[/] Logout",
                    "[bold #d2a8ff]4.[/] Show database connection status",
                    "[dim]0.[/] Back",
                ],
                border_style="#d2a8ff",
                subtitle=f"Session: {self._session_banner()}",
            )

            choice = self._ask_choice(4)
            if choice == 0:
                return
            if choice == 1:
                self._flow_login()
            elif choice == 2:
                self._flow_register()
            elif choice == 3:
                self.auth.logout()
                self.console.print(Padding("\n[bold #3fb950][OK][/] Signed out.", (0, 4)))
                input("\n    Press Enter to continue...")
                return
            elif choice == 4:
                self._clear_screen()
                self._show_db_status()
                input("\n    Press Enter to continue...")

    def _flow_login(self) -> None:
        username = self._ask("Username")
        if not username:
            return
        password = getpass.getpass("    Password: ")
        ok, _sess, msg = self.auth.login(username, password)
        if not ok:
            self._print_action_result(ok, msg)

    def _flow_register(self) -> None:
        username = self._ask("New username")
        email = self._ask("Email")
        if not username or not email:
            return
        password = getpass.getpass("    Password: ")
        confirm = getpass.getpass("    Confirm password: ")
        ok, _sess, msg = self.auth.register(username, email, password, confirm)
        if not ok:
            self._print_action_result(ok, msg)

    def _show_db_status(self) -> None:
        status = get_databases_status()
        display_names = {
            "mongodb": "MongoDB",
            "cassandra": "Cassandra",
            "dgraph": "Dgraph",
        }
        badges: List[str] = []
        for engine, state in status.items():
            s = str(state).strip().lower()
            is_connected = (
                "initialized" in s
                or ("connected" in s and "disconnected" not in s and "offline" not in s)
            )
            label = display_names.get(engine.lower(), engine)
            if is_connected:
                badges.append(f"[bold #3fb950]● CONNECTED[/] [bold #e6edf3]{rich_escape(label)}[/]")
            else:
                badges.append(f"[bold #f85149]● DISCONNECTED[/] [bold #e6edf3]{rich_escape(label)}[/]")
        self.console.print(Align.center("    ".join(badges)))


def main() -> int:
    try:
        MovieVaultCLI().run()
        return 0
    except (KeyboardInterrupt, EOFError):
        print("\n    Exiting MovieVault CLI.")
        return 0
    finally:
        try:
            close_all_connections()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
