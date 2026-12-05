"""
MovieVault — Database Cleanup Script (`data/drop.py`).

Cleans data (and optionally schemas) across all 3 MovieVault databases:
- MongoDB:   deletes all documents (default) or drops the entire database (`--all`).
- Cassandra: truncates all tables in keyspace (default) or drops the keyspace (`--all`).
- Dgraph:    drops all data preserving schema (default) or drops data + schema (`--all`).

Usage:
    python data/drop.py                  # Drop DATA only across all 3 DBs (interactive confirm)
    python data/drop.py --all            # Drop DATA + SCHEMA across all 3 DBs
    python data/drop.py --all -y         # Drop DATA + SCHEMA without confirmation prompt
    python data/drop.py --dgraph --all   # Target specific engine(s)
"""

from __future__ import annotations
from typing import List
from pathlib import Path
import sys
import argparse
import pydgraph

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from config import CASSANDRA_KEYSPACE, MONGO_DATABASE_NAME
from databases import (
    CassandraConnection,
    DgraphConnection,
    MongoConnection,
    close_all_connections,
)


def drop_mongodb(drop_schema: bool = False) -> None:
    """Clears MongoDB documents or drops the entire database when `drop_schema=True`."""
    print("\n=== [MongoDB] ===")
    try:
        mongo = MongoConnection()
    except Exception:
        mongo = None

    if (
        mongo is None
        or not mongo.initialized
        or mongo.client is None
        or mongo.database is None
    ):
        print("  [WARN] MongoDB is not reachable — skipping.")
        return

    if drop_schema:
        mongo.client.drop_database(MONGO_DATABASE_NAME)
        print(f"  ✔ Dropped database '{MONGO_DATABASE_NAME}' (data + collections + indexes).")
        return

    database = mongo.database
    collections = [
        name for name in database.list_collection_names() if not name.startswith("system.")
    ]
    if not collections:
        print(f"  ℹ Database '{MONGO_DATABASE_NAME}' has no collections to clear.")
        return

    total_deleted = 0
    for collection in sorted(collections):
        result = database[collection].delete_many({})
        total_deleted += result.deleted_count
        print(f"  ✔ Cleared collection '{collection}' ({result.deleted_count} docs deleted).")
    print(f"  Summary -> {total_deleted} total documents deleted (indexes & schemas preserved).")


def drop_cassandra(drop_schema: bool = False) -> None:
    """Truncates Cassandra tables or drops the entire keyspace when `drop_schema=True`."""
    print("\n=== [Cassandra] ===")
    try:
        cassandra = CassandraConnection()
    except Exception:
        cassandra = None

    if (
        cassandra is None
        or not cassandra.initialized
        or cassandra.session is None
    ):
        print("  [WARN] Cassandra is not reachable — skipping.")
        return

    session = cassandra.session
    keyspace = CASSANDRA_KEYSPACE

    if drop_schema:
        session.execute(f"DROP KEYSPACE IF EXISTS {keyspace};")
        print(f"  ✔ Dropped keyspace '{keyspace}' (data + tables + schema).")
        return

    rows = list(
        session.execute(
            "SELECT table_name FROM system_schema.tables WHERE keyspace_name = %s",
            (keyspace,),
        )
    )
    if not rows:
        print(f"  ℹ Keyspace '{keyspace}' has no tables to truncate.")
        return

    for row in sorted(rows, key=lambda r: r.table_name):
        session.execute(f"TRUNCATE TABLE {keyspace}.{row.table_name};")
        print(f"  ✔ Truncated table '{keyspace}.{row.table_name}'.")
    print(f"  Summary -> {len(rows)} tables truncated (keyspace & schemas preserved).")


def drop_dgraph(drop_schema: bool = False) -> None:
    """Drops Dgraph data only or drops both data and schema when `drop_schema=True`."""
    print("\n=== [Dgraph] ===")
    try:
        dgraph = DgraphConnection()
    except Exception:
        dgraph = None

    if (
        dgraph is None
        or not dgraph.initialized
        or dgraph.client is None
    ):
        print("  [WARN] Dgraph is not reachable — skipping.")
        return

    client = dgraph.client
    if drop_schema:
        client.alter(pydgraph.Operation(drop_all=True))
        print("  ✔ Executed drop_all=True (all nodes, edges, and schema removed).")
    else:
        client.alter(pydgraph.Operation(drop_op=pydgraph.Operation.DATA))
        print("  ✔ Executed drop_op=DATA (all nodes and edges removed; schema preserved).")


def parse_args(argv: List[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Clean data (and optionally schemas) from MovieVault's MongoDB, Cassandra, and Dgraph databases."
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="drop_schema",
        help="Drop both DATA and SCHEMA (database / keyspace / drop_all). Default drops data only.",
    )
    parser.add_argument(
        "--mongodb",
        action="store_true",
        help="Target MongoDB (if no engine flags are given, all 3 databases are targeted).",
    )
    parser.add_argument(
        "--cassandra",
        action="store_true",
        help="Target Apache Cassandra.",
    )
    parser.add_argument(
        "--dgraph",
        action="store_true",
        help="Target Dgraph.",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip interactive confirmation prompt.",
    )
    return parser.parse_args(argv)


def main(argv: List[str] | None = None) -> None:
    args = parse_args(argv)
    target_all_engines = not (args.mongodb or args.cassandra or args.dgraph)
    run_mongo = target_all_engines or args.mongodb
    run_cass = target_all_engines or args.cassandra
    run_dgraph = target_all_engines or args.dgraph

    targets = [
        name
        for name, enabled in (
            ("MongoDB", run_mongo),
            ("Cassandra", run_cass),
            ("Dgraph", run_dgraph),
        )
        if enabled
    ]
    mode = "DATA + SCHEMA (--all)" if args.drop_schema else "DATA ONLY"

    if not args.yes:
        answer = input(
            f"About to drop {mode} for [{', '.join(targets)}]. Continue? [y/N]: "
        ).strip().lower()
        if answer not in ("y", "yes"):
            print("Aborted.")
            return

    try:
        if run_mongo:
            drop_mongodb(drop_schema=args.drop_schema)
        if run_cass:
            drop_cassandra(drop_schema=args.drop_schema)
        if run_dgraph:
            drop_dgraph(drop_schema=args.drop_schema)
        print(f"\n✔ Cleanup finished ({mode}).")
    finally:
        close_all_connections()


if __name__ == "__main__":
    main()
