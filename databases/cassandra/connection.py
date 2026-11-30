"""
Apache Cassandra connection module for MovieVault implementing the Singleton pattern.
Ensures a single shared instance of Cluster and Session throughout the
application lifecycle, managing connection pooling and CQL execution.
"""
import socket
from typing import Optional, List
from cassandra.cluster import Cluster, Session

from config import (
    CASSANDRA_HOST,
    CASSANDRA_PORT,
    CASSANDRA_KEYSPACE,
)
from databases.connection import BaseConnection
from services.logger import log_info, log_warning


class CassandraConnection(BaseConnection):
    """
    Thread-safe Singleton class to manage the Apache Cassandra connection.
    Reuses the Cluster instance and its internal Session connection pool.
    """

    def __init__(
        self,
        hosts: Optional[str] = None,
        port: Optional[int] = None,
        keyspace: Optional[str] = None,
        nodes: Optional[List[str]] = None,
    ) -> None:
        if getattr(self, "_attempted", False):
            return

        lock = self._locks.get(self.__class__, self._creation_lock)
        with lock:
            if getattr(self, "_attempted", False):
                return
            self._cluster: Optional[Cluster] = None
            self._session: Optional[Session] = None
            if hosts:
                endpoint = hosts
                resolved_nodes = nodes or [host.strip() for host in hosts.split(",") if host.strip()]
            elif nodes:
                endpoint = ",".join(nodes)
                resolved_nodes = nodes
            else:
                endpoint = CASSANDRA_HOST
                resolved_nodes = [CASSANDRA_HOST]

            self._nodes: List[str] = resolved_nodes
            self._port: int = port or CASSANDRA_PORT
            self._keyspace: str = keyspace or CASSANDRA_KEYSPACE

            try:
                super().__init__(endpoint)
                # Fast TCP reachability probe before creating Cluster
                with socket.create_connection((self._nodes[0], self._port), timeout=1.0):
                    pass

                self._cluster = Cluster(
                    contact_points=self._nodes,
                    port=self._port,
                    connect_timeout=5,
                )
                # Connect session without keyspace first (so keyspace can be created if needed)
                self._session = self._cluster.connect()
                self._initialized = True
                self._attempted = True
                log_info(f"Cassandra Connected on {self.endpoint}:{self._port} (keyspace={self._keyspace})")
            except Exception as exc:
                if self._cluster is not None:
                    try:
                        self._cluster.shutdown()
                    except Exception:
                        pass
                self._cluster = None
                self._session = None
                self._initialized = False
                self._attempted = True
                log_warning(f"Cassandra Connection failed on {self.endpoint}:{self._port}: {exc}")
                raise ConnectionError(f"Failed to connect to Cassandra at {self.endpoint}:{self._port}. Please check that the Cassandra server is running and accessible.")

    @classmethod
    def instance(
        cls,
        hosts: Optional[str] = None,
        nodes: Optional[List[str]] = None,
        port: Optional[int] = None,
        keyspace: Optional[str] = None,
    ) -> "CassandraConnection":
        """Returns the unique Singleton instance."""
        if cls not in cls._instances:
            cls(hosts=hosts, port=port, keyspace=keyspace, nodes=nodes)
        return cls._instances[cls]


    @property
    def cluster(self) -> Cluster:
        """Gets the active Cluster instance."""
        return self._cluster

    @property
    def session(self) -> Session:
        """Gets the active CQL Session instance."""
        return self._session

    @property
    def keyspace(self) -> str:
        """Gets the target keyspace name."""
        return self._keyspace

    @property
    def nodes(self) -> List[str]:
        """Gets the contact point nodes list."""
        return self._nodes

    @property
    def port(self) -> int:
        """Gets the connection port."""
        return self._port

    def set_keyspace(self, keyspace: str) -> None:
        """Switches the active session keyspace."""
        self._keyspace = keyspace
        self._session.set_keyspace(keyspace)

    def close(self) -> None:
        """Closes the session and cluster connections and resets the singleton."""
        if hasattr(self, "_session") and self._session:
            try:
                self._session.shutdown()
            except Exception:
                pass
        if hasattr(self, "_cluster") and self._cluster:
            try:
                self._cluster.shutdown()
            except Exception:
                pass
        super().close()
