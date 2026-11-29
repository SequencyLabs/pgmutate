"""Swaps SQL literals held in Python strings (`pysql.py`) for their active mutant where the code hands a query to
psycopg. `install` wraps psycopg's `execute`, `executemany`, `copy`, and `sql.SQL` once per process.

A mutant PostgreSQL refuses for syntax, a name, or a type (SQLSTATE class 42) counts as invalid, not killed, for every
test, since no data changes that. `refused` reads the SQLSTATE from the exception chain that failed the test, so it
also catches refusals raised later during pipeline sync or result fetching. A data error (class 22) depends on the
test's data and counts as a kill.
"""

import functools
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import psycopg
from psycopg import sql as psql

from pgmutate.pysql import QUERY

_CURSOR_METHODS = ("execute", "executemany", "copy")


class QuerySwapper:
    """Tracks observed SQL literals and substitutes the active `pysql` mutant on psycopg calls."""

    def __init__(self) -> None:
        self.originals: set[str] = set()
        self.source: str = ""
        self.seen: set[str] = set()
        self.other: set[str] = set()
        self.active: Mapping[str, str] | None = None
        self.applied: bool = False
        self._installed: bool = False
        self._original_cursor_methods: dict[str, Callable[..., object]] = {}
        self._original_sql_init: Callable[..., None] | None = None

    def configure(self, source: Path, listed: Sequence[Mapping[str, object]]) -> None:
        self.source = str(source)
        self.originals.clear()
        self.originals.update(str(m["original"]) for m in listed if m.get("kind") == "pysql")

    def reset(self) -> None:
        self.seen.clear()
        self.other.clear()

    def activate(self, mutant: Mapping[str, str] | None) -> None:
        self.active = mutant
        self.applied = False

    def refused(self, error: BaseException | None) -> bool:
        """Return True when the active mutant was sent and PostgreSQL refused it with SQLSTATE class 42."""
        if not self.applied:
            return False
        visited: set[int] = set()
        current = error
        while current is not None and id(current) not in visited:
            visited.add(id(current))
            if isinstance(current, psycopg.Error) and (current.sqlstate or "")[:2] == "42":
                return True
            current = current.__cause__ or current.__context__
        return False

    def from_source(self) -> bool:
        """Return True when the caller that invoked psycopg belongs to the mutated source tree."""
        if not self.source:
            return False
        try:
            frame = sys._getframe(2)
        except ValueError:
            return False
        while frame and "/psycopg/" in frame.f_code.co_filename.replace("\\", "/"):
            frame = frame.f_back
        return frame is not None and frame.f_code.co_filename.startswith(self.source)

    def swap(self, query: object) -> object:
        if not isinstance(query, str):
            return query
        if query in self.originals:
            self.seen.add(query)
            if self.active and self.active["original"] == query:
                self.applied = True
                return self.active["text"]
            return query
        if QUERY.search(query) and self.from_source():
            self.other.add(" ".join(query.split())[:80])
        return query

    def install(self, source: Path, listed: Sequence[Mapping[str, object]]) -> None:
        """Wrap psycopg cursor methods and `sql.SQL.__init__` idempotently."""
        self.configure(source, listed)
        if self._installed:
            return
        swapper = self

        def wrap(inner: Callable[..., object]) -> Callable[..., object]:
            @functools.wraps(inner)
            def call(self: object, query: object, *args: object, **kwargs: object) -> object:
                return inner(self, swapper.swap(query), *args, **kwargs)

            return call

        for name in _CURSOR_METHODS:
            original = getattr(psycopg.Cursor, name)
            self._original_cursor_methods[name] = original
            setattr(psycopg.Cursor, name, wrap(original))

        build: Callable[..., None] = vars(psql.SQL)["__init__"]
        self._original_sql_init = build

        @functools.wraps(build)
        def make(self: psql.SQL, obj: object) -> None:
            build(self, swapper.swap(obj))

        setattr(psql.SQL, "__init__", make)
        self._installed = True

    def uninstall(self) -> None:
        """Restore original psycopg methods if installed."""
        if not self._installed:
            return
        for name, original in self._original_cursor_methods.items():
            setattr(psycopg.Cursor, name, original)
        self._original_cursor_methods.clear()
        if self._original_sql_init is not None:
            setattr(psql.SQL, "__init__", self._original_sql_init)
            self._original_sql_init = None
        self._installed = False
