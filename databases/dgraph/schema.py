"""
Schema initialization module for Dgraph in MovieVault (`databases/dgraph/schema.py`).

Graph-optimized polyglot schema:
- Dgraph stores ONLY graph topology (nodes + edges + temporal/rating facets),
  `mongo_id` references to MongoDB ObjectIds, and the minimal scalar indexes
  required for DQL filtering/sorting (`impact_score`, `list_name`, `genre_name`).
- All rich metadata (titles, synopses, posters, release years, runtimes, emails,
  avatars, review contents, actor/director bios) lives exclusively in MongoDB
  and is batch-hydrated by `ObjectId` after graph traversal.
"""

from pydgraph import Operation

from databases.dgraph.connection import DgraphConnection
from services.logger import log_info


DGRAPH_SCHEMA_DDL = """
# ------------------------
# SHARED IDENTITY & MINIMAL SORT/FILTER PREDICATES
# ------------------------

mongo_id: string @index(hash) @upsert .
impact_score: float @index(float) .
list_name: string @index(hash) .
genre_name: string @index(hash) .

# ------------------------
# GRAPH EDGES
# ------------------------

# User -> User (social graph; count(~friends_with) = followers)
friends_with: [uid] @reverse @count .

# User -> Movie (facets: watched_at: datetime, rating: float, liked_at: datetime)
watched: [uid] @reverse @count .
rated: [uid] @reverse .
liked_movie: [uid] @reverse .

# User -> Review -> Movie & User -> Review (likes)
wrote: [uid] @reverse .
review_of: [uid] @reverse .
liked_review: [uid] @reverse .

# User -> MovieList -> Movie
created_list: [uid] @reverse .
has_movie: [uid] @reverse .

# Director/Actor -> Movie & Movie -> Genre
directed: [uid] @reverse .
acted_in: [uid] @reverse .
has_genre: [uid] @reverse .

# ------------------------
# NODE TYPES
# ------------------------

type User {
    mongo_id
    friends_with
    watched
    rated
    liked_movie
    wrote
    liked_review
    created_list
}

type Movie {
    mongo_id
    impact_score
    has_genre
}

type Review {
    mongo_id
    review_of
}

type Director {
    mongo_id
    directed
}

type Actor {
    mongo_id
    acted_in
}

type MovieList {
    mongo_id
    list_name
    has_movie
}

type Genre {
    mongo_id
    genre_name
}
"""


class DgraphSchema:
    """Static utility class for applying the optimized MovieVault Dgraph schema."""

    def __new__(cls):
        raise NotImplementedError("DgraphSchema is a static utility class.")

    def __init__(self):
        raise NotImplementedError("DgraphSchema is a static utility class.")

    @staticmethod
    def create_schema(client=None) -> bool:
        """Applies the optimized Dgraph schema and indexes."""
        if client is None:
            conn = DgraphConnection()
            if not conn.initialized or conn.client is None:
                return False
            client = conn.client

        operation = Operation(schema=DGRAPH_SCHEMA_DDL)
        client.alter(operation)
        log_info("Dgraph schema applied (graph-optimized mongo_id model)")
        return True

    @staticmethod
    def setup(client=None):
        """Entry point to initialize the Dgraph schema."""
        if client is None:
            conn = DgraphConnection()
            if not conn.initialized or conn.client is None:
                return None
            client = conn.client

        DgraphSchema.create_schema(client)
        return client
