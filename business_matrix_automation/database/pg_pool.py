"""Thread-safe PostgreSQL (psycopg2) connection pool with PyMySQL-compatible cursor wrapper."""

from __future__ import annotations

import logging
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, Iterator, Optional, Sequence, Tuple
from urllib.parse import unquote_plus, urlparse

import psycopg2
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool

from config.settings import get_settings

logger = logging.getLogger("business_matrix.pg_pool")

_RE_INSERT = re.compile(r"^\s*INSERT\b", re.I)
_RE_INSERT_IGNORE = re.compile(r"^\s*INSERT\s+IGNORE\s+INTO\b", re.I)
_RE_SQL_SINGLE_QUOTED = re.compile(r"'(?:[^']|'')*'")
_RE_SINGLE_PERCENT = re.compile(r"(?<!%)%(?!%)")


def _escape_pg_percent_literals(sql: str) -> str:
    """Escape literal '%' inside SQL single-quoted strings for psycopg2 parameterized queries."""
    if "%" not in sql or "'" not in sql:
        return sql
    return _RE_SQL_SINGLE_QUOTED.sub(lambda m: _RE_SINGLE_PERCENT.sub("%%", m.group(0)), sql)


@dataclass(frozen=True)
class PostgresConnectionConfig:
    """Resolved PostgreSQL connection parameters."""

    host: str
    port: int
    user: str
    password: str
    database: str
    pool_size: int = 10
    max_overflow: int = 20
    connect_timeout: int = 5

    @property
    def pool_key(self) -> Tuple[str, int, str, str]:
        return (self.host, self.port, self.user, self.database)


def resolve_pg_config(database_uri: Optional[str] = None, include_db: bool = True) -> PostgresConnectionConfig:
    """Build PostgresConnectionConfig from explicit URI or cached Settings."""
    settings = get_settings()
    uri = database_uri or settings.sqlalchemy_database_uri
    if uri.startswith("postgres"):
        parsed = urlparse(uri)
        db_name = parsed.path.lstrip("/") if (include_db and parsed.path) else "postgres"
        return PostgresConnectionConfig(
            host=parsed.hostname or settings.pg_host,
            port=int(parsed.port or settings.pg_port),
            user=unquote_plus(parsed.username) if parsed.username else settings.pg_user,
            password=unquote_plus(parsed.password) if parsed.password is not None else settings.pg_password,
            database=db_name or (settings.pg_database if include_db else "postgres"),
            pool_size=max(2, settings.pg_pool_size),
            max_overflow=max(0, settings.pg_max_overflow),
        )
    return PostgresConnectionConfig(
        host=settings.pg_host,
        port=settings.pg_port,
        user=settings.pg_user,
        password=settings.pg_password,
        database=settings.pg_database if include_db else "postgres",
        pool_size=max(2, settings.pg_pool_size),
        max_overflow=max(0, settings.pg_max_overflow),
    )


def _translate_sql_for_pg(sql: str) -> str:
    """Translate minor MySQL-isms to PostgreSQL when executing parameterized DBAPI SQL."""
    out = sql
    if "`" in out:
        out = out.replace("`", '"')
    if "IFNULL(" in out or "ifnull(" in out:
        out = re.sub(r"\bIFNULL\s*\(", "COALESCE(", out, flags=re.I)
    if _RE_INSERT_IGNORE.match(out):
        out = _RE_INSERT_IGNORE.sub("INSERT INTO", out, count=1)
        if "ON CONFLICT" not in out.upper():
            out = out.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    return out


class _PgCompatCursor:
    """Thin psycopg2 RealDictCursor wrapper supporting .lastrowid via LASTVAL()."""

    def __init__(self, raw_cur: Any) -> None:
        self._cur = raw_cur
        self._was_insert = False
        self._has_returning = False
        self._cached_lastrowid: Optional[int] = None

    def execute(self, sql: str, params: Any = None) -> Any:
        pg_sql = _translate_sql_for_pg(sql)
        self._was_insert = bool(_RE_INSERT.match(pg_sql))
        self._has_returning = "RETURNING" in pg_sql.upper()
        self._cached_lastrowid = None
        if params is None:
            return self._cur.execute(pg_sql)
        return self._cur.execute(_escape_pg_percent_literals(pg_sql), params)

    def executemany(self, sql: str, seq_of_params: Sequence[Any]) -> Any:
        pg_sql = _escape_pg_percent_literals(_translate_sql_for_pg(sql))
        self._was_insert = False
        self._cached_lastrowid = None
        return self._cur.executemany(pg_sql, seq_of_params)

    @property
    def lastrowid(self) -> int:
        if self._cached_lastrowid is not None:
            return self._cached_lastrowid
        if self._was_insert and (self._cur.rowcount or 0) > 0:
            if self._has_returning:
                row = self._cur.fetchone()
                if row:
                    val = row["id"] if isinstance(row, dict) else row[0]
                    self._cached_lastrowid = int(val)
                    return self._cached_lastrowid
            try:
                self._cur.execute("SELECT LASTVAL() AS id")
                row = self._cur.fetchone()
                if row:
                    val = row["id"] if isinstance(row, dict) else row[0]
                    self._cached_lastrowid = int(val)
                    return self._cached_lastrowid
            except psycopg2.Error:
                return 0
        return 0

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    @property
    def description(self) -> Any:
        return self._cur.description

    def fetchone(self) -> Optional[Dict[str, Any]]:
        row = self._cur.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self) -> list[Dict[str, Any]]:
        return [dict(r) for r in self._cur.fetchall()]

    def fetchmany(self, size: Optional[int] = None) -> list[Dict[str, Any]]:
        rows = self._cur.fetchmany(size) if size is not None else self._cur.fetchmany()
        return [dict(r) for r in rows]

    def close(self) -> None:
        self._cur.close()

    def __enter__(self) -> "_PgCompatCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def __iter__(self):
        for row in self._cur:
            yield dict(row)


class _PgCompatConnection:
    """Thin psycopg2 connection wrapper returning _PgCompatCursor from .cursor()."""

    def __init__(self, raw_conn: Any) -> None:
        self._conn = raw_conn

    def cursor(self, cursor_factory: Any = None) -> _PgCompatCursor:
        return _PgCompatCursor(self._conn.cursor(cursor_factory=cursor_factory or RealDictCursor))

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()

    @property
    def closed(self) -> int:
        return self._conn.closed


class PostgresConnectionPool:
    """Bounded, thread-safe PostgreSQL connection pool with health checks."""

    def __init__(self, config: PostgresConnectionConfig) -> None:
        self.config = config
        max_conn = max(2, config.pool_size + config.max_overflow)
        self._pool = ThreadedConnectionPool(
            minconn=1,
            maxconn=max_conn,
            host=config.host,
            port=config.port,
            user=config.user,
            password=config.password,
            dbname=config.database,
            connect_timeout=config.connect_timeout,
        )

    @contextmanager
    def connection(self) -> Iterator[_PgCompatConnection]:
        raw_conn = self._pool.getconn()
        try:
            if raw_conn.closed:
                self._pool.putconn(raw_conn, close=True)
                raw_conn = self._pool.getconn()
            # Ensure clean transaction state
            if raw_conn.status != psycopg2.extensions.STATUS_READY:
                raw_conn.rollback()
            yield _PgCompatConnection(raw_conn)
        except Exception:
            try:
                if not raw_conn.closed:
                    raw_conn.rollback()
            except Exception:
                pass
            raise
        finally:
            try:
                if not raw_conn.closed:
                    if raw_conn.status != psycopg2.extensions.STATUS_READY:
                        raw_conn.rollback()
                    self._pool.putconn(raw_conn)
                else:
                    self._pool.putconn(raw_conn, close=True)
            except Exception:
                pass

    @contextmanager
    def transaction(self) -> Iterator[Tuple[_PgCompatCursor, str]]:
        """Yield (cursor, '%s') inside an atomic PostgreSQL transaction."""
        with self.connection() as conn:
            try:
                cur = conn.cursor()
                yield cur, "%s"
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def close_all(self) -> None:
        self._pool.closeall()


_PG_POOLS: Dict[Tuple[str, int, str, str], PostgresConnectionPool] = {}
_PG_POOLS_LOCK = threading.Lock()


def get_pg_pool(database_uri: Optional[str] = None, include_db: bool = True) -> PostgresConnectionPool:
    """Return a shared PostgresConnectionPool keyed by target host/port/user/database."""
    cfg = resolve_pg_config(database_uri=database_uri, include_db=include_db)
    with _PG_POOLS_LOCK:
        pool = _PG_POOLS.get(cfg.pool_key)
        if pool is None:
            pool = PostgresConnectionPool(cfg)
            _PG_POOLS[cfg.pool_key] = pool
        return pool
