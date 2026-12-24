"""Embedded vector and hybrid search with the LanceDB API: `import arterydb as lancedb`."""

from .db import DBConnection, connect
from .query import QueryBuilder
from .table import DeleteResult, Table

__version__ = "0.0.1"

__all__ = ["DBConnection", "DeleteResult", "QueryBuilder", "Table", "connect"]
