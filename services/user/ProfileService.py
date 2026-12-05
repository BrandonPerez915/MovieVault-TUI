"""
Profile & Personal Lists read service for MovieVault
(backend/services/ProfileService.py).

Provides MongoDB-backed reads for user profiles, followers/following lists,
user reviews, watched movies, personal lists, and per-movie user interaction
state (watched, liked, existing review) persisted across runs.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Dict, List, Optional, Tuple

from bson import ObjectId
from pymongo import DESCENDING
from pymongo.database import Database

from databases.mongodb import MongoConnection
from services.movies.CatalogService import MovieSummary


@dataclass
class UserProfile:
    """Public and private profile summary for a MovieVault user."""

    username: str
    email: str = ""
    created_at: str = ""
    reviews_count: int = 0
    watched_count: int = 0
    lists_count: int = 0
    followers_count: int = 0
    following_count: int = 0
    is_following: bool = False
    avatar_url: str = ""


@dataclass
class UserListSummary:
    """Personal movie list belonging to a user."""

    name: str
    description: str = ""
    movies: List[MovieSummary] = field(default_factory=list)

    @property
    def movies_count(self) -> int:
        return len(self.movies)


class ProfileService:
    """
    Read service powering the Instagram-style Profile view,
    the My Lists management tab, and persistent movie interaction states (Singleton).
    """

    _instance: Optional["ProfileService"] = None

    def __new__(cls, *args: Any, **kwargs: Any) -> "ProfileService":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        if getattr(self, "_initialized", False):
            return
        self._initialized = True

    def _get_mongo_db(self) -> Optional[Database]:
        try:
            mongo = MongoConnection()
            if mongo.initialized and mongo.database is not None:
                return mongo.database
        except Exception:
            pass
        return None

    def _resolve_movie_summary(
        self,
        db: Database,
        raw_id: Any,
        title: str,
        fallback_poster: str = "",
    ) -> MovieSummary:
        clean_title = (title or "").strip()
        doc: Optional[Dict[str, Any]] = None
        try:
            if isinstance(raw_id, ObjectId):
                doc = db["movies"].find_one({"_id": raw_id})
            elif raw_id and ObjectId.is_valid(str(raw_id)):
                doc = db["movies"].find_one({"_id": ObjectId(str(raw_id))})
            if doc is None and clean_title:
                exact_rx = {"$regex": f"^{re.escape(clean_title)}$", "$options": "i"}
                doc = db["movies"].find_one({"title": clean_title})
                if doc is None:
                    doc = db["movies"].find_one(
                        {"$text": {"$search": f'"{clean_title}"'}, "title": exact_rx}
                    )
                if doc is None:
                    doc = db["movies"].find_one({"title": exact_rx})
        except Exception:
            doc = None

        if doc is not None:
            return MovieSummary(
                movie_id=str(doc["_id"]),
                title=doc.get("title", clean_title),
                release_year=int(doc.get("release_year") or 0),
                rating=round(float(doc.get("rating") or 0.0), 2),
                poster_url=doc.get("poster_url") or fallback_poster or "",
                genres=list(doc.get("genres") or []),
                impact_score=float(doc.get("impact_score") or 0.0),
            )

        return MovieSummary(
            movie_id=str(raw_id or clean_title),
            title=clean_title or "Untitled",
            release_year=0,
            rating=0.0,
            poster_url=fallback_poster or "",
            genres=[],
            impact_score=0.0,
        )

    def _collect_followers_set(self, db: Database, username: str) -> List[str]:
        """Returns deduplicated usernames that follow `username` in MongoDB."""
        clean = username.strip().lstrip("@")
        rx = {"$regex": f"^{re.escape(clean)}$", "$options": "i"}
        seen: Dict[str, str] = {}

        user_doc = db["users"].find_one({"username": rx}, {"followers": 1})
        if user_doc:
            for u in user_doc.get("followers") or []:
                if u and str(u).strip():
                    s = str(u).strip()
                    seen[s.lower()] = s

        for doc in db["users"].find({"following": rx}, {"username": 1}):
            uname = str(doc.get("username") or "").strip()
            if uname:
                seen[uname.lower()] = uname

        seen.pop(clean.lower(), None)
        return list(seen.values())

    def _collect_following_set(self, db: Database, username: str) -> List[str]:
        """Returns deduplicated usernames that `username` follows in MongoDB."""
        clean = username.strip().lstrip("@")
        rx = {"$regex": f"^{re.escape(clean)}$", "$options": "i"}
        seen: Dict[str, str] = {}

        user_doc = db["users"].find_one({"username": rx}, {"following": 1})
        if user_doc:
            for u in user_doc.get("following") or []:
                if u and str(u).strip():
                    s = str(u).strip()
                    seen[s.lower()] = s

        for doc in db["users"].find({"followers": rx}, {"username": 1}):
            uname = str(doc.get("username") or "").strip()
            if uname:
                seen[uname.lower()] = uname

        seen.pop(clean.lower(), None)
        return list(seen.values())

    def get_user_profile(
        self,
        viewer_username: str,
        target_username: str,
    ) -> Optional[UserProfile]:
        """
        Retrieves the profile summary for `target_username` as seen by `viewer_username`.
        """
        clean_target = (target_username or "").strip().lstrip("@")
        if not clean_target:
            return None

        clean_viewer = (viewer_username or "").strip().lstrip("@")
        db = self._get_mongo_db()
        if db is None:
            return UserProfile(username=clean_target)

        try:
            rx_target = {"$regex": f"^{re.escape(clean_target)}$", "$options": "i"}
            user_doc = db["users"].find_one({"username": rx_target})
            reviews_count = db["reviews"].count_documents({"owner.username": rx_target})
            user_lists = self.get_user_lists(clean_target)
            _, watched_total = self.get_user_watched_movies(clean_target, page=1, page_size=1)

            if user_doc is None and reviews_count == 0 and not user_lists:
                return None

            canonical_username = (
                user_doc.get("username", clean_target) if user_doc else clean_target
            )
            email = user_doc.get("email", "") if user_doc else ""
            created_raw = user_doc.get("created_at") if user_doc else None
            created_str = (
                created_raw.strftime("%Y-%m-%d")
                if hasattr(created_raw, "strftime")
                else str(created_raw or "")
            )

            followers_list = self._collect_followers_set(db, canonical_username)
            following_list = self._collect_following_set(db, canonical_username)
            is_following = bool(
                clean_viewer
                and clean_viewer.lower() in {u.lower() for u in followers_list}
            )

            return UserProfile(
                username=canonical_username,
                email=email,
                created_at=created_str,
                reviews_count=reviews_count,
                watched_count=watched_total,
                lists_count=len(user_lists),
                followers_count=len(followers_list),
                following_count=len(following_list),
                is_following=is_following,
                avatar_url=str(user_doc.get("avatar_url") or "") if user_doc else "",
            )
        except Exception:
            return UserProfile(username=clean_target)

    def get_user_reviews(
        self,
        username: str,
        page: int = 1,
        page_size: int = 10,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """
        Retrieves paginated reviews published by `username` from `mongodb["reviews"]`.
        """
        clean_user = (username or "").strip().lstrip("@")
        if not clean_user:
            return [], 0

        db = self._get_mongo_db()
        if db is None:
            return [], 0

        try:
            # Resolve canonical username via idx_unique_username first
            user_doc = db["users"].find_one(
                {"username": clean_user}, {"username": 1}
            )
            canonical_user = (
                str(user_doc["username"])
                if user_doc and user_doc.get("username")
                else clean_user
            )
            # Uses idx_username_created_at: [("owner.username", 1), ("created_at", 1)]
            query_filter: Dict[str, Any] = {"owner.username": canonical_user}
            total = db["reviews"].count_documents(query_filter)
            if total == 0:
                query_filter = {
                    "owner.username": {
                        "$regex": f"^{re.escape(clean_user)}$",
                        "$options": "i",
                    }
                }
                total = db["reviews"].count_documents(query_filter)
            if total == 0:
                return [], 0

            skip = max(0, (max(1, page) - 1) * max(1, page_size))
            cursor = (
                db["reviews"]
                .find(query_filter)
                .sort("created_at", DESCENDING)
                .skip(skip)
                .limit(max(1, page_size))
            )

            rows: List[Dict[str, Any]] = []
            for doc in cursor:
                movie_obj = doc.get("movie") or {}
                created = doc.get("created_at")
                created_str = (
                    created.strftime("%Y-%m-%d %H:%M")
                    if hasattr(created, "strftime")
                    else str(created or "")
                )
                rows.append(
                    {
                        "_review_id": str(doc.get("_id", "")),
                        "movie_id": str(movie_obj.get("id") or ""),
                        "movie_title": str(movie_obj.get("title") or "Untitled"),
                        "username": str((doc.get("owner") or {}).get("username") or clean_user),
                        "rating": round(float(doc.get("rating") or 0.0), 1),
                        "likes": int(doc.get("likes") or 0),
                        "liked_by": list(doc.get("liked_by") or []),
                        "comments_count": int(doc.get("comments_count") or 0),
                        "content": str(doc.get("content") or ""),
                        "created_at": created_str,
                    }
                )
            return rows, total
        except Exception:
            return [], 0

    def get_user_watched_movies(
        self,
        username: str,
        page: int = 1,
        page_size: int = 12,
    ) -> Tuple[List[MovieSummary], int]:
        """
        Retrieves paginated movies watched/logged by `username` across:
        1. `users.watched_movies`
        2. `movies.watched_by`
        3. `reviews` authored by `username`
        """
        clean_user = (username or "").strip().lstrip("@")
        if not clean_user:
            return [], 0

        db = self._get_mongo_db()
        if db is None:
            return [], 0

        try:
            rx_user = {"$regex": f"^{re.escape(clean_user)}$", "$options": "i"}
            entries_by_key: Dict[str, Tuple[Any, str, str]] = {}

            # 1. Explicit watched_movies on user document
            user_doc = db["users"].find_one({"username": rx_user}, {"watched_movies": 1})
            if user_doc:
                for m in user_doc.get("watched_movies") or []:
                    title = str(m.get("title") or "").strip()
                    if title:
                        entries_by_key[title.lower()] = (
                            m.get("id"),
                            title,
                            str(m.get("poster_url") or ""),
                        )

            # 2. Movies with username in watched_by
            for mdoc in db["movies"].find(
                {"watched_by": rx_user},
                {"_id": 1, "title": 1, "poster_url": 1},
            ):
                title = str(mdoc.get("title") or "").strip()
                if title and title.lower() not in entries_by_key:
                    entries_by_key[title.lower()] = (
                        mdoc.get("_id"),
                        title,
                        str(mdoc.get("poster_url") or ""),
                    )

            # 3. Movies reviewed by user
            for rdoc in db["reviews"].find({"owner.username": rx_user}, {"movie": 1}).sort(
                "created_at", DESCENDING
            ):
                m_obj = rdoc.get("movie") or {}
                title = str(m_obj.get("title") or "").strip()
                if title and title.lower() not in entries_by_key:
                    entries_by_key[title.lower()] = (
                        m_obj.get("id"),
                        title,
                        "",
                    )

            all_items = list(entries_by_key.values())
            total = len(all_items)
            if total == 0:
                return [], 0

            skip = max(0, (max(1, page) - 1) * max(1, page_size))
            page_slice = all_items[skip : skip + max(1, page_size)]
            summaries = [
                self._resolve_movie_summary(db, mid, mtitle, mposter)
                for mid, mtitle, mposter in page_slice
            ]
            return summaries, total
        except Exception:
            return [], 0

    def get_user_lists(self, username: str) -> List[UserListSummary]:
        """
        Retrieves all personal movie lists belonging to `username` by merging
        `mongodb["lists"]` and `mongodb["users"].lists`.
        """
        clean_user = (username or "").strip().lstrip("@")
        if not clean_user:
            return []

        db = self._get_mongo_db()
        if db is None:
            return []

        try:
            rx_user = {"$regex": f"^{re.escape(clean_user)}$", "$options": "i"}
            merged_lists: Dict[str, List[Any]] = {}

            # Dedicated `lists` collection
            for ldoc in db["lists"].find({"owner.username": rx_user}):
                lname = str(ldoc.get("name") or "").strip()
                if not lname:
                    continue
                ldesc = str(ldoc.get("description") or "").strip()
                lkey = lname.lower()
                if lkey not in merged_lists:
                    merged_lists[lkey] = [lname, ldesc, {}]
                elif ldesc and not merged_lists[lkey][1]:
                    merged_lists[lkey][1] = ldesc
                movies_map = merged_lists[lkey][2]
                for m in ldoc.get("movies") or []:
                    mtitle = str(m.get("title") or "").strip()
                    if mtitle and mtitle.lower() not in movies_map:
                        movies_map[mtitle.lower()] = (
                            m.get("id"),
                            mtitle,
                            str(m.get("poster_url") or ""),
                        )

            # Embedded `lists` array in `users` collection
            user_doc = db["users"].find_one({"username": rx_user}, {"lists": 1})
            if user_doc:
                for ulist in user_doc.get("lists") or []:
                    lname = str(ulist.get("name") or "").strip()
                    if not lname:
                        continue
                    ldesc = str(ulist.get("description") or "").strip()
                    lkey = lname.lower()
                    if lkey not in merged_lists:
                        merged_lists[lkey] = [lname, ldesc, {}]
                    elif ldesc and not merged_lists[lkey][1]:
                        merged_lists[lkey][1] = ldesc
                    movies_map = merged_lists[lkey][2]
                    for m in ulist.get("movies") or []:
                        mtitle = str(m.get("title") or "").strip()
                        if mtitle and mtitle.lower() not in movies_map:
                            movies_map[mtitle.lower()] = (
                                m.get("id"),
                                mtitle,
                                str(m.get("poster_url") or ""),
                            )

            result: List[UserListSummary] = []
            for canonical_name, canonical_desc, movies_map in merged_lists.values():
                movies = [
                    self._resolve_movie_summary(db, mid, mtitle, mposter)
                    for mid, mtitle, mposter in movies_map.values()
                ]
                result.append(
                    UserListSummary(
                        name=canonical_name,
                        description=canonical_desc,
                        movies=movies,
                    )
                )
            return result
        except Exception:
            return []

    def get_followers(
        self,
        username: str,
        viewer_username: str = "",
    ) -> List[Dict[str, Any]]:
        """Retrieves the list of accounts that follow `username`."""
        clean_user = (username or "").strip().lstrip("@")
        if not clean_user:
            return []

        db = self._get_mongo_db()
        if db is None:
            return []

        try:
            clean_viewer = (viewer_username or "").strip().lstrip("@")
            viewer_following = (
                {u.lower() for u in self._collect_following_set(db, clean_viewer)}
                if clean_viewer
                else set()
            )
            followers = self._collect_followers_set(db, clean_user)
            rows: List[Dict[str, Any]] = []
            for f_user in followers:
                f_followers = self._collect_followers_set(db, f_user)
                rows.append(
                    {
                        "username": f_user,
                        "followers_count": len(f_followers),
                        "is_following": f_user.lower() in viewer_following,
                    }
                )
            return rows
        except Exception:
            return []

    def get_following(
        self,
        username: str,
        viewer_username: str = "",
    ) -> List[Dict[str, Any]]:
        """Retrieves the list of accounts followed by `username`."""
        clean_user = (username or "").strip().lstrip("@")
        if not clean_user:
            return []

        db = self._get_mongo_db()
        if db is None:
            return []

        try:
            clean_viewer = (viewer_username or "").strip().lstrip("@")
            viewer_following = (
                {u.lower() for u in self._collect_following_set(db, clean_viewer)}
                if clean_viewer
                else set()
            )
            following = self._collect_following_set(db, clean_user)
            rows: List[Dict[str, Any]] = []
            for f_user in following:
                f_followers = self._collect_followers_set(db, f_user)
                rows.append(
                    {
                        "username": f_user,
                        "followers_count": len(f_followers),
                        "is_following": f_user.lower() in viewer_following,
                    }
                )
            return rows
        except Exception:
            return []

    def get_user_movie_status(
        self,
        username: str,
        movie_title: str,
        movie_id: str = "",
    ) -> Dict[str, Any]:
        """
        Returns the persistent interaction state between `username` and a movie:
            - watched (bool)
            - liked (bool)
            - likes_count (int)
            - existing_review (Optional[Dict[str, Any]])
        """
        state: Dict[str, Any] = {
            "watched": False,
            "liked": False,
            "likes_count": 0,
            "existing_review": None,
            "watched_at": None,
            "viewed_on": "",
        }
        clean_user = (username or "").strip().lstrip("@")
        clean_title = (movie_title or "").strip()
        db = self._get_mongo_db()
        if db is None or not clean_title:
            return state

        try:
            rx_user = {"$regex": f"^{re.escape(clean_user)}$", "$options": "i"}
            rx_title = {"$regex": f"^{re.escape(clean_title)}$", "$options": "i"}

            user_doc = db["users"].find_one(
                {"username": rx_user},
                {"watched_movies": 1, "liked_movies": 1},
            )
            if user_doc:
                for m in user_doc.get("watched_movies") or []:
                    if not isinstance(m, dict):
                        continue
                    same_id = bool(movie_id and str(m.get("id") or "") == str(movie_id))
                    same_title = str(m.get("title") or "").lower() == clean_title.lower()
                    if same_id or same_title:
                        state["watched"] = True
                        state["watched_at"] = m.get("watched_at")
                        state["viewed_on"] = str(m.get("viewed_on") or "")
                        break
                liked_titles = {
                    str(m.get("title") or "").lower()
                    for m in (user_doc.get("liked_movies") or [])
                }
                if clean_title.lower() in liked_titles:
                    state["liked"] = True

            rev_doc = db["reviews"].find_one(
                {"owner.username": rx_user, "movie.title": rx_title}
            )
            if rev_doc is not None:
                if state["watched"] and state["watched_at"] is None:
                    state["watched_at"] = rev_doc.get("created_at")
                state["existing_review"] = {
                    "_id": str(rev_doc.get("_id", "")),
                    "rating": float(rev_doc.get("rating") or 5.0),
                    "content": str(rev_doc.get("content") or ""),
                    "likes": int(rev_doc.get("likes") or 0),
                    "liked_by": list(rev_doc.get("liked_by") or []),
                }
        except Exception:
            pass

        return state

    def get_friends_feed(
        self,
        username: str,
        limit: int = 50,
        days: int = 7,
    ) -> List[Dict[str, Any]]:
        """
        Collects recent activity (watched movies, liked movies, and reviews) from
        the last `days` days: first for followed accounts (`section='following'`),
        then general community activity (`section='general'`).
        """
        clean = (username or "").strip().lstrip("@")
        if not clean:
            return []

        db = self._get_mongo_db()
        if db is None:
            return []

        try:
            now = datetime.now(timezone.utc)
            cutoff = now - timedelta(days=max(1, days))

            def _parse_dt(val: Any) -> Optional[datetime]:
                if isinstance(val, datetime):
                    return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
                raw = str(val or "").strip()
                if not raw:
                    return None
                try:
                    iso = raw.replace("Z", "+00:00")
                    dt = datetime.fromisoformat(iso)
                    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
                except Exception:
                    pass
                for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
                    try:
                        return datetime.strptime(raw[: len(fmt)], fmt).replace(tzinfo=timezone.utc)
                    except Exception:
                        continue
                return None

            def _norm_ts(val: Any) -> str:
                dt = _parse_dt(val)
                if dt is not None:
                    return dt.strftime("%Y-%m-%d %H:%M")
                return str(val or "")[:16]

            def _in_window(val: Any) -> bool:
                dt = _parse_dt(val)
                return dt is not None and dt >= cutoff

            def _time_ago(val: Any) -> str:
                dt = _parse_dt(val)
                if dt is None:
                    return ""
                secs = max(0, int((now - dt).total_seconds()))
                if secs < 60:
                    return "just now"
                if secs < 3600:
                    return f"{secs // 60}m ago"
                if secs < 86400:
                    return f"{secs // 3600}h ago"
                return f"{secs // 86400}d ago"

            def _build_events(
                user_docs: List[Dict[str, Any]],
                rev_docs: List[Dict[str, Any]],
                section: str,
            ) -> List[Dict[str, Any]]:
                avatar_by_user: Dict[str, str] = {}
                ev_list: List[Dict[str, Any]] = []

                for udoc in user_docs:
                    uname = str(udoc.get("username") or "").strip()
                    if not uname:
                        continue
                    avatar = str(udoc.get("avatar_url") or "")
                    avatar_by_user[uname.lower()] = avatar

                    for w in (udoc.get("watched_movies") or [])[-15:]:
                        m_title = str(w.get("title") or "") if isinstance(w, dict) else str(w or "")
                        m_poster = str(w.get("poster_url") or "") if isinstance(w, dict) else ""
                        raw_ts = w.get("watched_at") if isinstance(w, dict) else ""
                        if not m_title or not _in_window(raw_ts):
                            continue
                        ev_list.append(
                            {
                                "username": uname,
                                "avatar_url": avatar,
                                "action": "viewed",
                                "movie_title": m_title,
                                "poster_url": m_poster,
                                "rating": 0.0,
                                "description": "Viewed",
                                "detail": "",
                                "created_at": _norm_ts(raw_ts),
                                "time_ago": _time_ago(raw_ts),
                                "section": section,
                            }
                        )

                    for lk in (udoc.get("liked_movies") or [])[-15:]:
                        m_title = str(lk.get("title") or "") if isinstance(lk, dict) else str(lk or "")
                        m_poster = str(lk.get("poster_url") or "") if isinstance(lk, dict) else ""
                        raw_ts = lk.get("liked_at") if isinstance(lk, dict) else ""
                        if not m_title or not _in_window(raw_ts):
                            continue
                        ev_list.append(
                            {
                                "username": uname,
                                "avatar_url": avatar,
                                "action": "liked",
                                "movie_title": m_title,
                                "poster_url": m_poster,
                                "rating": 0.0,
                                "description": "Liked",
                                "detail": "",
                                "created_at": _norm_ts(raw_ts),
                                "time_ago": _time_ago(raw_ts),
                                "section": section,
                            }
                        )

                for rdoc in rev_docs:
                    owner = rdoc.get("owner") or {}
                    movie = rdoc.get("movie") or {}
                    uname = str(owner.get("username") or "").strip()
                    m_title = str(movie.get("title") or "").strip()
                    raw_ts = rdoc.get("created_at")
                    if not uname or not m_title or not _in_window(raw_ts):
                        continue
                    rating = float(rdoc.get("rating") or 0.0)
                    content = str(rdoc.get("content") or "").strip()
                    if len(content) > 180:
                        content = content[:177] + "..."
                    action_kind = "reviewed" if content else "rated"
                    ev_list.append(
                        {
                            "username": uname,
                            "avatar_url": avatar_by_user.get(uname.lower(), ""),
                            "action": action_kind,
                            "movie_title": m_title,
                            "poster_url": "",
                            "rating": rating,
                            "description": f"{action_kind.capitalize()} (★ {rating:.1f})",
                            "detail": content if action_kind == "reviewed" else "",
                            "created_at": _norm_ts(raw_ts),
                            "time_ago": _time_ago(raw_ts),
                            "section": section,
                        }
                    )

                missing_titles = sorted(
                    {
                        ev["movie_title"]
                        for ev in ev_list
                        if ev.get("movie_title") and not ev.get("poster_url")
                    }
                )
                if missing_titles:
                    poster_by_title: Dict[str, str] = {}
                    for mdoc in db["movies"].find(
                        {"title": {"$in": missing_titles}},
                        {"title": 1, "poster_url": 1},
                    ):
                        t = str(mdoc.get("title") or "")
                        p = str(mdoc.get("poster_url") or "")
                        if t and p:
                            poster_by_title[t.lower()] = p
                    for ev in ev_list:
                        if not ev.get("poster_url"):
                            ev["poster_url"] = poster_by_title.get(
                                ev["movie_title"].lower(), ""
                            )

                ev_list.sort(key=lambda ev: str(ev.get("created_at") or ""), reverse=True)
                return ev_list[:limit]

            friends = self._collect_following_set(db, clean)
            friend_lower = {f.lower() for f in friends}
            following_events: List[Dict[str, Any]] = []
            if friends:
                friend_regexes = [
                    {"$regex": f"^{re.escape(f)}$", "$options": "i"} for f in friends
                ]
                f_user_docs = list(
                    db["users"].find(
                        {"$or": [{"username": rx} for rx in friend_regexes]},
                        {"username": 1, "avatar_url": 1, "watched_movies": 1, "liked_movies": 1},
                    )
                )
                f_rev_docs = list(
                    db["reviews"]
                    .find({"$or": [{"owner.username": rx} for rx in friend_regexes]})
                    .sort("created_at", -1)
                    .limit(limit)
                )
                following_events = _build_events(f_user_docs, f_rev_docs, "following")

            # General community section (excluding self & followed users)
            excluded = friend_lower | {clean.lower()}
            g_user_docs = [
                u
                for u in db["users"]
                .find({}, {"username": 1, "avatar_url": 1, "watched_movies": 1, "liked_movies": 1})
                .limit(60)
                if str(u.get("username") or "").strip().lower() not in excluded
            ]
            g_rev_docs = [
                r
                for r in db["reviews"].find({}).sort("created_at", -1).limit(limit * 2)
                if str(((r.get("owner") or {}).get("username")) or "").strip().lower()
                not in excluded
            ]
            general_events = _build_events(g_user_docs, g_rev_docs, "general")

            return following_events + general_events
        except Exception:
            return []

    def get_feed_section_page(
        self,
        viewer_username: str,
        action: str,
        *,
        skip: int = 0,
        limit: int = 12,
        search_query: str = "",
        scope: str = "all",
        movie_title: str = "",
        start_date: str = "",
        end_date: str = "",
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """
        Fetches a paginated batch (`skip`, `limit`) of feed activity for a single section
        (`reviewed`, `viewed`, `liked`, or `rated`), with optional user/movie search filter,
        scope (`all`, `following`, `general`), explicit `movie_title`, and date range
        (`start_date` / `end_date` in `YYYY-MM-DD`).
        Returns `(items, has_more)`.
        """
        db = self._get_mongo_db()
        if db is None:
            return [], False

        clean_viewer = (viewer_username or "").strip().lstrip("@")
        clean_search = (search_query or "").strip().lstrip("@").lower()
        clean_movie = (movie_title or "").strip().lower()
        clean_action = (action or "reviewed").strip().lower()
        clean_scope = (scope or "all").strip().lower()
        skip = max(0, int(skip))
        limit = max(1, int(limit))

        try:
            now = datetime.now(timezone.utc)

            def _parse_dt(val: Any) -> Optional[datetime]:
                if isinstance(val, datetime):
                    return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
                raw = str(val or "").strip()
                if not raw:
                    return None
                try:
                    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
                except Exception:
                    pass
                for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
                    try:
                        return datetime.strptime(raw[: len(fmt)], fmt).replace(tzinfo=timezone.utc)
                    except Exception:
                        continue
                return None

            start_dt = _parse_dt(start_date) if (start_date or "").strip() else None
            end_dt = _parse_dt(end_date) if (end_date or "").strip() else None
            if end_dt is not None and len((end_date or "").strip()) <= 10:
                end_dt = end_dt.replace(hour=23, minute=59, second=59)

            def _in_date_range(val: Any) -> bool:
                if start_dt is None and end_dt is None:
                    return True
                dt = _parse_dt(val)
                if dt is None:
                    return False
                if start_dt is not None and dt < start_dt:
                    return False
                if end_dt is not None and dt > end_dt:
                    return False
                return True

            def _time_ago(val: Any) -> str:
                dt = _parse_dt(val)
                if dt is None:
                    return ""
                secs = max(0, int((now - dt).total_seconds()))
                if secs < 60:
                    return "just now"
                if secs < 3600:
                    return f"{secs // 60}m ago"
                if secs < 86400:
                    return f"{secs // 3600}h ago"
                return f"{secs // 86400}d ago"

            def _norm_ts(val: Any) -> str:
                dt = _parse_dt(val)
                return dt.strftime("%Y-%m-%d %H:%M") if dt is not None else str(val or "")[:16]

            friends = self._collect_following_set(db, clean_viewer) if clean_viewer else set()
            friend_lower = {f.lower() for f in friends}

            def _user_allowed(uname: str) -> bool:
                ul = uname.lower()
                if clean_scope == "following":
                    return ul in friend_lower
                if clean_scope == "general":
                    return ul not in friend_lower and ul != clean_viewer.lower()
                return True

            events: List[Dict[str, Any]] = []

            if clean_action in ("reviewed", "rated"):
                query: Dict[str, Any] = {}
                if clean_action == "reviewed":
                    query["content"] = {"$exists": True, "$ne": ""}
                else:
                    query["rating"] = {"$gt": 0}

                if clean_scope == "following":
                    if not friends:
                        return [], False
                    query["$or"] = [
                        {"owner.username": {"$regex": f"^{re.escape(f)}$", "$options": "i"}}
                        for f in friends
                    ]

                if clean_search:
                    rx = {"$regex": re.escape(clean_search), "$options": "i"}
                    search_clause = {"$or": [{"owner.username": rx}, {"movie.title": rx}]}
                    query = {"$and": [query, search_clause]} if query else search_clause

                if clean_movie:
                    movie_clause = {"movie.title": {"$regex": re.escape(clean_movie), "$options": "i"}}
                    query = {"$and": [query, movie_clause]} if query else movie_clause

                if start_dt is not None or end_dt is not None:
                    date_cond: Dict[str, Any] = {}
                    if start_dt is not None:
                        date_cond["$gte"] = start_dt
                    if end_dt is not None:
                        date_cond["$lte"] = end_dt
                    date_clause = {"created_at": date_cond}
                    query = {"$and": [query, date_clause]} if query else date_clause

                # If general scope, filter excluded users in Python after fetch or via $nin
                if clean_scope == "general":
                    excluded_list = list(friend_lower | ({clean_viewer.lower()} if clean_viewer else set()))
                    if excluded_list:
                        rx_excl = [re.compile(f"^{re.escape(u)}$", re.IGNORECASE) for u in excluded_list]
                        excl_clause = {"owner.username": {"$nin": rx_excl}}
                        query = {"$and": [query, excl_clause]} if query else excl_clause

                cursor = (
                    db["reviews"]
                    .find(query)
                    .sort("created_at", -1)
                    .skip(skip)
                    .limit(limit + 1)
                )
                docs = list(cursor)
                has_more = len(docs) > limit
                for rdoc in docs[:limit]:
                    owner = rdoc.get("owner") or {}
                    movie = rdoc.get("movie") or {}
                    uname = str(owner.get("username") or "").strip()
                    m_title = str(movie.get("title") or "").strip()
                    if not uname or not m_title:
                        continue
                    rating = float(rdoc.get("rating") or 0.0)
                    content = str(rdoc.get("content") or "").strip()
                    if len(content) > 160:
                        content = content[:157] + "..."
                    raw_ts = rdoc.get("created_at")
                    events.append(
                        {
                            "username": uname,
                            "avatar_url": "",
                            "action": clean_action,
                            "movie_title": m_title,
                            "poster_url": "",
                            "rating": rating,
                            "description": f"{clean_action.capitalize()} (★ {rating:.1f})",
                            "detail": content if clean_action == "reviewed" else "",
                            "created_at": _norm_ts(raw_ts),
                            "time_ago": _time_ago(raw_ts),
                        }
                    )

            else:
                # "viewed" (watched_movies) or "liked" (liked_movies)
                arr_field = "watched_movies" if clean_action == "viewed" else "liked_movies"
                ts_field = "watched_at" if clean_action == "viewed" else "liked_at"
                user_query: Dict[str, Any] = {arr_field: {"$exists": True, "$ne": []}}
                if clean_scope == "following":
                    if not friends:
                        return [], False
                    user_query["$or"] = [
                        {"username": {"$regex": f"^{re.escape(f)}$", "$options": "i"}}
                        for f in friends
                    ]

                all_ev: List[Dict[str, Any]] = []
                for udoc in db["users"].find(
                    user_query,
                    {"username": 1, "avatar_url": 1, arr_field: 1},
                ):
                    uname = str(udoc.get("username") or "").strip()
                    if not uname or not _user_allowed(uname):
                        continue
                    avatar = str(udoc.get("avatar_url") or "")
                    for item in (udoc.get(arr_field) or []):
                        m_title = str(item.get("title") or "") if isinstance(item, dict) else str(item or "")
                        if not m_title:
                            continue
                        if clean_search and clean_search not in uname.lower() and clean_search not in m_title.lower():
                            continue
                        if clean_movie and clean_movie not in m_title.lower():
                            continue
                        m_poster = str(item.get("poster_url") or "") if isinstance(item, dict) else ""
                        raw_ts = item.get(ts_field) if isinstance(item, dict) else ""
                        if not _in_date_range(raw_ts):
                            continue
                        all_ev.append(
                            {
                                "username": uname,
                                "avatar_url": avatar,
                                "action": clean_action,
                                "movie_title": m_title,
                                "poster_url": m_poster,
                                "rating": 0.0,
                                "description": clean_action.capitalize(),
                                "detail": "",
                                "created_at": _norm_ts(raw_ts),
                                "time_ago": _time_ago(raw_ts),
                            }
                        )

                all_ev.sort(key=lambda ev: str(ev.get("created_at") or ""), reverse=True)
                has_more = len(all_ev) > skip + limit
                events = all_ev[skip : skip + limit]

            # Batch-resolve missing avatars & movie posters for this <= 12 batch
            missing_users = sorted({ev["username"] for ev in events if ev["username"] and not ev["avatar_url"]})
            if missing_users:
                av_map: Dict[str, str] = {}
                for udoc in db["users"].find({"username": {"$in": missing_users}}, {"username": 1, "avatar_url": 1}):
                    un = str(udoc.get("username") or "")
                    if un and udoc.get("avatar_url"):
                        av_map[un.lower()] = str(udoc["avatar_url"])
                for ev in events:
                    if not ev["avatar_url"]:
                        ev["avatar_url"] = av_map.get(ev["username"].lower(), "")

            missing_titles = sorted({ev["movie_title"] for ev in events if ev["movie_title"] and not ev["poster_url"]})
            if missing_titles:
                p_map: Dict[str, str] = {}
                for mdoc in db["movies"].find({"title": {"$in": missing_titles}}, {"title": 1, "poster_url": 1}):
                    t = str(mdoc.get("title") or "")
                    if t and mdoc.get("poster_url"):
                        p_map[t.lower()] = str(mdoc["poster_url"])
                for ev in events:
                    if not ev["poster_url"]:
                        ev["poster_url"] = p_map.get(ev["movie_title"].lower(), "")

            return events, has_more
        except Exception:
            return [], False
