"""
Database access and connection management for MovieVault.
Provides thread-safe Singleton access to:
- MongoConnection: MongoDB document store (movies, reviews, users, lists, actors, directors)
- CassandraConnection: Apache Cassandra time-series logs & activity events
- DgraphConnection: Dgraph graph database for social and recommendation graphs
"""
from typing import Dict

from databases.mongodb.connection import MongoConnection
from databases.cassandra.connection import CassandraConnection
from databases.dgraph.connection import DgraphConnection
from databases.connection import BaseConnection


def is_mongodb_reachable(reset: bool = False) -> bool:
    """Returns True if MongoDB is initialized and responds to ping.

    Only attempts a fresh connection on the first call or when `reset=True`
    (explicit Reconnect button).
    """
    try:
        mongo = MongoConnection.reconnect() if reset else MongoConnection()
        if not mongo.initialized or mongo.client is None:
            return False
        mongo.client.admin.command("ping")
        return True
    except Exception:
        return False


def get_databases_status() -> Dict[str, str]:
    """Returns the current status of all database engines without triggering reconnects."""
    status: Dict[str, str] = {}

    # MongoDB
    try:
        mongo = MongoConnection()
        if mongo.initialized and mongo.client is not None:
            mongo.client.admin.command("ping")
            status["mongodb"] = "INITIALIZED"
        else:
            status["mongodb"] = "STANDBY (Offline)"
    except Exception as e:
        status["mongodb"] = f"STANDBY ({type(e).__name__})"

    # Cassandra
    try:
        cass = CassandraConnection()
        status["cassandra"] = "INITIALIZED" if cass.initialized else "STANDBY (Offline)"
    except Exception as e:
        status["cassandra"] = f"STANDBY ({type(e).__name__})"

    # Dgraph
    try:
        dg = DgraphConnection()
        status["dgraph"] = "INITIALIZED" if dg.initialized else "STANDBY (Offline)"
    except Exception as e:
        status["dgraph"] = f"STANDBY ({type(e).__name__})"

    return status


def close_all_connections() -> None:
    """Closes all active database connections without opening new ones."""
    for conn_cls in (MongoConnection, CassandraConnection, DgraphConnection):
        try:
            conn_cls.reset_instance()
        except Exception:
            pass


__all__ = [
    "MongoConnection",
    "CassandraConnection",
    "DgraphConnection",
    "BaseConnection",
    "get_databases_status",
    "is_mongodb_reachable",
    "close_all_connections",
]
