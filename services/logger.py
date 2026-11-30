"""
Centralized file logger for MovieVault (`services/logger.py`).

Writes high-signal operational events (database connections, TMDB API requests,
database queries, and auth lifecycle events) to daily log files under
`data/logs/movievault_YYYY-MM-DD.log`.
"""

from datetime import datetime
import logging
from pathlib import Path
from threading import Lock
from typing import Optional

from config import ROOT_DIR

LOGS_DIR: Path = ROOT_DIR / "data" / "logs"


class AppLogger:
    """Thread-safe singleton file logger storing daily logs in `data/logs/`."""

    _instance: Optional["AppLogger"] = None
    _lock: Lock = Lock()

    def __new__(cls) -> "AppLogger":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    inst = super().__new__(cls)
                    inst._logger = logging.getLogger("movievault")
                    inst._logger.setLevel(logging.INFO)
                    inst._logger.propagate = False
                    inst._current_date: str = "" # type: ignore
                    inst._ensure_handler()
                    cls._instance = inst
        return cls._instance

    def _ensure_handler(self) -> None:
        today = datetime.now().strftime("%Y-%m-%d")
        if self._current_date == today and self._logger.handlers:
            return
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            log_path = LOGS_DIR / f"movievault_{today}.log"
            for h in list(self._logger.handlers):
                self._logger.removeHandler(h)
                try:
                    h.close()
                except Exception:
                    pass
            handler = logging.FileHandler(log_path, encoding="utf-8")
            handler.setFormatter(
                logging.Formatter(
                    fmt="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S",
                )
            )
            self._logger.addHandler(handler)
            self._current_date = today
        except Exception:
            # Never crash the TUI if filesystem logging is unavailable
            pass

    def info(self, message: str) -> None:
        with self._lock:
            self._ensure_handler()
            self._logger.info(message)

    def warning(self, message: str) -> None:
        with self._lock:
            self._ensure_handler()
            self._logger.warning(message)

    def error(self, message: str) -> None:
        with self._lock:
            self._ensure_handler()
            self._logger.error(message)


def get_logger() -> AppLogger:
    """Returns the centralized MovieVault AppLogger singleton."""
    return AppLogger()


def log_info(message: str) -> None:
    AppLogger().info(message)


def log_warning(message: str) -> None:
    AppLogger().warning(message)


def log_error(message: str) -> None:
    AppLogger().error(message)
