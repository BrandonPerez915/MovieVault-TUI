"""
MongoDB -> Apache Cassandra Activity Sync Service (`databases/cassandra/sync.py`).

Records time-series user activity into Cassandra storing ONLY MongoDB ObjectId
references and minimal event fields (timestamps, rating, liked, viewed_on,
genre, action, list_name). Fails silently whenever Cassandra is offline.
"""

from datetime import datetime, timedelta, timezone
import hashlib
from typing import Dict, Iterable, List, Optional, Tuple
import uuid

from cassandra.cluster import Session
from pymongo.database import Database

from config import CASSANDRA_KEYSPACE
from databases.cassandra.connection import CassandraConnection
from databases.cassandra.schema import CassandraSchema
from services.logger import log_info, log_warning


def _utc_dt(dt: Optional[datetime] = None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def normalize_genre_key(genre: str) -> str:
    """Normalizes a genre name for Cassandra partition keys (handles Sci-Fi aliases)."""
    clean = str(genre or "").strip().lower()
    if clean in ("sci-fi", "scifi", "sci fi", "science fiction"):
        return "science fiction"
    return clean


class CassandraSyncService:
    """Singleton service that logs user activity events into Cassandra."""

    _instance: Optional["CassandraSyncService"] = None
    _schema_applied: bool = False

    def __new__(cls) -> "CassandraSyncService":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def _get_session(self) -> Optional[Session]:
        try:
            conn = CassandraConnection()
            if conn.initialized and conn.session is not None:
                return conn.session
        except Exception:
            pass
        return None

    def ensure_schema(
        self,
        session: Optional[Session] = None,
        keyspace: str = CASSANDRA_KEYSPACE,
    ) -> bool:
        """Applies the Cassandra keyspace & tables once per process when online."""
        active = session or self._get_session()
        if active is None:
            return False
        if self._schema_applied and session is None:
            return True
        try:
            CassandraSchema.create_schema(active, keyspace=keyspace)
            self._schema_applied = True
            return True
        except Exception as exc:
            log_warning(f"Cassandra schema setup failed: {exc}")
            return False

    def _ready_session(
        self, session: Optional[Session] = None
    ) -> Optional[Session]:
        active = session or self._get_session()
        if active is None:
            return None
        if not self._schema_applied:
            self.ensure_schema(active)
        return active

    # ------------------------------------------------------------------
    # EVENT LOGGERS
    # ------------------------------------------------------------------

    def log_watch(
        self,
        user_oid: str,
        movie_oid: str,
        genres: Optional[Iterable[str]] = None,
        rating: float = 0.0,
        liked: bool = False,
        viewed_on: str = "Streaming",
        watched_at: Optional[datetime] = None,
        session: Optional[Session] = None,
    ) -> bool:
        active = self._ready_session(session)
        u_id, m_id = str(user_oid).strip(), str(movie_oid).strip()
        if active is None or not u_id or not m_id:
            return False
        ts = _utc_dt(watched_at)
        ks = CASSANDRA_KEYSPACE
        try:
            active.execute(
                f"INSERT INTO {ks}.user_watch_history "
                "(user_oid, watched_at, movie_oid, rating, liked, viewed_on) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (u_id, ts, m_id, float(rating or 0.0), bool(liked), str(viewed_on or "Streaming")),
            )
            seen_genres = set()
            for g in genres or []:
                g_key = normalize_genre_key(g)
                if g_key and g_key not in seen_genres:
                    seen_genres.add(g_key)
                    active.execute(
                        f"INSERT INTO {ks}.user_watch_history_by_genre "
                        "(user_oid, genre, watched_at, movie_oid, rating, liked, viewed_on) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (
                            u_id,
                            g_key,
                            ts,
                            m_id,
                            float(rating or 0.0),
                            bool(liked),
                            str(viewed_on or "Streaming"),
                        ),
                    )
            return True
        except Exception as exc:
            log_warning(f"Cassandra log_watch failed: {exc}")
            return False

    def delete_watch(
        self,
        user_oid: str,
        movie_oid: str,
        genres: Optional[Iterable[str]] = None,
        session: Optional[Session] = None,
    ) -> bool:
        """Deletes all watch log entries for `(user_oid, movie_oid)` in Cassandra."""
        active = self._ready_session(session)
        u_id, m_id = str(user_oid).strip(), str(movie_oid).strip()
        if active is None or not u_id or not m_id:
            return False
        ks = CASSANDRA_KEYSPACE
        try:
            rows = active.execute(
                f"SELECT watched_at, movie_oid FROM {ks}.user_watch_history WHERE user_oid = %s",
                (u_id,),
            )
            for row in rows:
                if str(getattr(row, "movie_oid", "") or "") == m_id:
                    active.execute(
                        f"DELETE FROM {ks}.user_watch_history "
                        "WHERE user_oid = %s AND watched_at = %s AND movie_oid = %s",
                        (u_id, row.watched_at, m_id),
                    )
            seen_genres = set()
            for g in genres or []:
                g_key = normalize_genre_key(g)
                if g_key and g_key not in seen_genres:
                    seen_genres.add(g_key)
                    g_rows = active.execute(
                        f"SELECT watched_at, movie_oid FROM {ks}.user_watch_history_by_genre "
                        "WHERE user_oid = %s AND genre = %s",
                        (u_id, g_key),
                    )
                    for grow in g_rows:
                        if str(getattr(grow, "movie_oid", "") or "") == m_id:
                            active.execute(
                                f"DELETE FROM {ks}.user_watch_history_by_genre "
                                "WHERE user_oid = %s AND genre = %s AND watched_at = %s AND movie_oid = %s",
                                (u_id, g_key, grow.watched_at, m_id),
                            )
            return True
        except Exception as exc:
            log_warning(f"Cassandra delete_watch failed: {exc}")
            return False

    def update_watch_liked(
        self,
        user_oid: str,
        movie_oid: str,
        liked: bool,
        genres: Optional[Iterable[str]] = None,
        session: Optional[Session] = None,
    ) -> bool:
        """Updates the `liked` flag for `(user_oid, movie_oid)` in Cassandra watch tables."""
        active = self._ready_session(session)
        u_id, m_id = str(user_oid).strip(), str(movie_oid).strip()
        if active is None or not u_id or not m_id:
            return False
        ks = CASSANDRA_KEYSPACE
        try:
            rows = active.execute(
                f"SELECT watched_at, movie_oid FROM {ks}.user_watch_history WHERE user_oid = %s",
                (u_id,),
            )
            for row in rows:
                if str(getattr(row, "movie_oid", "") or "") == m_id:
                    active.execute(
                        f"UPDATE {ks}.user_watch_history SET liked = %s "
                        "WHERE user_oid = %s AND watched_at = %s AND movie_oid = %s",
                        (bool(liked), u_id, row.watched_at, m_id),
                    )
            seen_genres = set()
            for g in genres or []:
                g_key = normalize_genre_key(g)
                if g_key and g_key not in seen_genres:
                    seen_genres.add(g_key)
                    g_rows = active.execute(
                        f"SELECT watched_at, movie_oid FROM {ks}.user_watch_history_by_genre "
                        "WHERE user_oid = %s AND genre = %s",
                        (u_id, g_key),
                    )
                    for grow in g_rows:
                        if str(getattr(grow, "movie_oid", "") or "") == m_id:
                            active.execute(
                                f"UPDATE {ks}.user_watch_history_by_genre SET liked = %s "
                                "WHERE user_oid = %s AND genre = %s AND watched_at = %s AND movie_oid = %s",
                                (bool(liked), u_id, g_key, grow.watched_at, m_id),
                            )
            return True
        except Exception as exc:
            log_warning(f"Cassandra update_watch_liked failed: {exc}")
            return False

    def log_review(
        self,
        review_oid: str,
        user_oid: str,
        movie_oid: str,
        rating: float,
        liked: bool = False,
        genres: Optional[Iterable[str]] = None,
        viewed_on: str = "Streaming",
        created_at: Optional[datetime] = None,
        session: Optional[Session] = None,
    ) -> bool:
        active = self._ready_session(session)
        r_id, u_id, m_id = (
            str(review_oid).strip(),
            str(user_oid).strip(),
            str(movie_oid).strip(),
        )
        if active is None or not r_id or not u_id or not m_id:
            return False
        ts = _utc_dt(created_at)
        ks = CASSANDRA_KEYSPACE
        try:
            active.execute(
                f"INSERT INTO {ks}.user_review_history "
                "(user_oid, created_at, rating, review_oid, movie_oid, liked) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (u_id, ts, float(rating), r_id, m_id, bool(liked)),
            )
            active.execute(
                f"INSERT INTO {ks}.movie_review_history "
                "(movie_oid, created_at, rating, review_oid, user_oid, liked) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (m_id, ts, float(rating), r_id, u_id, bool(liked)),
            )
            # Also record corresponding watch event
            self.log_watch(
                user_oid=u_id,
                movie_oid=m_id,
                genres=genres,
                rating=rating,
                liked=liked,
                viewed_on=viewed_on,
                watched_at=ts,
                session=active,
            )
            return True
        except Exception as exc:
            log_warning(f"Cassandra log_review failed: {exc}")
            return False

    def log_liked_review(
        self,
        user_oid: str,
        review_oid: str,
        review_owner_oid: str,
        movie_oid: str,
        liked_at: Optional[datetime] = None,
        session: Optional[Session] = None,
    ) -> bool:
        active = self._ready_session(session)
        u_id, r_id, owner_id, m_id = (
            str(user_oid).strip(),
            str(review_oid).strip(),
            str(review_owner_oid).strip(),
            str(movie_oid).strip(),
        )
        if active is None or not u_id or not r_id:
            return False
        ts = _utc_dt(liked_at)
        ks = CASSANDRA_KEYSPACE
        try:
            active.execute(
                f"INSERT INTO {ks}.user_liked_reviews "
                "(user_oid, liked_at, review_oid, review_owner_oid, movie_oid) "
                "VALUES (%s, %s, %s, %s, %s)",
                (u_id, ts, r_id, owner_id, m_id),
            )
            return True
        except Exception as exc:
            log_warning(f"Cassandra log_liked_review failed: {exc}")
            return False

    def delete_liked_review(
        self,
        user_oid: str,
        review_oid: str,
        session: Optional[Session] = None,
    ) -> bool:
        """Deletes liked review log entries for `(user_oid, review_oid)` in Cassandra."""
        active = self._ready_session(session)
        u_id, r_id = str(user_oid).strip(), str(review_oid).strip()
        if active is None or not u_id or not r_id:
            return False
        ks = CASSANDRA_KEYSPACE
        try:
            rows = active.execute(
                f"SELECT liked_at, review_oid FROM {ks}.user_liked_reviews WHERE user_oid = %s",
                (u_id,),
            )
            for row in rows:
                if str(getattr(row, "review_oid", "") or "") == r_id:
                    active.execute(
                        f"DELETE FROM {ks}.user_liked_reviews "
                        "WHERE user_oid = %s AND liked_at = %s AND review_oid = %s",
                        (u_id, row.liked_at, r_id),
                    )
            return True
        except Exception as exc:
            log_warning(f"Cassandra delete_liked_review failed: {exc}")
            return False

    def log_list_activity(
        self,
        user_oid: str,
        action: str,
        list_name: str,
        movie_oid: str = "",
        list_owner_oid: str = "",
        event_at: Optional[datetime] = None,
        session: Optional[Session] = None,
    ) -> bool:
        active = self._ready_session(session)
        u_id = str(user_oid).strip()
        clean_list = str(list_name or "").strip()
        if active is None or not u_id or not clean_list:
            return False
        ts = _utc_dt(event_at)
        ks = CASSANDRA_KEYSPACE
        try:
            active.execute(
                f"INSERT INTO {ks}.user_list_activity "
                "(user_oid, event_at, event_id, action, list_name, movie_oid, list_owner_oid) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    u_id,
                    ts,
                    uuid.uuid4(),
                    str(action or "updated").strip(),
                    clean_list,
                    str(movie_oid or "").strip(),
                    str(list_owner_oid or u_id).strip(),
                ),
            )
            return True
        except Exception as exc:
            log_warning(f"Cassandra log_list_activity failed: {exc}")
            return False

    def log_follow(
        self,
        user_oid: str,
        target_user_oid: str,
        followed_at: Optional[datetime] = None,
        session: Optional[Session] = None,
    ) -> bool:
        active = self._ready_session(session)
        u_id, t_id = str(user_oid).strip(), str(target_user_oid).strip()
        if active is None or not u_id or not t_id or u_id == t_id:
            return False
        ts = _utc_dt(followed_at)
        ks = CASSANDRA_KEYSPACE
        try:
            active.execute(
                f"INSERT INTO {ks}.user_followed_accounts "
                "(user_oid, followed_at, target_user_oid) "
                "VALUES (%s, %s, %s)",
                (u_id, ts, t_id),
            )
            return True
        except Exception as exc:
            log_warning(f"Cassandra log_follow failed: {exc}")
            return False

    # ------------------------------------------------------------------
    # BULK BOOTSTRAP SYNC FROM MONGODB -> CASSANDRA
    # ------------------------------------------------------------------

    def sync_from_mongodb(
        self,
        db: Database,
        session: Optional[Session] = None,
    ) -> Tuple[int, int, int, int]:
        """
        Projects existing MongoDB `users`, `movies`, and `reviews` into Cassandra
        storing ONLY ObjectIds + timestamps + minimal event attributes.
        Returns `(watches_synced, reviews_synced, list_events_synced, follows_synced)`.
        """
        active = self._ready_session(session)
        if active is None or db is None:
            return 0, 0, 0, 0

        watches_n = 0
        reviews_n = 0
        lists_n = 0
        follows_n = 0

        # Movie oid -> genres lookup
        movie_genres: Dict[str, List[str]] = {}
        for m in db["movies"].find({}, {"_id": 1, "genres": 1}):
            movie_genres[str(m["_id"])] = [str(g) for g in (m.get("genres") or []) if g]

        # Users lookup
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
        username_to_oid: Dict[str, str] = {}
        for u in user_docs:
            uname = str(u.get("username") or "").strip().lower()
            if uname:
                username_to_oid[uname] = str(u["_id"])

        def _spread_dt(seed_key: str, base: Optional[datetime] = None) -> datetime:
            """Deterministic timestamp spread (~60% in last 25d, ~40% across earlier months of the year)."""
            anchor = _utc_dt(base)
            digest = hashlib.md5(seed_key.encode("utf-8")).digest()
            if digest[2] % 10 < 6:
                days_back = digest[0] % 25
            else:
                # Spread across earlier months within the same calendar year
                day_of_year = max(26, anchor.timetuple().tm_yday - 1)
                days_back = 25 + (digest[0] % max(1, day_of_year - 25))
            hours_back = digest[1] % 24
            return anchor - timedelta(days=days_back, hours=hours_back)

        # 1. Reviews (also logs watch + genre watch) + liked reviews
        reviewed_pairs = set()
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
            raw_dt = r.get("created_at") if isinstance(r.get("created_at"), datetime) else None
            dt = raw_dt if raw_dt is not None else _spread_dt(f"rev:{r_id}")
            liked_by = [str(x).strip().lower() for x in (r.get("liked_by") or [])]
            owner_uname = str(u_obj.get("username") or "").strip().lower()
            self_liked = bool(owner_uname and owner_uname in liked_by)
            if self.log_review(
                review_oid=r_id,
                user_oid=u_id,
                movie_oid=m_id,
                rating=float(r.get("rating") or 0.0),
                liked=self_liked,
                genres=movie_genres.get(m_id, []),
                created_at=dt,
                session=active,
            ):
                reviews_n += 1
                watches_n += 1
                reviewed_pairs.add((u_id, m_id))

            for liker_uname in liked_by:
                liker_id = username_to_oid.get(liker_uname, "")
                if liker_id and liker_id != u_id:
                    self.log_liked_review(
                        user_oid=liker_id,
                        review_oid=r_id,
                        review_owner_oid=u_id,
                        movie_oid=m_id,
                        liked_at=_spread_dt(f"lr:{liker_id}:{r_id}"),
                        session=active,
                    )

        # 2. Extra watched movies, lists, and follows
        for u in user_docs:
            u_id = str(u["_id"])
            liked_movie_ids = {
                str(lm.get("id"))
                for lm in (u.get("liked_movies") or [])
                if isinstance(lm, dict) and lm.get("id")
            }
            for wm in u.get("watched_movies") or []:
                m_oid = str(wm.get("id") or "") if isinstance(wm, dict) else ""
                if m_oid and (u_id, m_oid) not in reviewed_pairs:
                    wm_platform = str(wm.get("viewed_on") or "Streaming").strip() or "Streaming"
                    wm_dt = wm.get("watched_at") if isinstance(wm.get("watched_at"), datetime) else None
                    if self.log_watch(
                        user_oid=u_id,
                        movie_oid=m_oid,
                        genres=movie_genres.get(m_oid, []),
                        rating=0.0,
                        liked=m_oid in liked_movie_ids,
                        viewed_on=wm_platform,
                        watched_at=wm_dt or _spread_dt(f"w:{u_id}:{m_oid}"),
                        session=active,
                    ):
                        watches_n += 1

            for lst in u.get("lists") or []:
                if not isinstance(lst, dict):
                    continue
                lname = str(lst.get("name") or "").strip()
                if not lname:
                    continue
                if self.log_list_activity(
                    user_oid=u_id,
                    action="created",
                    list_name=lname,
                    list_owner_oid=u_id,
                    event_at=_spread_dt(f"lc:{u_id}:{lname}"),
                    session=active,
                ):
                    lists_n += 1
                for lm in (lst.get("movies") or [])[:5]:
                    m_oid = str(lm.get("id") or "") if isinstance(lm, dict) else ""
                    if m_oid and self.log_list_activity(
                        user_oid=u_id,
                        action="added_movie",
                        list_name=lname,
                        movie_oid=m_oid,
                        list_owner_oid=u_id,
                        event_at=_spread_dt(f"la:{u_id}:{lname}:{m_oid}"),
                        session=active,
                    ):
                        lists_n += 1

            for target_uname in u.get("following") or []:
                t_id = username_to_oid.get(str(target_uname).strip().lower(), "")
                if t_id and t_id != u_id:
                    if self.log_follow(
                        user_oid=u_id,
                        target_user_oid=t_id,
                        followed_at=_spread_dt(f"f:{u_id}:{t_id}"),
                        session=active,
                    ):
                        follows_n += 1

        log_info(
            f"Cassandra bootstrap sync completed: "
            f"{watches_n} watches, {reviews_n} reviews, {lists_n} list events, {follows_n} follows"
        )
        return watches_n, reviews_n, lists_n, follows_n
