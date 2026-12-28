"""Named locks, so that two workers never register the same invoice at once."""

from collections import defaultdict
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from threading import Lock
from typing import Protocol

import psycopg


class NamedLock(Protocol):
    def __call__(self, name: str) -> AbstractContextManager[None]: ...


class LocalLock:
    """Enough for one process."""

    def __init__(self) -> None:
        self._locks: defaultdict[str, Lock] = defaultdict(Lock)

    @contextmanager
    def __call__(self, name: str) -> Iterator[None]:
        with self._locks[name]:
            yield


class PostgresLock:
    """Held across processes and machines, and released if the holder dies."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    @contextmanager
    def __call__(self, name: str) -> Iterator[None]:
        with psycopg.connect(self.database_url, autocommit=True) as connection:
            connection.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (name,))
            yield  # closing the connection releases the lock
