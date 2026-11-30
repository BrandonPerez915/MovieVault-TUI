"""
Dgraph connection module for MovieVault implementing the Singleton pattern.
Ensures a single shared instance of DgraphClient and DgraphClientStub via gRPC throughout the
application lifecycle, managing graph traversals, mutations, and query execution.
"""
import socket
from typing import Optional
from pydgraph import DgraphClient, DgraphClientStub

from config import DGRAPH_HOST, DGRAPH_PORT, DGRAPH_URL
from databases.connection import BaseConnection
from services.logger import log_info, log_warning


class DgraphConnection(BaseConnection):
    """
    Thread-safe Singleton class to manage the Dgraph connection.
    Reuses the DgraphClient and gRPC Stub connection pool.
    """

    def __init__(
        self,
        endpoint: str = DGRAPH_URL,
    ) -> None:
        if getattr(self, "_attempted", False):
            return

        lock = self._locks.get(self.__class__, self._creation_lock)
        with lock:
            if getattr(self, "_attempted", False):
                return
            self._stub: Optional[DgraphClientStub] = None
            self._client: Optional[DgraphClient] = None
            host, port = DGRAPH_HOST, DGRAPH_PORT
            try:
                super().__init__(endpoint)
                # Fast TCP reachability probe before creating lazy gRPC stub
                if ":" in self.endpoint:
                    raw_h, raw_p = self.endpoint.rsplit(":", 1)
                    host = raw_h or host
                    if raw_p.isdigit():
                        port = int(raw_p)
                with socket.create_connection((host, port), timeout=1.0):
                    pass
                self._stub = DgraphClientStub(self.endpoint)
                self._client = DgraphClient(self._stub)
                self._client.check_version()
                self._initialized = True
                self._attempted = True
                log_info(f"Dgraph Connected on {host}:{port}")
            except Exception as exc:
                if self._stub is not None:
                    try:
                        self._stub.close()
                    except Exception:
                        pass
                self._stub = None
                self._client = None
                self._initialized = False
                self._attempted = True
                log_warning(f"Dgraph Connection failed on {host}:{port}: {exc}")
                raise ConnectionError(f"Failed to connect to Dgraph at {host}:{port}. Please check that the Dgraph server is running and accessible.")


    @classmethod
    def instance(
        cls,
        endpoint: str = DGRAPH_URL,
    ) -> "DgraphConnection":
        """Returns the unique Singleton instance."""
        if cls not in cls._instances:
            cls(endpoint=endpoint)
        return cls._instances[cls]


    @property
    def client(self) -> DgraphClient:
        """Gets the active DgraphClient instance."""
        return self._client


    @property
    def stub(self) -> DgraphClientStub:
        """Gets the active gRPC DgraphClientStub instance."""
        return self._stub


    def close(self) -> None:
        """Closes gRPC channel and resets the singleton."""
        if hasattr(self, "_stub") and self._stub:
            try:
                self._stub.close()
            except Exception:
                pass
        super().close()
