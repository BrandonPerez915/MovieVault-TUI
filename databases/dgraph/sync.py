"""
MongoDB -> Dgraph Graph Synchronization Service (`databases/dgraph/sync.py`).

Maintains the minimal graph projection in Dgraph using atomic Upsert Blocks
keyed by `mongo_id` (MongoDB ObjectId hex string). Never duplicates rich
MongoDB fields into Dgraph, and fails silently whenever Dgraph is offline.
"""

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pydgraph
from pymongo.database import Database

from databases.dgraph.connection import DgraphConnection
from databases.dgraph.schema import DgraphSchema
from services.logger import log_info, log_warning


def _esc(value: str) -> str:
    """Escapes a string literal for Dgraph RDF N-Quads."""
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "")
    )


def _iso_utc(dt: Optional[datetime] = None) -> str:
    """Formats a datetime in UTC ISO-8601 for Dgraph datetime facets."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    elif dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def list_mongo_id(user_oid: str, list_name: str) -> str:
    """Deterministic `mongo_id` key for an embedded MongoDB user list."""
    return f"list:{str(user_oid).strip()}:{str(list_name).strip().lower()}"


def genre_mongo_id(genre_name: str) -> str:
    """Deterministic `mongo_id` key for a Genre graph node."""
    return f"genre:{str(genre_name).strip().lower()}"


class DgraphSyncService:
    """Singleton service that projects MongoDB entities and edges into Dgraph."""

    _instance: Optional["DgraphSyncService"] = None
    _schema_applied: bool = False

    def __new__(cls) -> "DgraphSyncService":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def _get_client(self) -> Optional[pydgraph.DgraphClient]:
        try:
            conn = DgraphConnection()
            if conn.initialized and conn.client is not None:
                return conn.client
        except Exception:
            pass
        return None

    def ensure_schema(self, client: Optional[pydgraph.DgraphClient] = None) -> bool:
        """Applies the optimized Dgraph schema once per process when Dgraph is online."""
        active = client or self._get_client()
        if active is None:
            return False
        if self._schema_applied and client is None:
            return True
        try:
            DgraphSchema.create_schema(active)
            self._schema_applied = True
            return True
        except Exception as exc:
            log_warning(f"Dgraph schema setup failed: {exc}")
            return False

    def _upsert(
        self,
        query: str,
        set_nquads: str = "",
        del_nquads: str = "",
        cond: str = "",
        client: Optional[pydgraph.DgraphClient] = None,
    ) -> bool:
        active = client or self._get_client()
        if active is None:
            return False
        txn = active.txn()
        try:
            mutations = []
            if set_nquads:
                mutations.append(
                    txn.create_mutation(set_nquads=set_nquads, cond=cond or None)
                )
            if del_nquads:
                mutations.append(
                    txn.create_mutation(del_nquads=del_nquads, cond=cond or None)
                )
            if not mutations:
                return False
            request = txn.create_request(
                query=query,
                mutations=mutations,
                commit_now=True,
            )
            txn.do_request(request)
            return True
        except Exception as exc:
            log_warning(f"Dgraph upsert failed: {exc}")
            return False
        finally:
            txn.discard()

    # ------------------------------------------------------------------
    # NODE UPSERTS
    # ------------------------------------------------------------------

    def sync_user(
        self, user_oid: str, client: Optional[pydgraph.DgraphClient] = None
    ) -> bool:
        uid_str = str(user_oid).strip()
        if not uid_str:
            return False
        q = f'query {{ u as var(func: eq(mongo_id, "{_esc(uid_str)}")) }}'
        nquads = (
            f'uid(u) <dgraph.type> "User" .\n'
            f'uid(u) <mongo_id> "{_esc(uid_str)}" .\n'
        )
        return self._upsert(q, set_nquads=nquads, client=client)

    def sync_movie(
        self,
        movie_oid: str,
        impact_score: float = 0.0,
        director_oids: Optional[Iterable[str]] = None,
        actor_oids: Optional[Iterable[str]] = None,
        genres: Optional[Iterable[str]] = None,
        client: Optional[pydgraph.DgraphClient] = None,
    ) -> bool:
        m_id = str(movie_oid).strip()
        if not m_id:
            return False

        dirs = [str(d).strip() for d in (director_oids or []) if str(d).strip()]
        acts = [str(a).strip() for a in (actor_oids or []) if str(a).strip()]
        gnrs = [str(g).strip() for g in (genres or []) if str(g).strip()]

        q_lines = [f'm as var(func: eq(mongo_id, "{_esc(m_id)}"))']
        nq_lines = [
            'uid(m) <dgraph.type> "Movie" .',
            f'uid(m) <mongo_id> "{_esc(m_id)}" .',
            f'uid(m) <impact_score> "{float(impact_score or 0.0)}"^^<xs:float> .',
        ]

        for idx, d_id in enumerate(dirs):
            var = f"d{idx}"
            q_lines.append(f'{var} as var(func: eq(mongo_id, "{_esc(d_id)}"))')
            nq_lines.append(f'uid({var}) <dgraph.type> "Director" .')
            nq_lines.append(f'uid({var}) <mongo_id> "{_esc(d_id)}" .')
            nq_lines.append(f"uid({var}) <directed> uid(m) .")

        for idx, a_id in enumerate(acts):
            var = f"a{idx}"
            q_lines.append(f'{var} as var(func: eq(mongo_id, "{_esc(a_id)}"))')
            nq_lines.append(f'uid({var}) <dgraph.type> "Actor" .')
            nq_lines.append(f'uid({var}) <mongo_id> "{_esc(a_id)}" .')
            nq_lines.append(f"uid({var}) <acted_in> uid(m) .")

        for idx, g_name in enumerate(gnrs):
            var = f"g{idx}"
            g_id = genre_mongo_id(g_name)
            q_lines.append(f'{var} as var(func: eq(mongo_id, "{_esc(g_id)}"))')
            nq_lines.append(f'uid({var}) <dgraph.type> "Genre" .')
            nq_lines.append(f'uid({var}) <mongo_id> "{_esc(g_id)}" .')
            nq_lines.append(f'uid({var}) <genre_name> "{_esc(g_name.lower())}" .')
            nq_lines.append(f"uid(m) <has_genre> uid({var}) .")

        query = "query {\n  " + "\n  ".join(q_lines) + "\n}"
        return self._upsert(query, set_nquads="\n".join(nq_lines) + "\n", client=client)

    # ------------------------------------------------------------------
    # INTERACTION EDGE UPSERTS
    # ------------------------------------------------------------------

    def sync_follow(
        self,
        user_oid: str,
        target_oid: str,
        active: bool = True,
        client: Optional[pydgraph.DgraphClient] = None,
    ) -> bool:
        u_id, t_id = str(user_oid).strip(), str(target_oid).strip()
        if not u_id or not t_id or u_id == t_id:
            return False
        q = (
            "query {\n"
            f'  u as var(func: eq(mongo_id, "{_esc(u_id)}"))\n'
            f'  t as var(func: eq(mongo_id, "{_esc(t_id)}"))\n'
            "}"
        )
        if active:
            nquads = (
                'uid(u) <dgraph.type> "User" .\n'
                f'uid(u) <mongo_id> "{_esc(u_id)}" .\n'
                'uid(t) <dgraph.type> "User" .\n'
                f'uid(t) <mongo_id> "{_esc(t_id)}" .\n'
                "uid(u) <friends_with> uid(t) .\n"
            )
            return self._upsert(q, set_nquads=nquads, client=client)
        return self._upsert(
            q,
            del_nquads="uid(u) <friends_with> uid(t) .\n",
            cond="@if(gt(len(u), 0) AND gt(len(t), 0))",
            client=client,
        )

    def sync_watched(
        self,
        user_oid: str,
        movie_oid: str,
        watched_at: Optional[datetime] = None,
        active: bool = True,
        client: Optional[pydgraph.DgraphClient] = None,
    ) -> bool:
        u_id, m_id = str(user_oid).strip(), str(movie_oid).strip()
        if not u_id or not m_id:
            return False
        q = (
            "query {\n"
            f'  u as var(func: eq(mongo_id, "{_esc(u_id)}"))\n'
            f'  m as var(func: eq(mongo_id, "{_esc(m_id)}"))\n'
            "}"
        )
        if active:
            ts = _iso_utc(watched_at)
            nquads = (
                'uid(u) <dgraph.type> "User" .\n'
                f'uid(u) <mongo_id> "{_esc(u_id)}" .\n'
                'uid(m) <dgraph.type> "Movie" .\n'
                f'uid(m) <mongo_id> "{_esc(m_id)}" .\n'
                f"uid(u) <watched> uid(m) (watched_at={ts}) .\n"
            )
            return self._upsert(q, set_nquads=nquads, client=client)
        return self._upsert(
            q,
            del_nquads="uid(u) <watched> uid(m) .\n",
            cond="@if(gt(len(u), 0) AND gt(len(m), 0))",
            client=client,
        )

    def sync_liked_movie(
        self,
        user_oid: str,
        movie_oid: str,
        liked_at: Optional[datetime] = None,
        active: bool = True,
        client: Optional[pydgraph.DgraphClient] = None,
    ) -> bool:
        u_id, m_id = str(user_oid).strip(), str(movie_oid).strip()
        if not u_id or not m_id:
            return False
        q = (
            "query {\n"
            f'  u as var(func: eq(mongo_id, "{_esc(u_id)}"))\n'
            f'  m as var(func: eq(mongo_id, "{_esc(m_id)}"))\n'
            "}"
        )
        if active:
            ts = _iso_utc(liked_at)
            nquads = (
                'uid(u) <dgraph.type> "User" .\n'
                f'uid(u) <mongo_id> "{_esc(u_id)}" .\n'
                'uid(m) <dgraph.type> "Movie" .\n'
                f'uid(m) <mongo_id> "{_esc(m_id)}" .\n'
                f"uid(u) <liked_movie> uid(m) (liked_at={ts}) .\n"
            )
            return self._upsert(q, set_nquads=nquads, client=client)
        return self._upsert(
            q,
            del_nquads="uid(u) <liked_movie> uid(m) .\n",
            cond="@if(gt(len(u), 0) AND gt(len(m), 0))",
            client=client,
        )

    def sync_review(
        self,
        review_oid: str,
        user_oid: str,
        movie_oid: str,
        rating: float,
        created_at: Optional[datetime] = None,
        client: Optional[pydgraph.DgraphClient] = None,
    ) -> bool:
        r_id, u_id, m_id = (
            str(review_oid).strip(),
            str(user_oid).strip(),
            str(movie_oid).strip(),
        )
        if not r_id or not u_id or not m_id:
            return False
        ts = _iso_utc(created_at)
        q = (
            "query {\n"
            f'  u as var(func: eq(mongo_id, "{_esc(u_id)}"))\n'
            f'  m as var(func: eq(mongo_id, "{_esc(m_id)}"))\n'
            f'  r as var(func: eq(mongo_id, "{_esc(r_id)}"))\n'
            "}"
        )
        nquads = (
            'uid(u) <dgraph.type> "User" .\n'
            f'uid(u) <mongo_id> "{_esc(u_id)}" .\n'
            'uid(m) <dgraph.type> "Movie" .\n'
            f'uid(m) <mongo_id> "{_esc(m_id)}" .\n'
            'uid(r) <dgraph.type> "Review" .\n'
            f'uid(r) <mongo_id> "{_esc(r_id)}" .\n'
            "uid(u) <wrote> uid(r) .\n"
            "uid(r) <review_of> uid(m) .\n"
            f"uid(u) <rated> uid(m) (rating={float(rating)}) .\n"
            f"uid(u) <watched> uid(m) (watched_at={ts}) .\n"
        )
        return self._upsert(q, set_nquads=nquads, client=client)

    def sync_liked_review(
        self,
        user_oid: str,
        review_oid: str,
        active: bool = True,
        client: Optional[pydgraph.DgraphClient] = None,
    ) -> bool:
        u_id, r_id = str(user_oid).strip(), str(review_oid).strip()
        if not u_id or not r_id:
            return False
        q = (
            "query {\n"
            f'  u as var(func: eq(mongo_id, "{_esc(u_id)}"))\n'
            f'  r as var(func: eq(mongo_id, "{_esc(r_id)}"))\n'
            "}"
        )
        if active:
            nquads = (
                'uid(u) <dgraph.type> "User" .\n'
                f'uid(u) <mongo_id> "{_esc(u_id)}" .\n'
                'uid(r) <dgraph.type> "Review" .\n'
                f'uid(r) <mongo_id> "{_esc(r_id)}" .\n'
                "uid(u) <liked_review> uid(r) .\n"
            )
            return self._upsert(q, set_nquads=nquads, client=client)
        return self._upsert(
            q,
            del_nquads="uid(u) <liked_review> uid(r) .\n",
            cond="@if(gt(len(u), 0) AND gt(len(r), 0))",
            client=client,
        )

    def sync_list_movie(
        self,
        user_oid: str,
        list_name: str,
        movie_oid: str,
        active: bool = True,
        client: Optional[pydgraph.DgraphClient] = None,
    ) -> bool:
        u_id = str(user_oid).strip()
        m_id = str(movie_oid).strip()
        clean_list = str(list_name).strip()
        if not u_id or not m_id or not clean_list:
            return False
        l_id = list_mongo_id(u_id, clean_list)
        q = (
            "query {\n"
            f'  u as var(func: eq(mongo_id, "{_esc(u_id)}"))\n'
            f'  l as var(func: eq(mongo_id, "{_esc(l_id)}"))\n'
            f'  m as var(func: eq(mongo_id, "{_esc(m_id)}"))\n'
            "}"
        )
        if active:
            nquads = (
                'uid(u) <dgraph.type> "User" .\n'
                f'uid(u) <mongo_id> "{_esc(u_id)}" .\n'
                'uid(l) <dgraph.type> "MovieList" .\n'
                f'uid(l) <mongo_id> "{_esc(l_id)}" .\n'
                f'uid(l) <list_name> "{_esc(clean_list.lower())}" .\n'
                'uid(m) <dgraph.type> "Movie" .\n'
                f'uid(m) <mongo_id> "{_esc(m_id)}" .\n'
                "uid(u) <created_list> uid(l) .\n"
                "uid(l) <has_movie> uid(m) .\n"
            )
            return self._upsert(q, set_nquads=nquads, client=client)
        return self._upsert(
            q,
            del_nquads="uid(l) <has_movie> uid(m) .\n",
            cond="@if(gt(len(l), 0) AND gt(len(m), 0))",
            client=client,
        )

    # ------------------------------------------------------------------
    # BULK BOOTSTRAP SYNC FROM MONGODB -> DGRAPH
    # ------------------------------------------------------------------

    def sync_from_mongodb(
        self,
        db: Database,
        client: Optional[pydgraph.DgraphClient] = None,
    ) -> Tuple[int, int, int]:
        """
        Idempotently projects existing MongoDB `movies`, `users`, and `reviews`
        into Dgraph using only `mongo_id` references and graph edges.
        Returns `(movies_synced, users_synced, reviews_synced)`.
        """
        active = client or self._get_client()
        if active is None or db is None:
            return 0, 0, 0

        self.ensure_schema(active)

        movies_synced = 0
        users_synced = 0
        reviews_synced = 0

        # 1. Movies + Directors + Actors + Genres
        for m in db["movies"].find(
            {},
            {"_id": 1, "impact_score": 1, "directors": 1, "cast": 1, "genres": 1},
        ):
            m_id = str(m["_id"])
            dir_ids = [
                str(d["id"])
                for d in (m.get("directors") or [])
                if isinstance(d, dict) and d.get("id")
            ]
            act_ids = [
                str(a["id"])
                for a in (m.get("cast") or [])
                if isinstance(a, dict) and a.get("id")
            ]
            genres = [str(g) for g in (m.get("genres") or []) if g]
            if self.sync_movie(
                m_id,
                impact_score=float(m.get("impact_score") or 0.0),
                director_oids=dir_ids,
                actor_oids=act_ids,
                genres=genres,
                client=active,
            ):
                movies_synced += 1

        # Build username -> user_oid map
        username_to_oid: Dict[str, str] = {}
        user_docs = list(
            db["users"].find(
                {},
                {
                    "_id": 1,
                    "username": 1,
                    "following": 1,
                    "watched_movies": 1,
                    "liked_movies": 1,
                    "lists": 1,
                },
            )
        )
        for u in user_docs:
            uname = str(u.get("username") or "").strip().lower()
            if uname:
                username_to_oid[uname] = str(u["_id"])

        # 2. Users + follows + watched + liked_movies + lists
        for u in user_docs:
            u_id = str(u["_id"])
            if self.sync_user(u_id, client=active):
                users_synced += 1
            for target_uname in u.get("following") or []:
                t_id = username_to_oid.get(str(target_uname).strip().lower())
                if t_id and t_id != u_id:
                    self.sync_follow(u_id, t_id, active=True, client=active)
            for wm in u.get("watched_movies") or []:
                m_oid = wm.get("id") if isinstance(wm, dict) else None
                if m_oid:
                    self.sync_watched(u_id, str(m_oid), active=True, client=active)
            for lm in u.get("liked_movies") or []:
                m_oid = lm.get("id") if isinstance(lm, dict) else None
                if m_oid:
                    self.sync_liked_movie(u_id, str(m_oid), active=True, client=active)
            for lst in u.get("lists") or []:
                lname = str(lst.get("name") or "").strip() if isinstance(lst, dict) else ""
                if not lname:
                    continue
                for lm in lst.get("movies") or []:
                    m_oid = lm.get("id") if isinstance(lm, dict) else None
                    if m_oid:
                        self.sync_list_movie(
                            u_id, lname, str(m_oid), active=True, client=active
                        )

        # 3. Reviews + ratings + liked_reviews
        for r in db["reviews"].find(
            {},
            {"_id": 1, "owner": 1, "user": 1, "movie": 1, "rating": 1, "created_at": 1, "liked_by": 1},
        ):
            r_id = str(r["_id"])
            u_obj = r.get("owner") or r.get("user") or {}
            m_obj = r.get("movie") or {}
            u_id = str(u_obj.get("id") or "") or username_to_oid.get(
                str(u_obj.get("username") or "").strip().lower(), ""
            )
            m_id = str(m_obj.get("id") or "")
            if not u_id or not m_id:
                continue
            created_at = r.get("created_at")
            dt = created_at if isinstance(created_at, datetime) else None
            if self.sync_review(
                r_id,
                u_id,
                m_id,
                rating=float(r.get("rating") or 0.0),
                created_at=dt,
                client=active,
            ):
                reviews_synced += 1
            for liker_uname in r.get("liked_by") or []:
                liker_id = username_to_oid.get(str(liker_uname).strip().lower())
                if liker_id:
                    self.sync_liked_review(liker_id, r_id, active=True, client=active)

        log_info(
            f"Dgraph bootstrap sync completed: "
            f"{movies_synced} movies, {users_synced} users, {reviews_synced} reviews"
        )
        return movies_synced, users_synced, reviews_synced
