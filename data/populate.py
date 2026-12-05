"""
MovieVault — Database Population Script (`data/populate.py`).

Populates and synchronizes all 3 databases:
1. N popular movies + 6 anchor movies from TMDB recursively (MongoDB).
2. The default admin account (`admin` / `admin123`, `role="admin"`).
3. M test users with varied watchlists, descriptions, watched movies, movie likes, and reviews.
4. Rich user-to-user social interactions (follows and cross-user review likes).
5. Optimized graph projection in Dgraph (minimal `mongo_id` nodes, edges, and facets).
6. Optimized time-series activity logs in Cassandra (minimal `ObjectId` references & timestamps).
7. Exports all accounts (admin + demo users) to `users.md`.

Usage:
    python data/populate.py --movies 20 --users 30
    python data/populate.py --dgraph-only
    python data/populate.py --cassandra-only
    python data/populate.py --sync-only
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import random
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from databases import (
    CassandraConnection,
    DgraphConnection,
    MongoConnection,
    close_all_connections,
)
from databases.cassandra.sync import CassandraSyncService
from databases.dgraph.sync import DgraphSyncService
from services.user.ActionService import ActionService
from services.user.AuthService import (
    AuthService,
    DEFAULT_ADMIN_EMAIL,
    DEFAULT_ADMIN_PASSWORD,
    DEFAULT_ADMIN_USERNAME,
    UserSession,
    generate_dicebear_avatar_url,
)
from services.movies.CatalogService import CatalogService
from services.movies.TMDBService import TMDBService
from config import ROOT_DIR

TARGET_MOVIES = 80
TARGET_USERS = 30
OUTPUT_USERS_FILE = ROOT_DIR / "users.md"

# Real TMDB anchor movies sharing Christopher Nolan (director) and overlapping
# cast (Michael Caine, Christian Bale, Cillian Murphy, Tom Hardy, Anne Hathaway)
# plus Sci-Fi/Action/Drama genres so all 8 Dgraph recommendation queries
# (including Req 1 "Inception", Req 3 "Interstellar" + "Watchlist", Req 4, 5, 7, 8)
# are guaranteed to return real, rich recommendations.
ANCHOR_TMDB_IDS: List[int] = [
    155,     # The Dark Knight
    27205,   # Inception
    157336,  # Interstellar
    272,     # Batman Begins
    49026,   # The Dark Knight Rises
    1124,    # The Prestige
]

USER_PROFILES: List[Tuple[str, str]] = [
    ("cinephile_alex", "Alex!Vault01"),
    ("sofia_noir", "Sofia!Vault02"),
    ("marco_scifi", "Marco!Vault03"),
    ("elena_frames", "Elena!Vault04"),
    ("lucas_reel", "Lucas!Vault05"),
    ("valeria_cut", "Valeria!Vault06"),
    ("diego_imdb", "Diego!Vault07"),
    ("camila_lens", "Camila!Vault08"),
    ("mateo_imax", "Mateo!Vault09"),
    ("lucia_indie", "Lucia!Vault10"),
    ("nicolas_35mm", "Nicolas!Vault11"),
    ("paula_oscar", "Paula!Vault12"),
    ("andres_plot", "Andres!Vault13"),
    ("fernanda_cam", "Fernanda!Vault14"),
    ("gabriel_arc", "Gabriel!Vault15"),
    ("renata_score", "Renata!Vault16"),
    ("tomas_noir", "Tomas!Vault17"),
    ("mariana_cine", "Mariana!Vault18"),
    ("santiago_pov", "Santiago!Vault19"),
    ("daniela_film", "Daniela!Vault20"),
    ("emilio_edit", "Emilio!Vault21"),
    ("natalia_cast", "Natalia!Vault22"),
    ("sebastian_reel", "Sebastian!Vault23"),
    ("karla_drama", "Karla!Vault24"),
    ("rodrigo_shot", "Rodrigo!Vault25"),
    ("andrea_scene", "Andrea!Vault26"),
    ("javier_spool", "Javier!Vault27"),
    ("monica_stage", "Monica!Vault28"),
    ("ricardo_crew", "Ricardo!Vault29"),
    ("claudia_take", "Claudia!Vault30"),
]

LIST_TEMPLATES: List[Tuple[str, str]] = [
    ("Must Watch Classics", "Essential films everyone should experience at least once."),
    ("Weekend Marathon", "High-energy picks ideal for a Saturday movie night."),
    ("Mind Bending Plots", "Stories packed with twists, mystery, and nonlinear pacing."),
    ("Visual Masterpieces", "Cinematography, lighting, and production design at their peak."),
    ("Comfort Rewatches", "Movies I can always come back to after a long week."),
    ("Director Spotlight", "Standout works from visionary filmmakers."),
    ("Late Night Thrillers", "Tense, gripping cinema best watched after midnight."),
    ("Critics & Awards", "Acclaimed performances and award-winning storytelling."),
    ("Hidden & Underrated", "Titles that deserve a much larger audience."),
    ("Soundtrack Gems", "Films elevated by unforgettable musical scores."),
]

REVIEW_TEMPLATES: List[str] = [
    "Incredibly engaging from start to finish. The pacing never drops and the cast delivers.",
    "Stunning cinematography and a memorable score. Easily one of my favorite watches recently.",
    "Smart writing with genuine emotional weight. The final act completely won me over.",
    "Solid performances all around, even if the middle section slows down a little.",
    "A bold visual experience with standout direction and sharp editing throughout.",
    "Watched this on a whim and was blown away by the atmosphere and tension.",
    "Great character chemistry and thoughtful dialogue. Definitely worth a rewatch.",
    "Ambitious, stylish, and deeply entertaining. Kept me hooked until the credits.",
    "Strong premise and great execution; a couple of predictable beats, still very enjoyable.",
    "Masterclass in visual storytelling. Every frame feels deliberate and expressive.",
]

VIEWED_ON_OPTIONS: List[str] = [
    "Netflix",
    "HBO Max",
    "Disney+",
    "Prime Video",
    "Apple TV+",
    "Movie Theater",
    "IMAX",
    "Blu-ray / DVD",
    "MUBI",
]
RATING_OPTIONS: List[float] = [2.5, 3.0, 3.5, 4.0, 4.5, 5.0]


def _random_timestamp(
    rng: random.Random,
    recent_days: int | None = None,
) -> datetime:
    """
    Returns a random UTC timestamp:
    - If `recent_days` is set, within the last `recent_days` days (keeps 7d Dgraph recs live).
    - Otherwise, distributed evenly across all months of the current year (Jan 1 -> today)
      so Cassandra activity logs & yearly PlotextPlot trends cover every month cleanly.
    """
    now = datetime.now(timezone.utc)
    if recent_days is not None:
        days_back = rng.randint(0, max(0, recent_days))
    else:
        day_of_year = max(1, now.timetuple().tm_yday - 1)
        days_back = rng.randint(0, day_of_year)
    hours_back = rng.randint(0, 23)
    mins_back = rng.randint(0, 59)
    return now - timedelta(days=days_back, hours=hours_back, minutes=mins_back)


def _connect_mongo() -> Any:
    mongo = MongoConnection()
    if not mongo.initialized:
        raise RuntimeError("MongoDB is not connected. Verify MONGO_URI and your running instance.")
    return mongo.database


def populate_movies(db: Any, target_count: int = TARGET_MOVIES) -> List[Dict[str, Any]]:
    """Populates `target_count` movies recursively from TMDB (with actors & directors)."""
    tmdb = TMDBService()
    if not tmdb.is_configured:
        raise RuntimeError("TMDB API key/token is not configured in .env.")

    print(f"=== [1/6] Populating {target_count} movies recursively from TMDB ===")

    catalog = CatalogService()
    print(f"  Seeding {len(ANCHOR_TMDB_IDS)} anchor movies (shared director/cast/genres)...")
    for tid in ANCHOR_TMDB_IDS:
        try:
            doc, is_new, _, _ = catalog.ingest_movie(db, tid, include_person_details=True)
            tag = "NEW" if is_new else "EXISTING"
            title = (doc or {}).get("title", f"tmdb:{tid}")
            print(f"  [ANCHOR] [{tag}] {title}")
        except Exception as exc:
            print(f"  [ANCHOR] [WARN] tmdb:{tid}: {exc}")

    def _on_progress(curr: int, total: int, title: str, status: str) -> None:
        tag = "NEW" if status == "new" else ("SKIPPED" if status == "skipped" else "ERROR")
        print(f"  [{curr}/{total}] [{tag}] {title}")

    report = catalog.populate_popular(
        db=db,
        n=target_count,
        include_person_details=True,
        on_progress=_on_progress,
    )
    print(
        f"  Summary -> new_movies={report.new_movies}, skipped={report.skipped_existing}, "
        f"new_actors={report.new_actors}, new_directors={report.new_directors}, errors={report.errors}"
    )

    movies = list(
        db["movies"].find(
            {},
            {
                "_id": 1,
                "tmdb_id": 1,
                "title": 1,
                "release_year": 1,
                "poster_url": 1,
                "impact_score": 1,
                "genres": 1,
            },
        ).limit(max(target_count + len(ANCHOR_TMDB_IDS), 200))
    )
    if not movies:
        raise RuntimeError("No movies found in MongoDB after TMDB population.")
    return movies


def create_test_users(
    database: Any,
    auth: AuthService,
    profiles: List[Tuple[str, str]],
) -> List[Tuple[UserSession, str]]:
    """Registers (or logs in) test users, ensuring each has a random DiceBear avatar."""
    print(f"\n=== [2/6] Creating {len(profiles)} test users ===")
    sessions: List[Tuple[UserSession, str]] = []

    for index, (username, password) in enumerate(profiles, start=1):
        email = f"{username}@movievault.demo"
        ok, session, msg = auth.register(username, email, password, password)
        if not ok or session is None:
            ok_login, login_session, login_msg = auth.login(username, password)
            if ok_login and login_session is not None:
                session = login_session
                if not session.avatar_url:
                    dicebear_url = generate_dicebear_avatar_url(username)
                    database["users"].update_one(
                        {"username": username},
                        {"$set": {"avatar_url": dicebear_url}},
                    )
                    session.avatar_url = dicebear_url
                print(f"  [{index}/{len(profiles)}] [EXISTING] @{username}")
            else:
                print(f"  [{index}/{len(profiles)}] [WARN] @{username}: {msg} | {login_msg}")
                continue
        else:
            print(f"  [{index}/{len(profiles)}] [CREATED] @{username}")
        sessions.append((session, password))

    return sessions


def populate_user_activity(
    database: Any,
    actions: ActionService,
    users: List[Tuple[UserSession, str]],
    movies: List[Dict[str, Any]],
    random_generator: random.Random,
) -> List[Tuple[str, str]]:
    """
    Creates distinct lists, watched movies, movie likes, and reviews per user.
    Returns a list of `(review_owner_username, movie_title)` pairs for cross-user liking.
    """
    print("\n=== [3/6] Generating lists, watched movies, likes, and reviews ===")
    created_reviews: List[Tuple[str, str]] = []

    # Map anchor movies by tmdb_id so every demo user gets deterministic
    # graph patterns guaranteeing results for all 8 Dgraph recommendations.
    by_tmdb = {int(m["tmdb_id"]): m for m in movies if m.get("tmdb_id")}
    m_tdk = by_tmdb.get(155)       # The Dark Knight
    m_inc = by_tmdb.get(27205)     # Inception (Req 1 default)
    m_int = by_tmdb.get(157336)    # Interstellar (Req 3 default)
    m_bb = by_tmdb.get(272)        # Batman Begins
    m_tdkr = by_tmdb.get(49026)    # The Dark Knight Rises
    m_pres = by_tmdb.get(1124)     # The Prestige
    anchor_ids = {m["_id"] for m in (m_tdk, m_inc, m_int, m_bb, m_tdkr, m_pres) if m}

    # Shared consensus pool (3 non-anchor movies) so every user shares >= 5 movies rated >= 4.0 (Req 6)
    non_anchors = [m for m in movies if m["_id"] not in anchor_ids]
    consensus_extras = non_anchors[:3]

    for index, (session, _) in enumerate(users, start=1):
        is_even = (index % 2 == 0)

        # Deterministic anchor split per parity:
        # Even users: watch+like (Inception, Interstellar, The Dark Knight);
        #             keep UNWATCHED: Batman Begins (in Watchlist), TDKR & The Prestige (outside Watchlist).
        # Odd users:  watch+like (Inception, Interstellar, Batman Begins, TDKR);
        #             keep UNWATCHED: The Dark Knight (in Watchlist), The Prestige (outside Watchlist).
        if is_even:
            must_watch_like = [m for m in (m_inc, m_int, m_tdk) if m]
            watchlist_unwatched = [m for m in (m_bb,) if m]
            outside_unwatched = [m for m in (m_tdkr, m_pres) if m]
        else:
            must_watch_like = [m for m in (m_inc, m_int, m_bb, m_tdkr) if m]
            watchlist_unwatched = [m for m in (m_tdk,) if m]
            outside_unwatched = [m for m in (m_pres,) if m]

        reserved_unwatched_ids = {m["_id"] for m in (watchlist_unwatched + outside_unwatched)}

        # Always create default "Watchlist" (used by Req 3, Req 5, Req 7 defaults)
        actions.create_list(
            session,
            "Watchlist",
            description="Curated films to watch next.",
        )
        watchlist_seed = [m for m in ([m_int] + watchlist_unwatched) if m]
        for movie in watchlist_seed:
            actions.add_movie_to_list(
                session,
                "Watchlist",
                str(movie.get("title") or ""),
                poster_url=str(movie.get("poster_url") or ""),
                description="Curated films to watch next.",
            )

        # Additional personal lists (3-6 per user, each with 8-15 movies, excluding outside_unwatched)
        list_pool = [m for m in movies if m["_id"] not in {x["_id"] for x in outside_unwatched}]
        num_lists = random_generator.randint(3, min(6, len(LIST_TEMPLATES)))
        chosen_lists = random_generator.sample(LIST_TEMPLATES, k=num_lists)

        for list_name, list_description in chosen_lists:
            actions.create_list(session, list_name, description=list_description)
            list_movies = random_generator.sample(
                list_pool, k=min(len(list_pool), random_generator.randint(8, 15))
            )
            for movie in list_movies:
                actions.add_movie_to_list(
                    session,
                    list_name,
                    str(movie.get("title") or ""),
                    poster_url=str(movie.get("poster_url") or ""),
                    description=list_description,
                )

        # 1) Guaranteed high-rated reviews (anchors within last 6 days for Dgraph Req 2 & Req 8)
        reviewed_titles = set()
        watched_for_rewatch: List[Dict[str, Any]] = []
        anchor_like_ids = {x["_id"] for x in must_watch_like}
        guaranteed_reviews = list(must_watch_like) + [
            m for m in consensus_extras if m["_id"] not in reserved_unwatched_ids
        ]
        seen_ids = set()
        for movie in guaranteed_reviews:
            if movie["_id"] in seen_ids:
                continue
            seen_ids.add(movie["_id"])
            title = str(movie.get("title") or "").strip()
            if not title:
                continue
            year = int(movie.get("release_year") or 2020)
            rating = random_generator.choice([4.0, 4.5, 5.0])
            liked = movie["_id"] in anchor_like_ids
            rev_dt = (
                _random_timestamp(random_generator, recent_days=5)
                if liked
                else _random_timestamp(random_generator)
            )
            ok, _ = actions.create_review(
                session,
                movie_title=title,
                release_year=year,
                rating=rating,
                content=random_generator.choice(REVIEW_TEMPLATES),
                liked=liked,
                viewed_on=random_generator.choice(VIEWED_ON_OPTIONS),
                created_at=rev_dt,
            )
            if ok:
                reviewed_titles.add(title.lower())
                watched_for_rewatch.append(movie)
                created_reviews.append((session.username, title))

        # 2) Additional random reviews (15-28 per user) spread across the year
        eligible_random = [
            m
            for m in non_anchors
            if m["_id"] not in reserved_unwatched_ids
            and str(m.get("title") or "").lower() not in reviewed_titles
        ]
        extra_rev_k = min(len(eligible_random), random_generator.randint(15, 28))
        for movie in random_generator.sample(eligible_random, k=extra_rev_k) if extra_rev_k else []:
            title = str(movie.get("title") or "").strip()
            if not title:
                continue
            year = int(movie.get("release_year") or 2020)
            ok, _ = actions.create_review(
                session,
                movie_title=title,
                release_year=year,
                rating=random_generator.choice(RATING_OPTIONS),
                content=random_generator.choice(REVIEW_TEMPLATES),
                liked=random_generator.random() < 0.65,
                viewed_on=random_generator.choice(VIEWED_ON_OPTIONS),
                created_at=_random_timestamp(random_generator),
            )
            if ok:
                reviewed_titles.add(title.lower())
                watched_for_rewatch.append(movie)
                created_reviews.append((session.username, title))

        # 3) Extra watched & liked movies (15-30 per user, never touching reserved_unwatched_ids!)
        remaining = [
            m
            for m in non_anchors
            if m["_id"] not in reserved_unwatched_ids
            and str(m.get("title") or "").lower() not in reviewed_titles
        ]
        extra_k = min(len(remaining), random_generator.randint(15, 30)) if remaining else 0
        extra_watched = random_generator.sample(remaining, k=extra_k) if extra_k > 0 else []
        extra_likes = 0

        for movie in extra_watched:
            title = str(movie.get("title") or "").strip()
            if not title:
                continue
            ev_dt = _random_timestamp(random_generator)
            movie_document = database["movies"].find_one({"_id": movie["_id"]}, {"watched_by": 1, "liked_by": 1})
            watched_by = {str(user).lower() for user in ((movie_document or {}).get("watched_by") or [])}
            if session.username.lower() not in watched_by:
                actions.mark_movie_watched(
                    session,
                    title,
                    viewed_on=random_generator.choice(VIEWED_ON_OPTIONS),
                    watched_at=ev_dt,
                )
            watched_for_rewatch.append(movie)
            liked_by = {str(u).lower() for u in ((movie_document or {}).get("liked_by") or [])}
            if random_generator.random() < 0.70 and session.username.lower() not in liked_by:
                ok_like, _ = actions.like_movie(session, title, liked_at=ev_dt)
                if ok_like:
                    extra_likes += 1

        # 4) Historical rewatches logged directly into Cassandra time-series (10-20 per user across the year)
        cass_sync = CassandraSyncService()
        rewatch_count = 0
        if watched_for_rewatch:
            n_rewatches = random_generator.randint(10, 20)
            for _ in range(n_rewatches):
                rw_movie = random_generator.choice(watched_for_rewatch)
                if cass_sync.log_watch(
                    user_oid=str(session.user_id),
                    movie_oid=str(rw_movie["_id"]),
                    genres=rw_movie.get("genres") or [],
                    rating=random_generator.choice(RATING_OPTIONS),
                    liked=random_generator.random() < 0.65,
                    viewed_on=random_generator.choice(VIEWED_ON_OPTIONS),
                    watched_at=_random_timestamp(random_generator),
                ):
                    rewatch_count += 1

        print(
            f"  [{index}/{len(users)}] @{session.username}: "
            f"{num_lists + 1} lists, {len(reviewed_titles)} reviews, "
            f"+{len(extra_watched)} watched, +{extra_likes} likes, +{rewatch_count} rewatches"
        )

    return created_reviews


def populate_social_interactions(
    db: Any,
    actions: ActionService,
    users: List[Tuple[UserSession, str]],
    created_reviews: List[Tuple[str, str]],
    rng: random.Random,
) -> None:
    """Forces dense follow graphs and cross-user review likes."""
    print("\n=== [4/6] Generating social interactions (follows & review likes) ===")
    total_follows = 0
    total_review_likes = 0

    all_sessions = [s for s, _ in users]
    following_map: Dict[str, set] = {}

    for idx, session in enumerate(all_sessions):
        others = [o for o in all_sessions if o.username.lower() != session.username.lower()]
        # Guarantee each user follows at least 3 opposite-parity users (for Req 2, 4, 7)
        # while leaving plenty of non-friends (for Req 1, 6)
        opposite_parity = [
            o for j, o in enumerate(all_sessions)
            if o.username.lower() != session.username.lower() and (j % 2) != (idx % 2)
        ]
        must_follow = rng.sample(opposite_parity, k=min(len(opposite_parity), 3))
        remaining_others = [o for o in others if o not in must_follow]
        extra_k = min(len(remaining_others), rng.randint(8, 14))
        follow_targets = must_follow + rng.sample(remaining_others, k=extra_k)
        followed_names = set()
        for target in follow_targets:
            ok, _ = actions.follow_user(
                session, target.username, followed_at=_random_timestamp(rng)
            )
            if ok:
                total_follows += 1
            followed_names.add(target.username.lower())
        following_map[session.username.lower()] = followed_names

    # Guarantee non-friends like every user's "Inception" review (for Req 1)
    for owner_sess in all_sessions:
        owner_uname = owner_sess.username
        owner_following = following_map.get(owner_uname.lower(), set())
        non_friends = [
            s for s in all_sessions
            if s.username.lower() != owner_uname.lower()
            and s.username.lower() not in owner_following
        ]
        for liker in rng.sample(non_friends, k=min(len(non_friends), 3)):
            rev_doc = db["reviews"].find_one(
                {"owner.username": owner_uname, "movie.title": "Inception"},
                {"liked_by": 1},
            )
            if rev_doc is None:
                continue
            liked_by = {str(u).lower() for u in (rev_doc.get("liked_by") or [])}
            if liker.username.lower() not in liked_by:
                ok, _ = actions.like_review(
                    liker, "Inception", owner_uname, liked_at=_random_timestamp(rng)
                )
                if ok:
                    total_review_likes += 1

    # Additional random cross-user review likes (30-50 per user across varied dates)
    for session in all_sessions:
        other_reviews = [
            (owner, title)
            for owner, title in created_reviews
            if owner.lower() != session.username.lower()
        ]
        if other_reviews:
            picks = rng.sample(other_reviews, k=min(len(other_reviews), rng.randint(30, 50)))
            for owner, title in picks:
                rev_doc = db["reviews"].find_one(
                    {"owner.username": owner, "movie.title": title},
                    {"liked_by": 1},
                )
                liked_by = {str(u).lower() for u in ((rev_doc or {}).get("liked_by") or [])}
                if session.username.lower() not in liked_by:
                    ok, _ = actions.like_review(
                        session, title, owner, liked_at=_random_timestamp(rng)
                    )
                    if ok:
                        total_review_likes += 1

    print(f"  Summary -> follows_created={total_follows}, review_likes_created={total_review_likes}")


def build_user_profiles(count: int) -> List[Tuple[str, str]]:
    """Returns `count` `(username, password)` tuples, extending beyond the built-in 30 if needed."""
    count = max(0, count)
    profiles = list(USER_PROFILES[:count])
    extra_idx = len(profiles) + 1
    while len(profiles) < count:
        profiles.append((f"movie_fan_{extra_idx:02d}", f"Vault!User{extra_idx:02d}"))
        extra_idx += 1
    return profiles


def export_users_file(
    users: List[Tuple[UserSession, str]],
    output_path: Path = OUTPUT_USERS_FILE,
    include_admin: bool = True,
) -> Path:
    """Writes the admin account and all created test users to a Markdown table (`users.md`)."""
    lines = [
        "# MovieVault Demo Users",
        "",
        "| # | Username | Email | Password | Role |",
        "| - | -------- | ----- | -------- | ---- |",
    ]
    row_num = 1
    if include_admin:
        lines.append(
            f"| {row_num} | `{DEFAULT_ADMIN_USERNAME}` | `{DEFAULT_ADMIN_EMAIL}` | "
            f"`{DEFAULT_ADMIN_PASSWORD}` | **admin** |"
        )
        row_num += 1

    for session, password in users:
        email = session.email or f"{session.username}@movievault.demo"
        role = "**admin**" if session.is_admin else "user"
        lines.append(
            f"| {row_num} | `{session.username}` | `{email}` | `{password}` | {role} |"
        )
        row_num += 1

    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    total_exported = len(users) + (1 if include_admin else 0)
    print(f"\n✔ Exported {total_exported} accounts to {output_path}")
    return output_path


def populate_dgraph(database: Any) -> Tuple[int, int, int]:
    """Applies the optimized Dgraph schema and syncs all MongoDB entities/edges into Dgraph."""
    print("\n=== [5/6] Projecting MongoDB ObjectId graph into Dgraph ===")
    try:
        dg = DgraphConnection()
    except Exception:
        dg = None

    if dg is None or not dg.initialized or dg.client is None:
        print("  [WARN] Dgraph is not reachable — skipping Dgraph graph sync.")
        return 0, 0, 0

    sync = DgraphSyncService()
    sync.ensure_schema(dg.client)
    movies_n, users_n, reviews_n = sync.sync_from_mongodb(database, client=dg.client)
    print(
        f"  Summary -> dgraph_movies={movies_n}, dgraph_users={users_n}, dgraph_reviews={reviews_n}"
    )
    return movies_n, users_n, reviews_n


def populate_cassandra(
    database: Any,
    force_sync: bool = True,
) -> Tuple[int, int, int, int]:
    """Applies the optimized Cassandra schema and syncs all MongoDB activity into Cassandra."""
    print("\n=== [6/6] Projecting MongoDB ObjectId activity logs into Cassandra ===")
    try:
        cass = CassandraConnection()
    except Exception:
        cass = None

    if cass is None or not cass.initialized or cass.session is None:
        print("  [WARN] Cassandra is not reachable — skipping Cassandra activity sync.")
        return 0, 0, 0, 0

    sync = CassandraSyncService()
    sync.ensure_schema(cass.session)
    if not force_sync:
        from config import CASSANDRA_KEYSPACE
        existing = cass.session.execute(
            f"SELECT user_oid FROM {CASSANDRA_KEYSPACE}.user_watch_history LIMIT 1"
        ).one()
        if existing is not None:
            print("  ✔ Cassandra already received live activity logs during seeding (skipping duplicate bootstrap).")
            return 0, 0, 0, 0

    watches_n, reviews_n, lists_n, follows_n = sync.sync_from_mongodb(
        database, session=cass.session
    )
    print(
        f"  Summary -> cassandra_watches={watches_n}, cassandra_reviews={reviews_n}, "
        f"cassandra_list_events={lists_n}, cassandra_follows={follows_n}"
    )
    return watches_n, reviews_n, lists_n, follows_n


def run_populate(
    movies_count: int = TARGET_MOVIES,
    users_count: int = TARGET_USERS,
    seed: int = 42,
    output_path: Path = OUTPUT_USERS_FILE,
    dgraph_only: bool = False,
    cassandra_only: bool = False,
    sync_only: bool = False,
) -> int:
    random_generator = random.Random(seed)
    database = _connect_mongo()

    if dgraph_only or cassandra_only or sync_only:
        if dgraph_only or sync_only:
            populate_dgraph(database)
        if cassandra_only or sync_only:
            populate_cassandra(database)
        return 0

    # Ensure Dgraph & Cassandra schemas are ready before live inserts if online
    try:
        dg = DgraphConnection()
        if dg.initialized and dg.client is not None:
            DgraphSyncService().ensure_schema(dg.client)
    except Exception:
        pass
    try:
        cass = CassandraConnection()
        if cass.initialized and cass.session is not None:
            CassandraSyncService().ensure_schema(cass.session)
    except Exception:
        pass

    movies = populate_movies(database, target_count=max(1, movies_count))

    auth = AuthService()
    actions = ActionService()

    print("\n=== Ensuring default admin account ===")
    auth.ensure_default_admin()
    print(f"  [ADMIN] @{DEFAULT_ADMIN_USERNAME} ({DEFAULT_ADMIN_EMAIL})")

    profiles = build_user_profiles(users_count)
    users = create_test_users(database, auth, profiles)
    if users:
        created_reviews = populate_user_activity(database, actions, users, movies, random_generator)
        populate_social_interactions(database, actions, users, created_reviews, random_generator)

    populate_dgraph(database)
    populate_cassandra(database, force_sync=False)
    export_users_file(users, output_path, include_admin=True)
    return 0


def parse_args(argv: List[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Populate MovieVault databases with TMDB movies, an admin user, and demo users."
    )
    parser.add_argument(
        "--movies",
        type=int,
        default=TARGET_MOVIES,
        help=f"Number of popular movies to populate from TMDB (default: {TARGET_MOVIES}).",
    )
    parser.add_argument(
        "--users",
        type=int,
        default=TARGET_USERS,
        help=f"Number of demo users to create (default: {TARGET_USERS}).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Random seed for reproducible activity (default: 42).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=OUTPUT_USERS_FILE,
        help=f"Output Markdown file path (default: {OUTPUT_USERS_FILE.name}).",
    )
    parser.add_argument(
        "--dgraph-only",
        action="store_true",
        help="Skip TMDB/user seeding and only project existing MongoDB data into Dgraph.",
    )
    parser.add_argument(
        "--cassandra-only",
        action="store_true",
        help="Skip TMDB/user seeding and only project existing MongoDB data into Cassandra.",
    )
    parser.add_argument(
        "--sync-only",
        action="store_true",
        help="Skip TMDB/user seeding and project existing MongoDB data into both Dgraph and Cassandra.",
    )
    return parser.parse_args(argv)


def main(argv: List[str] | None = None) -> None:
    args = parse_args(argv)
    try:
        run_populate(
            movies_count=args.movies,
            users_count=args.users,
            seed=args.seed,
            output_path=args.output,
            dgraph_only=args.dgraph_only,
            cassandra_only=args.cassandra_only,
            sync_only=args.sync_only,
        )
    finally:
        close_all_connections()


if __name__ == "__main__":
    main()
