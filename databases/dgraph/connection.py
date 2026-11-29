"""
Dgraph connection module for MovieVault implementing the Singleton pattern.
Ensures a single shared instance of DgraphClient and DgraphClientStub via gRPC throughout the
application lifecycle, managing graph traversals, mutations, and query execution.
"""
import socket
from pydgraph import DgraphClient, DgraphClientStub

from config import DGRAPH_HOST, DGRAPH_PORT, DGRAPH_URL
from databases.connection import BaseConnection


class DgraphConnection(BaseConnection):
    """
    Thread-safe Singleton class to manage the Dgraph connection.
    Reuses the DgraphClient and gRPC Stub connection pool.
    """

    def __init__(
        self,
        endpoint: str = DGRAPH_URL,
    ) -> None:
        if getattr(self, "_initialized", False):
            return

        lock = self._locks.get(self.__class__, self._creation_lock)
        with lock:
            if getattr(self, "_initialized", False):
                return
            try:
                super().__init__(endpoint)
                # Fast TCP reachability probe before creating lazy gRPC stub
                host, port = DGRAPH_HOST, DGRAPH_PORT
                if ":" in self.endpoint:
                    raw_h, raw_p = self.endpoint.rsplit(":", 1)
                    host = raw_h or host
                    if raw_p.isdigit():
                        port = int(raw_p)
                with socket.create_connection((host, port), timeout=1.5):
                    pass
                self._stub: DgraphClientStub = DgraphClientStub(self.endpoint)
                self._client: DgraphClient = DgraphClient(self._stub)
                self._client.check_version()
                self._initialized = True
            except Exception:
                if hasattr(self, "_stub") and self._stub:
                    try:
                        self._stub.close()
                    except Exception:
                        pass
                self._instances.pop(self.__class__, None)
                self._initialized = False
                raise ConnectionError(f"Failed to connect to Dgraph at {self.endpoint}. Please check that the Dgraph server is running and accessible.")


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
