from pathlib import Path

import psycopg
from psycopg import errors as pg_errors
from psycopg import sql as psql

from pgmutate.swap import QuerySwapper


def test_swap_tracks_seen_and_applies_only_active_mutant(tmp_path: Path):
    orig = "SELECT id FROM items WHERE active = true"
    mutated = "SELECT id FROM items WHERE active = false"
    swapper = QuerySwapper()
    swapper.configure(tmp_path, [{"kind": "pysql", "original": orig, "text": mutated}])

    assert swapper.swap(123) == 123
    assert swapper.swap(orig) == orig
    assert orig in swapper.seen
    assert not swapper.applied

    swapper.activate({"original": orig, "text": mutated})
    assert swapper.swap(orig) == mutated
    assert swapper.applied

    swapper.activate({"original": "SELECT other FROM items WHERE x = 1", "text": "SELECT other FROM items WHERE x = 2"})
    assert swapper.swap(orig) == orig
    assert not swapper.applied

    swapper.reset()
    assert not swapper.seen
    assert not swapper.other


def test_refused_distinguishes_sqlstate_class_42_from_class_22_and_walks_chain():
    swapper = QuerySwapper()
    assert not swapper.refused(pg_errors.SyntaxError("bad syntax"))

    swapper.applied = True
    assert swapper.refused(pg_errors.SyntaxError("bad syntax"))
    assert swapper.refused(pg_errors.UndefinedTable("missing table"))
    assert not swapper.refused(pg_errors.InvalidTextRepresentation("bad data"))
    assert not swapper.refused(psycopg.Error("no sqlstate"))
    assert not swapper.refused(ValueError("plain error"))

    wrapped = RuntimeError("pipeline failed")
    wrapped.__cause__ = pg_errors.UndefinedFunction("missing function")
    assert swapper.refused(wrapped)

    contextual = RuntimeError("outer")
    contextual.__context__ = pg_errors.SyntaxError("bad syntax")
    assert swapper.refused(contextual)


def test_install_wraps_psycopg_sql_idempotently_and_uninstall_restores(tmp_path: Path):
    orig = "SELECT id FROM items WHERE active = true"
    mutated = "SELECT id FROM items WHERE active = false"
    swapper = QuerySwapper()
    try:
        swapper.install(tmp_path, [{"kind": "pysql", "original": orig, "text": mutated}])
        swapper.install(tmp_path, [{"kind": "pysql", "original": orig, "text": mutated}])
        swapper.activate({"original": orig, "text": mutated})
        assert psql.SQL(orig).as_string() == mutated
        assert swapper.applied
    finally:
        swapper.uninstall()

    assert psql.SQL(orig).as_string() == orig
