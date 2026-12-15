"""Thread-safe PyMySQL connection pool with timeouts, health checks, and automatic reconnection."""

from __future__ import annotations

import logging
import queue
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, Iterator, Optional, Tuple
from urllib.parse import unquote_plus, urlparse

import pymysql
from pymysql.cursors import DictCursor

from config.settings import get_settings

logger = logging.getLogger("business_matrix.mysql_pool")

TRANSIENT_MYSQL_ERRNOS = {
    2003,  # Can't connect to MySQL server
    2006,  # MySQL server has gone away
    2013,  # Lost connection to MySQL server during query
    2014,  # Commands out of sync
    2055,  # Lost connection to MySQL server
    1205,  # Lock wait timeout exceeded
}


@dataclass(frozen=True)
class MySQLConnectionConfig:
    """Resolved MySQL connection parameters."""

    host: str
    port: int
    user: str
    password: str
    database: Optional[str]
    pool_size: int = 10
    max_overflow: int = 20
    connect_timeout: float = 5.0
    read_timeout: float = 15.0
    write_timeout: float = 15.0
    max_age_seconds: float = 1800.0

    @property
    def pool_key(self) -> Tuple[str, int, str, Optional[str]]:
        return (self.host, self.port, self.user, self.database)


def resolve_mysql_config(database_uri: Optional[str] = None, include_db: bool = True) -> MySQLConnectionConfig:
    """Build MySQLConnectionConfig from explicit URI or cached Settings."""
    settings = get_settings()
    if database_uri and database_uri.startswith("mysql"):
        parsed = urlparse(database_uri)
        db_name = parsed.path.lstrip("/") if (include_db and parsed.path) else None
        return MySQLConnectionConfig(
            host=parsed.hostname or settings.mysql_host,
            port=int(parsed.port or settings.mysql_port),
            user=unquote_plus(parsed.username) if parsed.username else settings.mysql_user,
            password=unquote_plus(parsed.password) if parsed.password is not None else settings.mysql_password,
            database=db_name or (settings.mysql_database if include_db else None),
            pool_size=max(2, settings.mysql_pool_size),
            max_overflow=max(0, settings.mysql_max_overflow),
        )
    return MySQLConnectionConfig(
        host=settings.mysql_host,
        port=settings.mysql_port,
        user=settings.mysql_user,
        password=settings.mysql_password,
        database=settings.mysql_database if include_db else None,
        pool_size=max(2, settings.mysql_pool_size),
        max_overflow=max(0, settings.mysql_max_overflow),
    )


class _PooledConn:
    """Wrapper tracking creation and last-used timestamps for pooled PyMySQL connections."""

    __slots__ = ("conn", "created_at", "last_used_at")

    def __init__(self, conn: pymysql.connections.Connection) -> None:
        now = time.monotonic()
        self.conn = conn
        self.created_at = now
        self.last_used_at = now


class MySQLConnectionPool:
    """Bounded, thread-safe PyMySQL connection pool with auto-reconnect and timeouts."""

    def __init__(self, config: MySQLConnectionConfig) -> None:
        self.config = config
        self._max_total = max(2, config.pool_size + config.max_overflow)
        self._pool: queue.LifoQueue[_PooledConn] = queue.LifoQueue(maxsize=max(2, config.pool_size))
        self._semaphore = threading.BoundedSemaphore(self._max_total)
        self._stats_lock = threading.Lock()
        self._active_count = 0
        self._total_created = 0
        self._total_reconnected = 0

    def _create_raw_connection(self) -> _PooledConn:
        conn = pymysql.connect(
            host=self.config.host,
            port=self.config.port,
            user=self.config.user,
            password=self.config.password,
            database=self.config.database,
            charset="utf8mb4",
            cursorclass=DictCursor,
            autocommit=False,
            connect_timeout=self.config.connect_timeout,
            read_timeout=self.config.read_timeout,
            write_timeout=self.config.write_timeout,
        )
        with self._stats_lock:
            self._total_created += 1
        return _PooledConn(conn)

    @staticmethod
    def _close_quietly(entry: Optional[_PooledConn]) -> None:
        if entry is None:
            return
        try:
            entry.conn.close()
        except Exception:
            pass

    def _checkout(self, acquire_timeout: float = 5.0) -> _PooledConn:
        if not self._semaphore.acquire(timeout=acquire_timeout):
            raise TimeoutError(
                f"Timed out waiting for MySQL connection from pool (max={self._max_total})."
            )
        try:
            with self._stats_lock:
                self._active_count += 1

            while True:
                try:
                    entry = self._pool.get_nowait()
                except queue.Empty:
                    return self._create_raw_connection()

                now = time.monotonic()
                if (now - entry.created_at) > self.config.max_age_seconds:
                    self._close_quietly(entry)
                    continue

                if not getattr(entry.conn, "open", False):
                    self._close_quietly(entry)
                    continue

                # Ping if idle > 10s so stale server-closed sockets reconnect seamlessly
                if (now - entry.last_used_at) > 10.0:
                    try:
                        entry.conn.ping(reconnect=True)
                        with self._stats_lock:
                            self._total_reconnected += 1
                    except Exception:
                        self._close_quietly(entry)
                        continue

                entry.last_used_at = now
                return entry
        except Exception:
            with self._stats_lock:
                self._active_count = max(0, self._active_count - 1)
            self._semaphore.release()
            raise

    def _checkin(self, entry: Optional[_PooledConn], healthy: bool) -> None:
        try:
            if entry is not None:
                if healthy and getattr(entry.conn, "open", False):
                    try:
                        entry.conn.rollback()
                        entry.last_used_at = time.monotonic()
                        self._pool.put_nowait(entry)
                        return
                    except Exception:
                        pass
                self._close_quietly(entry)
        finally:
            with self._stats_lock:
                self._active_count = max(0, self._active_count - 1)
            self._semaphore.release()

    @contextmanager
    def connection(self) -> Iterator[pymysql.connections.Connection]:
        """Borrow a healthy pooled PyMySQL connection (auto-reconnecting on stale sockets)."""
        entry = self._checkout()
        healthy = True
        try:
            yield entry.conn
        except pymysql.MySQLError as exc:
            errno = exc.args[0] if exc.args else None
            if errno in TRANSIENT_MYSQL_ERRNOS or not getattr(entry.conn, "open", False):
                healthy = False
            raise
        except Exception:
            healthy = getattr(entry.conn, "open", False)
            raise
        finally:
            self._checkin(entry, healthy=healthy)

    @contextmanager
    def transaction(self) -> Iterator[Tuple[Any, str]]:
        """Yield (DictCursor, '%s') inside a committed/rolled-back pooled transaction."""
        with self.connection() as conn:
            try:
                with conn.cursor() as cur:
                    yield cur, "%s"
                conn.commit()
            except pymysql.MySQLError as exc:
                errno = exc.args[0] if exc.args else None
                try:
                    if getattr(conn, "open", False):
                        conn.rollback()
                except Exception:
                    pass
                if errno in TRANSIENT_MYSQL_ERRNOS:
                    logger.warning("Transient MySQL error (%s); connection discarded for auto-reconnect.", exc)
                raise
            except Exception:
                try:
                    if getattr(conn, "open", False):
                        conn.rollback()
                except Exception:
                    pass
                raise

    def execute_with_reconnect(self, fn: Any) -> Any:
        """Execute a callable(cur, ph) with automatic one-shot reconnect retry on transient MySQL drop."""
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            try:
                with self.transaction() as (cur, ph):
                    return fn(cur, ph)
            except pymysql.MySQLError as exc:
                errno = exc.args[0] if exc.args else None
                last_exc = exc
                if attempt == 0 and errno in TRANSIENT_MYSQL_ERRNOS:
                    logger.info("Retrying MySQL operation after transient disconnect (%s)...", exc)
                    continue
                raise
        if last_exc is not None:
            raise last_exc

    def stats(self) -> Dict[str, Any]:
        with self._stats_lock:
            return {
                "host": self.config.host,
                "port": self.config.port,
                "database": self.config.database,
                "pool_size": self.config.pool_size,
                "max_overflow": self.config.max_overflow,
                "idle": self._pool.qsize(),
                "active": self._active_count,
                "total_created": self._total_created,
                "total_reconnected": self._total_reconnected,
            }

    def close_all(self) -> None:
        while True:
            try:
                entry = self._pool.get_nowait()
                self._close_quietly(entry)
            except queue.Empty:
                break


_POOL_REGISTRY_LOCK = threading.Lock()
_POOL_REGISTRY: Dict[Tuple[str, int, str, Optional[str]], MySQLConnectionPool] = {}


def get_mysql_pool(database_uri: Optional[str] = None, include_db: bool = True) -> MySQLConnectionPool:
    """Return a shared thread-safe MySQLConnectionPool for the target database."""
    cfg = resolve_mysql_config(database_uri=database_uri, include_db=include_db)
    with _POOL_REGISTRY_LOCK:
        pool = _POOL_REGISTRY.get(cfg.pool_key)
        if pool is None:
            pool = MySQLConnectionPool(cfg)
            _POOL_REGISTRY[cfg.pool_key] = pool
        return pool


def reset_mysql_pools() -> None:
    """Close and clear all cached connection pools."""
    with _POOL_REGISTRY_LOCK:
        for pool in _POOL_REGISTRY.values():
            pool.close_all()
        _POOL_REGISTRY.clear()
