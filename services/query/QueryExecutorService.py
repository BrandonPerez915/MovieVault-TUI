"""
Multi-database query execution engine (`services/query/QueryExecutorService.py`).
"""

import json
import re
import time
from typing import Any, Dict, List, Optional

from databases import CassandraConnection, DgraphConnection, MongoConnection
from databases.cassandra.queries import ActivityRepository
from databases.dgraph.queries import RecommendationsRepository
from databases.mongodb.queries import MongoQueryResult, MoviesRepository
from services.logger import log_error, log_info
from services.user.AuthService import AuthService
from services.user.SettingsService import SettingsService
from services.query.QueryCatalogService import (
    QueryResult,
    _parse_float,
    _parse_int,
    get_query_by_id,
)


class UnifiedDatabaseConnection:
    """Connection hub coordinating MongoDB, Cassandra, and Dgraph connections."""

    _instance: Optional["UnifiedDatabaseConnection"] = None

    @classmethod
    def get_instance(cls) -> "UnifiedDatabaseConnection":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @property
    def mongodb(self) -> Any:
        try:
            mongo = MongoConnection()
            return mongo.database if getattr(mongo, "initialized", False) else None
        except Exception:
            return None

    @property
    def cassandra(self) -> Any:
        try:
            cass = CassandraConnection()
            return cass.session if getattr(cass, "initialized", False) else None
        except Exception:
            return None

    @property
    def dgraph(self) -> Any:
        try:
            dg = DgraphConnection()
            return dg.client if getattr(dg, "initialized", False) else None
        except Exception:
            return None

    @property
    def status(self) -> Dict[str, str]:
        return {
            "mongodb": "INITIALIZED" if self.mongodb is not None else "UNINITIALIZED",
            "cassandra": "INITIALIZED" if self.cassandra is not None else "UNINITIALIZED",
            "dgraph": "INITIALIZED" if self.dgraph is not None else "UNINITIALIZED",
        }



def _execute_social_query(query_id: str, params: Dict[str, str], t0: float) -> QueryResult:
    """Executes Explore -> Social queries against MongoDB (`users`, `reviews`)."""
    db = None
    try:
        hub = UnifiedDatabaseConnection.get_instance()
        if hub:
            db = hub.mongodb
    except Exception:
        pass
    if db is None:
        try:
            mongo = MongoConnection()
            db = mongo.database if mongo.initialized else None
        except Exception:
            db = None

    if db is None:
        elapsed = (time.perf_counter() - t0) * 1000.0
        return QueryResult(
            query_id=query_id,
            module_id="social",
            title=f"Social: {query_id}",
            database="MongoDB",
            explanation="Social discovery query against MongoDB.",
            columns=[],
            rows=[],
            raw_query="",
            query_language="json",
            execution_ms=elapsed,
            data_source="offline",
        )

    rows: List[Dict[str, Any]] = []
    columns: List[str] = []
    title = "Social Results"

    if query_id == "social_users":
        title = "Social: Users Directory"
        columns = ["username", "reviews_count", "watched_count", "lists_count", "followers_count"]
        q = (params.get("username") or "").strip().lstrip("@")
        filt: Dict[str, Any] = {}
        if q:
            filt["username"] = {"$regex": re.escape(q), "$options": "i"}
        docs = list(
            db["users"].find(
                filt,
                {"username": 1, "avatar_url": 1, "watched_movies": 1, "lists": 1, "followers": 1},
            ).limit(50)
        )
        for u in docs:
            uname = str(u.get("username") or "")
            if not uname:
                continue
            rev_cnt = db["reviews"].count_documents(
                {"owner.username": {"$regex": f"^{re.escape(uname)}$", "$options": "i"}}
            )
            rows.append(
                {
                    "username": uname,
                    "avatar_url": str(u.get("avatar_url") or ""),
                    "reviews_count": rev_cnt,
                    "watched_count": len(u.get("watched_movies") or []),
                    "lists_count": len(u.get("lists") or []),
                    "followers_count": len(u.get("followers") or []),
                }
            )

    elif query_id == "social_reviews":
        title = "Social: Community Reviews"
        columns = ["username", "movie_title", "rating", "likes", "created_at", "content"]
        uname = (params.get("username") or "").strip().lstrip("@")
        movie_title = (params.get("movie_title") or "").strip()
        keywords = (params.get("keywords") or "").strip()
        filt = {}
        if uname:
            filt["owner.username"] = {"$regex": re.escape(uname), "$options": "i"}
        if movie_title:
            filt["movie.title"] = {"$regex": re.escape(movie_title), "$options": "i"}
        if keywords:
            filt["content"] = {"$regex": re.escape(keywords), "$options": "i"}
        docs = list(db["reviews"].find(filt).sort("created_at", -1).limit(50))
        for d in docs:
            owner = d.get("owner") or {}
            movie = d.get("movie") or {}
            created = d.get("created_at")
            created_str = created.strftime("%Y-%m-%d") if hasattr(created, "strftime") else str(created or "")[:10]
            rows.append(
                {
                    "username": str(owner.get("username") or "anonymous"),
                    "movie_title": str(movie.get("title") or "Untitled"),
                    "rating": float(d.get("rating") or 0.0),
                    "likes": int(d.get("likes") or 0),
                    "created_at": created_str,
                    "content": str(d.get("content") or "").strip(),
                    "_liked_by": list(d.get("liked_by") or []),
                }
            )

    elif query_id == "social_recent_activity":
        title = "Social: Recent User Activity"
        columns = ["username", "action", "movie_title", "detail", "created_at"]
        uname = (params.get("username") or "").strip().lstrip("@")
        rev_filt: Dict[str, Any] = {}
        if uname:
            rev_filt["owner.username"] = {"$regex": f"^{re.escape(uname)}$", "$options": "i"}
        rev_docs = list(db["reviews"].find(rev_filt).sort("created_at", -1).limit(40))
        for d in rev_docs:
            owner = d.get("owner") or {}
            movie = d.get("movie") or {}
            created = d.get("created_at")
            created_str = created.strftime("%Y-%m-%d") if hasattr(created, "strftime") else str(created or "")[:10]
            rows.append(
                {
                    "username": str(owner.get("username") or "anonymous"),
                    "action": "Reviewed",
                    "movie_title": str(movie.get("title") or "Untitled"),
                    "detail": f"★ {float(d.get('rating') or 0.0):.1f} — {str(d.get('content') or '')[:60]}",
                    "created_at": created_str,
                }
            )
        if uname:
            u_doc = db["users"].find_one(
                {"username": {"$regex": f"^{re.escape(uname)}$", "$options": "i"}},
                {"username": 1, "watched_movies": 1},
            )
            if u_doc:
                for w in reversed(list(u_doc.get("watched_movies") or [])[-15:]):
                    rows.append(
                        {
                            "username": str(u_doc.get("username") or uname),
                            "action": "Watched",
                            "movie_title": str(w.get("title") or "Untitled"),
                            "detail": "Logged as watched",
                            "created_at": str(w.get("watched_at") or "")[:10],
                        }
                    )

    elapsed = (time.perf_counter() - t0) * 1000.0
    return QueryResult(
        query_id=query_id,
        module_id="social",
        title=title,
        database="MongoDB",
        explanation="Social discovery query against MongoDB.",
        columns=columns,
        rows=rows,
        total_count=len(rows),
        execution_ms=elapsed,
        is_live=True,
        query_language="json",
        raw_query=json.dumps({"social_query": query_id, "params": params}),
    )


def execute_query(query_id: str, params: Dict[str, str]) -> QueryResult:
    """
    Executes the requested requirement by delegating to the corresponding module
    (`mongo_queries.py`, `cassandra_queries.py`, or `dgraph_queries.py`).
    """
    if query_id.startswith("social_"):
        return _execute_social_query(query_id, params, time.perf_counter())

    spec = get_query_by_id(query_id)
    if spec is None:
        raise ValueError(f"Unknown requirement: {query_id}")

    t0 = time.perf_counter()
    auth = AuthService()
    session_user = auth.current_session.username if auth.current_session else "guest"

    # If username param is empty, fallback to active session user
    effective_username = (params.get("username") or "").strip() or session_user

    rows: List[Dict[str, Any]] = []
    total_count: int = 0
    mongo_source: str = "mongodb"
    is_live = False
    query_language = "json"
    raw_query = ""

    # -------------------------- MONGODB (Reqs 1–8) --------------------------
    if spec.database == "MongoDB":
        db = None
        try:
            hub = UnifiedDatabaseConnection.get_instance()
            if hub:
                db = hub.mongodb
        except Exception:
            pass
        if db is None:
            try:
                mongo = MongoConnection()
                db = mongo.database if mongo.initialized else None
            except Exception:
                db = None

        is_live = db is not None
        query_language = "json"
        page = max(1, _parse_int(params.get("page"), 1))
        page_size = SettingsService().page_size
        movies_repo = MoviesRepository(database=db)
        m_res: Optional[MongoQueryResult] = None

        if query_id == "mongo_req_1":
            m_res = movies_repo.by_title_decade_language(
                title=params.get("title", ""),
                start_decade=_parse_int(params.get("start_decade"), 1970),
                end_decade=_parse_int(params.get("end_decade"), 2020),
                language=params.get("language", "en"),
                page=page,
                page_size=page_size,
                database=db,
            )
            raw_query = json.dumps(
                {
                    "repository": "MoviesRepository.by_title_decade_language",
                    "collection": "movies",
                    "index": "idx_movies_lang_impact_decade_title",
                    "params": {
                        "title": params.get("title", ""),
                        "start_decade": _parse_int(params.get("start_decade"), 1970),
                        "end_decade": _parse_int(params.get("end_decade"), 2020),
                        "language": params.get("language", "en"),
                        "page": page,
                        "page_size": page_size,
                    },
                },
                indent=2,
                ensure_ascii=False,
            )

        elif query_id == "mongo_req_2":
            m_res = movies_repo.by_genre_and_country(
                genre=params.get("genre", ""),
                country=params.get("country", ""),
                director=params.get("director", ""),
                page=page,
                page_size=page_size,
                database=db,
            )
            raw_query = json.dumps(
                {
                    "repository": "MoviesRepository.by_genre_and_country",
                    "collection": "movies",
                    "index": "idx_movies_genre_impact / idx_movies_country_impact / idx_movies_director_impact_rating_decade",
                    "params": {
                        "genre": params.get("genre", ""),
                        "country": params.get("country", ""),
                        "director": params.get("director", ""),
                        "page": page,
                        "page_size": page_size,
                    },
                },
                indent=2,
                ensure_ascii=False,
            )

        elif query_id == "mongo_req_3":
            m_res = movies_repo.by_rating_director_decade(
                min_rating=_parse_float(params.get("min_rating"), 4.0),
                director=params.get("director", ""),
                start_decade=_parse_int(params.get("start_decade"), 2000),
                end_decade=_parse_int(params.get("end_decade"), 2020),
                page=page,
                page_size=page_size,
                database=db,
            )
            raw_query = json.dumps(
                {
                    "repository": "MoviesRepository.by_rating_director_decade",
                    "collection": "movies",
                    "index": "idx_movies_director_impact_rating_decade",
                    "params": {
                        "min_rating": _parse_float(params.get("min_rating"), 4.0),
                        "director": params.get("director", ""),
                        "start_decade": _parse_int(params.get("start_decade"), 2000),
                        "end_decade": _parse_int(params.get("end_decade"), 2020),
                        "page": page,
                        "page_size": page_size,
                    },
                },
                indent=2,
                ensure_ascii=False,
            )

        elif query_id == "mongo_req_4":
            m_res = movies_repo.by_synopsis_keywords(
                keywords=params.get("keywords", ""),
                page=page,
                page_size=page_size,
                database=db,
            )
            raw_query = json.dumps(
                {
                    "repository": "MoviesRepository.by_synopsis_keywords",
                    "collection": "movies",
                    "index": "idx_movies_text_title_synopsis",
                    "params": {
                        "keywords": params.get("keywords", ""),
                        "page": page,
                        "page_size": page_size,
                    },
                },
                indent=2,
                ensure_ascii=False,
            )

        elif query_id == "mongo_req_5":
            m_res = movies_repo.reviews_by_text_keywords(
                movie_title=params.get("movie_title", ""),
                keywords=params.get("keywords", ""),
                page=page,
                page_size=page_size,
                database=db,
            )
            raw_query = json.dumps(
                {
                    "repository": "MoviesRepository.reviews_by_text_keywords",
                    "collection": "reviews",
                    "index": "idx_reviews_movie_title_likes_comments / idx_reviews_text_content",
                    "params": {
                        "movie_title": params.get("movie_title", ""),
                        "keywords": params.get("keywords", ""),
                        "page": page,
                        "page_size": page_size,
                    },
                },
                indent=2,
                ensure_ascii=False,
            )

        elif query_id == "mongo_req_6":
            m_res = movies_repo.by_actor_and_director(
                actor_name=params.get("actor_name", ""),
                director_name=params.get("director_name", ""),
                page=page,
                page_size=page_size,
                database=db,
            )
            raw_query = json.dumps(
                {
                    "repository": "MoviesRepository.by_actor_and_director",
                    "collection": "movies",
                    "index": "idx_movies_cast_impact / idx_movies_director_impact_rating_decade",
                    "params": {
                        "actor_name": params.get("actor_name", ""),
                        "director_name": params.get("director_name", ""),
                        "page": page,
                        "page_size": page_size,
                    },
                },
                indent=2,
                ensure_ascii=False,
            )

        elif query_id == "mongo_req_7":
            from databases.mongodb.queries import build_actor_impact_pipeline

            actor_val = (params.get("actor_name") or "").strip()
            m_res = movies_repo.actor_impact_analysis(
                actor_name=actor_val,
                database=db,
            )
            pipe_7 = build_actor_impact_pipeline(actor_val or "Leonardo DiCaprio")
            raw_query = f"db.movies.aggregate(\n{json.dumps(pipe_7, indent=2, ensure_ascii=False)}\n)"

        elif query_id == "mongo_req_8":
            from databases.mongodb.queries import build_user_wrapped_pipeline

            m_res = movies_repo.user_wrapped_statistics(
                username=effective_username,
                database=db,
            )
            pipe_8 = build_user_wrapped_pipeline(effective_username)
            raw_query = f"db.reviews.aggregate(\n{json.dumps(pipe_8, indent=2, ensure_ascii=False)}\n)"

        if m_res is not None:
            rows = m_res.rows
            total_count = m_res.total
            mongo_source = m_res.source

    # -------------------------- CASSANDRA (Reqs 1–8) --------------------------
    elif spec.database == "Cassandra":
        session = None
        try:
            hub = UnifiedDatabaseConnection.get_instance()
            if hub:
                session = hub.cassandra
        except Exception:
            pass
        if session is None:
            try:
                cass = CassandraConnection()
                session = cass.session if cass.initialized else None
            except Exception:
                session = None

        mongo_db = None
        try:
            hub = UnifiedDatabaseConnection.get_instance()
            if hub:
                mongo_db = hub.mongodb
        except Exception:
            pass
        if mongo_db is None:
            try:
                mongo = MongoConnection()
                mongo_db = mongo.database if mongo.initialized else None
            except Exception:
                mongo_db = None

        is_live = session is not None
        query_language = "sql"
        start_date = params.get("start_date", "").strip() or None
        end_date = params.get("end_date", "").strip() or None
        activity_repo = ActivityRepository(session=session, mongo=mongo_db)

        if query_id == "cassandra_req_1":
            genre_filter = (params.get("genre") or "").strip()
            if genre_filter:
                rows = activity_repo.watch_history_by_genre(
                    username=effective_username,
                    genre=genre_filter,
                    start_date=start_date,
                    end_date=end_date,
                )
                raw_query = (
                    f"-- ActivityRepository.watch_history_by_genre\n"
                    f"-- username={effective_username!r}, genre={genre_filter!r}, "
                    f"start_date={start_date!r}, end_date={end_date!r}"
                )
            else:
                rows = activity_repo.watch_history(
                    username=effective_username,
                    start_date=start_date,
                    end_date=end_date,
                )
                raw_query = (
                    f"-- ActivityRepository.watch_history\n"
                    f"-- username={effective_username!r}, start_date={start_date!r}, end_date={end_date!r}"
                )

        elif query_id == "cassandra_req_2":
            rows = activity_repo.watch_history_by_genre(
                username=effective_username,
                genre=params.get("genre", ""),
                start_date=start_date,
                end_date=end_date,
            )
            raw_query = (
                f"-- ActivityRepository.watch_history_by_genre\n"
                f"-- username={effective_username!r}, genre={params.get('genre', '')!r}, "
                f"start_date={start_date!r}, end_date={end_date!r}"
            )

        elif query_id == "cassandra_req_3":
            raw_min = (params.get("min_rating") or "").strip()
            raw_max = (params.get("max_rating") or "").strip()
            if raw_min or raw_max:
                min_r = _parse_float(raw_min, 0.0)
                max_r = _parse_float(raw_max, 5.0)
                rows = activity_repo.reviews_history_by_rating(
                    username=effective_username,
                    min_rating=min_r,
                    max_rating=max_r,
                    start_date=start_date,
                    end_date=end_date,
                )
                raw_query = (
                    f"-- ActivityRepository.reviews_history_by_rating\n"
                    f"-- username={effective_username!r}, min_rating={min_r}, "
                    f"max_rating={max_r}, start_date={start_date!r}, end_date={end_date!r}"
                )
            else:
                rows = activity_repo.reviews_history(
                    username=effective_username,
                    start_date=start_date,
                    end_date=end_date,
                )
                raw_query = (
                    f"-- ActivityRepository.reviews_history\n"
                    f"-- username={effective_username!r}, start_date={start_date!r}, end_date={end_date!r}"
                )

        elif query_id == "cassandra_req_4":
            rows = activity_repo.reviews_history_by_rating(
                username=effective_username,
                min_rating=_parse_float(params.get("min_rating"), 3.5),
                max_rating=_parse_float(params.get("max_rating"), 5.0),
                start_date=start_date,
                end_date=end_date,
            )
            raw_query = (
                f"-- ActivityRepository.reviews_history_by_rating\n"
                f"-- username={effective_username!r}, min_rating={params.get('min_rating')}, "
                f"max_rating={params.get('max_rating')}, start_date={start_date!r}, end_date={end_date!r}"
            )

        elif query_id == "cassandra_req_5":
            htype = (params.get("history_type") or "reviews").strip().lower()
            if htype == "my_lists":
                rows = activity_repo.list_activity_history(
                    username=effective_username,
                    start_date=start_date,
                    end_date=end_date,
                )
                raw_query = (
                    f"-- ActivityRepository.list_activity_history\n"
                    f"-- username={effective_username!r}, start_date={start_date!r}, end_date={end_date!r}"
                )
            else:
                rows = activity_repo.movie_activity_history(
                    movie_title=params.get("movie_title", ""),
                    history_type=htype,
                )
                raw_query = (
                    f"-- ActivityRepository.movie_activity_history\n"
                    f"-- movie_title={params.get('movie_title', '')!r}, history_type={htype!r}"
                )

        elif query_id == "cassandra_req_6":
            rows = activity_repo.liked_reviews_history(
                username=effective_username,
                start_date=start_date,
                end_date=end_date,
            )
            raw_query = (
                f"-- ActivityRepository.liked_reviews_history\n"
                f"-- username={effective_username!r}, start_date={start_date!r}, end_date={end_date!r}"
            )

        elif query_id == "cassandra_req_7":
            rows = activity_repo.list_activity_history(
                username=effective_username,
                start_date=start_date,
                end_date=end_date,
            )
            raw_query = (
                f"-- ActivityRepository.list_activity_history\n"
                f"-- username={effective_username!r}, start_date={start_date!r}, end_date={end_date!r}"
            )

        elif query_id == "cassandra_req_8":
            rows = activity_repo.followed_accounts_history(
                username=effective_username,
                start_date=start_date,
                end_date=end_date,
            )
            raw_query = (
                f"-- ActivityRepository.followed_accounts_history\n"
                f"-- username={effective_username!r}, start_date={start_date!r}, end_date={end_date!r}"
            )

    # -------------------------- DGRAPH (Reqs 1–8) --------------------------
    elif spec.database == "Dgraph":
        client = None
        try:
            hub = UnifiedDatabaseConnection.get_instance()
            if hub:
                client = hub.dgraph
        except Exception:
            pass
        if client is None:
            try:
                dgraph = DgraphConnection()
                client = dgraph.client if dgraph.initialized else None
            except Exception:
                client = None

        mongo_db = None
        try:
            hub = UnifiedDatabaseConnection.get_instance()
            if hub:
                mongo_db = hub.mongodb
        except Exception:
            pass
        if mongo_db is None:
            try:
                mongo = MongoConnection()
                mongo_db = mongo.database if mongo.initialized else None
            except Exception:
                mongo_db = None

        is_live = client is not None
        query_language = "graphql"
        recs_repo = RecommendationsRepository(client=client, mongo=mongo_db)

        if query_id == "dgraph_req_1":
            rows = recs_repo.users_who_liked_my_review(
                username=effective_username,
                favorite_movie_title=params.get("favorite_movie_title", ""),
            )
            raw_query = (
                f"# RecommendationsRepository.users_who_liked_my_review\n"
                f"# username={effective_username!r}, favorite_movie_title={params.get('favorite_movie_title', '')!r}"
            )

        elif query_id == "dgraph_req_2":
            rows = recs_repo.movies_watched_by_friends(
                username=effective_username,
                min_rating=_parse_float(params.get("min_rating"), 4.0),
            )
            raw_query = (
                f"# RecommendationsRepository.movies_watched_by_friends\n"
                f"# username={effective_username!r}, min_rating={params.get('min_rating', '4.0')}"
            )

        elif query_id == "dgraph_req_3":
            rows = recs_repo.same_genre_not_in_personal_list(
                username=effective_username,
                list_name=params.get("list_name", ""),
                selected_movie_title=params.get("selected_movie_title", ""),
            )
            raw_query = (
                f"# RecommendationsRepository.same_genre_not_in_personal_list\n"
                f"# username={effective_username!r}, list_name={params.get('list_name', '')!r}, "
                f"selected_movie_title={params.get('selected_movie_title', '')!r}"
            )

        elif query_id == "dgraph_req_4":
            rows = recs_repo.movies_liked_by_friends_same_director(
                username=effective_username,
            )
            raw_query = (
                f"# RecommendationsRepository.movies_liked_by_friends_same_director\n"
                f"# username={effective_username!r}"
            )

        elif query_id == "dgraph_req_5":
            rows = recs_repo.movies_sharing_actor_with_liked_movie(
                username=effective_username,
            )
            raw_query = (
                f"# RecommendationsRepository.movies_sharing_actor_with_liked_movie\n"
                f"# username={effective_username!r}"
            )

        elif query_id == "dgraph_req_6":
            rows = recs_repo.friends_by_shared_taste(
                username=effective_username,
                min_rating=_parse_float(params.get("min_rating"), 4.0),
                min_shared_movies=_parse_int(params.get("min_shared_movies"), 5),
            )
            raw_query = (
                f"# RecommendationsRepository.friends_by_shared_taste\n"
                f"# username={effective_username!r}, min_rating={params.get('min_rating', '4.0')}, "
                f"min_shared_movies={params.get('min_shared_movies', '5')}"
            )

        elif query_id == "dgraph_req_7":
            rows = recs_repo.movies_in_own_list_liked_by_friends(
                username=effective_username,
            )
            raw_query = (
                f"# RecommendationsRepository.movies_in_own_list_liked_by_friends\n"
                f"# username={effective_username!r}"
            )

        elif query_id == "dgraph_req_8":
            rows = recs_repo.movies_by_recent_actor_director_combo(
                username=effective_username,
            )
            raw_query = (
                f"# RecommendationsRepository.movies_by_recent_actor_director_combo\n"
                f"# username={effective_username!r}"
            )

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    if rows:
        columns = [k for k in rows[0].keys() if not str(k).startswith("_")]
    else:
        columns = list(spec.expected_columns)

    if total_count == 0 and rows:
        total_count = len(rows)

    if not is_live:
        data_source = "offline"
    elif spec.database == "MongoDB":
        data_source = mongo_source
    elif spec.database == "Cassandra":
        data_source = "cassandra"
    else:
        data_source = "dgraph"

    log_info(
        f"Query [{spec.database}] {spec.id} -> {len(rows)} rows "
        f"(total={total_count}, {elapsed_ms:.2f} ms, source={data_source})"
    )

    return QueryResult(
        query_id=spec.id,
        title=spec.title,
        database=spec.database,
        module_id=spec.module_id,
        columns=columns,
        rows=rows,
        raw_query=raw_query,
        query_language=query_language,
        execution_ms=elapsed_ms,
        explanation=spec.description,
        is_live=is_live,
        active_username=effective_username,
        data_source=data_source,
        total_count=total_count,
    )


def execute_raw_query(engine: str, query_text: str) -> Dict[str, Any]:
    """
    Executes an ad-hoc query from the Admin Panel interactive console.

    Supports:
    - MongoDB: JSON with `collection`, `filter` (or `pipeline`), `limit`
    - Cassandra: Direct CQL statement (`SELECT ...`)
    - Dgraph: DQL block (`{ q(func: ...) { ... } }`)
    """
    t0 = time.perf_counter()
    clean_query = (query_text or "").strip()

    if not clean_query:
        return {
            "ok": False,
            "error": "Query cannot be empty.",
            "rows": [],
            "execution_ms": 0.0,
        }

    try:
        if engine == "MongoDB":
            try:
                mongo = MongoConnection()
                db = mongo.database if mongo.initialized else None
            except Exception:
                db = None
            if db is None:
                return {
                    "ok": False,
                    "error": "MongoDB is not connected.",
                    "rows": [],
                    "execution_ms": 0.0,
                }
            payload = json.loads(clean_query)
            col_name = payload.get("collection", "movies")
            collection = db[col_name]

            if "pipeline" in payload:
                docs = list(collection.aggregate(payload["pipeline"]))
            else:
                flt = payload.get("filter", {})
                proj = payload.get("projection")
                limit = int(payload.get("limit", 10))
                cursor = collection.find(flt, proj)
                if "sort" in payload and isinstance(payload["sort"], list):
                    cursor = cursor.sort([(k, int(v)) for k, v in payload["sort"]])
                docs = list(cursor.limit(limit))

            for d in docs:
                if "_id" in d:
                    d["_id"] = str(d["_id"])
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            log_info(f"Ad-hoc [MongoDB] {col_name} -> {len(docs)} rows ({elapsed_ms:.2f} ms)")
            return {
                "ok": True,
                "error": "",
                "rows": docs,
                "execution_ms": elapsed_ms,
            }

        elif engine == "Cassandra":
            try:
                cass = CassandraConnection()
                session = cass.session if cass.initialized else None
            except Exception:
                session = None
            if session is None:
                return {
                    "ok": False,
                    "error": "Cassandra is not connected.",
                    "rows": [],
                    "execution_ms": 0.0,
                }
            rs = session.execute(clean_query)
            docs = [dict(row._asdict()) if hasattr(row, "_asdict") else {"value": str(row)} for row in rs]
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            log_info(f"Ad-hoc [Cassandra] -> {len(docs)} rows ({elapsed_ms:.2f} ms)")
            return {
                "ok": True,
                "error": "",
                "rows": docs,
                "execution_ms": elapsed_ms,
            }

        elif engine == "Dgraph":
            try:
                dg = DgraphConnection()
                client = dg.client if dg.initialized else None
            except Exception:
                client = None
            if client is None:
                return {
                    "ok": False,
                    "error": "Dgraph is not connected.",
                    "rows": [],
                    "execution_ms": 0.0,
                }
            txn = client.txn(read_only=True)
            try:
                resp = txn.query(clean_query)
                data = json.loads(resp.json.decode("utf-8"))
            finally:
                txn.discard()

            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            out_rows = [data] if isinstance(data, dict) else data
            log_info(f"Ad-hoc [Dgraph] -> {len(out_rows)} rows ({elapsed_ms:.2f} ms)")
            return {
                "ok": True,
                "error": "",
                "rows": out_rows,
                "execution_ms": elapsed_ms,
            }

        return {
            "ok": False,
            "error": f"Unsupported engine: {engine}",
            "rows": [],
            "execution_ms": 0.0,
        }
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
        log_error(f"Ad-hoc [{engine}] failed ({elapsed_ms:.2f} ms): {exc}")
        return {
            "ok": False,
            "error": str(exc),
            "rows": [],
            "execution_ms": elapsed_ms,
        }




class QueryExecutorService:
    """Singleton service executing official requirements and ad-hoc console queries."""

    _instance: Optional["QueryExecutorService"] = None

    def __new__(cls) -> "QueryExecutorService":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def execute_query(self, query_id: str, params: Dict[str, str]) -> QueryResult:
        return execute_query(query_id, params)

    def execute_raw_query(self, engine: str, query_text: str) -> Dict[str, Any]:
        return execute_raw_query(engine, query_text)
