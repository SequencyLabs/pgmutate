"""A pytest plugin that runs each test once clean, recording which Python functions, `pysql` literals, and PostgreSQL
tables it reaches, then re-runs it under each reached mutant and appends one JSONL line per run to
`OUT/results-<shard>.jsonl`.

One pytest session executes every run so PostgreSQL starts and migrations apply once. Each shard owns mutants by
SHA-256 hash and skips runs already present in its log, so restarted shards resume cleanly.
"""

import hashlib
import importlib
import json
import os
import signal
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from types import FrameType
from typing import NoReturn, TextIO

import psycopg
import pytest
from _pytest.fixtures import FixtureDef, SubRequest
from _pytest.reports import TestReport
from _pytest.runner import runtestprotocol
from mutmut.mutation import trampoline
from psycopg.conninfo import make_conninfo

from pgmutate.config import Config, is_kept, load_config, matches_prefix, parse_prefixes
from pgmutate.report import KILLED, rows
from pgmutate.swap import QuerySwapper

try:
    from hypothesis import settings as _hypothesis_settings
except ImportError:
    _hypothesis_settings = None

if _hypothesis_settings is not None:
    _hypothesis_settings.register_profile("mutate", max_examples=25, deadline=None, database=None, derandomize=True)

CHECK_EVERY = 20
_REAL_EXIT = os._exit


class Timeout(Exception):
    pass


class MutantExit(BaseException):
    """Raised in place of `os._exit` under a mutant so a test that triggers an immediate exit fails instead of
    killing the shard process."""


def _refuse_exit(status: int) -> NoReturn:
    raise MutantExit(status)


@dataclass
class _Session:
    out: Path
    shard: int
    shards: int
    only: tuple[str, ...]
    config: Config
    log: TextIO
    swapper: QuerySwapper = field(default_factory=QuerySwapper)
    mutants: list[dict[str, str]] = field(default_factory=list)
    hits: set[str] = field(default_factory=set)
    tables: set[str] = field(default_factory=set)
    server: dict[str, str] = field(default_factory=dict)
    done: set[tuple[str, str]] = field(default_factory=set)
    broken_tests: set[str] = field(default_factory=set)
    kept_killed: set[str] = field(default_factory=set)
    refused: set[str] = field(default_factory=set)
    refusal: bool = False
    timed_out: bool = False
    original_write_text: Callable[..., int] | None = None
    original_record_hit: Callable[..., None] | None = None

    def note(self, row: dict[str, object]) -> None:
        test, mutant, result = str(row["test"]), str(row["mutant"]), str(row["result"])
        self.done.add((test, mutant))
        if result == "broke the process" and not mutant:
            self.broken_tests.add(test)
        if is_kept(test, self.config.keep_prefixes) and result in KILLED:
            self.kept_killed.add(mutant)
        if result == "invalid":
            self.refused.add(mutant)

    def write(self, row: dict[str, object]) -> None:
        if row["result"] != "started":
            self.note(row)
        self.log.write(json.dumps(row) + "\n")
        self.log.flush()

    def reaches(self, mutant: dict[str, str]) -> bool:
        kind = mutant["kind"]
        if kind == "python":
            return mutant["function"] in self.hits
        if kind == "pysql":
            return mutant["original"] in self.swapper.seen
        return bool(self.tables)

    def owned(self, test: str, mutant: dict[str, str]) -> bool:
        mutant_id = mutant["id"]
        bucket = int(hashlib.sha256(mutant_id.encode()).hexdigest(), 16) % self.shards
        return (
            matches_prefix(mutant_id, self.only)
            and bucket == self.shard
            and (test, mutant_id) not in self.done
            and mutant_id not in self.kept_killed
            and mutant_id not in self.refused
        )


_SESSION: _Session | None = None


def _session() -> _Session:
    if _SESSION is None:
        raise RuntimeError("pgmutate plugin is not configured")
    return _SESSION


def _mutated_modules(py_dir: Path) -> list[str]:
    if not py_dir.is_dir():
        return []
    names: list[str] = []
    for entry in sorted(py_dir.iterdir()):
        if entry.is_dir() and (entry / "__init__.py").is_file():
            names.append(entry.name)
        elif entry.is_file() and entry.suffix == ".py" and entry.stem != "__init__":
            names.append(entry.stem)
    return names


def _record(name: str, caller: str | None = None) -> None:
    if _SESSION is not None:
        _SESSION.hits.add(name)


def pytest_configure(config: pytest.Config) -> None:
    global _SESSION
    out = Path(os.environ.get("PGMUTATE_OUT", ".")).resolve()
    shard, shards = (int(part) for part in os.environ.get("PGMUTATE_SHARD", "0/1").split("/"))
    if shards < 1 or not (0 <= shard < shards):
        raise pytest.UsageError(f"invalid PGMUTATE_SHARD={shard}/{shards}")
    only = parse_prefixes(os.environ.get("PGMUTATE_ONLY", ""))
    cfg_env = os.environ.get("PGMUTATE_CONFIG")
    keep_env = os.environ.get("PGMUTATE_KEEP")
    cfg = load_config(Path(cfg_env) if cfg_env else None, keep_override=Path(keep_env) if keep_env else None)

    py_dir = out / "py"
    for name in _mutated_modules(py_dir):
        module = importlib.import_module(name)
        origin = getattr(module, "__file__", None) or ""
        if not origin.startswith(str(py_dir)):
            raise pytest.UsageError(f"{name} is {origin}, not the mutated copy in {py_dir}")

    original_record_hit = getattr(trampoline, "record_trampoline_hit", None)
    setattr(trampoline, "record_trampoline_hit", _record)

    listed: list[dict[str, str]] = json.loads((out / "mutants.json").read_text(encoding="utf-8"))
    swapper = QuerySwapper()
    swapper.install(py_dir, listed)

    results_path = out / f"results-{shard}.jsonl"
    handle = results_path.open("a", encoding="utf-8")
    session = _Session(
        out=out,
        shard=shard,
        shards=shards,
        only=only,
        config=cfg,
        log=handle,
        swapper=swapper,
        mutants=listed,
        original_record_hit=original_record_hit,
    )
    for row in rows(results_path):
        session.note(row)

    if cfg.readonly_globs:
        original_write_text = Path.write_text
        globs = cfg.readonly_globs

        def guarded_write_text(
            self: Path,
            data: str,
            encoding: str | None = None,
            errors: str | None = None,
            newline: str | None = None,
        ) -> int:
            posix = self.as_posix()
            if any(fnmatchcase(posix, pattern) for pattern in globs):
                return len(data)
            return original_write_text(self, data, encoding, errors, newline)

        session.original_write_text = original_write_text
        setattr(Path, "write_text", guarded_write_text)

    _SESSION = session


def pytest_unconfigure(config: pytest.Config) -> None:
    global _SESSION
    if _SESSION is None:
        return
    session = _SESSION
    _SESSION = None
    session.swapper.uninstall()
    if session.original_record_hit is not None:
        setattr(trampoline, "record_trampoline_hit", session.original_record_hit)
    if session.original_write_text is not None:
        setattr(Path, "write_text", session.original_write_text)
    session.log.close()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Generator[None, TestReport, TestReport]:
    report = yield
    if _SESSION is not None and call.excinfo and _SESSION.swapper.refused(call.excinfo.value):
        _SESSION.refusal = True
    return report


def _sort_key(nodeid: str, config: Config) -> tuple[object, ...]:
    return (
        not is_kept(nodeid, config.keep_prefixes),
        *(pattern in nodeid for pattern in config.last_patterns),
        *(pattern not in nodeid for pattern in config.first_patterns),
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    session = _session()
    which = os.environ.get("PGMUTATE_TESTS")
    chosen = [
        item
        for item in items
        if not which or is_kept(item.nodeid, session.config.keep_prefixes) == (which == "kept")
    ]
    config.hook.pytest_deselected(items=[item for item in items if item not in chosen])
    items[:] = sorted(chosen, key=lambda item: _sort_key(item.nodeid, session.config))


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef: FixtureDef[object], request: SubRequest) -> Generator[None, object, object]:
    value = yield
    session = _session()
    cfg = session.config
    if fixturedef.argname == cfg.url_fixture and isinstance(value, str):
        session.server["url"] = value
    elif fixturedef.argname == cfg.template_fixture and isinstance(value, str):
        session.server["template"] = value
    elif (
        fixturedef.argname == cfg.db_fixture
        and isinstance(value, str)
        and os.environ.get("MUTANT_UNDER_TEST") == "stats"
    ):
        fixturedef.addfinalizer(lambda: _probe(session, value))
    return value


def _probe(session: _Session, url: str) -> None:
    """Record touched tables in the configured PostgreSQL schemas once other connections close and flush stats."""
    with psycopg.connect(url, autocommit=True) as conn:
        deadline = time.monotonic() + 10
        while (
            conn.execute(
                "select count(*) from pg_stat_activity where datname = current_database() "
                "and pid <> pg_backend_pid()"
            ).fetchone()
            != (0,)
            and time.monotonic() < deadline
        ):
            time.sleep(0.05)
        session.tables.update(
            table
            for (table,) in conn.execute(
                "select relname from pg_stat_user_tables where schemaname = any(%s) and "
                "seq_scan + coalesce(idx_scan, 0) + n_tup_ins + n_tup_upd + n_tup_del > 0",
                (list(session.config.sql_schemas),),
            )
        )


def _define(session: _Session, text: str) -> bool:
    """Apply a SQL definition to the template database each test copies. Returns False when PostgreSQL refuses it."""
    with psycopg.connect(make_conninfo(session.server["url"], dbname=session.server["template"])) as conn:
        try:
            conn.execute(text.encode())
        except psycopg.Error:
            conn.rollback()
            return False
        conn.commit()
    return True


def _ring(signum: int, frame: FrameType | None) -> None:
    if _SESSION is not None:
        _SESSION.timed_out = True
    raise Timeout()


def _run(session: _Session, item: pytest.Item, after: pytest.Item | None, limit: float = 0) -> tuple[str, float]:
    if isinstance(item, pytest.Function):
        item._initrequest()
    begin = time.monotonic()
    session.timed_out = False
    signal.signal(signal.SIGALRM, _ring)
    signal.setitimer(signal.ITIMER_REAL, limit)
    try:
        reports = [r for r in runtestprotocol(item, log=False, nextitem=after) if isinstance(r, TestReport)]
    except Timeout:
        reports = []
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    took = time.monotonic() - begin
    if session.timed_out or not reports:
        return "timeout", took
    if any(r.failed for r in reports):
        return "killed", took
    return ("skipped" if any(r.skipped for r in reports) else "survived"), took


def _under(
    session: _Session,
    item: pytest.Item,
    after: pytest.Item | None,
    mutant: dict[str, str],
    limit: float,
) -> tuple[str, float]:
    kind = mutant["kind"]
    if kind == "python":
        os.environ["MUTANT_UNDER_TEST"] = mutant["id"]
        try:
            return _run(session, item, after, limit)
        finally:
            os.environ["MUTANT_UNDER_TEST"] = ""
    if kind == "pysql":
        session.swapper.activate(mutant)
        session.refusal = False
        try:
            outcome = _run(session, item, after, limit)
            return ("invalid", 0.0) if session.refusal else outcome
        finally:
            session.swapper.activate(None)
    if not _define(session, mutant["text"]):
        return "invalid", 0.0
    try:
        return _run(session, item, after, limit)
    finally:
        if not _define(session, mutant["original"]):
            raise RuntimeError(f"could not restore {mutant['function']}")


def _broken(session: _Session, test: str, mutant: str) -> None:
    session.write({"test": test, "mutant": mutant, "result": "broke the process"})
    _REAL_EXIT(3)


def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> bool:
    session = _session()
    test = item.nodeid
    if test in session.broken_tests:
        return True
    after = next(
        (i for i in item.session.items if i is not item and i.parent is item.parent),
        next((i for i in item.session.items if i is not item), None),
    )
    item.ihook.pytest_runtest_logstart(nodeid=test, location=item.location)
    session.hits.clear()
    session.tables.clear()
    session.swapper.reset()
    os.environ["MUTANT_UNDER_TEST"] = "stats"
    clean, took = _run(session, item, after)
    os.environ["MUTANT_UNDER_TEST"] = ""
    reached = [m for m in session.mutants if session.reaches(m)]
    session.write(
        {
            "test": test,
            "mutant": "",
            "result": "clean" if clean == "survived" else f"clean {clean}",
            "seconds": took,
            "reached": len(reached),
            "unmutated_sql": sorted(session.swapper.other),
        }
    )
    kills = 0
    for mutant in [m for m in reached if session.owned(test, m)] if clean == "survived" else []:
        session.write({"test": test, "mutant": mutant["id"], "result": "started"})
        setattr(os, "_exit", _refuse_exit)
        try:
            outcome, seconds = _under(session, item, after, mutant, max(30.0, 5 * took))
        finally:
            setattr(os, "_exit", _REAL_EXIT)
        session.write({"test": test, "mutant": mutant["id"], "result": outcome, "seconds": round(seconds, 2)})
        kills += outcome in ("killed", "timeout")
        if outcome in ("killed", "timeout") and kills % CHECK_EVERY == 0 and _run(session, item, after)[0] != "survived":
            _broken(session, test, mutant["id"])
    reports = runtestprotocol(item, log=True, nextitem=nextitem)
    if clean == "survived" and any(r.failed for r in reports):
        _broken(session, test, "")
    item.ihook.pytest_runtest_logfinish(nodeid=test, location=item.location)
    return True
