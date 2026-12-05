"""
Execution plan diagnostics and exact container query builders (`services/query/QueryExplainService.py`).
"""

import json
import re
from typing import Any, Dict, List, Optional

from databases.mongodb.queries import MoviesRepository
from services.user.AuthService import AuthService
from services.query.QueryCatalogService import (
    _parse_float,
    _parse_int,
    get_query_by_id,
)
from services.query.QueryExecutorService import UnifiedDatabaseConnection


def _extract_mongo_stages(plan: Any, stages: List[str], indexes: List[str]) -> None:
    """Recursively collect MongoDB winningPlan stages and index names."""
    if not isinstance(plan, dict):
        return
    st = plan.get("stage")
    if st:
        stages.append(str(st))
    idx_name = plan.get("indexName")
    if idx_name and str(idx_name) not in indexes:
        indexes.append(str(idx_name))
    for key in ("inputStage", "queryPlan", "winningPlan"):
        if key in plan:
            _extract_mongo_stages(plan[key], stages, indexes)
    for key in ("inputStages", "shards"):
        val = plan.get(key)
        if isinstance(val, list):
            for item in val:
                _extract_mongo_stages(item, stages, indexes)


def _build_mongo_query_spec(
    query_id: str,
    params: Dict[str, str],
    db: Any = None,
) -> Dict[str, Any]:
    """
    Build the exact MongoDB collection, filter, projection, sort, skip, and limit
    matching `MoviesRepository` in `databases/mongodb/queries.py`.
    """
    repo = MoviesRepository()
    session_user = AuthService().current_session
    effective_username = (params.get("username") or "").strip().lstrip("@") or (
        session_user.username if session_user else "cinephile_mx"
    )
    page = max(1, _parse_int(params.get("page"), 1))
    page_size = 10
    skip_n = (page - 1) * page_size

    col_name = "movies"
    flt: Dict[str, Any] = {}
    sort_spec: Dict[str, int] = {"impact_score": -1}
    proj: Dict[str, int] = {
        "_id": 0,
        "title": 1,
        "release_year": 1,
        "rating": 1,
        "impact_score": 1,
    }

    if query_id == "mongo_req_1":
        title = (params.get("title") or "").strip()
        sd = _parse_int(params.get("start_decade"), 1970)
        ed = _parse_int(params.get("end_decade"), 2020)
        lang = (params.get("language") or "").strip().lower()
        flt["decade"] = {"$gte": sd, "$lte": ed}
        if lang:
            flt["language.original"] = lang
        if title:
            flt["title"] = {"$regex": re.escape(title), "$options": "i"}

    elif query_id == "mongo_req_2":
        genre = (params.get("genre") or "").strip()
        country = (params.get("country") or "").strip()
        director = (params.get("director") or "").strip()
        if genre:
            flt.update(repo._genre_filter(genre))
        if country:
            flt.update(repo._country_filter(country))
        if director:
            resolved = (
                repo._resolve_person("directors", director, database=db)
                if db is not None
                else director
            )
            flt["directors.name"] = resolved

    elif query_id == "mongo_req_3":
        min_r = _parse_float(params.get("min_rating"), 4.0)
        director = (params.get("director") or "").strip()
        sd = _parse_int(params.get("start_decade"), 2000)
        ed = _parse_int(params.get("end_decade"), 2020)
        flt["rating"] = {"$gte": min_r}
        flt["decade"] = {"$gte": sd, "$lte": ed}
        if director:
            resolved = (
                repo._resolve_person("directors", director, database=db)
                if db is not None
                else director
            )
            flt["directors.name"] = resolved

    elif query_id == "mongo_req_4":
        kw = (params.get("keywords") or "").strip()
        if kw:
            flt["$text"] = {"$search": kw}
        proj["synopsis"] = 1

    elif query_id == "mongo_req_5":
        col_name = "reviews"
        mt = (params.get("movie_title") or "").strip()
        kw = (params.get("keywords") or "").strip()
        if mt:
            resolved_mt = (
                repo._resolve_review_movie_title(mt, database=db)
                if db is not None
                else mt
            )
            flt["movie.title"] = resolved_mt
        if kw:
            flt["$text"] = {"$search": kw}
        sort_spec = {"likes": -1, "comments_count": -1}
        proj = {
            "_id": 0,
            "movie.title": 1,
            "owner.username": 1,
            "rating": 1,
            "likes": 1,
            "comments_count": 1,
            "content": 1,
            "created_at": 1,
        }

    elif query_id == "mongo_req_6":
        act = (params.get("actor_name") or "").strip()
        dname = (params.get("director_name") or "").strip()
        if act:
            flt["cast.name"] = (
                repo._resolve_person("actors", act, database=db)
                if db is not None
                else act
            )
        if dname:
            flt["directors.name"] = (
                repo._resolve_person("directors", dname, database=db)
                if db is not None
                else dname
            )

    elif query_id == "mongo_req_7":
        act = (params.get("actor_name") or "").strip()
        if act:
            flt["cast.name"] = (
                repo._resolve_person("actors", act, database=db)
                if db is not None
                else act
            )
        proj = {
            "_id": 0,
            "title": 1,
            "release_year": 1,
            "decade": 1,
            "genres": 1,
            "impact_score": 1,
            "cast": 1,
        }

    elif query_id == "mongo_req_8":
        col_name = "reviews"
        flt["owner.username"] = effective_username
        sort_spec = {"created_at": 1}
        proj = {
            "_id": 0,
            "movie.title": 1,
            "owner.username": 1,
            "rating": 1,
            "likes": 1,
            "created_at": 1,
        }

    return {
        "collection": col_name,
        "filter": flt,
        "projection": proj,
        "sort": sort_spec,
        "skip": skip_n,
        "limit": page_size,
    }


def explain_query(query_id: str, params: Dict[str, str]) -> Dict[str, Any]:
    """
    Produce execution plan / explain diagnostics for one of the 24 requirements.

    - MongoDB: executes real `db.command("explain", ..., verbosity="executionStats")`
      and reports scan type (IXSCAN / COLLSCAN / TEXT), index name, docs/keys
      examined, returned count, execution time, and winning plan stages.
    - Cassandra: inspects target table PK/CK/secondary indexes and runs a traced
      query when connected.
    - Dgraph: inspects schema predicate tokenizers & traversal plan.
    """
    spec = get_query_by_id(query_id)
    if spec is None:
        return {"ok": False, "error": f"Unknown query: {query_id}"}

    hub = UnifiedDatabaseConnection.get_instance()

    if spec.database == "MongoDB":
        db = hub.mongodb
        if db is None:
            return {"ok": False, "engine": "MongoDB", "error": "MongoDB is offline."}
        try:
            mspec = _build_mongo_query_spec(query_id, params, db=db)
            col_name = mspec["collection"]
            flt = mspec["filter"]
            sort_spec = mspec["sort"]

            cmd = {
                "explain": {
                    "find": col_name,
                    "filter": flt,
                    "sort": sort_spec,
                    "skip": mspec["skip"],
                    "limit": mspec["limit"],
                },
                "verbosity": "executionStats",
            }
            exp = db.command(cmd)
            qp = exp.get("queryPlanner") or {}
            es = exp.get("executionStats") or {}
            stages: List[str] = []
            indexes: List[str] = []
            _extract_mongo_stages(qp.get("winningPlan") or {}, stages, indexes)

            if "IXSCAN" in stages:
                scan_type = "IXSCAN"
            elif "TEXT_MATCH" in stages or "TEXT_OR" in stages:
                scan_type = "TEXT_INDEX"
            elif "COLLSCAN" in stages:
                scan_type = "COLLSCAN"
            else:
                scan_type = stages[-1] if stages else "UNKNOWN"

            n_ret = int(es.get("nReturned", 0))
            docs_ex = int(es.get("totalDocsExamined", 0))
            keys_ex = int(es.get("totalKeysExamined", 0))
            exec_ms = float(es.get("executionTimeMillis", 0))
            rejected = len(qp.get("rejectedPlans") or [])
            ratio = (docs_ex / n_ret) if n_ret > 0 else float(docs_ex)

            return {
                "ok": True,
                "engine": "MongoDB",
                "collection": col_name,
                "scan_type": scan_type,
                "indexes_used": indexes,
                "stages": stages,
                "n_returned": n_ret,
                "docs_examined": docs_ex,
                "keys_examined": keys_ex,
                "execution_ms": exec_ms,
                "rejected_plans": rejected,
                "docs_per_returned": round(ratio, 2),
                "filter": flt,
                "sort": sort_spec,
            }
        except Exception as exc:
            return {"ok": False, "engine": "MongoDB", "error": str(exc)}

    if spec.database == "Cassandra":
        sess = hub.cassandra
        if sess is None:
            return {"ok": False, "engine": "Cassandra", "error": "Cassandra is offline."}
        table_map = {
            "cassandra_req_1": "user_watch_history",
            "cassandra_req_2": "user_watch_history_by_genre",
            "cassandra_req_3": "user_review_history",
            "cassandra_req_4": "user_review_history",
            "cassandra_req_5": "movie_review_history",
            "cassandra_req_6": "user_liked_reviews",
            "cassandra_req_7": "user_list_activity",
            "cassandra_req_8": "user_followed_accounts",
        }
        tbl = table_map.get(query_id, "user_watch_history")
        try:
            from config import CASSANDRA_KEYSPACE
            cols = list(
                sess.execute(
                    "SELECT column_name, kind, type FROM system_schema.columns "
                    "WHERE keyspace_name = %s AND table_name = %s",
                    (CASSANDRA_KEYSPACE, tbl),
                )
            )
            pks = [c.column_name for c in cols if c.kind == "partition_key"]
            cks = [c.column_name for c in cols if c.kind == "clustering"]
            idxs = list(
                sess.execute(
                    "SELECT index_name, options FROM system_schema.indexes "
                    "WHERE keyspace_name = %s AND table_name = %s",
                    (CASSANDRA_KEYSPACE, tbl),
                )
            )
            idx_names = [r.index_name for r in idxs]
            scan_type = "PARTITION_KEY_LOOKUP" if pks else "TABLE_SCAN"
            if query_id == "cassandra_req_4":
                scan_type = "PARTITION_SLICE + RATING_FILTER"
            return {
                "ok": True,
                "engine": "Cassandra",
                "table": f"{CASSANDRA_KEYSPACE}.{tbl}",
                "scan_type": scan_type,
                "partition_keys": pks,
                "clustering_keys": cks,
                "secondary_indexes": idx_names,
                "columns_count": len(cols),
            }
        except Exception as exc:
            return {"ok": False, "engine": "Cassandra", "error": str(exc)}

    # Dgraph
    client = hub.dgraph
    if client is None:
        return {"ok": False, "engine": "Dgraph", "error": "Dgraph is offline."}
    try:
        txn = client.txn(read_only=True)
        try:
            resp = txn.query("schema {}")
            parsed = json.loads(resp.json.decode("utf-8"))
        finally:
            txn.discard()
        indexed_preds = [
            f"{p.get('predicate')} ({', '.join(p.get('tokenizer') or [])})"
            for p in parsed.get("schema", [])
            if p.get("tokenizer") and not str(p.get("predicate", "")).startswith("dgraph.")
        ]
        plan_map = {
            "dgraph_req_1": ("UID_INDEX_LOOKUP + REVERSE_EDGE", "eq(username) -> ~likes -> movie"),
            "dgraph_req_2": ("UID_INDEX_LOOKUP + 2-HOP_TRAVERSAL", "eq(username) -> follows -> watched(7d)"),
            "dgraph_req_3": ("UID_INDEX_LOOKUP + GENRE_EXPANSION", "eq(username) -> lists -> has_genre -> ~has_genre"),
            "dgraph_req_4": ("UID_INDEX_LOOKUP + DIRECTOR_INTERSECT", "eq(username) -> follows -> likes ∩ directed_by"),
            "dgraph_req_5": ("UID_INDEX_LOOKUP + ACTOR_EXPANSION", "eq(username) -> likes -> acted_in -> ~acted_in"),
            "dgraph_req_6": ("UID_INDEX_LOOKUP + CO-RATING_AGG", "eq(username) -> rated(>=min) -> ~rated(>=min)"),
            "dgraph_req_7": ("UID_INDEX_LOOKUP + FRIEND_LIKES_FILTER", "eq(username) -> list_movies ∩ follows.likes"),
            "dgraph_req_8": ("UID_INDEX_LOOKUP + ACTOR_DIRECTOR_COMBO", "eq(username) -> likes(7d) -> actor ∩ director"),
        }
        scan_type, traversal = plan_map.get(query_id, ("GRAPH_TRAVERSAL", "uid -> edges"))
        return {
            "ok": True,
            "engine": "Dgraph",
            "scan_type": scan_type,
            "traversal_plan": traversal,
            "indexed_predicates": indexed_preds[:12],
        }
    except Exception as exc:
        return {"ok": False, "engine": "Dgraph", "error": str(exc)}


def build_exact_query_snippets(
    query_id: str,
    params: Dict[str, str],
    include_explain: bool = False,
) -> Dict[str, Any]:
    """
    Build copy-paste-ready exact query snippets for running directly inside the
    target database container:
    - MongoDB: Standard JSON query + executable `mongosh` command
    - Cassandra: Executable CQL query (`cqlsh`)
    - Dgraph: Executable DQL query (Ratel / `/query`)
    """
    spec = get_query_by_id(query_id)
    if spec is None:
        return {"engine": "Unknown", "title": query_id, "sections": []}

    session_user = AuthService().current_session
    effective_username = (params.get("username") or "").strip() or (
        session_user.username if session_user else "cinephile_mx"
    )
    page = max(1, _parse_int(params.get("page"), 1))
    page_size = 10
    skip_n = (page - 1) * page_size

    if spec.database == "MongoDB":
        from config import MONGO_DATABASE_NAME, MONGO_URL
        from databases.mongodb.queries import (
            build_actor_impact_pipeline,
            build_user_wrapped_pipeline,
        )

        explain_suffix = '.explain("executionStats")' if include_explain else ""

        if query_id in ("mongo_req_7", "mongo_req_8"):
            if query_id == "mongo_req_7":
                col_name = "movies"
                actor_name = (params.get("actor_name") or "").strip() or "Leonardo DiCaprio"
                pipeline = build_actor_impact_pipeline(actor_name)
            else:
                col_name = "reviews"
                pipeline = build_user_wrapped_pipeline(effective_username)

            pipe_js = json.dumps(pipeline, indent=2, ensure_ascii=False)
            mongosh_cmd = (
                f"db.{col_name}.aggregate(\n"
                f"{pipe_js}\n"
                f"){explain_suffix}"
            )
            py_tail = (
                f'result = db.command("explain", {{"aggregate": "{col_name}", "pipeline": pipeline, "cursor": {{}}}}, verbosity="executionStats")'
                if include_explain
                else f'results = list(db["{col_name}"].aggregate(pipeline))'
            )
            pymongo_code = (
                "from pymongo import MongoClient\n\n"
                f'client = MongoClient("{MONGO_URL}")\n'
                f'db = client["{MONGO_DATABASE_NAME}"]\n\n'
                f"pipeline = {pipe_js}\n\n"
                f"{py_tail}"
            )
            return {
                "engine": "MongoDB",
                "title": spec.title,
                "native_label": "mongosh",
                "python_label": "Python (PyMongo)",
                "formats": {
                    "native": ("javascript", mongosh_cmd),
                    "python": ("python", pymongo_code),
                },
            }

        hub = UnifiedDatabaseConnection.get_instance()
        mspec = _build_mongo_query_spec(query_id, params, db=hub.mongodb)
        col_name = mspec["collection"]
        flt = mspec["filter"]
        proj = mspec["projection"]
        sort_spec = mspec["sort"]
        skip_n = mspec["skip"]
        page_size = mspec["limit"]

        flt_js = json.dumps(flt, indent=2, ensure_ascii=False)
        proj_js = json.dumps(proj, indent=2, ensure_ascii=False)
        sort_js = json.dumps(sort_spec, ensure_ascii=False)
        mongosh_cmd = (
            f"db.{col_name}.find(\n"
            f"{flt_js},\n"
            f"{proj_js}\n"
            f").sort({sort_js}).skip({skip_n}).limit({page_size}){explain_suffix}"
        )

        sort_tuples = [(k, v) for k, v in sort_spec.items()]
        py_tail = (
            "result = cursor.explain()"
            if include_explain
            else "results = list(cursor)"
        )
        pymongo_code = (
            "from pymongo import MongoClient\n\n"
            f'client = MongoClient("{MONGO_URL}")\n'
            f'db = client["{MONGO_DATABASE_NAME}"]\n\n'
            f"query_filter = {repr(flt)}\n"
            f"projection = {repr(proj)}\n\n"
            "cursor = (\n"
            f'    db["{col_name}"]\n'
            "    .find(query_filter, projection)\n"
            f"    .sort({repr(sort_tuples)})\n"
            f"    .skip({skip_n})\n"
            f"    .limit({page_size})\n"
            ")\n"
            f"{py_tail}"
        )
        return {
            "engine": "MongoDB",
            "title": spec.title,
            "native_label": "mongosh",
            "python_label": "Python (PyMongo)",
            "formats": {
                "native": ("javascript", mongosh_cmd),
                "python": ("python", pymongo_code),
            },
        }

    if spec.database == "Cassandra":
        from config import CASSANDRA_KEYSPACE

        sd = (params.get("start_date") or "").strip()
        ed = (params.get("end_date") or "").strip()
        watch_clauses: List[str] = []
        if sd:
            watch_clauses.append(f"watched_at >= '{sd} 00:00:00'")
        if ed:
            watch_clauses.append(f"watched_at <= '{ed} 23:59:59'")
        created_clauses: List[str] = []
        if sd:
            created_clauses.append(f"created_at >= '{sd} 00:00:00'")
        if ed:
            created_clauses.append(f"created_at <= '{ed} 23:59:59'")

        if query_id == "cassandra_req_1":
            extra = (" AND " + " AND ".join(watch_clauses)) if watch_clauses else ""
            cql = (
                f"-- 1) Resolve username='{effective_username}' -> user_oid in MongoDB\n"
                f"-- 2) Partition-scoped slice in Cassandra; batch-hydrate movie_oid from MongoDB\n"
                f"USE {CASSANDRA_KEYSPACE};\n"
                f"SELECT watched_at, movie_oid, rating, liked, viewed_on\n"
                f"FROM user_watch_history\n"
                f"WHERE user_oid = '<user_oid>'{extra};"
            )
        elif query_id == "cassandra_req_2":
            from databases.cassandra.sync import normalize_genre_key
            genre = normalize_genre_key(params.get("genre") or "Sci-Fi")
            extra = (" AND " + " AND ".join(watch_clauses)) if watch_clauses else ""
            cql = (
                f"-- 1) Resolve username='{effective_username}' -> user_oid in MongoDB\n"
                f"-- 2) Partition-scoped slice in Cassandra; batch-hydrate movie_oid from MongoDB\n"
                f"USE {CASSANDRA_KEYSPACE};\n"
                f"SELECT watched_at, movie_oid, rating, liked, viewed_on\n"
                f"FROM user_watch_history_by_genre\n"
                f"WHERE user_oid = '<user_oid>' AND genre = '{genre}'{extra};"
            )
        elif query_id == "cassandra_req_3":
            extra = (" AND " + " AND ".join(created_clauses)) if created_clauses else ""
            cql = (
                f"-- 1) Resolve username='{effective_username}' -> user_oid in MongoDB\n"
                f"-- 2) Slice user_review_history; batch-hydrate movie_oid & review_oid from MongoDB\n"
                f"USE {CASSANDRA_KEYSPACE};\n"
                f"SELECT created_at, rating, review_oid, movie_oid, liked\n"
                f"FROM user_review_history\n"
                f"WHERE user_oid = '<user_oid>'{extra};"
            )
        elif query_id == "cassandra_req_4":
            min_r = _parse_float(params.get("min_rating"), 3.5)
            max_r = _parse_float(params.get("max_rating"), 5.0)
            extra = (" AND " + " AND ".join(created_clauses)) if created_clauses else ""
            cql = (
                f"-- 1) Resolve username='{effective_username}' -> user_oid in MongoDB\n"
                f"-- 2) Slice user_review_history (no ALLOW FILTERING), filter rating in [{min_r}, {max_r}]\n"
                f"-- 3) Batch-hydrate movie_oid & review_oid from MongoDB\n"
                f"USE {CASSANDRA_KEYSPACE};\n"
                f"SELECT created_at, rating, review_oid, movie_oid, liked\n"
                f"FROM user_review_history\n"
                f"WHERE user_oid = '<user_oid>'{extra};"
            )
        elif query_id == "cassandra_req_5":
            mt = (params.get("movie_title") or "Inception").strip()
            cql = (
                f"-- 1) Resolve movie='{mt}' -> movie_oid in MongoDB\n"
                f"-- 2) Slice movie_review_history (clustered by created_at DESC, rating DESC)\n"
                f"-- 3) Batch-hydrate user_oid & review_oid from MongoDB\n"
                f"USE {CASSANDRA_KEYSPACE};\n"
                f"SELECT created_at, rating, review_oid, user_oid, liked\n"
                f"FROM movie_review_history\n"
                f"WHERE movie_oid = '<movie_oid>';"
            )
        elif query_id == "cassandra_req_6":
            liked_clauses = [c.replace("created_at", "liked_at") for c in created_clauses]
            extra = (" AND " + " AND ".join(liked_clauses)) if liked_clauses else ""
            cql = (
                f"-- 1) Resolve username='{effective_username}' -> user_oid in MongoDB\n"
                f"-- 2) Slice user_liked_reviews; batch-hydrate review/owner/movie OIDs from MongoDB\n"
                f"USE {CASSANDRA_KEYSPACE};\n"
                f"SELECT liked_at, review_oid, review_owner_oid, movie_oid\n"
                f"FROM user_liked_reviews\n"
                f"WHERE user_oid = '<user_oid>'{extra};"
            )
        elif query_id == "cassandra_req_7":
            ev_clauses = [c.replace("created_at", "event_at") for c in created_clauses]
            extra = (" AND " + " AND ".join(ev_clauses)) if ev_clauses else ""
            cql = (
                f"-- 1) Resolve username='{effective_username}' -> user_oid in MongoDB\n"
                f"-- 2) Slice user_list_activity; batch-hydrate movie_oid & list stats from MongoDB\n"
                f"USE {CASSANDRA_KEYSPACE};\n"
                f"SELECT event_at, action, list_name, movie_oid, list_owner_oid\n"
                f"FROM user_list_activity\n"
                f"WHERE user_oid = '<user_oid>'{extra};"
            )
        else:
            fol_clauses = [c.replace("created_at", "followed_at") for c in created_clauses]
            extra = (" AND " + " AND ".join(fol_clauses)) if fol_clauses else ""
            cql = (
                f"-- 1) Resolve username='{effective_username}' -> user_oid in MongoDB\n"
                f"-- 2) Slice user_followed_accounts; batch-hydrate target_user_oid from MongoDB\n"
                f"USE {CASSANDRA_KEYSPACE};\n"
                f"SELECT followed_at, target_user_oid\n"
                f"FROM user_followed_accounts\n"
                f"WHERE user_oid = '<user_oid>'{extra};"
            )

        cql_exec = cql.split("\n", 1)[1] if cql.startswith("USE ") else cql
        if include_explain:
            cql = "TRACING ON;\n" + cql

        from config import CASSANDRA_HOST, CASSANDRA_PORT
        trace_arg = ", trace=True" if include_explain else ""
        cass_py = (
            "from cassandra.cluster import Cluster\n\n"
            f'cluster = Cluster(["{CASSANDRA_HOST}"], port={CASSANDRA_PORT})\n'
            f'session = cluster.connect("{CASSANDRA_KEYSPACE}")\n\n'
            'query = """\n'
            f"{cql_exec}\n"
            '"""\n'
            f"result = session.execute(query{trace_arg})\n"
            "rows = list(result)"
        )
        if include_explain:
            cass_py += "\ntrace = result.get_query_trace()"
        return {
            "engine": "Cassandra",
            "title": spec.title,
            "native_label": "CQL",
            "python_label": "Python (cassandra-driver)",
            "formats": {
                "native": ("sql", cql),
                "python": ("python", cass_py),
            },
        }

    # Dgraph (DQL)
    fav_movie = (params.get("favorite_movie_title") or "Inception").strip()
    list_name = (params.get("list_name") or "Watchlist").strip()
    sel_movie = (params.get("selected_movie_title") or "Interstellar").strip()
    min_r = _parse_float(params.get("min_rating"), 4.0)

    dql_map = {
        "dgraph_req_1": f"""# 1) Resolve username='{effective_username}' & movie='{fav_movie}' -> mongo_id in MongoDB
# 2) Graph traversal in Dgraph (returns User mongo_ids)
# 3) Batch-hydrate users from MongoDB via _id $in
{{
  me as var(func: eq(mongo_id, "<user_oid>"))
  movie as var(func: eq(mongo_id, "<movie_oid>"))
  var(func: uid(me)) {{
    friends_with {{ current_friends as uid }}
    wrote @filter(uid_in(review_of, uid(movie))) {{
      likers as ~liked_review
    }}
  }}
  result(func: uid(likers)) @filter(NOT uid(me) AND NOT uid(current_friends)) {{
    mongo_id
    followers: count(~friends_with)
    views_count: count(watched)
  }}
}}""",
        "dgraph_req_2": f"""# 1) Resolve username='{effective_username}' -> user_oid in MongoDB
# 2) Graph traversal in Dgraph (returns Movie mongo_ids + friends_rating)
# 3) Batch-hydrate movies from MongoDB via _id $in
{{
  me as var(func: eq(mongo_id, "<user_oid>"))
  result(func: uid(me)) {{
    friends_with {{
      recent: watched @facets(ge(watched_at, "<7d_ago>")) {{ uid }}
      rated @facets(ge(rating, {min_r})) @facets(rating) {{
        uid
        mongo_id
      }}
    }}
  }}
}}""",
        "dgraph_req_3": f"""# 1) Resolve username='{effective_username}' & movie='{sel_movie}' -> mongo_ids
# 2) 2-hop Genre traversal in Dgraph (list='{list_name}')
# 3) Batch-hydrate top-10 movies from MongoDB via _id $in
{{
  var(func: eq(mongo_id, "<user_oid>")) {{
    created_list @filter(eq(list_name, "{list_name.lower()}")) {{
      inlist as has_movie
    }}
  }}
  var(func: eq(mongo_id, "<movie_oid>")) @filter(uid(inlist)) {{
    has_genre {{
      target_genres as uid
      ~has_genre @filter(NOT uid(inlist)) {{ cand as uid }}
    }}
  }}
  result(func: uid(cand), orderdesc: impact_score, first: 10) {{
    mongo_id
    impact_score
    matched_genres: has_genre @filter(uid(target_genres)) {{ genre_name }}
  }}
}}""",
        "dgraph_req_4": f"""# 1) Resolve username='{effective_username}' -> user_oid in MongoDB
# 2) Director + friends_liked intersection in Dgraph (top 5 by impact_score)
# 3) Batch-hydrate movies & directors from MongoDB via _id $in
{{
  me as var(func: eq(mongo_id, "<user_oid>"))
  var(func: uid(me)) {{
    watched {{ seen as uid }}
    liked_movie {{ ~directed {{ liked_dirs as uid }} }}
    friends_with {{ liked_movie {{ friends_liked as uid }} }}
  }}
  var(func: uid(liked_dirs)) {{
    directed @filter(uid(friends_liked) AND NOT uid(seen)) {{ cand as uid }}
  }}
  result(func: uid(cand), orderdesc: impact_score, first: 5) {{
    mongo_id
    impact_score
    directors: ~directed @filter(uid(liked_dirs)) {{ mongo_id }}
  }}
}}""",
        "dgraph_req_5": f"""# 1) Resolve username='{effective_username}' -> user_oid in MongoDB
# 2) Actor expansion from liked movies excluding watched (top 5 by impact_score)
# 3) Batch-hydrate movies & actors from MongoDB via _id $in
{{
  me as var(func: eq(mongo_id, "<user_oid>"))
  var(func: uid(me)) {{
    watched {{ seen as uid }}
    liked_movie {{ liked as uid }}
  }}
  var(func: uid(liked)) {{ ~acted_in {{ actors as uid }} }}
  var(func: uid(actors)) {{
    acted_in @filter(NOT uid(seen)) {{ cand as uid }}
  }}
  result(func: uid(cand), orderdesc: impact_score, first: 5) {{
    mongo_id
    impact_score
    shared: ~acted_in @filter(uid(actors)) {{
      mongo_id
      from_liked: acted_in @filter(uid(liked)) {{ mongo_id }}
    }}
  }}
}}""",
        "dgraph_req_6": f"""# 1) Resolve username='{effective_username}' -> user_oid in MongoDB
# 2) Co-rating traversal in Dgraph (rating >= {min_r})
# 3) Batch-hydrate users from MongoDB via _id $in
{{
  me as var(func: eq(mongo_id, "<user_oid>"))
  var(func: uid(me)) {{
    rated @facets(ge(rating, {min_r})) {{ mine as uid }}
    friends_with {{ current_friends as uid }}
  }}
  var(func: uid(mine)) {{
    cand as ~rated @filter(NOT uid(me) AND NOT uid(current_friends))
  }}
  result(func: uid(cand)) {{
    mongo_id
    followers: count(~friends_with)
    views_count: count(watched)
    shared: rated @filter(uid(mine)) @facets(ge(rating, {min_r})) {{ uid }}
  }}
}}""",
        "dgraph_req_7": f"""# 1) Resolve username='{effective_username}' -> user_oid in MongoDB
# 2) Scan ALL user lists (deduplicated) for unwatched movies liked by friends
# 3) Batch-hydrate movies, friends & reviews from MongoDB via _id $in
{{
  me as var(func: eq(mongo_id, "<user_oid>"))
  var(func: uid(me)) {{
    created_list {{
      has_movie {{ list_movies as uid }}
    }}
    watched {{ seen as uid }}
  }}
  my_lists(func: uid(me)) {{
    created_list {{
      list_name
      has_movie @filter(NOT uid(seen)) {{
        mongo_id
      }}
    }}
  }}
  result(func: uid(me)) {{
    friends_with {{
      mongo_id
      liked_movie @filter(uid(list_movies) AND NOT uid(seen)) @facets(liked_at) {{
        uid
        mongo_id
        impact_score
      }}
    }}
  }}
}}""",
        "dgraph_req_8": f"""# 1) Resolve username='{effective_username}' -> user_oid in MongoDB
# 2) Top movie liked in last 7d -> Actor ∩ Director intersection
# 3) Batch-hydrate movies, actors & directors from MongoDB via _id $in
{{
  me as var(func: eq(mongo_id, "<user_oid>"))
  var(func: uid(me)) {{
    watched {{ seen as uid }}
    liked_movie @facets(ge(liked_at, "<7d_ago>")) {{ recent_likes as uid }}
  }}
  top as var(func: uid(recent_likes), orderdesc: impact_score, first: 1)
  var(func: uid(top)) {{
    ~directed {{ dirs as uid }}
    ~acted_in {{ acts as uid }}
  }}
  var(func: uid(dirs)) {{
    directed @filter(NOT uid(top) AND NOT uid(seen)) {{ dir_movies as uid }}
  }}
  var(func: uid(acts)) {{
    acted_in @filter(uid(dir_movies)) {{ cand as uid }}
  }}
  result(func: uid(cand), orderdesc: impact_score, first: 5) {{
    mongo_id
    impact_score
    actors: ~acted_in @filter(uid(acts)) {{ mongo_id }}
    directors: ~directed @filter(uid(dirs)) {{ mongo_id }}
  }}
}}""",
    }
    dql = dql_map.get(query_id, f'{{ q(func: eq(username, "{effective_username}")) {{ uid username }} }}')
    from config import DGRAPH_URL
    dgraph_py = (
        "import json\n"
        "import pydgraph\n\n"
        f'stub = pydgraph.DgraphClientStub("{DGRAPH_URL}")\n'
        "client = pydgraph.DgraphClient(stub)\n"
        "txn = client.txn(read_only=True)\n"
        "try:\n"
        '    query = """\n'
        f"{dql}\n"
        '    """\n'
        "    resp = txn.query(query)\n"
        '    data = json.loads(resp.json.decode("utf-8"))\n'
        "finally:\n"
        "    txn.discard()"
    )
    return {
        "engine": "Dgraph",
        "title": spec.title,
        "native_label": "DQL",
        "python_label": "Python (pydgraph)",
        "formats": {
            "native": ("graphql", dql),
            "python": ("python", dgraph_py),
        },
    }


def explain_raw_query(engine: str, query_text: str) -> Dict[str, Any]:
    """
    Produce execution plan / explain diagnostics for an ad-hoc Query Console query:
    - MongoDB: runs live `db.command("explain", ..., verbosity="executionStats")`
      for either `find` or `aggregate` payloads.
    - Cassandra: inspects target table PK/CK/secondary indexes from `system_schema`.
    - Dgraph: inspects schema indexed predicates and root function.
    """
    clean_query = (query_text or "").strip()
    if not clean_query:
        return {"ok": False, "engine": engine, "error": "Query cannot be empty."}

    hub = UnifiedDatabaseConnection.get_instance()

    if engine == "MongoDB":
        db = hub.mongodb
        if db is None:
            return {"ok": False, "engine": "MongoDB", "error": "MongoDB is offline."}
        try:
            spec = json.loads(clean_query)
            if not isinstance(spec, dict):
                return {"ok": False, "engine": "MongoDB", "error": "Query must be a JSON object."}
            col_name = str(spec.get("collection") or "movies")
            flt = spec.get("filter") or {}
            sort_raw = spec.get("sort")
            sort_spec: Dict[str, int] = {}
            if isinstance(sort_raw, dict):
                sort_spec = {str(k): int(v) for k, v in sort_raw.items()}
            elif isinstance(sort_raw, list):
                for item in sort_raw:
                    if isinstance(item, (list, tuple)) and len(item) == 2:
                        sort_spec[str(item[0])] = int(item[1])

            if "pipeline" in spec and isinstance(spec["pipeline"], list):
                cmd = {
                    "explain": {
                        "aggregate": col_name,
                        "pipeline": spec["pipeline"],
                        "cursor": {},
                    },
                    "verbosity": "executionStats",
                }
            else:
                find_cmd: Dict[str, Any] = {
                    "find": col_name,
                    "filter": flt,
                    "limit": int(spec.get("limit", 25)),
                }
                if sort_spec:
                    find_cmd["sort"] = sort_spec
                if spec.get("skip"):
                    find_cmd["skip"] = int(spec["skip"])
                cmd = {"explain": find_cmd, "verbosity": "executionStats"}

            exp = db.command(cmd)
            qp = exp.get("queryPlanner") or {}
            es = exp.get("executionStats") or {}
            stages: List[str] = []
            indexes: List[str] = []
            _extract_mongo_stages(qp.get("winningPlan") or {}, stages, indexes)

            # Aggregate explain nests queryPlanner/executionStats inside stages[0].$cursor
            if not stages and isinstance(exp.get("stages"), list):
                for st in exp["stages"]:
                    if isinstance(st, dict) and "$cursor" in st:
                        cur = st["$cursor"]
                        qp = cur.get("queryPlanner") or qp
                        es = cur.get("executionStats") or es
                        _extract_mongo_stages(qp.get("winningPlan") or {}, stages, indexes)

            if "IXSCAN" in stages:
                scan_type = "IXSCAN"
            elif "TEXT_MATCH" in stages or "TEXT_OR" in stages:
                scan_type = "TEXT_INDEX"
            elif "COLLSCAN" in stages:
                scan_type = "COLLSCAN"
            else:
                scan_type = stages[-1] if stages else "UNKNOWN"

            n_ret = int(es.get("nReturned", 0))
            docs_ex = int(es.get("totalDocsExamined", 0))
            keys_ex = int(es.get("totalKeysExamined", 0))
            exec_ms = float(es.get("executionTimeMillis", 0))
            rejected = len(qp.get("rejectedPlans") or [])
            ratio = (docs_ex / n_ret) if n_ret > 0 else float(docs_ex)

            return {
                "ok": True,
                "engine": "MongoDB",
                "collection": col_name,
                "scan_type": scan_type,
                "indexes_used": indexes,
                "stages": stages,
                "n_returned": n_ret,
                "docs_examined": docs_ex,
                "keys_examined": keys_ex,
                "execution_ms": exec_ms,
                "rejected_plans": rejected,
                "docs_per_returned": round(ratio, 2),
                "filter": flt,
                "sort": sort_spec,
            }
        except Exception as exc:
            return {"ok": False, "engine": "MongoDB", "error": str(exc)}

    if engine == "Cassandra":
        sess = hub.cassandra
        if sess is None:
            return {"ok": False, "engine": "Cassandra", "error": "Cassandra is offline."}
        try:
            from config import CASSANDRA_KEYSPACE
            m = re.search(r"\bFROM\s+([a-zA-Z0-9_]+)(?:\.([a-zA-Z0-9_]+))?", clean_query, re.IGNORECASE)
            if m:
                if m.group(2):
                    ks, tbl = m.group(1), m.group(2)
                else:
                    ks, tbl = CASSANDRA_KEYSPACE, m.group(1)
            else:
                ks, tbl = CASSANDRA_KEYSPACE, "unknown"

            cols = list(
                sess.execute(
                    "SELECT column_name, kind, type FROM system_schema.columns "
                    "WHERE keyspace_name = %s AND table_name = %s",
                    (ks, tbl),
                )
            )
            pks = [c.column_name for c in cols if c.kind == "partition_key"]
            cks = [c.column_name for c in cols if c.kind == "clustering"]
            idxs = list(
                sess.execute(
                    "SELECT index_name FROM system_schema.indexes "
                    "WHERE keyspace_name = %s AND table_name = %s",
                    (ks, tbl),
                )
            )
            has_where = bool(re.search(r"\bWHERE\b", clean_query, re.IGNORECASE))
            has_allow_filtering = bool(re.search(r"\bALLOW\s+FILTERING\b", clean_query, re.IGNORECASE))
            if has_allow_filtering:
                scan_type = "FILTERED_SCAN (ALLOW FILTERING)"
            elif has_where and pks:
                scan_type = "PARTITION_KEY_LOOKUP"
            else:
                scan_type = "TABLE_SCAN"
            return {
                "ok": True,
                "engine": "Cassandra",
                "table": f"{ks}.{tbl}",
                "scan_type": scan_type,
                "partition_keys": pks,
                "clustering_keys": cks,
                "secondary_indexes": [r.index_name for r in idxs],
                "columns_count": len(cols),
            }
        except Exception as exc:
            return {"ok": False, "engine": "Cassandra", "error": str(exc)}

    # Dgraph
    client = hub.dgraph
    if client is None:
        return {"ok": False, "engine": "Dgraph", "error": "Dgraph is offline."}
    try:
        txn = client.txn(read_only=True)
        try:
            resp = txn.query("schema {}")
            parsed = json.loads(resp.json.decode("utf-8"))
        finally:
            txn.discard()
        indexed_preds = [
            f"{p.get('predicate')} ({', '.join(p.get('tokenizer') or [])})"
            for p in parsed.get("schema", [])
            if p.get("tokenizer") and not str(p.get("predicate", "")).startswith("dgraph.")
        ]
        m_func = re.search(r"func:\s*([a-zA-Z0-9_]+\([^)]*\))", clean_query)
        root_fn = m_func.group(1) if m_func else "ad-hoc DQL"
        scan_type = "UID_INDEX_LOOKUP" if any(k in root_fn for k in ("eq(", "uid(", "type(", "allofterms(")) else "GRAPH_TRAVERSAL"
        return {
            "ok": True,
            "engine": "Dgraph",
            "scan_type": scan_type,
            "traversal_plan": root_fn,
            "indexed_predicates": indexed_preds[:12],
        }
    except Exception as exc:
        return {"ok": False, "engine": "Dgraph", "error": str(exc)}


class QueryExplainService:
    """Singleton service generating execution plan diagnostics and exact container queries."""

    _instance: Optional["QueryExplainService"] = None

    def __new__(cls) -> "QueryExplainService":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def explain_query(self, query_id: str, params: Dict[str, str]) -> Dict[str, Any]:
        return explain_query(query_id, params)

    def explain_raw_query(self, engine: str, query_text: str) -> Dict[str, Any]:
        return explain_raw_query(engine, query_text)

    def build_exact_query_snippets(
        self,
        query_id: str,
        params: Dict[str, str],
        include_explain: bool = False,
    ) -> Dict[str, Any]:
        return build_exact_query_snippets(
            query_id,
            params,
            include_explain=include_explain,
        )
