"""
Services package for MovieVault (`services/`).

Organized into:
- `services.user`: ActionService, AuthService, ProfileService, SettingsService
- `services.movies`: CatalogService, PosterService, TMDBService
- `services.query`: QueryCatalogService, QueryExecutorService, QueryExplainService
"""

from typing import Any

__all__ = [
    "ActionService",
    "AuthService",
    "UserSession",
    "CatalogService",
    "PosterService",
    "ProfileService",
    "QueryCatalogService",
    "QueryExecutorService",
    "QueryExplainService",
    "SettingsService",
    "TMDBService",
]


def __getattr__(name: str) -> Any:
    if name == "ActionService":
        from services.user.ActionService import ActionService
        return ActionService
    if name in ("AuthService", "UserSession"):
        from services.user import AuthService as _auth
        return getattr(_auth, name)
    if name == "CatalogService":
        from services.movies.CatalogService import CatalogService
        return CatalogService
    if name == "PosterService":
        from services.movies.PosterService import PosterService
        return PosterService
    if name == "ProfileService":
        from services.user.ProfileService import ProfileService
        return ProfileService
    if name == "SettingsService":
        from services.user.SettingsService import SettingsService
        return SettingsService
    if name == "TMDBService":
        from services.movies.TMDBService import TMDBService
        return TMDBService
    if name == "QueryCatalogService":
        from services.query.QueryCatalogService import QueryCatalogService
        return QueryCatalogService
    if name == "QueryExecutorService":
        from services.query.QueryExecutorService import QueryExecutorService
        return QueryExecutorService
    if name == "QueryExplainService":
        from services.query.QueryExplainService import QueryExplainService
        return QueryExplainService
    raise AttributeError(f"module 'services' has no attribute {name!r}")
