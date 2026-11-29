"""
Modular query services package (`services/query/`).

- `QueryCatalogService`: Official requirements metadata, column labels, and cell formatting.
- `QueryExecutorService`: Live multi-database requirement & ad-hoc query execution.
- `QueryExplainService`: Execution plan analysis (`explain_query`) and exact container queries.
"""

from services.query.QueryCatalogService import (
    COLUMN_LABELS,
    MODULES,
    QUERIES,
    QueryCatalogService,
    QueryParam,
    QueryResult,
    QuerySpec,
    format_cell_value,
    get_column_label,
    get_modules,
    get_queries_by_database,
    get_queries_by_module,
    get_query_by_id,
)
from services.query.QueryExecutorService import (
    QueryExecutorService,
    UnifiedDatabaseConnection,
    execute_query,
    execute_raw_query,
)
from services.query.QueryExplainService import (
    QueryExplainService,
    build_exact_query_snippets,
    explain_query,
    explain_raw_query,
)

__all__ = [
    "COLUMN_LABELS",
    "MODULES",
    "QUERIES",
    "QueryCatalogService",
    "QueryExecutorService",
    "QueryExplainService",
    "QueryParam",
    "QueryResult",
    "QuerySpec",
    "UnifiedDatabaseConnection",
    "build_exact_query_snippets",
    "execute_query",
    "execute_raw_query",
    "explain_query",
    "explain_raw_query",
    "format_cell_value",
    "get_column_label",
    "get_modules",
    "get_queries_by_database",
    "get_queries_by_module",
    "get_query_by_id",
]
