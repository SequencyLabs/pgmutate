import functools
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import psycopg
import pytest
from psycopg import sql as psql

from pgmutate.pysql import QUERY
from pgmutate.records import Kind

_CURSOR_METHODS = {"execute": "query", "executemany": "query", "copy": "statement"}


class QuerySwapper:
    def __init__(self) -> None:
        self.originals: set[str] = set()
        self.source: str = ""
        self.seen: set[str] = set()
        self.other: set[str] = set()
        self.active: Mapping[str, str] | None = None
        self.applied: bool = False
        self._patches: pytest.MonkeyPatch | None = None

    def configure(self, source: Path, listed: Sequence[Mapping[str, object]]) -> None:
        self.source = str(source)
        self.originals = {str(m["original"]) for m in listed if m.get("kind") == Kind.PYSQL}

    def reset(self) -> None:
        self.seen.clear()
        self.other.clear()

    def activate(self, mutant: Mapping[str, str] | None) -> None:
        self.active = mutant
        self.applied = False

    def refused(self, error: BaseException | None) -> bool:
        return self.applied and _refusal(error)

    def from_source(self) -> bool:
        frame = sys._getframe(1)
        while frame and (
            frame.f_code.co_filename == __file__ or "/psycopg/" in frame.f_code.co_filename.replace("\\", "/")
        ):
            frame = frame.f_back
        return bool(self.source) and frame is not None and frame.f_code.co_filename.startswith(self.source)

    def swap(self, query: object) -> object:
        if not isinstance(query, str):
            return query
        if query in self.originals:
            self.seen.add(query)
            replacement = _replacement(query, self.active)
            if replacement is None:
                return query
            self.applied = True
            return replacement
        if QUERY.search(query) and self.from_source():
            self.other.add(_label(query))
        return query

    def install(self, source: Path, listed: Sequence[Mapping[str, object]]) -> None:
        self.configure(source, listed)
        if self._patches is not None:
            return
        self._patches = pytest.MonkeyPatch()
        swap = self.swap

        def wrap(inner: Callable[..., object], keyword: str) -> Callable[..., object]:
            @functools.wraps(inner)
            def call(self: object, *args: object, **kwargs: object) -> object:
                if args:
                    args = (swap(args[0]), *args[1:])
                elif keyword in kwargs:
                    kwargs[keyword] = swap(kwargs[keyword])
                return inner(self, *args, **kwargs)

            return call

        for name, keyword in _CURSOR_METHODS.items():
            self._patches.setattr(psycopg.Cursor, name, wrap(getattr(psycopg.Cursor, name), keyword))
        self._patches.setattr(psql.SQL, "__init__", wrap(vars(psql.SQL)["__init__"], "obj"))

    def uninstall(self) -> None:
        if self._patches is not None:
            self._patches.undo()
            self._patches = None


def _replacement(query: str, active: Mapping[str, str] | None) -> str | None:
    return active["text"] if active and active["original"] == query else None


def _label(query: str) -> str:
    return " ".join(query.split())[:80]


def _refusal(error: BaseException | None) -> bool:
    visited: set[int] = set()
    current = error
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        if isinstance(current, psycopg.Error) and (current.sqlstate or "")[:2] == "42":
            return True
        current = current.__cause__ or current.__context__
    return False
