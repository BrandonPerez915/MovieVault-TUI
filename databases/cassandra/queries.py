"""
Apache Cassandra queries repository for MovieVault (`databases/cassandra/queries.py`).

Polyglot persistence architecture:
1. Input identifiers (`username`, `movie_title`) are resolved to MongoDB `ObjectId`
   strings (`user_oid`, `movie_oid`) via MongoDB.
2. Cassandra executes partition-scoped time-series CQL slices (no ALLOW FILTERING)
   over space-optimized tables storing only ObjectIds + timestamps + tiny scalars.
3. Returned ObjectId sets are batch-hydrated from MongoDB in a single `$in` query
   per collection (`movies`, `users`, `reviews`) to attach titles, release years,
   posters, review contents, usernames, avatars, follower counts, and list stats.
"""

from typing import Any, Dict, Iterable, List, Optional, Tuple
from datetime import datetime, timedelta, timezone
import re
from bson import ObjectId
from cassandra.cluster import Session
from pymongo.database import Database

from config import CASSANDRA_KEYSPACE
from databases.cassandra.sync import normalize_genre_key
from databases.mongodb.connection import MongoConnection
from services.logger import log_warning


def resolve_date_range(
    start: Optional[str] = None,
    end: Optional[str] = None,
    day_range: int = 30,
) -> Tuple[datetime, datetime]:
    """
    Resolves the date range `[start_dt, end_dt]` (UTC).
    If valid YYYY-MM-DD dates are not provided, returns the last `day_range`
    days (default 30 days) leading up to the current timestamp.
    """
    now = datetime.now(timezone.utc)
    default_start = now - timedelta(days=day_range)

    start_datetime = default_start
    end_datetime = now

    if start and start.strip():
        try:
            parsed_start = datetime.strptime(start.strip(), "%Y-%m-%d")
            start_datetime = parsed_start.replace(tzinfo=timezone.utc)
        except ValueError:
            start_datetime = default_start

    if end and end.strip():
        try:
            parsed_end = datetime.strptime(end.strip(), "%Y-%m-%d")
            end_datetime = parsed_end.replace(
                hour=23, minute=59, second=59, tzinfo=timezone.utc
            )
        except ValueError:
            end_datetime = now

    return start_datetime, end_datetime


def _format_timestamp(dt: Any) -> str:
    """
    Formats a datetime object as a string in "YYYY-MM-DD HH:MM" format.
    """
    if isinstance(dt, datetime):
        return dt.strftime("%Y-%m-%d %H:%M")
    return str(dt or "")


def _format_date(dt: Any) -> str:
    """
    Formats a datetime object as a string in "YYYY-MM-DD" format.
    """
    if isinstance(dt, datetime):
        return dt.strftime("%Y-%m-%d")
    return str(dt or "")


def _to_object_ids(raw_ids: Iterable[str]) -> List[ObjectId]:
    """
    Converts an iterable of raw strings to a list of valid MongoDB ObjectIds,
    ignoring invalid or duplicate IDs.
    """
    out: List[ObjectId] = []
    seen = set()
    for raw in raw_ids:
        current_oid = str(raw or "").strip()
        if current_oid and current_oid not in seen and ObjectId.is_valid(current_oid):
            seen.add(current_oid)
            out.append(ObjectId(current_oid))
    return out


class ActivityRepository:
    """
    Repository class for user activity and history queries in Apache Cassandra,
    with automatic MongoDB ObjectId resolution and batch hydration.
    """

    def __init__(
        self,
        session: Optional[Session] = None,
        mongo: Optional[Database] = None,
    ) -> None:
        self.session = session
        self.mongo = mongo

    def _resolve_session(self, session: Optional[Session] = None) -> Optional[Session]:
        """Returns the provided Cassandra session or the default session if available."""
        if session is not None:
            return session

        return session if session is not None else self.session

    def _resolve_mongo(self, mongo: Optional[Database] = None) -> Optional[Database]:
        """Returns the provided MongoDB database or the default database if available."""
        if mongo is not None:
            return mongo

        if self.mongo is not None:
            return self.mongo

        try:
            connection = MongoConnection()
            if connection.initialized and connection.database is not None:
                return connection.database
        except Exception:
            log_warning("MongoDB connection could not be established inside CassandraRepository.")
        return None

    @staticmethod
    def _exec(
        session: Optional[Session],
        cql: str,
        params: Tuple[Any, ...],
    ) -> List[Any]:
        """Executes a CQL query with the given parameters and returns the result rows."""
        if session is None:
            return []

        try:
            return list(session.execute(cql, params))
        except Exception as exc:
            log_warning(f"Cassandra CQL query failed: {exc}")
            return []

    # ------------------- MONGODB RESOLUTION & BATCH HYDRATION HELPERS -------------------

    @staticmethod
    def _resolve_user(database: Optional[Database], username_or_id: str) -> Tuple[str, str]:
        """Returns `(user_oid_hex, canonical_username)`."""
        clean = (username_or_id or "").strip().lstrip("@")
        # If no input is provided, return empty strings
        if not clean:
            return "", ""
        # If the database is not available, return the cleaned input as both values
        if database is None:
            return (clean, clean) if ObjectId.is_valid(clean) else ("", clean)
        # If an ObjectId is provided, look up the user by `_id`
        if ObjectId.is_valid(clean):
            document = database["users"].find_one({"_id": ObjectId(clean)}, {"_id": 1, "username": 1})
        else:
            # First, try to find an exact match for the username (case-sensitive)
            document = database["users"].find_one({"username": clean}, {"_id": 1, "username": 1})
            # Fallback to case-insensitive regex match if no exact match is found
            if document is None:
                document = database["users"].find_one(
                    {"username": {"$regex": f"^{re.escape(clean)}$", "$options": "i"}},
                    {"_id": 1, "username": 1},
                )

        if document is None:
            return "", clean
        return str(document["_id"]), str(document.get("username") or clean)

    @staticmethod
    def _resolve_movie(database: Optional[Database], title_or_id: str) -> Tuple[str, Dict[str, Any]]:
        """Returns `(movie_oid_hex, movie_doc)`."""
        clean = (title_or_id or "").strip()
        projection = {"_id": 1, "title": 1, "release_year": 1, "poster_url": 1}

        # If no input is provided, return empty string and empty dict
        if not clean or database is None:
            return (clean, {}) if ObjectId.is_valid(clean) else ("", {})
        # If an ObjectId is provided, look up the movie by `_id`
        if ObjectId.is_valid(clean):
            document = database["movies"].find_one({"_id": ObjectId(clean)}, projection)
        else:
            # First, try to find an exact match for the title (case-sensitive)
            document = database["movies"].find_one({"title": clean}, projection)
            # Fallback to case-insensitive regex match if no exact match is found using the indexed text search
            if document is None:
                exact_regex = {"$regex": f"^{re.escape(clean)}$", "$options": "i"}
                document = database["movies"].find_one(
                    {"$text": {"$search": f'"{clean}"'}, "title": exact_regex}, projection
                )
                # If no text search result is found, fallback to a direct regex match on the title
                if document is None:
                    document = database["movies"].find_one({"title": exact_regex}, projection)

        if document is None:
            return "", {}
        return str(document["_id"]), document

    @staticmethod
    def _hydrate_movies(
        database: Optional[Database], movie_oids: Iterable[str]
    ) -> Dict[str, Dict[str, Any]]:
        """Returns a mapping of movie_oid_hex to movie document for the given list of movie ObjectIds."""
        if database is None:
            return {}

        oids = _to_object_ids(movie_oids)
        if not oids:
            return {}
        # If there is valid ObjectIds, fetch the corresponding movie documents from MongoDB
        documents = database["movies"].find(
            {"_id": {"$in": oids}},
            {
                "title": 1,
                "release_year": 1,
                "poster_url": 1,
                "rating": 1,
                "genres": 1
            },
        )
        return {str(document["_id"]): document for document in documents}

    @staticmethod
    def _hydrate_users(
        database: Optional[Database], user_oids: Iterable[str]
    ) -> Dict[str, Dict[str, Any]]:
        """ Returns a mapping of user_oid_hex to user document for the given list of user ObjectIds."""
        if database is None:
            return {}

        oids = _to_object_ids(user_oids)
        if not oids:
            return {}
        # If there are valid ObjectIds, fetch the corresponding user documents from MongoDB
        documents = database["users"].find(
            {"_id": {"$in": oids}},
            {
                "username": 1,
                "avatar_url": 1,
                "followers": 1,
                "watched_movies": 1,
                "lists": 1,
            },
        )
        return {str(document["_id"]): document for document in documents}

    @staticmethod
    def _hydrate_reviews(
        database: Optional[Database], review_oids: Iterable[str]
    ) -> Dict[str, Dict[str, Any]]:
        """ Returns a mapping of review_oid_hex to review document for the given list of review ObjectIds."""
        if database is None:
            return {}

        oids = _to_object_ids(review_oids)
        if not oids:
            return {}
        # If there are valid ObjectIds, fetch the corresponding review documents from MongoDB
        documents = database["reviews"].find(
            {"_id": {"$in": oids}},
            {"content": 1, "rating": 1, "likes": 1, "liked_by": 1, "owner": 1, "movie": 1},
        )
        return {str(document["_id"]): document for document in documents}

    # ------------------------ CASSANDRA REQ 1: User watch history ------------------------

    def watch_history(
        self,
        username: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        session: Optional[Session] = None,
        mongo: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        User watch history over the last 30 days or `[start_date, end_date]`.
        Expected columns: watch_date, movie_title, my_rating, liked, viewed_on.
        """
        active_session = self._resolve_session(session)
        database = self._resolve_mongo(mongo)
        user_oid, _ = self._resolve_user(database, username)

        if active_session is None or not user_oid:
            return []

        start_datetime, end_datetime = resolve_date_range(start_date, end_date)
        cql = (
            f"SELECT watched_at, movie_oid, rating, liked, viewed_on "
            f"FROM {CASSANDRA_KEYSPACE}.user_watch_history "
            f"WHERE user_oid = %s AND watched_at >= %s AND watched_at <= %s"
        )
        # Execute the CQL query and fetch raw rows from Cassandra
        raw_rows = self._exec(active_session, cql, (user_oid, start_datetime, end_datetime))
        # Batch hydrate movie documents from MongoDB for the fetched movie ObjectIds
        movies_map = self._hydrate_movies(database, [getattr(row, "movie_oid", "") for row in raw_rows])

        out: List[Dict[str, Any]] = []
        seen_movies: set[str] = set()

        for row in raw_rows:
            movie_oid = str(getattr(row, "movie_oid", "") or "")

            if not movie_oid or movie_oid in seen_movies:
                continue

            movie_document = movies_map.get(movie_oid)
            if not movie_document:
                continue

            seen_movies.add(movie_oid)
            rating_val = float(getattr(row, "rating", 0.0) or 0.0)
            out.append(
                {
                    "watch_date": _format_date(getattr(row, "watched_at", None)),
                    "movie_title": movie_document.get("title", ""),
                    "my_rating": round(rating_val, 1) if rating_val > 0 else "—",
                    "viewed_on": str(getattr(row, "viewed_on", "") or "Streaming"),
                    "_movie_id": movie_oid,
                    "_poster_url": str(movie_document.get("poster_url") or ""),
                    "_release_year": int(movie_document.get("release_year") or 0),
                    "_rating": round(rating_val if rating_val > 0 else float(movie_document.get("rating") or 0.0), 1),
                    "_genres": list(movie_document.get("genres") or []),
                }
            )
        return out

    # ------------------------------------------------------------------
    # CASSANDRA REQ 2: User watch history by genre
    # ------------------------------------------------------------------

    def watch_history_by_genre(
        self,
        username: str,
        genre: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        session: Optional[Session] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        User watch history filtered by genre over last 30 days or date range.
        Expected columns: watch_date, movie_title, my_rating, like, viewed_on.
        """
        active_session = self._resolve_session(session)
        db = self._resolve_mongo(mongo_db)
        user_oid, _ = self._resolve_user(db, username)
        g_key = normalize_genre_key(genre)
        if active_session is None or not user_oid or not g_key:
            return []

        start_dt, end_dt = resolve_date_range(start_date, end_date)
        cql = (
            f"SELECT watched_at, movie_oid, rating, liked, viewed_on "
            f"FROM {CASSANDRA_KEYSPACE}.user_watch_history_by_genre "
            f"WHERE user_oid = %s AND genre = %s AND watched_at >= %s AND watched_at <= %s"
        )
        raw_rows = self._exec(active_session, cql, (user_oid, g_key, start_dt, end_dt))
        movies_map = self._hydrate_movies(db, [getattr(r, "movie_oid", "") for r in raw_rows])

        out: List[Dict[str, Any]] = []
        seen_movies: set[str] = set()
        for r in raw_rows:
            m_oid = str(getattr(r, "movie_oid", "") or "")
            if not m_oid or m_oid in seen_movies:
                continue
            m_doc = movies_map.get(m_oid)
            if not m_doc:
                continue
            seen_movies.add(m_oid)
            rating_val = float(getattr(r, "rating", 0.0) or 0.0)
            out.append(
                {
                    "watch_date": _format_date(getattr(r, "watched_at", None)),
                    "movie_title": m_doc.get("title", ""),
                    "my_rating": round(rating_val, 1) if rating_val > 0 else "—",
                    "viewed_on": str(getattr(r, "viewed_on", "") or "Streaming"),
                    "_movie_id": m_oid,
                    "_poster_url": str(m_doc.get("poster_url") or ""),
                    "_release_year": int(m_doc.get("release_year") or 0),
                    "_rating": round(rating_val if rating_val > 0 else float(m_doc.get("rating") or 0.0), 1),
                    "_genres": list(m_doc.get("genres") or []),
                }
            )
        return out

    # ------------------------------------------------------------------
    # CASSANDRA REQ 3: User review history
    # ------------------------------------------------------------------

    def reviews_history(
        self,
        username: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        session: Optional[Session] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        User review history over last 30 days or date range, ordered by date DESC.
        Expected columns: movie_title, release_year, rating, liked, timestamp, review_content.
        """
        active_session = self._resolve_session(session)
        db = self._resolve_mongo(mongo_db)
        user_oid, _ = self._resolve_user(db, username)
        if active_session is None or not user_oid:
            return []

        start_dt, end_dt = resolve_date_range(start_date, end_date)
        cql = (
            f"SELECT created_at, rating, review_oid, movie_oid, liked "
            f"FROM {CASSANDRA_KEYSPACE}.user_review_history "
            f"WHERE user_oid = %s AND created_at >= %s AND created_at <= %s"
        )
        raw_rows = self._exec(active_session, cql, (user_oid, start_dt, end_dt))
        movies_map = self._hydrate_movies(db, [getattr(r, "movie_oid", "") for r in raw_rows])
        reviews_map = self._hydrate_reviews(db, [getattr(r, "review_oid", "") for r in raw_rows])

        out: List[Dict[str, Any]] = []
        seen_reviews: set[str] = set()
        for r in raw_rows:
            m_oid = str(getattr(r, "movie_oid", "") or "")
            r_oid = str(getattr(r, "review_oid", "") or "")
            dedup_key = r_oid or m_oid
            if not dedup_key or dedup_key in seen_reviews:
                continue
            m_doc = movies_map.get(m_oid)
            if not m_doc:
                continue
            seen_reviews.add(dedup_key)
            rev_doc = reviews_map.get(r_oid) or {}
            out.append(
                {
                    "movie_title": m_doc.get("title", ""),
                    "release_year": int(m_doc.get("release_year") or 0),
                    "rating": round(float(getattr(r, "rating", 0.0) or 0.0), 1),
                    "timestamp": _format_timestamp(getattr(r, "created_at", None)),
                    "review_content": str(rev_doc.get("content") or ""),
                    "username": username,
                    "_movie_id": m_oid,
                    "_poster_url": str(m_doc.get("poster_url") or ""),
                    "_likes": int(rev_doc.get("likes") or 0),
                    "_liked_by": list(rev_doc.get("liked_by") or []),
                }
            )
        return out

    # ------------------------------------------------------------------
    # CASSANDRA REQ 4: User review history filtered by rating range
    # ------------------------------------------------------------------

    def reviews_history_by_rating(
        self,
        username: str,
        min_rating: float,
        max_rating: float,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        session: Optional[Session] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        User review history filtered by `[min_rating, max_rating]` and date range,
        ordered by date DESC and rating DESC (no ALLOW FILTERING).
        Expected columns: movie_title, release_year, rating, liked, timestamp, review_content.
        """
        lo = min(float(min_rating), float(max_rating))
        hi = max(float(min_rating), float(max_rating))
        all_rows = self.reviews_history(
            username=username,
            start_date=start_date,
            end_date=end_date,
            session=session,
            mongo_db=mongo_db,
        )
        filtered = [r for r in all_rows if lo <= float(r.get("rating") or 0.0) <= hi]
        filtered.sort(key=lambda r: (r.get("timestamp", ""), float(r.get("rating") or 0.0)), reverse=True)
        return filtered

    # ------------------------------------------------------------------
    # CASSANDRA REQ 5: Movie review history
    # ------------------------------------------------------------------

    def movie_reviews_history(
        self,
        movie_title: str,
        session: Optional[Session] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        History of all user reviews written for `movie_title`,
        ordered by date DESC and rating DESC.
        Expected columns: movie_title, release_year, rating, username, liked, timestamp, review_content.
        """
        active_session = self._resolve_session(session)
        db = self._resolve_mongo(mongo_db)
        movie_oid, movie_doc = self._resolve_movie(db, movie_title)
        if active_session is None or not movie_oid:
            return []

        cql = (
            f"SELECT created_at, rating, review_oid, user_oid, liked "
            f"FROM {CASSANDRA_KEYSPACE}.movie_review_history "
            f"WHERE movie_oid = %s"
        )
        raw_rows = self._exec(active_session, cql, (movie_oid,))
        users_map = self._hydrate_users(db, [getattr(r, "user_oid", "") for r in raw_rows])
        reviews_map = self._hydrate_reviews(db, [getattr(r, "review_oid", "") for r in raw_rows])

        title = str(movie_doc.get("title") or movie_title)
        year = int(movie_doc.get("release_year") or 0)
        out: List[Dict[str, Any]] = []
        seen_reviews: set[str] = set()
        for r in raw_rows:
            u_oid = str(getattr(r, "user_oid", "") or "")
            r_oid = str(getattr(r, "review_oid", "") or "")
            dedup_key = r_oid or u_oid
            if not dedup_key or dedup_key in seen_reviews:
                continue
            seen_reviews.add(dedup_key)
            u_doc = users_map.get(u_oid) or {}
            rev_doc = reviews_map.get(r_oid) or {}
            out.append(
                {
                    "movie_title": title,
                    "release_year": year,
                    "rating": round(float(getattr(r, "rating", 0.0) or 0.0), 1),
                    "username": str(u_doc.get("username") or "unknown"),
                    "timestamp": _format_timestamp(getattr(r, "created_at", None)),
                    "review_content": str(rev_doc.get("content") or ""),
                    "_movie_id": movie_oid,
                    "_poster_url": str(movie_doc.get("poster_url") or ""),
                    "_likes": int(rev_doc.get("likes") or 0),
                    "_liked_by": list(rev_doc.get("liked_by") or []),
                }
            )
        return out

    def movie_activity_history(
        self,
        movie_title: str,
        history_type: str = "reviews",
        session: Optional[Session] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        Historical activity for `movie_title` filtered by `history_type`:
        - "reviews": reviews written for the movie
        - "likes": likes given to reviews of the movie
        - "watches": user watch logs for the movie
        - "lists": list events involving the movie
        """
        htype = (history_type or "reviews").strip().lower()
        if htype == "reviews":
            return self.movie_reviews_history(
                movie_title=movie_title,
                session=session,
                mongo_db=mongo_db,
            )

        active_session = self._resolve_session(session)
        db = self._resolve_mongo(mongo_db)
        movie_oid, movie_doc = self._resolve_movie(db, movie_title)
        if active_session is None or not movie_oid:
            return []

        title = str(movie_doc.get("title") or movie_title)
        year = int(movie_doc.get("release_year") or 0)
        poster = str(movie_doc.get("poster_url") or "")

        if htype == "likes":
            cql = (
                f"SELECT user_oid, liked_at, review_oid, review_owner_oid "
                f"FROM {CASSANDRA_KEYSPACE}.user_liked_reviews "
                f"WHERE movie_oid = %s ALLOW FILTERING"
            )
            raw_rows = self._exec(active_session, cql, (movie_oid,))
            raw_rows.sort(
                key=lambda r: getattr(r, "liked_at", None) or datetime.min,
                reverse=True,
            )
            u_oids = [getattr(r, "user_oid", "") for r in raw_rows] + [
                getattr(r, "review_owner_oid", "") for r in raw_rows
            ]
            users_map = self._hydrate_users(db, u_oids)
            reviews_map = self._hydrate_reviews(db, [getattr(r, "review_oid", "") for r in raw_rows])
            out: List[Dict[str, Any]] = []
            for r in raw_rows:
                u_doc = users_map.get(str(getattr(r, "user_oid", "") or "")) or {}
                owner_doc = users_map.get(str(getattr(r, "review_owner_oid", "") or "")) or {}
                rev_doc = reviews_map.get(str(getattr(r, "review_oid", "") or "")) or {}
                owner_name = str(owner_doc.get("username") or "unknown")
                rv_rating = round(float(rev_doc.get("rating") or 0.0), 1)
                out.append(
                    {
                        "movie_title": title,
                        "release_year": year,
                        "username": str(u_doc.get("username") or "unknown"),
                        "review_owner": owner_name,
                        "review_rating": rv_rating,
                        "action": "Liked Review",
                        "detail": f"Liked @{owner_name}'s review (★ {rv_rating:.1f})",
                        "timestamp": _format_timestamp(getattr(r, "liked_at", None)),
                        "review_content": str(rev_doc.get("content") or ""),
                        "_movie_id": movie_oid,
                        "_poster_url": poster,
                        "_likes": int(rev_doc.get("likes") or 0),
                        "_liked_by": list(rev_doc.get("liked_by") or []),
                    }
                )
            return out

        if htype == "watches":
            cql = (
                f"SELECT user_oid, watched_at, rating, liked, viewed_on "
                f"FROM {CASSANDRA_KEYSPACE}.user_watch_history "
                f"WHERE movie_oid = %s ALLOW FILTERING"
            )
            raw_rows = self._exec(active_session, cql, (movie_oid,))
            raw_rows.sort(
                key=lambda r: getattr(r, "watched_at", None) or datetime.min,
                reverse=True,
            )
            users_map = self._hydrate_users(db, [getattr(r, "user_oid", "") for r in raw_rows])
            out = []
            for r in raw_rows:
                u_doc = users_map.get(str(getattr(r, "user_oid", "") or "")) or {}
                viewed_on = str(getattr(r, "viewed_on", "") or "Streaming")
                rating_val = float(getattr(r, "rating", 0.0) or 0.0)
                liked_flag = bool(getattr(r, "liked", False))
                parts = [f"Watched on {viewed_on}"]
                if rating_val > 0:
                    parts.append(f"★ {rating_val:.1f}")
                if liked_flag:
                    parts.append("Liked")
                out.append(
                    {
                        "movie_title": title,
                        "release_year": year,
                        "username": str(u_doc.get("username") or "unknown"),
                        "action": "Watched",
                        "detail": " · ".join(parts),
                        "timestamp": _format_timestamp(getattr(r, "watched_at", None)),
                        "watch_date": _format_date(getattr(r, "watched_at", None)),
                        "_movie_id": movie_oid,
                        "_poster_url": poster,
                    }
                )
            return out

        if htype == "lists":
            cql = (
                f"SELECT user_oid, event_at, action, list_name "
                f"FROM {CASSANDRA_KEYSPACE}.user_list_activity "
                f"WHERE movie_oid = %s ALLOW FILTERING"
            )
            raw_rows = self._exec(active_session, cql, (movie_oid,))
            raw_rows.sort(
                key=lambda r: getattr(r, "event_at", None) or datetime.min,
                reverse=True,
            )
            users_map = self._hydrate_users(db, [getattr(r, "user_oid", "") for r in raw_rows])
            out = []
            for r in raw_rows:
                u_doc = users_map.get(str(getattr(r, "user_oid", "") or "")) or {}
                act = str(getattr(r, "action", "") or "updated").replace("_", " ").title()
                lname = str(getattr(r, "list_name", "") or "Untitled")
                out.append(
                    {
                        "movie_title": title,
                        "release_year": year,
                        "username": str(u_doc.get("username") or "unknown"),
                        "action": act,
                        "detail": f"List: {lname}",
                        "timestamp": _format_timestamp(getattr(r, "event_at", None)),
                        "_movie_id": movie_oid,
                        "_poster_url": poster,
                    }
                )
            return out

        return self.movie_reviews_history(
            movie_title=movie_title,
            session=session,
            mongo_db=mongo_db,
        )

    # ------------------------------------------------------------------
    # CASSANDRA REQ 6: Liked reviews history
    # ------------------------------------------------------------------

    def liked_reviews_history(
        self,
        username: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        session: Optional[Session] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        User history of likes given to other reviews over last 30 days or date range.
        Expected columns: username, review_owner, review_rating, liked, movie_title, timestamp.
        """
        active_session = self._resolve_session(session)
        db = self._resolve_mongo(mongo_db)
        user_oid, canon_user = self._resolve_user(db, username)
        if active_session is None or not user_oid:
            return []

        start_dt, end_dt = resolve_date_range(start_date, end_date)
        cql = (
            f"SELECT liked_at, review_oid, review_owner_oid, movie_oid "
            f"FROM {CASSANDRA_KEYSPACE}.user_liked_reviews "
            f"WHERE user_oid = %s AND liked_at >= %s AND liked_at <= %s"
        )
        raw_rows = self._exec(active_session, cql, (user_oid, start_dt, end_dt))
        users_map = self._hydrate_users(db, [getattr(r, "review_owner_oid", "") for r in raw_rows])
        movies_map = self._hydrate_movies(db, [getattr(r, "movie_oid", "") for r in raw_rows])
        reviews_map = self._hydrate_reviews(db, [getattr(r, "review_oid", "") for r in raw_rows])

        out: List[Dict[str, Any]] = []
        seen_likes: set[str] = set()
        for r in raw_rows:
            owner_oid = str(getattr(r, "review_owner_oid", "") or "")
            m_oid = str(getattr(r, "movie_oid", "") or "")
            r_oid = str(getattr(r, "review_oid", "") or "")
            dedup_key = r_oid or f"{owner_oid}:{m_oid}"
            if not dedup_key or dedup_key in seen_likes:
                continue
            owner_doc = users_map.get(owner_oid) or {}
            m_doc = movies_map.get(m_oid) or {}
            rev_doc = reviews_map.get(r_oid) or {}
            if not m_doc and not rev_doc:
                continue
            seen_likes.add(dedup_key)
            out.append(
                {
                    "username": canon_user,
                    "review_owner": str(owner_doc.get("username") or "unknown"),
                    "review_rating": round(float(rev_doc.get("rating") or 0.0), 1),
                    "movie_title": str(
                        m_doc.get("title") or (rev_doc.get("movie") or {}).get("title") or ""
                    ),
                    "timestamp": _format_timestamp(getattr(r, "liked_at", None)),
                    "review_content": str(rev_doc.get("content") or ""),
                    "_movie_id": m_oid,
                    "_poster_url": str(m_doc.get("poster_url") or ""),
                    "_release_year": int(m_doc.get("release_year") or 0),
                    "_likes": int(rev_doc.get("likes") or 0),
                    "_liked_by": list(rev_doc.get("liked_by") or []),
                }
            )
        return out

    # ------------------------------------------------------------------
    # CASSANDRA REQ 7: List activity history
    # ------------------------------------------------------------------

    def list_activity_history(
        self,
        username: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        session: Optional[Session] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        User activity history regarding lists (creation, update, movie added/removed).
        Expected columns: username, action, content, list_name, timestamp, film_count, list_owner, likes.
        """
        active_session = self._resolve_session(session)
        db = self._resolve_mongo(mongo_db)
        user_oid, canon_user = self._resolve_user(db, username)
        if active_session is None or not user_oid:
            return []

        start_dt, end_dt = resolve_date_range(start_date, end_date)
        cql = (
            f"SELECT event_at, action, list_name, movie_oid, list_owner_oid "
            f"FROM {CASSANDRA_KEYSPACE}.user_list_activity "
            f"WHERE user_oid = %s AND event_at >= %s AND event_at <= %s"
        )
        raw_rows = self._exec(active_session, cql, (user_oid, start_dt, end_dt))
        movies_map = self._hydrate_movies(db, [getattr(r, "movie_oid", "") for r in raw_rows])
        owners_map = self._hydrate_users(
            db, [user_oid] + [getattr(r, "list_owner_oid", "") for r in raw_rows]
        )

        # Build (owner_oid, list_name_lower) -> (film_count, description, likes)
        list_meta: Dict[Tuple[str, str], Tuple[int, str, int]] = {}
        for o_id, o_doc in owners_map.items():
            for lst in o_doc.get("lists") or []:
                if isinstance(lst, dict):
                    ln = str(lst.get("name") or "").strip().lower()
                    if ln:
                        list_meta[(o_id, ln)] = (
                            len(lst.get("movies") or []),
                            str(lst.get("description") or ""),
                            int(lst.get("likes") or 0),
                        )

        out: List[Dict[str, Any]] = []
        for r in raw_rows:
            action = str(getattr(r, "action", "") or "updated")
            lname = str(getattr(r, "list_name", "") or "")
            m_oid = str(getattr(r, "movie_oid", "") or "")
            owner_oid = str(getattr(r, "list_owner_oid", "") or user_oid)
            owner_doc = owners_map.get(owner_oid) or {}
            m_doc = movies_map.get(m_oid) or {}
            film_count, desc, likes = list_meta.get((owner_oid, lname.lower()), (0, "", 0))

            if m_doc.get("title"):
                content = f"{action.replace('_', ' ').title()}: {m_doc['title']}"
            elif desc:
                content = desc
            else:
                content = f"{action.replace('_', ' ').title()} list '{lname}'"

            row: Dict[str, Any] = {
                "username": canon_user,
                "action": action,
                "content": content,
                "list_name": lname,
                "timestamp": _format_timestamp(getattr(r, "event_at", None)),
                "film_count": film_count,
                "list_owner": str(owner_doc.get("username") or canon_user),
                "likes": likes,
            }
            if m_doc.get("title"):
                row["_movie_id"] = m_oid
                row["_movie_title"] = m_doc["title"]
                row["_poster_url"] = str(m_doc.get("poster_url") or "")
                row["_release_year"] = int(m_doc.get("release_year") or 0)
            out.append(row)
        return out

    # ------------------------------------------------------------------
    # CASSANDRA REQ 8: Followed accounts history
    # ------------------------------------------------------------------

    def followed_accounts_history(
        self,
        username: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        session: Optional[Session] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        History of accounts followed by `username` over last 30 days or date range,
        ordered by date DESC and followers_count DESC.
        Expected columns: username, followed_username, followers_count, timestamp.
        """
        active_session = self._resolve_session(session)
        db = self._resolve_mongo(mongo_db)
        user_oid, canon_user = self._resolve_user(db, username)
        if active_session is None or not user_oid:
            return []

        start_dt, end_dt = resolve_date_range(start_date, end_date)
        cql = (
            f"SELECT followed_at, target_user_oid "
            f"FROM {CASSANDRA_KEYSPACE}.user_followed_accounts "
            f"WHERE user_oid = %s AND followed_at >= %s AND followed_at <= %s"
        )
        raw_rows = self._exec(active_session, cql, (user_oid, start_dt, end_dt))
        targets_map = self._hydrate_users(
            db, [getattr(r, "target_user_oid", "") for r in raw_rows]
        )

        out: List[Dict[str, Any]] = []
        for r in raw_rows:
            t_oid = str(getattr(r, "target_user_oid", "") or "")
            t_doc = targets_map.get(t_oid)
            if not t_doc:
                continue
            followers_cnt = len(t_doc.get("followers") or [])
            out.append(
                {
                    "username": canon_user,
                    "followed_username": str(t_doc.get("username") or ""),
                    "followers_count": followers_cnt,
                    "timestamp": _format_timestamp(getattr(r, "followed_at", None)),
                    "_user_id": t_oid,
                    "avatar_url": str(t_doc.get("avatar_url") or ""),
                    "watched_count": len(t_doc.get("watched_movies") or []),
                    "lists_count": len(t_doc.get("lists") or []),
                    "reviews_count": 0,
                }
            )

        out.sort(key=lambda r: (r["timestamp"], r["followers_count"]), reverse=True)
        return out


# Default singleton instance
activity_repository = ActivityRepository()


# Module-level convenience functions delegating to default repository
def watch_history(
    username: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    session: Optional[Session] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return activity_repository.watch_history(
        username=username,
        start_date=start_date,
        end_date=end_date,
        session=session,
        mongo=mongo_db,
    )


def watch_history_by_genre(
    username: str,
    genre: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    session: Optional[Session] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return activity_repository.watch_history_by_genre(
        username=username,
        genre=genre,
        start_date=start_date,
        end_date=end_date,
        session=session,
        mongo_db=mongo_db,
    )


def reviews_history(
    username: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    session: Optional[Session] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return activity_repository.reviews_history(
        username=username,
        start_date=start_date,
        end_date=end_date,
        session=session,
        mongo_db=mongo_db,
    )


def reviews_history_by_rating(
    username: str,
    min_rating: float,
    max_rating: float,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    session: Optional[Session] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return activity_repository.reviews_history_by_rating(
        username=username,
        min_rating=min_rating,
        max_rating=max_rating,
        start_date=start_date,
        end_date=end_date,
        session=session,
        mongo_db=mongo_db,
    )


def movie_reviews_history(
    movie_title: str,
    session: Optional[Session] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return activity_repository.movie_reviews_history(
        movie_title=movie_title,
        session=session,
        mongo_db=mongo_db,
    )


def liked_reviews_history(
    username: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    session: Optional[Session] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return activity_repository.liked_reviews_history(
        username=username,
        start_date=start_date,
        end_date=end_date,
        session=session,
        mongo_db=mongo_db,
    )


def list_activity_history(
    username: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    session: Optional[Session] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return activity_repository.list_activity_history(
        username=username,
        start_date=start_date,
        end_date=end_date,
        session=session,
        mongo_db=mongo_db,
    )


def followed_accounts_history(
    username: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    session: Optional[Session] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return activity_repository.followed_accounts_history(
        username=username,
        start_date=start_date,
        end_date=end_date,
        session=session,
        mongo_db=mongo_db,
    )
