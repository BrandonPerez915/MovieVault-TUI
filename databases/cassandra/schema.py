"""
Schema initialization module for Apache Cassandra in MovieVault (`databases/cassandra/schema.py`).

Space-optimized time-series polyglot schema:
- Every table is designed for a specific Activity query pattern (zero ALLOW FILTERING).
- Stores ONLY MongoDB ObjectId hex references (`user_oid`, `movie_oid`, `review_oid`,
  `target_user_oid`), timestamps, and tiny clustering/filtering attributes (`rating`,
  `liked`, `viewed_on`, `genre`, `action`, `list_name`).
- All rich metadata (movie titles, release years, posters, review contents, usernames,
  avatars, follower counts, list descriptions) stays exclusively in MongoDB and is
  batch-hydrated via `$in` after querying Cassandra.
"""

from typing import List, Optional

from cassandra.cluster import Session

from config import CASSANDRA_KEYSPACE
from databases.cassandra.connection import CassandraConnection
from services.logger import log_info


def get_cassandra_ddl_statements(keyspace: str = CASSANDRA_KEYSPACE) -> List[str]:
    """Returns the ordered list of CQL DDL statements to initialize the keyspace & tables."""
    ks = keyspace.strip() or "movievault"
    return [
        (
            f"CREATE KEYSPACE IF NOT EXISTS {ks} "
            "WITH replication = {'class': 'SimpleStrategy', 'replication_factor': 1};"
        ),
        # Req 1: User watch history (last 30d or date range)
        f"""
        CREATE TABLE IF NOT EXISTS {ks}.user_watch_history (
            user_oid text,
            watched_at timestamp,
            movie_oid text,
            rating float,
            liked boolean,
            viewed_on text,
            PRIMARY KEY ((user_oid), watched_at, movie_oid)
        ) WITH CLUSTERING ORDER BY (watched_at DESC, movie_oid ASC);
        """,
        # Req 2: User watch history filtered by genre (normalized lowercase)
        f"""
        CREATE TABLE IF NOT EXISTS {ks}.user_watch_history_by_genre (
            user_oid text,
            genre text,
            watched_at timestamp,
            movie_oid text,
            rating float,
            liked boolean,
            viewed_on text,
            PRIMARY KEY ((user_oid, genre), watched_at, movie_oid)
        ) WITH CLUSTERING ORDER BY (watched_at DESC, movie_oid ASC);
        """,
        # Req 3 & Req 4: User review history (and rating range filter)
        f"""
        CREATE TABLE IF NOT EXISTS {ks}.user_review_history (
            user_oid text,
            created_at timestamp,
            rating float,
            review_oid text,
            movie_oid text,
            liked boolean,
            PRIMARY KEY ((user_oid), created_at, rating, review_oid)
        ) WITH CLUSTERING ORDER BY (created_at DESC, rating DESC, review_oid ASC);
        """,
        # Req 5: Movie review history ordered by date DESC, rating DESC
        f"""
        CREATE TABLE IF NOT EXISTS {ks}.movie_review_history (
            movie_oid text,
            created_at timestamp,
            rating float,
            review_oid text,
            user_oid text,
            liked boolean,
            PRIMARY KEY ((movie_oid), created_at, rating, review_oid)
        ) WITH CLUSTERING ORDER BY (created_at DESC, rating DESC, review_oid ASC);
        """,
        # Req 6: Liked reviews history
        f"""
        CREATE TABLE IF NOT EXISTS {ks}.user_liked_reviews (
            user_oid text,
            liked_at timestamp,
            review_oid text,
            review_owner_oid text,
            movie_oid text,
            PRIMARY KEY ((user_oid), liked_at, review_oid)
        ) WITH CLUSTERING ORDER BY (liked_at DESC, review_oid ASC);
        """,
        # Req 7: List activity history
        f"""
        CREATE TABLE IF NOT EXISTS {ks}.user_list_activity (
            user_oid text,
            event_at timestamp,
            event_id uuid,
            action text,
            list_name text,
            movie_oid text,
            list_owner_oid text,
            PRIMARY KEY ((user_oid), event_at, event_id)
        ) WITH CLUSTERING ORDER BY (event_at DESC, event_id ASC);
        """,
        # Req 8: Followed accounts history
        f"""
        CREATE TABLE IF NOT EXISTS {ks}.user_followed_accounts (
            user_oid text,
            followed_at timestamp,
            target_user_oid text,
            PRIMARY KEY ((user_oid), followed_at, target_user_oid)
        ) WITH CLUSTERING ORDER BY (followed_at DESC, target_user_oid ASC);
        """,
    ]


class CassandraSchema:
    """Static utility class for applying the optimized MovieVault Cassandra schema."""

    def __new__(cls):
        raise NotImplementedError("CassandraSchema is a static utility class.")

    def __init__(self):
        raise NotImplementedError("CassandraSchema is a static utility class.")

    @staticmethod
    def create_schema(
        session: Optional[Session] = None,
        keyspace: str = CASSANDRA_KEYSPACE,
    ) -> bool:
        """Creates the Cassandra keyspace and all 7 optimized activity tables."""
        active_session = session
        if active_session is None:
            conn = CassandraConnection()
            if not conn.initialized or conn.session is None:
                return False
            active_session = conn.session

        for stmt in get_cassandra_ddl_statements(keyspace):
            active_session.execute(stmt)
        active_session.set_keyspace(keyspace)
        log_info(f"Cassandra schema applied (keyspace={keyspace}, 7 oid-based tables)")
        return True

    @staticmethod
    def setup(
        session: Optional[Session] = None,
        keyspace: str = CASSANDRA_KEYSPACE,
    ) -> Optional[Session]:
        """Entry point to initialize the Cassandra schema."""
        active_session = session
        if active_session is None:
            conn = CassandraConnection()
            if not conn.initialized or conn.session is None:
                return None
            active_session = conn.session

        CassandraSchema.create_schema(active_session, keyspace=keyspace)
        return active_session
