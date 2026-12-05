"""
Query catalog metadata and formatting helpers (`services/query/QueryCatalogService.py`).
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class QueryParam:
    """Specification of an input parameter for a query in the TUI."""
    name: str
    label: str
    default: str
    placeholder: str = ""
    options: List[Tuple[str, str]] = field(default_factory=list)


@dataclass
class QuerySpec:
    """Complete metadata for one of the 24 query requirements."""
    id: str
    req_number: int
    title: str
    database: str  # "MongoDB" | "Cassandra" | "Dgraph"
    module_id: str
    description: str
    params: List[QueryParam] = field(default_factory=list)
    expected_columns: List[str] = field(default_factory=list)
    requires_active_user: bool = False


@dataclass
class QueryResult:
    """Structured result returned after executing a query from the TUI."""
    query_id: str
    title: str
    database: str
    module_id: str
    columns: List[str]
    rows: List[Dict[str, Any]]
    raw_query: str
    query_language: str  # "json" | "sql" | "graphql"
    execution_ms: float
    explanation: str
    is_live: bool = False
    active_username: str = "guest"
    data_source: str = "offline"  # "mongodb" | "tmdb_cached" | "cassandra" | "dgraph" | "offline"
    total_count: int = 0


COLUMN_LABELS: Dict[str, str] = {
    "movie_title": "Title",
    "release_year": "Year",
    "avg_rating": "Rating",
    "rating": "Rating",
    "my_rating": "My Rating",
    "review_rating": "Review Rating",
    "friends_rating": "Friends Rating",
    "synopsis": "Synopsis",
    "username": "Username",
    "likes": "Likes ♥",
    "liked": "Liked",
    "like": "Liked",
    "comments_count": "Comments",
    "content": "Content",
    "review_content": "Review",
    "created_at": "Date",
    "timestamp": "Date",
    "watch_date": "Watch Date",
    "viewed_on": "Platform",
    "actor_name": "Actor / Actress",
    "is_active": "Active",
    "total_movies": "Total Movies",
    "impact_score": "Impact Score",
    "decade_distribution": "Decade Distribution",
    "genre_distribution": "Top Genres",
    "collaborators": "Frequent Collaborators",
    "total_reviews": "Total Reviews",
    "total_ratings": "Total Ratings",
    "top_genres": "Top Genres",
    "top_actors": "Top Actors",
    "top_directors": "Top Directors",
    "avg_likes_per_review": "Avg Likes/Review",
    "user_impact_score": "User Impact Score",
    "review_owner": "Review Author",
    "action": "Action",
    "list_name": "List",
    "film_count": "Films",
    "list_owner": "Creator",
    "followed_username": "Followed Account",
    "followers_count": "Followers",
    "followers": "Followers",
    "views_count": "Watched Films",
    "genre": "Genre",
    "director": "Director",
    "shared_actor": "Shared Actor",
    "shared_movies_count": "Shared Movies",
    "duration_minutes": "Duration (min)",
    "actor": "Actor / Actress",
}


def get_column_label(col_name: str) -> str:
    """Returns readable column label in English."""
    return COLUMN_LABELS.get(col_name, col_name.replace("_", " ").title())


def format_cell_value(col_name: str, val: Any) -> str:
    """Formats cell value for clear and accessible display."""
    if val is None:
        return "—"
    if isinstance(val, bool):
        return "♥ Yes" if val else "No"
    if col_name in ("avg_rating", "rating", "my_rating", "review_rating", "friends_rating"):
        try:
            return f"★ {float(val):.1f}"
        except (ValueError, TypeError):
            return str(val)
    return str(val)


MODULES: List[Dict[str, str]] = [
    {
        "id": "mongo_search",
        "name": "1. Movie & Review Search",
        "subtitle": "MongoDB (Reqs 1-6) • Catalog, Filters, Synopsis & Reviews (Page size 10)",
    },
    {
        "id": "mongo_analytics",
        "name": "2. Talent & Wrapped Stats",
        "subtitle": "MongoDB (Reqs 7-8) • Actor Impact Aggregations & User Profile",
    },
    {
        "id": "cassandra_activity",
        "name": "3. User Activity & History",
        "subtitle": "Apache Cassandra (Reqs 1-8) • Watchlist, Reviews, Likes, Lists & Follows",
    },
    {
        "id": "dgraph_recommendations",
        "name": "4. Recommendations & Discovery",
        "subtitle": "Dgraph (Reqs 1-8) • Suggested Friends & Graph Recommendations",
    },
]


QUERIES: List[QuerySpec] = [
    # ------------- SECTION 1: MOVIE AND REVIEW SEARCH (MONGODB REQS 1-6) -------------
    QuerySpec(
        id="mongo_req_1",
        req_number=1,
        title="Mongo Req 1: Movies by title, decade, and language",
        database="MongoDB",
        module_id="mongo_search",
        description=(
            "Query movies whose titles match the search terms, "
            "filtered by decade range and language, ordered by impact/popularity DESC (10 per page)."
        ),
        params=[
            QueryParam("title", "Title", "Godfather", "Default: Godfather — e.g. Godfather, Inception"),
            QueryParam("start_decade", "Start Decade", "1970", "Default: 1970 — e.g. 1970, 1990"),
            QueryParam("end_decade", "End Decade", "2020", "Default: 2020 — e.g. 2020"),
            QueryParam("language", "Language", "en", "Default: en — e.g. en, es, fr, ko"),
            QueryParam("page", "Page (10/page)", "1", "Default: 1 — e.g. 1"),
        ],
        expected_columns=["movie_title", "release_year", "avg_rating"],
    ),
    QuerySpec(
        id="mongo_req_2",
        req_number=2,
        title="Mongo Req 2: Movies by Genre and Country",
        database="MongoDB",
        module_id="mongo_search",
        description=(
            "Query movies belonging to a particular genre and originating from a specific country "
            "(and optional director), ordered by impact DESC (10 per page)."
        ),
        params=[
            QueryParam("genre", "Genre", "Drama", "Default: Drama — e.g. Drama, Sci-Fi, Crime"),
            QueryParam("country", "Country", "USA", "Default: USA — e.g. USA, Mexico, South Korea"),
            QueryParam("director", "Director (Optional)", "", "Optional (empty = any) — e.g. Alfonso Cuarón"),
            QueryParam("page", "Page (10/page)", "1", "Default: 1 — e.g. 1"),
        ],
        expected_columns=["movie_title", "release_year", "avg_rating"],
    ),
    QuerySpec(
        id="mongo_req_3",
        req_number=3,
        title="Mongo Req 3: Movies by Rating, Director, and Decade",
        database="MongoDB",
        module_id="mongo_search",
        description=(
            "Query movies with average rating >= specified score, directed by a specific director "
            "and produced in a decade range, ordered by impact DESC (10 per page)."
        ),
        params=[
            QueryParam("min_rating", "Min Rating", "4.0", "Default: 4.0 — range 0.5 to 5.0"),
            QueryParam("director", "Director", "Christopher Nolan", "Default: Christopher Nolan — e.g. Christopher Nolan"),
            QueryParam("start_decade", "Start Decade", "2000", "Default: 2000 — e.g. 2000"),
            QueryParam("end_decade", "End Decade", "2020", "Default: 2020 — e.g. 2020"),
            QueryParam("page", "Page (10/page)", "1", "Default: 1 — e.g. 1"),
        ],
        expected_columns=["movie_title", "release_year", "avg_rating"],
    ),
    QuerySpec(
        id="mongo_req_4",
        req_number=4,
        title="Mongo Req 4: Movies by keywords in synopsis",
        database="MongoDB",
        module_id="mongo_search",
        description=(
            "Query movies whose synopses partially include the specified keywords, "
            "ordered by impact DESC (10 per page)."
        ),
        params=[
            QueryParam("keywords", "Synopsis keywords", "dream", "Default: dream — e.g. dream, mafia, space"),
            QueryParam("page", "Page (10/page)", "1", "Default: 1 — e.g. 1"),
        ],
        expected_columns=["movie_title", "release_year", "avg_rating", "synopsis"],
    ),
    QuerySpec(
        id="mongo_req_5",
        req_number=5,
        title="Mongo Req 5: Reviews by keywords in text",
        database="MongoDB",
        module_id="mongo_search",
        description=(
            "Query movie reviews based on keywords in their content, ordered "
            "descending by likes and comments count (10 per page)."
        ),
        params=[
            QueryParam("movie_title", "Movie Title", "Inception", "Default: Inception — e.g. Inception"),
            QueryParam("keywords", "Keywords", "masterpiece", "Default: masterpiece — term in review"),
            QueryParam("page", "Page (10/page)", "1", "Default: 1 — e.g. 1"),
        ],
        expected_columns=[
            "movie_title",
            "username",
            "rating",
            "likes",
            "comments_count",
            "content",
            "created_at",
        ],
    ),
    QuerySpec(
        id="mongo_req_6",
        req_number=6,
        title="Mongo Req 6: Movies by Actor and Director",
        database="MongoDB",
        module_id="mongo_search",
        description=(
            "Query movies featuring a particular actor and/or director, ordered "
            "descending by impact (10 results per page)."
        ),
        params=[
            QueryParam("actor_name", "Actor / Actress", "Leonardo DiCaprio", "Default: Leonardo DiCaprio — e.g. Leonardo DiCaprio"),
            QueryParam("director_name", "Director", "Martin Scorsese", "Default: Martin Scorsese — e.g. Martin Scorsese"),
            QueryParam("page", "Page (10/page)", "1", "Default: 1 — e.g. 1"),
        ],
        expected_columns=["movie_title", "release_year", "avg_rating"],
    ),

    # ------------- SECTION 2: TALENT AND WRAPPED STATISTICS (MONGODB REQS 7–8) -------------
    QuerySpec(
        id="mongo_req_7",
        req_number=7,
        title="Mongo Req 7: Actor Impact Analysis (Aggregation)",
        database="MongoDB",
        module_id="mongo_analytics",
        description=(
            "Detailed analysis per actor: total movies, impact score, "
            "decade distribution, genre distribution, frequent collaborators, and active status."
        ),
        params=[
            QueryParam("actor_name", "Actor / Actress", "Leonardo DiCaprio", "Default: Leonardo DiCaprio — e.g. Leonardo DiCaprio"),
        ],
        expected_columns=[
            "actor_name",
            "is_active",
            "total_movies",
            "impact_score",
            "decade_distribution",
            "genre_distribution",
            "collaborators",
        ],
    ),
    QuerySpec(
        id="mongo_req_8",
        req_number=8,
        title="Mongo Req 8: User Statistics (Wrapped Style)",
        database="MongoDB",
        module_id="mongo_analytics",
        requires_active_user=True,
        description=(
            "Detailed user analysis (Spotify Wrapped style): total reviews, "
            "ratings, favorite genres/actors/directors, average likes per review, and impact."
        ),
        params=[
            QueryParam("username", "Username (empty = active session)", "", "e.g. cinephile_mx"),
        ],
        expected_columns=[
            "username",
            "total_reviews",
            "total_ratings",
            "top_genres",
            "top_actors",
            "top_directors",
            "avg_likes_per_review",
            "user_impact_score",
        ],
    ),

    # ------------- SECTION 3: USER ACTIVITY AND HISTORY (CASSANDRA REQS 1–8) -------------
    QuerySpec(
        id="cassandra_req_1",
        req_number=1,
        title="Cassandra Req 1: User watch history",
        database="Cassandra",
        module_id="cassandra_activity",
        requires_active_user=True,
        description=(
            "Movie watch history of a user in the last 30 days "
            "or optionally within a specific date range, ordered by date DESC."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
            QueryParam("genre", "Genre (Optional)", "", "e.g. Sci-Fi, Drama"),
            QueryParam("start_date", "Start Date (Optional)", "", "YYYY-MM-DD"),
            QueryParam("end_date", "End Date (Optional)", "", "YYYY-MM-DD"),
        ],
        expected_columns=["watch_date", "movie_title", "my_rating", "liked", "viewed_on"],
    ),
    QuerySpec(
        id="cassandra_req_2",
        req_number=2,
        title="Cassandra Req 2: User watch history filtered by genre",
        database="Cassandra",
        module_id="cassandra_activity",
        requires_active_user=True,
        description=(
            "Movies watched by a user in a specific genre in the last 30 days "
            "or within an inclusive date range, ordered by date DESC."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
            QueryParam("genre", "Genre", "Sci-Fi", "Default: Sci-Fi — e.g. Sci-Fi, Drama, Crime"),
            QueryParam("start_date", "Start Date (Optional)", "", "Optional: YYYY-MM-DD (default: last 30 days)"),
            QueryParam("end_date", "End Date (Optional)", "", "Optional: YYYY-MM-DD (default: today)"),
        ],
        expected_columns=["watch_date", "movie_title", "my_rating", "like", "viewed_on"],
    ),
    QuerySpec(
        id="cassandra_req_3",
        req_number=3,
        title="Cassandra Req 3: User review history",
        database="Cassandra",
        module_id="cassandra_activity",
        requires_active_user=True,
        description=(
            "History of reviews written by a user in the last 30 days "
            "or optionally within a date range, ordered by date DESC."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
            QueryParam("min_rating", "Min Rating (Optional)", "", "0.0 - 5.0"),
            QueryParam("max_rating", "Max Rating (Optional)", "", "0.0 - 5.0"),
            QueryParam("start_date", "Start Date (Optional)", "", "YYYY-MM-DD"),
            QueryParam("end_date", "End Date (Optional)", "", "YYYY-MM-DD"),
        ],
        expected_columns=[
            "movie_title",
            "release_year",
            "rating",
            "liked",
            "timestamp",
            "review_content",
        ],
    ),
    QuerySpec(
        id="cassandra_req_4",
        req_number=4,
        title="Cassandra Req 4: User review history by rating",
        database="Cassandra",
        module_id="cassandra_activity",
        requires_active_user=True,
        description=(
            "Reviews written by a user in the last 30 days or date range, "
            "within an inclusive rating range, ordered by date DESC and rating DESC."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
            QueryParam("min_rating", "Min Rating", "3.5", "Default: 3.5 — range 0.5 to 5.0"),
            QueryParam("max_rating", "Max Rating", "5.0", "Default: 5.0 — range 0.5 to 5.0"),
            QueryParam("start_date", "Start Date (Optional)", "", "Optional: YYYY-MM-DD (default: last 30 days)"),
            QueryParam("end_date", "End Date (Optional)", "", "Optional: YYYY-MM-DD (default: today)"),
        ],
        expected_columns=[
            "movie_title",
            "release_year",
            "rating",
            "liked",
            "timestamp",
            "review_content",
        ],
    ),
    QuerySpec(
        id="cassandra_req_5",
        req_number=5,
        title="Cassandra Req 5: General activity",
        database="Cassandra",
        module_id="cassandra_activity",
        requires_active_user=True,
        description=(
            "General historical activity: query a movie's reviews, review likes, watches, or list events, "
            "or your own movie list activity over time."
        ),
        params=[
            QueryParam(
                "history_type",
                "History Type",
                "reviews",
                "Select history type",
                options=[
                    ("Movie Reviews", "reviews"),
                    ("Movie Review Likes", "likes"),
                    ("Movie Watches", "watches"),
                    ("Movie List Activity", "lists"),
                    ("My List Activity", "my_lists"),
                ],
            ),
            QueryParam("movie_title", "Movie Title (for movie history)", "Inception", "Inception"),
            QueryParam("start_date", "Start Date (Optional)", "", "YYYY-MM-DD"),
            QueryParam("end_date", "End Date (Optional)", "", "YYYY-MM-DD"),
        ],
        expected_columns=[
            "movie_title",
            "username",
            "action",
            "detail",
            "timestamp",
        ],
    ),
    QuerySpec(
        id="cassandra_req_6",
        req_number=6,
        title="Cassandra Req 6: Liked reviews history",
        database="Cassandra",
        module_id="cassandra_activity",
        requires_active_user=True,
        description=(
            "History of likes given by a user to reviews by others in the last 30 days "
            "or optionally within a date range, ordered by date DESC."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
            QueryParam("start_date", "Start Date (Optional)", "", "YYYY-MM-DD"),
            QueryParam("end_date", "End Date (Optional)", "", "YYYY-MM-DD"),
        ],
        expected_columns=[
            "username",
            "review_owner",
            "review_rating",
            "liked",
            "movie_title",
            "timestamp",
        ],
    ),
    QuerySpec(
        id="cassandra_req_7",
        req_number=7,
        title="Cassandra Req 7: List activity history",
        database="Cassandra",
        module_id="cassandra_activity",
        requires_active_user=True,
        description=(
            "User activity history regarding lists (creation, update, "
            "or like) in the last 30 days or date range, ordered by date DESC."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
            QueryParam("start_date", "Start Date (Optional)", "", "YYYY-MM-DD"),
            QueryParam("end_date", "End Date (Optional)", "", "YYYY-MM-DD"),
        ],
        expected_columns=[
            "username",
            "action",
            "content",
            "list_name",
            "timestamp",
            "film_count",
            "list_owner",
            "likes",
        ],
    ),
    QuerySpec(
        id="cassandra_req_8",
        req_number=8,
        title="Cassandra Req 8: Followed accounts history",
        database="Cassandra",
        module_id="cassandra_activity",
        requires_active_user=True,
        description=(
            "History of accounts followed by a user in the last 30 days or optionally "
            "in a date range, ordered by date DESC and follower count DESC."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
            QueryParam("start_date", "Start Date (Optional)", "", "YYYY-MM-DD"),
            QueryParam("end_date", "End Date (Optional)", "", "YYYY-MM-DD"),
        ],
        expected_columns=[
            "username",
            "followed_username",
            "followers_count",
            "timestamp",
        ],
    ),

    # ------------- SECTION 4: RECOMMENDATIONS AND DISCOVERY (DGRAPH REQS 1–8) -------------
    QuerySpec(
        id="dgraph_req_1",
        req_number=1,
        title="Dgraph Req 1: Recommended users who liked my review",
        database="Dgraph",
        module_id="dgraph_recommendations",
        requires_active_user=True,
        description=(
            "Recommends up to 10 users to add as friends who liked "
            "reviews on the user's favorite movie, ordered by followers and views DESC."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
            QueryParam("favorite_movie_title", "Favorite Movie", "Inception", "Default: Inception — e.g. Inception"),
        ],
        expected_columns=["username", "followers", "views_count"],
    ),
    QuerySpec(
        id="dgraph_req_2",
        req_number=2,
        title="Dgraph Req 2: Movies watched by friends (last 7 days)",
        database="Dgraph",
        module_id="dgraph_recommendations",
        requires_active_user=True,
        description=(
            "Recommends movies watched by friends of the user in the last 7 days with "
            "rating >= filter, ordered by rating DESC and title ASC."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
            QueryParam("min_rating", "Min Rating", "4.0", "Default: 4.0 — range 0.5 to 5.0"),
        ],
        expected_columns=["movie_title", "release_year", "friends_rating"],
    ),
    QuerySpec(
        id="dgraph_req_3",
        req_number=3,
        title="Dgraph Req 3: Same-genre movies not in personal list",
        database="Dgraph",
        module_id="dgraph_recommendations",
        requires_active_user=True,
        description=(
            "Recommends up to 10 movies of the same genre as a movie selected from "
            "a personal list, that are not yet in that list, ordered by impact DESC."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
            QueryParam("list_name", "Personal List", "Watchlist", "Default: Watchlist — your list name"),
            QueryParam("selected_movie_title", "Movie in List", "Interstellar", "Default: Interstellar — base movie title"),
        ],
        expected_columns=["movie_title", "release_year", "genre", "impact_score"],
    ),
    QuerySpec(
        id="dgraph_req_4",
        req_number=4,
        title="Dgraph Req 4: Movies liked by friends (same director)",
        database="Dgraph",
        module_id="dgraph_recommendations",
        requires_active_user=True,
        description=(
            "Recommends up to 5 movies liked by friends, unwatched by the user, "
            "whose director also directed another movie liked by the user (by impact DESC)."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
        ],
        expected_columns=["movie_title", "release_year", "director", "impact_score"],
    ),
    QuerySpec(
        id="dgraph_req_5",
        req_number=5,
        title="Dgraph Req 5: Movies with actor from liked movie",
        database="Dgraph",
        module_id="dgraph_recommendations",
        requires_active_user=True,
        description=(
            "Recommends up to 5 unwatched movies that feature an actor present in "
            "one or more movies liked by the user, ordered by impact_score DESC."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
        ],
        expected_columns=["movie_title", "release_year", "shared_actor", "impact_score", "why_recommended"],
    ),
    QuerySpec(
        id="dgraph_req_6",
        req_number=6,
        title="Dgraph Req 6: Potential friends with shared tastes (>=5 movies)",
        database="Dgraph",
        module_id="dgraph_recommendations",
        requires_active_user=True,
        description=(
            "Recommends up to 10 potential friends who rated >= 4 stars at least "
            "5 movies that the user also rated >= 4 stars (by followers and views DESC)."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
            QueryParam("min_rating", "Min Rating", "4.0", "Default: 4.0 — range 0.5 to 5.0"),
            QueryParam("min_shared_movies", "Min Shared Movies", "5", "Default: 5 — e.g. 5"),
        ],
        expected_columns=["username", "followers", "views_count", "shared_movies_count"],
    ),
    QuerySpec(
        id="dgraph_req_7",
        req_number=7,
        title="Dgraph Req 7: Unwatched movies in my lists liked by friends",
        database="Dgraph",
        module_id="dgraph_recommendations",
        requires_active_user=True,
        description=(
            "Scans all personal lists of the user (deduplicating movies) and recommends "
            "unwatched movies with the most friend likes, ordered by friend likes and impact_score DESC."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
        ],
        expected_columns=[
            "movie_title",
            "release_year",
            "duration_minutes",
            "avg_rating",
            "impact_score",
            "in_lists",
            "friend_likes_count",
            "friends_who_liked",
        ],
    ),
    QuerySpec(
        id="dgraph_req_8",
        req_number=8,
        title="Dgraph Req 8: Movies by Actor+Director combo (liked in last 7 days)",
        database="Dgraph",
        module_id="dgraph_recommendations",
        requires_active_user=True,
        description=(
            "Recommends up to 5 movies sharing the same actor and director combination "
            "found in another movie liked by the user in the last 7 days (by impact DESC)."
        ),
        params=[
            QueryParam("username", "Username (empty = active)", "", "Username"),
        ],
        expected_columns=["movie_title", "release_year", "actor", "director", "impact_score"],
    ),
]


def get_modules() -> List[Dict[str, str]]:
    """Return the list of main application modules."""
    return MODULES


def get_queries_by_module(module_id: str) -> List[QuerySpec]:
    """Return the query specifications belonging to a module."""
    return [q for q in QUERIES if q.module_id == module_id]


def get_queries_by_database(database: str) -> List[QuerySpec]:
    """Return the query specifications belonging to a database engine (MongoDB, Cassandra, Dgraph)."""
    target = database.strip().lower()
    return [q for q in QUERIES if q.database.lower() == target]


def get_query_by_id(query_id: str) -> Optional[QuerySpec]:
    """Look up a QuerySpec by its unique identifier."""
    for q in QUERIES:
        if q.id == query_id:
            return q
    return None


def _parse_int(value: Optional[str], default: int) -> int:
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return default


def _parse_float(value: Optional[str], default: float) -> float:
    try:
        return float(str(value).strip())
    except (ValueError, TypeError):
        return default




class QueryCatalogService:
    """Singleton service exposing official MovieVault query specifications and formatters."""

    _instance: Optional["QueryCatalogService"] = None

    def __new__(cls) -> "QueryCatalogService":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    @property
    def modules(self) -> List[Dict[str, str]]:
        return MODULES

    @property
    def queries(self) -> List[QuerySpec]:
        return QUERIES

    def get_modules(self) -> List[Dict[str, str]]:
        return get_modules()

    def get_queries_by_module(self, module_id: str) -> List[QuerySpec]:
        return get_queries_by_module(module_id)

    def get_queries_by_database(self, database: str) -> List[QuerySpec]:
        return get_queries_by_database(database)

    def get_query_by_id(self, query_id: str) -> Optional[QuerySpec]:
        return get_query_by_id(query_id)

    def get_column_label(self, col_name: str) -> str:
        return get_column_label(col_name)

    def format_cell_value(self, col_name: str, val: Any) -> str:
        return format_cell_value(col_name, val)
