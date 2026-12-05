"""
Dgraph queries (DQL) repository for MovieVault (`databases/dgraph/queries.py`).

Polyglot persistence architecture:
1. Input identifiers (`username`, `movie_title`) are resolved to MongoDB `ObjectId`
   strings (`mongo_id`) via MongoDB.
2. Dgraph executes pure graph traversals over minimal `mongo_id` nodes, edges,
   and facets (`watched_at`, `rating`, `liked_at`), sorting top-K by `impact_score`
   or native edge counts (`count(~friends_with)`, `count(watched)`).
3. Returned `mongo_id` sets are batch-hydrated from MongoDB in a single `$in`
   query per collection (`movies`, `users`, `actors`, `directors`) to attach
   titles, release years, posters, ratings, runtimes, usernames, avatars, and names.
"""

from datetime import datetime, timedelta, timezone
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from bson import ObjectId
import pydgraph
from pymongo.database import Database

from databases.mongodb.connection import MongoConnection
from services.logger import log_warning, log_error

P_IMPACT = "impact_score"   # float @index(float)
F_RATING = "rating"         # facet of `rated`       (float)
F_WATCHED_AT = "watched_at" # facet of `watched`     (datetime)
F_LIKED_AT = "liked_at"     # facet of `liked_movie` (datetime)


def _num(value: float) -> str:
    """Formats a number safely for inlining in a DQL facet filter."""
    value = float(value)
    return str(int(value)) if value.is_integer() else repr(value)


def _since(days: int = 7) -> str:
    """ISO datetime (UTC) for `days` ago, safe to inline in a DQL facet filter."""
    dt = datetime.now(timezone.utc) - timedelta(days=days)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _to_object_ids(oids: Iterable[str]) -> List[ObjectId]:
    out: List[ObjectId] = []
    seen = set()
    for oid in oids:
        current_oid = str(oid or "").strip()
        if current_oid and current_oid not in seen and ObjectId.is_valid(current_oid):
            seen.add(current_oid)
            out.append(ObjectId(current_oid))
    return out


class RecommendationsRepository:
    """
    Repository class for social recommendations and graph discovery queries in Dgraph,
    with automatic MongoDB ObjectId resolution and batch hydration.
    """

    def __init__(
        self,
        client: Optional[pydgraph.DgraphClient] = None,
        mongo: Optional[Database] = None,
    ) -> None:
        self.client = client
        self.mongo = mongo

    def _resolve_client(
        self, client: Optional[pydgraph.DgraphClient] = None
    ) -> Optional[pydgraph.DgraphClient]:
        return client if client is not None else self.client

    def _resolve_mongo(self, mongo: Optional[Database] = None) -> Optional[Database]:
        if mongo is not None:
            return mongo
        if self.mongo is not None:
            return self.mongo

        try:
            connection = MongoConnection()
            if connection.initialized and connection.database is not None:
                return connection.database
        except Exception:
            log_error("Failed to connect to MongoDB for ObjectId resolution")
        return None

    @staticmethod
    def _run(
        client: Optional[pydgraph.DgraphClient],
        query: str,
        variables: Dict[str, str],
    ) -> Dict[str, Any]:
        """Runs a read-only DQL query and returns the decoded JSON (or {})."""
        if client is None:
            return {}
        transaction = client.txn(read_only=True)

        try:
            res = transaction.query(query, variables=variables)
            return json.loads(res.json)
        except Exception as exc:
            log_warning(f"Dgraph DQL query failed: {exc}")
            return {}
        finally:
            transaction.discard()


    @staticmethod
    def _resolve_user_mongo_id(database: Optional[Database], username_or_id: str) -> str:
        clean = (username_or_id or "").strip().lstrip("@")

        if not clean:
            return ""
        if ObjectId.is_valid(clean):
            return clean
        if database is None:
            return ""
        document = database["users"].find_one({"username": clean}, {"_id": 1})

        return str(document["_id"]) if document else ""

    @staticmethod
    def _resolve_movie_mongo_id(database: Optional[Database], title_or_id: str) -> str:
        clean = (title_or_id or "").strip()

        if not clean:
            return ""
        if ObjectId.is_valid(clean):
            return clean
        if database is None:
            return ""
        document = database["movies"].find_one({"title": clean}, {"_id": 1})

        return str(document["_id"]) if document else ""

    @staticmethod
    def _hydrate_movies(
        database: Optional[Database], movie_ids: Iterable[str]
    ) -> Dict[str, Dict[str, Any]]:
        if database is None:
            return {}
        oids = _to_object_ids(movie_ids)
        if not oids:
            return {}

        documents = database["movies"].find(
            {"_id": {"$in": oids}},
            {
                "_id": 1,
                "title": 1,
                "release_year": 1,
                "rating": 1,
                "genres": 1,
                "director": 1,
                "synopsis": 1,
                "poster_url": 1,
                "country": 1,
                "original_language": 1,
                "impact_score": 1,
                "runtime": 1,
            },
        )
        return {str(document["_id"]): document for document in documents}

    @staticmethod
    def _hydrate_users(
        database: Optional[Database], user_ids: Iterable[str]
    ) -> Dict[str, Dict[str, Any]]:
        if database is None:
            return {}
        oids = _to_object_ids(user_ids)
        if not oids:
            return {}

        documents = list(
            database["users"].find(
                {"_id": {"$in": oids}},
                {
                    "username": 1,
                    "avatar_url": 1,
                    "watched_movies": 1,
                    "lists": 1,
                    "following": 1,
                },
            )
        )
        # Batch review counts for these users
        review_counts: Dict[str, int] = {}
        try:
            pipeline = [
                {"$match": {"owner.id": {"$in": oids}}},
                {"$group": {"_id": "$owner.id", "cnt": {"$sum": 1}}},
            ]
            for grp in database["reviews"].aggregate(pipeline):
                review_counts[str(grp["_id"])] = int(grp.get("cnt") or 0)
        except Exception:
            pass

        result: Dict[str, Dict[str, Any]] = {}
        for d in documents:
            uid_s = str(d["_id"])
            d["_reviews_count"] = review_counts.get(uid_s, 0)
            result[uid_s] = d
        return result

    @staticmethod
    def _hydrate_people(
        db: Optional[Database], collection: str, person_ids: Iterable[str]
    ) -> Dict[str, str]:
        if db is None:
            return {}
        oids = _to_object_ids(person_ids)
        if not oids:
            return {}
        docs = db[collection].find({"_id": {"$in": oids}}, {"name": 1})
        return {str(d["_id"]): str(d.get("name") or "") for d in docs}

    @staticmethod
    def _movie_card_meta(m_id: str, m_doc: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "_movie_id": m_id,
            "_poster_url": str(m_doc.get("poster_url") or ""),
            "_rating": round(float(m_doc.get("rating") or 0.0), 2),
            "_genres": list(m_doc.get("genres") or []),
        }

    @staticmethod
    def _user_card_meta(
        u_id: str, u_doc: Dict[str, Any], followers: int, views_count: int
    ) -> Dict[str, Any]:
        return {
            "_user_id": u_id,
            "avatar_url": str(u_doc.get("avatar_url") or ""),
            "reviews_count": int(u_doc.get("_reviews_count") or 0),
            "watched_count": max(views_count, len(u_doc.get("watched_movies") or [])),
            "lists_count": len(u_doc.get("lists") or []),
            "followers_count": followers,
        }

    # ------------------------------------------------------------------
    # DGRAPH REQ 1: Users who liked my review on favorite movie
    # ------------------------------------------------------------------

    def users_who_liked_my_review(
        self,
        username: str,
        favorite_movie_title: str,
        client: Optional[pydgraph.DgraphClient] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        Recommends up to 10 users (not yet friends) who liked reviews written
        by `username` about `favorite_movie_title`, ordered by followers & views DESC.
        """
        active_client = self._resolve_client(client)
        db = self._resolve_mongo(mongo_db)
        user_id = self._resolve_user_mongo_id(db, username)
        movie_id = self._resolve_movie_mongo_id(db, favorite_movie_title)
        if not active_client or not user_id or not movie_id:
            return []

        query = """
        query q($user_id: string, $movie_id: string) {
          me as var(func: eq(mongo_id, $user_id))
          movie as var(func: eq(mongo_id, $movie_id))

          var(func: uid(me)) {
            friends_with { current_friends as uid }
            wrote @filter(uid_in(review_of, uid(movie))) {
              likers as ~liked_review
            }
          }

          result(func: uid(likers)) @filter(NOT uid(me) AND NOT uid(current_friends)) {
            mongo_id
            followers: count(~friends_with)
            views_count: count(watched)
          }
        }
        """
        data = self._run(
            active_client,
            query,
            {"$user_id": user_id, "$movie_id": movie_id},
        )
        raw_nodes = data.get("result") or []
        users_map = self._hydrate_users(db, [n.get("mongo_id", "") for n in raw_nodes])

        rows: List[Dict[str, Any]] = []
        for u in raw_nodes:
            u_id = str(u.get("mongo_id") or "")
            u_doc = users_map.get(u_id)
            if not u_doc:
                continue
            followers = int(u.get("followers") or 0)
            views_count = int(u.get("views_count") or 0)
            row: Dict[str, Any] = {
                "username": u_doc.get("username", ""),
                "followers": followers,
                "views_count": views_count,
            }
            row.update(self._user_card_meta(u_id, u_doc, followers, views_count))
            rows.append(row)

        rows.sort(key=lambda r: (r["followers"], r["views_count"]), reverse=True)
        return rows[:10]

    # ------------------------------------------------------------------
    # DGRAPH REQ 2: Movies watched recently by friends with rating >= min
    # ------------------------------------------------------------------

    def movies_watched_by_friends(
        self,
        username: str,
        min_rating: float = 4.0,
        client: Optional[pydgraph.DgraphClient] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        Recommends unwatched movies watched by friends in the last 7 days
        with rating >= `min_rating`, ordered by friends_rating DESC, title ASC.
        """
        active_client = self._resolve_client(client)
        db = self._resolve_mongo(mongo_db)
        user_id = self._resolve_user_mongo_id(db, username)
        if not active_client or not user_id:
            return []

        query = """
        query q($user_id: string) {
          me as var(func: eq(mongo_id, $user_id))

          result(func: uid(me)) {
            friends_with {
              mongo_id
              recent: watched @facets(ge(__F_WATCHED__, "__SINCE__")) @facets(__F_WATCHED__) {
                uid
              }
              rated @facets(ge(__F_RATING__, __MIN__)) @facets(__F_RATING__) {
                uid
                mongo_id
              }
            }
          }
        }
        """
        query = (
            query.replace("__F_WATCHED__", F_WATCHED_AT)
            .replace("__F_RATING__", F_RATING)
            .replace("__SINCE__", _since(7))
            .replace("__MIN__", _num(min_rating))
        )
        data = self._run(active_client, query, {"$user_id": user_id})

        best_by_id: Dict[str, float] = {}
        friend_events_by_movie: Dict[str, List[Dict[str, Any]]] = {}
        all_friend_ids: set[str] = set()
        for root in data.get("result") or []:
            for friend in root.get("friends_with") or []:
                f_id = str(friend.get("mongo_id") or "")
                recent_map: Dict[str, str] = {}
                for m in friend.get("recent") or []:
                    u = m.get("uid")
                    if u:
                        raw_ts = m.get(f"recent|{F_WATCHED_AT}")
                        recent_map[u] = str(raw_ts)[:10] if raw_ts else ""
                for m in friend.get("rated") or []:
                    u = m.get("uid")
                    if u not in recent_map:
                        continue
                    m_id = str(m.get("mongo_id") or "")
                    rating = m.get(f"rated|{F_RATING}")
                    if not m_id or rating is None:
                        continue
                    r_val = float(rating)
                    if m_id not in best_by_id or r_val > best_by_id[m_id]:
                        best_by_id[m_id] = r_val
                    if f_id:
                        all_friend_ids.add(f_id)
                    friend_events_by_movie.setdefault(m_id, []).append(
                        {
                            "friend_id": f_id,
                            "watched_at": recent_map[u],
                            "rating": round(r_val, 1),
                        }
                    )

        movies_map = self._hydrate_movies(db, best_by_id.keys())
        friends_map = self._hydrate_users(db, all_friend_ids)

        # Hydrate any reviews written by these friends for these movies
        reviews_lookup: Dict[tuple[str, str], Dict[str, Any]] = {}
        if db is not None and all_friend_ids and best_by_id:
            try:
                f_oids = _to_object_ids(all_friend_ids)
                m_oids = _to_object_ids(best_by_id.keys())
                for rdoc in db["reviews"].find(
                    {"owner.id": {"$in": f_oids}, "movie.id": {"$in": m_oids}},
                    {"owner": 1, "movie": 1, "content": 1, "rating": 1, "created_at": 1},
                ):
                    o_id = str((rdoc.get("owner") or {}).get("id") or "")
                    mv_id = str((rdoc.get("movie") or {}).get("id") or "")
                    if o_id and mv_id:
                        reviews_lookup[(o_id, mv_id)] = rdoc
            except Exception:
                pass

        rows: List[Dict[str, Any]] = []
        for m_id, friends_rating in best_by_id.items():
            m_doc = movies_map.get(m_id)
            if not m_doc:
                continue
            dir_obj = m_doc.get("director")
            director_name = (
                str(dir_obj.get("name") or "")
                if isinstance(dir_obj, dict)
                else str(dir_obj or "")
            )
            friends_activity: List[Dict[str, Any]] = []
            for ev in friend_events_by_movie.get(m_id, []):
                f_id = ev["friend_id"]
                f_doc = friends_map.get(f_id) or {}
                f_name = str(f_doc.get("username") or f_id or "friend")
                rev_doc = reviews_lookup.get((f_id, m_id))
                entry: Dict[str, Any] = {
                    "friend": f"@{f_name}",
                    "watched_at": ev["watched_at"],
                    "rating": ev["rating"],
                    "left_review": bool(rev_doc),
                }
                if rev_doc and str(rev_doc.get("content") or "").strip():
                    entry["review"] = str(rev_doc.get("content") or "").strip()
                friends_activity.append(entry)

            row: Dict[str, Any] = {
                "movie_title": m_doc.get("title", ""),
                "release_year": int(m_doc.get("release_year") or 0),
                "movie_rating": round(float(m_doc.get("rating") or 0.0), 1),
                "genres": list(m_doc.get("genres") or []),
                "director": director_name,
                "synopsis": str(m_doc.get("synopsis") or ""),
                "friends_activity": friends_activity,
            }
            row.update(self._movie_card_meta(m_id, m_doc))
            rows.append(row)

        rows.sort(key=lambda r: (-best_by_id.get(r["_movie_id"], 0.0), r["movie_title"] or ""))
        return rows

    # ------------------------------------------------------------------
    # DGRAPH REQ 3: Same-genre movies not in personal list (2-hop Genre)
    # ------------------------------------------------------------------

    def same_genre_not_in_personal_list(
        self,
        username: str,
        list_name: str,
        selected_movie_title: str,
        client: Optional[pydgraph.DgraphClient] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        Recommends up to 10 movies sharing at least one genre with `selected_movie_title`
        from the user's `list_name`, excluding movies already in that list,
        ordered by `impact_score` DESC.
        """
        active_client = self._resolve_client(client)
        db = self._resolve_mongo(mongo_db)
        user_id = self._resolve_user_mongo_id(db, username)
        movie_id = self._resolve_movie_mongo_id(db, selected_movie_title)
        clean_list = (list_name or "").strip().lower()
        if not active_client or not user_id or not movie_id or not clean_list:
            return []

        query = """
        query q($user_id: string, $list: string, $movie_id: string) {
          var(func: eq(mongo_id, $user_id)) {
            created_list @filter(eq(list_name, $list)) {
              inlist as has_movie
            }
          }

          var(func: eq(mongo_id, $movie_id)) @filter(uid(inlist)) {
            has_genre {
              target_genres as uid
              ~has_genre @filter(NOT uid(inlist)) {
                cand as uid
              }
            }
          }

          result(func: uid(cand), orderdesc: __IMPACT__, first: 10) {
            mongo_id
            __IMPACT__
            matched_genres: has_genre @filter(uid(target_genres)) {
              genre_name
            }
          }
        }
        """.replace("__IMPACT__", P_IMPACT)

        data = self._run(
            active_client,
            query,
            {"$user_id": user_id, "$list": clean_list, "$movie_id": movie_id},
        )
        raw_nodes = data.get("result") or []
        movies_map = self._hydrate_movies(db, [n.get("mongo_id", "") for n in raw_nodes])

        rows: List[Dict[str, Any]] = []
        for m in raw_nodes:
            m_id = str(m.get("mongo_id") or "")
            m_doc = movies_map.get(m_id)
            if not m_doc:
                continue
            matched = [
                str(g.get("genre_name") or "").title()
                for g in (m.get("matched_genres") or [])
                if g.get("genre_name")
            ]
            genre_str = ", ".join(matched) if matched else ", ".join(m_doc.get("genres") or [])
            impact = round(float(m.get(P_IMPACT) or m_doc.get("impact_score") or 0.0), 2)
            row: Dict[str, Any] = {
                "movie_title": m_doc.get("title", ""),
                "release_year": int(m_doc.get("release_year") or 0),
                "genre": genre_str,
                "impact_score": impact,
                "_reason": f"Genre: {genre_str}" if genre_str else "",
            }
            row.update(self._movie_card_meta(m_id, m_doc))
            rows.append(row)
        return rows

    # ------------------------------------------------------------------
    # DGRAPH REQ 4: Movies liked by friends sharing a director
    # ------------------------------------------------------------------

    def movies_liked_by_friends_same_director(
        self,
        username: str,
        client: Optional[pydgraph.DgraphClient] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        Recommends up to 5 unwatched movies liked by friends whose director
        also directed another movie liked by `username`, ordered by `impact_score` DESC.
        """
        active_client = self._resolve_client(client)
        db = self._resolve_mongo(mongo_db)
        user_id = self._resolve_user_mongo_id(db, username)
        if not active_client or not user_id:
            return []

        query = """
        query q($user_id: string) {
          me as var(func: eq(mongo_id, $user_id))

          var(func: uid(me)) {
            watched { seen as uid }
            liked_movie { ~directed { liked_dirs as uid } }
            friends_with {
              my_friends as uid
              liked_movie { friends_liked as uid }
            }
          }

          var(func: uid(liked_dirs)) {
            directed @filter(uid(friends_liked) AND NOT uid(seen)) { cand as uid }
          }

          result(func: uid(cand), orderdesc: __IMPACT__, first: 5) {
            mongo_id
            __IMPACT__
            directors: ~directed @filter(uid(liked_dirs)) { mongo_id }
            liked_by_friends: ~liked_movie @filter(uid(my_friends)) @facets(__F_LIKED__) {
              mongo_id
            }
          }
        }
        """.replace("__IMPACT__", P_IMPACT).replace("__F_LIKED__", F_LIKED_AT)

        data = self._run(active_client, query, {"$user_id": user_id})
        raw_nodes = data.get("result") or []
        movie_ids = [str(n.get("mongo_id") or "") for n in raw_nodes if n.get("mongo_id")]
        movies_map = self._hydrate_movies(db, movie_ids)
        dir_ids = [
            d.get("mongo_id", "")
            for n in raw_nodes
            for d in (n.get("directors") or [])
        ]
        dirs_map = self._hydrate_people(db, "directors", dir_ids)

        all_friend_ids = {
            str(f.get("mongo_id") or "")
            for n in raw_nodes
            for f in (n.get("liked_by_friends") or [])
            if f.get("mongo_id")
        }
        friends_map = self._hydrate_users(db, all_friend_ids)

        reviews_lookup: Dict[tuple[str, str], Dict[str, Any]] = {}
        if db is not None and all_friend_ids and movie_ids:
            try:
                f_oids = _to_object_ids(all_friend_ids)
                m_oids = _to_object_ids(movie_ids)
                for rdoc in db["reviews"].find(
                    {"owner.id": {"$in": f_oids}, "movie.id": {"$in": m_oids}},
                    {"owner": 1, "movie": 1, "content": 1, "rating": 1, "created_at": 1},
                ):
                    o_id = str((rdoc.get("owner") or {}).get("id") or "")
                    mv_id = str((rdoc.get("movie") or {}).get("id") or "")
                    if o_id and mv_id:
                        reviews_lookup[(o_id, mv_id)] = rdoc
            except Exception:
                pass

        rows: List[Dict[str, Any]] = []
        for m in raw_nodes:
            m_id = str(m.get("mongo_id") or "")
            m_doc = movies_map.get(m_id)
            if not m_doc:
                continue
            dir_names = [
                dirs_map[d["mongo_id"]]
                for d in (m.get("directors") or [])
                if d.get("mongo_id") in dirs_map and dirs_map[d["mongo_id"]]
            ]
            director_str = ", ".join(dir_names)
            impact = round(float(m.get(P_IMPACT) or m_doc.get("impact_score") or 0.0), 2)

            friends_who_liked: List[Dict[str, Any]] = []
            seen_f: set[str] = set()
            for f_node in m.get("liked_by_friends") or []:
                f_id = str(f_node.get("mongo_id") or "")
                if not f_id or f_id in seen_f:
                    continue
                seen_f.add(f_id)
                f_doc = friends_map.get(f_id) or {}
                f_name = str(f_doc.get("username") or f_id)
                raw_liked = f_node.get(f"liked_by_friends|{F_LIKED_AT}")
                liked_str = str(raw_liked)[:10] if raw_liked else ""
                rev_doc = reviews_lookup.get((f_id, m_id))
                entry: Dict[str, Any] = {
                    "friend": f"@{f_name}",
                    "liked_at": liked_str,
                    "left_review": bool(rev_doc),
                }
                if rev_doc:
                    if rev_doc.get("rating") is not None:
                        entry["rating"] = round(float(rev_doc.get("rating") or 0.0), 1)
                    rev_text = str(rev_doc.get("content") or "").strip()
                    if rev_text:
                        entry["review"] = rev_text
                friends_who_liked.append(entry)

            row: Dict[str, Any] = {
                "movie_title": m_doc.get("title", ""),
                "release_year": int(m_doc.get("release_year") or 0),
                "movie_rating": round(float(m_doc.get("rating") or 0.0), 1),
                "genres": list(m_doc.get("genres") or []),
                "director": director_str,
                "impact_score": impact,
                "synopsis": str(m_doc.get("synopsis") or ""),
                "friends_who_liked": friends_who_liked,
            }
            row.update(self._movie_card_meta(m_id, m_doc))
            rows.append(row)
        return rows

    # ------------------------------------------------------------------
    # DGRAPH REQ 5: Unwatched movies NOT in list sharing actor w/ liked movie
    # ------------------------------------------------------------------

    def movies_sharing_actor_with_liked_movie(
        self,
        username: str,
        list_name: str = "",
        client: Optional[pydgraph.DgraphClient] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        Recommends up to 5 unwatched movies that feature an actor present in
        one or more movies liked by `username`, ordered by `impact_score` DESC,
        including clear explanations of which actor also appeared in which liked movie(s).
        """
        active_client = self._resolve_client(client)
        db = self._resolve_mongo(mongo_db)
        user_id = self._resolve_user_mongo_id(db, username)
        if not active_client or not user_id:
            return []

        query = """
        query q($user_id: string) {
          me as var(func: eq(mongo_id, $user_id))

          var(func: uid(me)) {
            watched { seen as uid }
            liked_movie { liked as uid }
          }

          var(func: uid(liked)) {
            ~acted_in { actors as uid }
          }

          var(func: uid(actors)) {
            acted_in @filter(NOT uid(seen)) { cand as uid }
          }

          result(func: uid(cand), orderdesc: __IMPACT__, first: 5) {
            mongo_id
            __IMPACT__
            shared: ~acted_in @filter(uid(actors)) {
              mongo_id
              from_liked: acted_in @filter(uid(liked)) { mongo_id }
            }
          }
        }
        """.replace("__IMPACT__", P_IMPACT)

        data = self._run(active_client, query, {"$user_id": user_id})
        raw_nodes = data.get("result") or []

        all_movie_ids: set[str] = set()
        actor_ids: List[str] = []
        for n in raw_nodes:
            if n.get("mongo_id"):
                all_movie_ids.add(str(n["mongo_id"]))
            for a in n.get("shared") or []:
                if a.get("mongo_id"):
                    actor_ids.append(str(a["mongo_id"]))
                for lm in a.get("from_liked") or []:
                    if lm.get("mongo_id"):
                        all_movie_ids.add(str(lm["mongo_id"]))

        movies_map = self._hydrate_movies(db, all_movie_ids)
        actors_map = self._hydrate_people(db, "actors", actor_ids)

        rows: List[Dict[str, Any]] = []
        for m in raw_nodes:
            m_id = str(m.get("mongo_id") or "")
            m_doc = movies_map.get(m_id)
            if not m_doc:
                continue

            actor_names: List[str] = []
            reasons: List[str] = []
            seen_actors: set[str] = set()
            for a in m.get("shared") or []:
                a_id = str(a.get("mongo_id") or "")
                a_name = actors_map.get(a_id, "")
                if not a_name or a_id in seen_actors:
                    continue
                seen_actors.add(a_id)
                actor_names.append(a_name)
                liked_titles: List[str] = []
                for lm in a.get("from_liked") or []:
                    lm_id = str(lm.get("mongo_id") or "")
                    lm_doc = movies_map.get(lm_id)
                    if lm_doc and lm_doc.get("title"):
                        t = str(lm_doc["title"])
                        if t not in liked_titles:
                            liked_titles.append(t)
                if liked_titles:
                    reasons.append(f"{a_name} also appears in {', '.join(liked_titles)}")
                else:
                    reasons.append(f"Features {a_name} from a movie you liked")

            shared_str = ", ".join(actor_names[:3])
            impact = round(float(m.get(P_IMPACT) or m_doc.get("impact_score") or 0.0), 2)
            row: Dict[str, Any] = {
                "movie_title": m_doc.get("title", ""),
                "release_year": int(m_doc.get("release_year") or 0),
                "movie_rating": round(float(m_doc.get("rating") or 0.0), 1),
                "genres": list(m_doc.get("genres") or []),
                "shared_actor": shared_str,
                "impact_score": impact,
                "why_recommended": reasons,
                "synopsis": str(m_doc.get("synopsis") or ""),
            }
            row.update(self._movie_card_meta(m_id, m_doc))
            rows.append(row)
        return rows

    # ------------------------------------------------------------------
    # DGRAPH REQ 6: Potential friends with shared taste (>= min_shared_movies)
    # ------------------------------------------------------------------

    def friends_by_shared_taste(
        self,
        username: str,
        min_rating: float = 4.0,
        min_shared_movies: int = 5,
        client: Optional[pydgraph.DgraphClient] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        Recommends up to 10 potential friends (not yet followed) who rated >= `min_rating`
        at least `min_shared_movies` movies that `username` also rated >= `min_rating`,
        ordered by followers & views DESC.
        """
        active_client = self._resolve_client(client)
        db = self._resolve_mongo(mongo_db)
        user_id = self._resolve_user_mongo_id(db, username)
        if not active_client or not user_id:
            return []

        query = """
        query q($user_id: string) {
          me as var(func: eq(mongo_id, $user_id))

          var(func: uid(me)) {
            rated @facets(ge(__F_RATING__, __MIN__)) { mine as uid }
            friends_with { current_friends as uid }
          }

          var(func: uid(mine)) {
            cand as ~rated @filter(NOT uid(me) AND NOT uid(current_friends))
          }

          me_profile(func: uid(me)) {
            my_rated: rated @facets(ge(__F_RATING__, __MIN__)) @facets(__F_RATING__) {
              mongo_id
            }
            my_liked: liked_movie @filter(uid(mine)) {
              mongo_id
            }
          }

          result(func: uid(cand)) {
            mongo_id
            followers: count(~friends_with)
            views_count: count(watched)
            shared: rated @filter(uid(mine)) @facets(ge(__F_RATING__, __MIN__)) @facets(__F_RATING__) {
              uid
              mongo_id
            }
            their_liked: liked_movie @filter(uid(mine)) {
              mongo_id
            }
          }
        }
        """.replace("__F_RATING__", F_RATING).replace("__MIN__", _num(min_rating))

        data = self._run(active_client, query, {"$user_id": user_id})

        my_ratings_map: Dict[str, float] = {}
        my_liked_ids: set[str] = set()
        for me_node in data.get("me_profile") or []:
            for mr in me_node.get("my_rated") or []:
                mid = str(mr.get("mongo_id") or "")
                rv = mr.get(f"my_rated|{F_RATING}")
                if mid and rv is not None:
                    my_ratings_map[mid] = float(rv)
            for ml in me_node.get("my_liked") or []:
                mid = str(ml.get("mongo_id") or "")
                if mid:
                    my_liked_ids.add(mid)

        qualifying: List[Tuple[str, int, int, int, List[Dict[str, Any]], set[str]]] = []
        all_shared_movie_ids: set[str] = set()
        for u in data.get("result") or []:
            shared_nodes = u.get("shared") or []
            shared_cnt = len(shared_nodes)
            if shared_cnt >= min_shared_movies:
                their_liked_set = {
                    str(lm.get("mongo_id") or "")
                    for lm in (u.get("their_liked") or [])
                    if lm.get("mongo_id")
                }
                for sn in shared_nodes:
                    if sn.get("mongo_id"):
                        all_shared_movie_ids.add(str(sn["mongo_id"]))
                qualifying.append(
                    (
                        str(u.get("mongo_id") or ""),
                        int(u.get("followers") or 0),
                        int(u.get("views_count") or 0),
                        shared_cnt,
                        shared_nodes,
                        their_liked_set,
                    )
                )

        users_map = self._hydrate_users(db, [q[0] for q in qualifying])
        movies_map = self._hydrate_movies(db, all_shared_movie_ids)
        rows: List[Dict[str, Any]] = []
        for u_id, followers, views_count, shared_cnt, shared_nodes, their_liked_set in qualifying:
            u_doc = users_map.get(u_id)
            if not u_doc:
                continue

            shared_tastes: List[Dict[str, Any]] = []
            seen_m: set[str] = set()
            for sn in shared_nodes:
                m_id = str(sn.get("mongo_id") or "")
                if not m_id or m_id in seen_m:
                    continue
                seen_m.add(m_id)
                m_doc = movies_map.get(m_id) or {}
                m_title = str(m_doc.get("title") or m_id)
                their_r = sn.get(f"shared|{F_RATING}")
                your_r = my_ratings_map.get(m_id)
                taste_entry: Dict[str, Any] = {
                    "movie_title": m_title,
                }
                if your_r is not None:
                    taste_entry["your_rating"] = round(float(your_r), 1)
                if their_r is not None:
                    taste_entry["their_rating"] = round(float(their_r), 1)
                shared_tastes.append(taste_entry)

            shared_tastes.sort(
                key=lambda t: (
                    -(float(t.get("your_rating") or 0.0) + float(t.get("their_rating") or 0.0)),
                    t.get("movie_title") or "",
                )
            )

            row: Dict[str, Any] = {
                "username": u_doc.get("username", ""),
                "followers": followers,
                "views_count": views_count,
                "shared_movies_count": shared_cnt,
                "shared_tastes": shared_tastes,
            }
            row.update(self._user_card_meta(u_id, u_doc, followers, views_count))
            rows.append(row)

        rows.sort(key=lambda r: (r["followers"], r["views_count"]), reverse=True)
        return rows[:10]

    # ------------------------------------------------------------------
    # DGRAPH REQ 7: Unwatched movies in own list liked by friends
    # ------------------------------------------------------------------

    def movies_in_own_list_liked_by_friends(
        self,
        username: str,
        list_name: str = "",
        client: Optional[pydgraph.DgraphClient] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        Scans all personal lists owned by `username` (deduplicating movies across lists)
        and recommends unwatched movies liked by friends, ordered by friend likes DESC
        and `impact_score` DESC, including which lists contain each movie and friend details.
        """
        active_client = self._resolve_client(client)
        db = self._resolve_mongo(mongo_db)
        user_id = self._resolve_user_mongo_id(db, username)
        if not active_client or not user_id:
            return []

        query = """
        query q($user_id: string) {
          me as var(func: eq(mongo_id, $user_id))

          var(func: uid(me)) {
            created_list {
              has_movie { list_movies as uid }
            }
            watched { seen as uid }
          }

          my_lists(func: uid(me)) {
            created_list {
              list_name
              has_movie @filter(NOT uid(seen)) {
                mongo_id
              }
            }
          }

          result(func: uid(me)) {
            friends_with {
              mongo_id
              liked_movie @filter(uid(list_movies) AND NOT uid(seen)) @facets(__F_LIKED__) {
                uid
                mongo_id
                __IMPACT__
              }
            }
          }
        }
        """.replace("__IMPACT__", P_IMPACT).replace("__F_LIKED__", F_LIKED_AT)

        data = self._run(active_client, query, {"$user_id": user_id})

        # Map movie_id -> list names (deduplicated)
        lists_by_movie: Dict[str, List[str]] = {}
        for me_node in data.get("my_lists") or []:
            for lst in me_node.get("created_list") or []:
                lname = str(lst.get("list_name") or "").strip()
                if not lname:
                    continue
                for mv in lst.get("has_movie") or []:
                    mid = str(mv.get("mongo_id") or "")
                    if mid:
                        bucket = lists_by_movie.setdefault(mid, [])
                        if lname not in bucket:
                            bucket.append(lname)

        # Also check MongoDB user.lists for original list name casing
        if db is not None:
            try:
                u_oid = ObjectId(user_id) if ObjectId.is_valid(user_id) else None
                u_doc = db["users"].find_one({"_id": u_oid}, {"lists": 1}) if u_oid else None
                if u_doc:
                    canon_map = {
                        str(l.get("name") or "").strip().lower(): str(l.get("name") or "").strip()
                        for l in (u_doc.get("lists") or [])
                        if isinstance(l, dict) and l.get("name")
                    }
                    for mid, lnames in lists_by_movie.items():
                        lists_by_movie[mid] = [canon_map.get(n.lower(), n) for n in lnames]
            except Exception:
                pass

        matched_impact: Dict[str, float] = {}
        friend_likes_by_movie: Dict[str, List[Tuple[str, str]]] = {}
        all_friend_ids: set[str] = set()
        for root in data.get("result") or []:
            for friend in root.get("friends_with") or []:
                f_id = str(friend.get("mongo_id") or "")
                for m in friend.get("liked_movie") or []:
                    m_id = str(m.get("mongo_id") or "")
                    if not m_id:
                        continue
                    matched_impact[m_id] = max(
                        matched_impact.get(m_id, 0.0),
                        float(m.get(P_IMPACT) or 0.0),
                    )
                    if f_id:
                        all_friend_ids.add(f_id)
                        raw_liked = m.get(f"liked_movie|{F_LIKED_AT}")
                        liked_str = str(raw_liked)[:10] if raw_liked else ""
                        bucket = friend_likes_by_movie.setdefault(m_id, [])
                        if not any(existing_fid == f_id for existing_fid, _ in bucket):
                            bucket.append((f_id, liked_str))

        movies_map = self._hydrate_movies(db, matched_impact.keys())
        friends_map = self._hydrate_users(db, all_friend_ids)

        reviews_lookup: Dict[tuple[str, str], Dict[str, Any]] = {}
        if db is not None and all_friend_ids and matched_impact:
            try:
                f_oids = _to_object_ids(all_friend_ids)
                m_oids = _to_object_ids(matched_impact.keys())
                for rdoc in db["reviews"].find(
                    {"owner.id": {"$in": f_oids}, "movie.id": {"$in": m_oids}},
                    {"owner": 1, "movie": 1, "content": 1, "rating": 1},
                ):
                    o_id = str((rdoc.get("owner") or {}).get("id") or "")
                    mv_id = str((rdoc.get("movie") or {}).get("id") or "")
                    if o_id and mv_id:
                        reviews_lookup[(o_id, mv_id)] = rdoc
            except Exception:
                pass

        rows: List[Dict[str, Any]] = []
        for m_id, impact_val in matched_impact.items():
            m_doc = movies_map.get(m_id)
            if not m_doc:
                continue
            impact = round(float(impact_val or m_doc.get("impact_score") or 0.0), 2)
            runtime = int(m_doc.get("runtime") or 0)
            avg_rating = round(float(m_doc.get("rating") or 0.0), 2)

            friends_who_liked: List[Dict[str, Any]] = []
            for f_id, liked_str in friend_likes_by_movie.get(m_id, []):
                f_doc = friends_map.get(f_id) or {}
                f_name = str(f_doc.get("username") or f_id)
                rev_doc = reviews_lookup.get((f_id, m_id))
                entry: Dict[str, Any] = {
                    "friend": f"@{f_name}",
                    "liked_at": liked_str,
                    "left_review": bool(rev_doc),
                }
                if rev_doc:
                    if rev_doc.get("rating") is not None:
                        entry["rating"] = round(float(rev_doc.get("rating") or 0.0), 1)
                    rev_text = str(rev_doc.get("content") or "").strip()
                    if rev_text:
                        entry["review"] = rev_text
                friends_who_liked.append(entry)

            row: Dict[str, Any] = {
                "movie_title": m_doc.get("title", ""),
                "release_year": int(m_doc.get("release_year") or 0),
                "duration_minutes": runtime,
                "avg_rating": avg_rating,
                "impact_score": impact,
                "in_lists": lists_by_movie.get(m_id, []),
                "friend_likes_count": len(friends_who_liked),
                "friends_who_liked": friends_who_liked,
            }
            row.update(self._movie_card_meta(m_id, m_doc))
            rows.append(row)

        rows.sort(
            key=lambda r: (
                -int(r["friend_likes_count"]),
                -float(r["impact_score"]),
                r["movie_title"] or "",
            )
        )
        return rows

    # ------------------------------------------------------------------
    # DGRAPH REQ 8: Actor + Director combo from a movie liked in last 7 days
    # ------------------------------------------------------------------

    def movies_by_recent_actor_director_combo(
        self,
        username: str,
        client: Optional[pydgraph.DgraphClient] = None,
        mongo_db: Optional[Database] = None,
    ) -> List[Dict[str, Any]]:
        """
        Recommends up to 5 unwatched movies sharing both an Actor and a Director
        from the highest-impact movie liked by `username` in the last 7 days.
        """
        active_client = self._resolve_client(client)
        db = self._resolve_mongo(mongo_db)
        user_id = self._resolve_user_mongo_id(db, username)
        if not active_client or not user_id:
            return []

        query = """
        query q($user_id: string) {
          me as var(func: eq(mongo_id, $user_id))

          var(func: uid(me)) {
            watched { seen as uid }
            liked_movie @facets(ge(__F_LIKED__, "__SINCE__")) { recent_likes as uid }
          }

          top as var(func: uid(recent_likes), orderdesc: __IMPACT__, first: 1)

          var(func: uid(top)) {
            ~directed { dirs as uid }
            ~acted_in { acts as uid }
          }

          var(func: uid(dirs)) {
            directed @filter(NOT uid(top) AND NOT uid(seen)) { dir_movies as uid }
          }

          var(func: uid(acts)) {
            acted_in @filter(uid(dir_movies)) { cand as uid }
          }

          result(func: uid(cand), orderdesc: __IMPACT__, first: 5) {
            mongo_id
            __IMPACT__
            actors: ~acted_in @filter(uid(acts)) { mongo_id }
            directors: ~directed @filter(uid(dirs)) { mongo_id }
          }
        }
        """
        query = (
            query.replace("__F_LIKED__", F_LIKED_AT)
            .replace("__SINCE__", _since(7))
            .replace("__IMPACT__", P_IMPACT)
        )
        data = self._run(active_client, query, {"$user_id": user_id})
        raw_nodes = data.get("result") or []
        movies_map = self._hydrate_movies(db, [n.get("mongo_id", "") for n in raw_nodes])
        actor_ids = [
            a.get("mongo_id", "")
            for n in raw_nodes
            for a in (n.get("actors") or [])
        ]
        dir_ids = [
            d.get("mongo_id", "")
            for n in raw_nodes
            for d in (n.get("directors") or [])
        ]
        actors_map = self._hydrate_people(db, "actors", actor_ids)
        dirs_map = self._hydrate_people(db, "directors", dir_ids)

        rows: List[Dict[str, Any]] = []
        for m in raw_nodes:
            m_id = str(m.get("mongo_id") or "")
            m_doc = movies_map.get(m_id)
            if not m_doc:
                continue
            actor_names = [
                actors_map[a["mongo_id"]]
                for a in (m.get("actors") or [])
                if a.get("mongo_id") in actors_map and actors_map[a["mongo_id"]]
            ]
            dir_names = [
                dirs_map[d["mongo_id"]]
                for d in (m.get("directors") or [])
                if d.get("mongo_id") in dirs_map and dirs_map[d["mongo_id"]]
            ]
            actor_str = ", ".join(actor_names[:2])
            dir_str = ", ".join(dir_names[:2])
            impact = round(float(m.get(P_IMPACT) or m_doc.get("impact_score") or 0.0), 2)
            row: Dict[str, Any] = {
                "movie_title": m_doc.get("title", ""),
                "release_year": int(m_doc.get("release_year") or 0),
                "actor": actor_str,
                "director": dir_str,
                "impact_score": impact,
                "_reason": f"{actor_str} + {dir_str}".strip(" +"),
            }
            row.update(self._movie_card_meta(m_id, m_doc))
            rows.append(row)
        return rows


# Default singleton instance
recommendations_repository = RecommendationsRepository()


def users_who_liked_my_review(
    username: str,
    favorite_movie_title: str,
    client: Optional[pydgraph.DgraphClient] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return recommendations_repository.users_who_liked_my_review(
        username=username,
        favorite_movie_title=favorite_movie_title,
        client=client,
        mongo_db=mongo_db,
    )


def movies_watched_by_friends(
    username: str,
    min_rating: float = 4.0,
    client: Optional[pydgraph.DgraphClient] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return recommendations_repository.movies_watched_by_friends(
        username=username,
        min_rating=min_rating,
        client=client,
        mongo_db=mongo_db,
    )


def same_genre_not_in_personal_list(
    username: str,
    list_name: str,
    selected_movie_title: str,
    client: Optional[pydgraph.DgraphClient] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return recommendations_repository.same_genre_not_in_personal_list(
        username=username,
        list_name=list_name,
        selected_movie_title=selected_movie_title,
        client=client,
        mongo_db=mongo_db,
    )


def movies_liked_by_friends_same_director(
    username: str,
    client: Optional[pydgraph.DgraphClient] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return recommendations_repository.movies_liked_by_friends_same_director(
        username=username,
        client=client,
        mongo_db=mongo_db,
    )


def movies_sharing_actor_with_liked_movie(
    username: str,
    list_name: str,
    client: Optional[pydgraph.DgraphClient] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return recommendations_repository.movies_sharing_actor_with_liked_movie(
        username=username,
        list_name=list_name,
        client=client,
        mongo_db=mongo_db,
    )


def friends_by_shared_taste(
    username: str,
    min_rating: float = 4.0,
    min_shared_movies: int = 5,
    client: Optional[pydgraph.DgraphClient] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return recommendations_repository.friends_by_shared_taste(
        username=username,
        min_rating=min_rating,
        min_shared_movies=min_shared_movies,
        client=client,
        mongo_db=mongo_db,
    )


def movies_in_own_list_liked_by_friends(
    username: str,
    list_name: str,
    client: Optional[pydgraph.DgraphClient] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return recommendations_repository.movies_in_own_list_liked_by_friends(
        username=username,
        list_name=list_name,
        client=client,
        mongo_db=mongo_db,
    )


def movies_by_recent_actor_director_combo(
    username: str,
    client: Optional[pydgraph.DgraphClient] = None,
    mongo_db: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return recommendations_repository.movies_by_recent_actor_director_combo(
        username=username,
        client=client,
        mongo_db=mongo_db,
    )
