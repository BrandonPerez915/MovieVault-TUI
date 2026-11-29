"""
Schema and index initialization module for MongoDB in MovieVault.
Defines JSON Schema validators for dedicated collections ('movies', 'reviews',
'users', 'actors', 'directors', and 'lists') with foreign key references (ObjectId),
ensuring relational integrity in a document-based architecture.
"""

from typing import Any, Dict, Optional, List
from pymongo import ASCENDING, DESCENDING, TEXT
from pymongo.collection import Collection
from pymongo.database import Database
from pymongo.errors import OperationFailure

from databases.mongodb.connection import MongoConnection
from databases.mongodb.validators import (
    ACTORS_VALIDATOR,
    DIRECTORS_VALIDATOR,
    LISTS_VALIDATOR,
    MOVIES_VALIDATOR,
    REVIEWS_VALIDATOR,
    USERS_VALIDATOR,
)


class MongoSchema:
    """
    Provides methods to create collections with validation and to establish
    indexes that optimize query performance across the MovieVault application.
    """

    def __new__(cls):
        raise NotImplementedError(
            "MongoSchema is a static utility class and cannot be instantiated."
        )

    def __init__(self):
        raise NotImplementedError(
            "MongoSchema is a static utility class and cannot be instantiated."
        )

    @staticmethod
    def create_collection(
        database: Database,
        name: str,
        validator: Dict[str, Any],
    ) -> None:
        """Creates a collection with a JSON Schema validator or updates it if it already exists."""
        collections = database.list_collection_names()
        if name not in collections:
            database.create_collection(name, validator=validator)
        else:
            database.command(
                "collMod",
                name,
                validator=validator,
                validationLevel="moderate",
            )

    @staticmethod
    def _ensure_single_text_index(
        collection: Collection,
        keys: list,
        name: str,
        **kwargs: Any,
    ) -> None:
        """
        Ensures the target text index exists on `collection`.
        MongoDB allows at most one text index per collection; if a legacy or
        conflicting text index exists (e.g. with a different name or without
        `language_override`), it is dropped first before creating `name`.
        """
        try:
            existing_indexes = collection.index_information()

            for index_name, index_info in existing_indexes.items():
                index_fields = index_info.get("key", [])

                # If any _fts (full-text search) or any index with type "text" exists, check conflicts
                is_text_index = any(
                    index_field == "_fts" or
                    index_type == "text"
                    for index_field, index_type in index_fields
                )

                if is_text_index and (
                    index_name != name
                    or index_info.get("language_override") != kwargs.get("language_override", "language")
                ):
                    try:
                        collection.drop_index(index_name)
                    except Exception:
                        pass
            collection.create_index(keys, name=name, **kwargs)
        except OperationFailure:
            # Fallback: if an IndexOptionsConflict still occurs, drop conflicting text indexes and retry
            try:
                for index_name, index_info in collection.index_information().items():
                    index_fields = index_info.get("key", [])

                    is_text_index = any(
                        index_field == "_fts" or
                        index_type == "text"
                        for index_field, index_type in index_fields
                    )

                    if is_text_index:
                        collection.drop_index(index_name)

                collection.create_index(keys, name=name, **kwargs)
            except Exception:
                pass

    @staticmethod
    def _ensure_compound_index(
        collection: Any,
        keys: List[tuple],
        name: str,
        **kwargs: Any,
    ) -> None:
        """
        Ensures a named compound index matches `keys`. If an existing index with
        the same name has a legacy key definition, drops it and recreates it.
        """
        try:
            existing = collection.index_information()
            if name in existing:
                current_keys = [tuple(k) for k in (existing[name].get("key") or [])]
                if current_keys != list(keys):
                    collection.drop_index(name)
            collection.create_index(keys, name=name, **kwargs)
        except OperationFailure:
            try:
                collection.drop_index(name)
            except Exception:
                pass
            collection.create_index(keys, name=name, **kwargs)

    @staticmethod
    def create_indexes(database: Database) -> None:
        """
        Creates ESR-optimized indexes in MongoDB across all collections using a
        consistent `idx_<collection>_<fields>` naming convention:
        - actors:
            `idx_actors_name`, `idx_actors_tmdb_id_unique`
        - directors:
            `idx_directors_name`, `idx_directors_tmdb_id_unique`
        - movies:
            `idx_movies_lang_impact_decade_title` (Req 1 — ESR),
            `idx_movies_genre_impact` (Req 2 — ESR),
            `idx_movies_country_impact` (Req 2 — ESR),
            `idx_movies_director_impact_rating_decade` (Req 2/3/6 — ESR),
            `idx_movies_cast_impact` (Req 6/7 — ESR),
            `idx_movies_text_title_synopsis` (Req 4 — TEXT),
            `idx_movies_impact_score` (default impact sort),
            `idx_movies_added_date_desc` (recently added feed/home),
            `idx_movies_tmdb_id_unique` (catalog ingestion lookup)
        - reviews:
            `idx_reviews_movie_title_likes_comments` (Req 5),
            `idx_reviews_movie_id_created_at` (detail view & cascade delete),
            `idx_reviews_owner_created_at` (Req 8 & profile),
            `idx_reviews_text_content` (Req 5 — TEXT)
        - users:
            `idx_users_username_unique`, `idx_users_email_unique`
        """
        tmdb_partial = {"tmdb_id": {"$exists": True, "$type": "int"}}

        # INDEXES FOR 'actors' COLLECTION
        actors = database["actors"]
        actors.create_index([("name", ASCENDING)], name="idx_actors_name")
        MongoSchema._ensure_compound_index(
            actors,
            [("tmdb_id", ASCENDING)],
            name="idx_actors_tmdb_id_unique",
            unique=True,
            partialFilterExpression=tmdb_partial,
        )

        # INDEXES FOR 'directors' COLLECTION
        directors = database["directors"]
        directors.create_index([("name", ASCENDING)], name="idx_directors_name")
        MongoSchema._ensure_compound_index(
            directors,
            [("tmdb_id", ASCENDING)],
            name="idx_directors_tmdb_id_unique",
            unique=True,
            partialFilterExpression=tmdb_partial,
        )

        # INDEXES FOR 'movies' COLLECTION
        movies = database["movies"]

        # Requirement 1: Search by language (E), impact_score (S), decade & title (R)
        MongoSchema._ensure_compound_index(
            movies,
            [
                ("language.original", ASCENDING),
                ("impact_score", DESCENDING),
                ("decade", ASCENDING),
                ("title", ASCENDING),
            ],
            name="idx_movies_lang_impact_decade_title",
        )

        # Requirement 2: Filter by genre / country (E), sorted by impact (S)
        movies.create_index(
            [("genres", ASCENDING), ("impact_score", DESCENDING)],
            name="idx_movies_genre_impact",
        )
        movies.create_index(
            [("countries", ASCENDING), ("impact_score", DESCENDING)],
            name="idx_movies_country_impact",
        )

        # Requirement 2 (director), 3 & 6: Director (E), impact_score (S), rating & decade (R)
        MongoSchema._ensure_compound_index(
            movies,
            [
                ("directors.name", ASCENDING),
                ("impact_score", DESCENDING),
                ("rating", ASCENDING),
                ("decade", ASCENDING),
            ],
            name="idx_movies_director_impact_rating_decade",
        )

        # Requirement 4: Full-text search on movie title and synopsis.
        # `language_override="text_language"` prevents collision with the `language` object field.
        MongoSchema._ensure_single_text_index(
            movies,
            [
                ("title", TEXT),
                ("synopsis", TEXT),
            ],
            name="idx_movies_text_title_synopsis",
            default_language="english",
            language_override="text_language",
            weights={"title": 10, "synopsis": 1},
        )

        # Requirement 6 & 7: Cast actor name (E), sorted by impact score (S)
        movies.create_index(
            [("cast.name", ASCENDING), ("impact_score", DESCENDING)],
            name="idx_movies_cast_impact",
        )

        # Default impact sort & Recently Added feed/home sort
        movies.create_index(
            [("impact_score", DESCENDING)],
            name="idx_movies_impact_score",
        )
        movies.create_index(
            [("added_date", DESCENDING)],
            name="idx_movies_added_date_desc",
        )

        # Catalog ingestion & TMDB deduplication
        MongoSchema._ensure_compound_index(
            movies,
            [("tmdb_id", ASCENDING)],
            name="idx_movies_tmdb_id_unique",
            unique=True,
            partialFilterExpression=tmdb_partial,
        )

        # INDEXES FOR 'reviews' COLLECTION
        reviews = database["reviews"]
        # Requirement 5: Reviews for a movie, sorted by likes and comments count
        reviews.create_index(
            [
                ("movie.title", ASCENDING),
                ("likes", DESCENDING),
                ("comments_count", DESCENDING),
            ],
            name="idx_reviews_movie_title_likes_comments",
        )
        # Movie detail reviews lookup & cascade deletion by movie.id
        reviews.create_index(
            [("movie.id", ASCENDING), ("created_at", DESCENDING)],
            name="idx_reviews_movie_id_created_at",
        )
        # Requirement 5: Keyword text search on review content
        MongoSchema._ensure_single_text_index(
            reviews,
            [("content", TEXT)],
            name="idx_reviews_text_content",
            default_language="english",
            language_override="text_language",
        )
        # Requirement 8 & User profile historical reviews lookup
        reviews.create_index(
            [("owner.username", ASCENDING), ("created_at", ASCENDING)],
            name="idx_reviews_owner_created_at",
        )

        # INDEXES FOR 'users' COLLECTION
        users = database["users"]
        users.create_index(
            [("username", ASCENDING)], unique=True, name="idx_users_username_unique"
        )
        users.create_index(
            [("email", ASCENDING)], unique=True, name="idx_users_email_unique"
        )

    @staticmethod
    def setup(database: Optional[Database] = None) -> Database:
        """Entry point to initialize all collections and indexes in MongoDB."""
        if database is None:
            database = MongoConnection.instance().database

        MongoSchema.create_collection(database, "actors", ACTORS_VALIDATOR)
        MongoSchema.create_collection(database, "directors", DIRECTORS_VALIDATOR)
        MongoSchema.create_collection(database, "movies", MOVIES_VALIDATOR)
        MongoSchema.create_collection(database, "reviews", REVIEWS_VALIDATOR)
        MongoSchema.create_collection(database, "users", USERS_VALIDATOR)
        MongoSchema.create_collection(database, "lists", LISTS_VALIDATOR)
        MongoSchema.create_indexes(database)
        return database
