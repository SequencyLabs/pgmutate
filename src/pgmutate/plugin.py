import hashlib
import importlib
import json
import os
import signal
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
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
from pgmutate.records import BROKEN_EXIT, Kind, Phase, Result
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
    pass


def _refuse_exit(status: int) -> NoReturn:
    raise MutantExit(status)


@contextmanager
def _mutant_under_test(name: str) -> Generator[None]:
    trampoline.set_mutant_under_test(name)
    try:
        yield
    finally:
        trampoline.set_mutant_under_test("")


def _run(item: pytest.Item, after: pytest.Item | None, limit: float = 0) -> tuple[Result, float]:
    if isinstance(item, pytest.Function):
        item._initrequest()
    rang = False

    def ring(signum: int, frame: FrameType | None) -> None:
        nonlocal rang
        rang = True
        raise Timeout()

    begin = time.monotonic()
    signal.signal(signal.SIGALRM, ring)
    signal.setitimer(signal.ITIMER_REAL, limit)
    try:
        reports = [r for r in runtestprotocol(item, log=False, nextitem=after) if isinstance(r, TestReport)]
    except Timeout:
        reports = []
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    return _outcome(rang, reports), time.monotonic() - begin


def _outcome(rang: bool, reports: list[TestReport]) -> Result:
    if rang or not reports:
        return Result.TIMEOUT
    if any(r.failed for r in reports):
        return Result.KILLED
    return Result.SKIPPED if any(r.skipped for r in reports) else Result.SURVIVED


def _bucket(mutant_id: str, shards: int) -> int:
    return int(hashlib.sha256(mutant_id.encode()).hexdigest(), 16) % shards


def _clean_row(test: str, clean: Result, took: float, reached: int, unmutated: set[str]) -> dict[str, object]:
    return {
        "test": test,
        "mutant": "",
        "result": "clean" if clean == Result.SURVIVED else f"clean {clean}",
        "seconds": took,
        "reached": reached,
        "unmutated_sql": sorted(unmutated),
    }


def _partner(items: list[pytest.Item], item: pytest.Item) -> pytest.Item | None:
    return next(
        (i for i in items if i is not item and i.parent is item.parent),
        next((i for i in items if i is not item), None),
    )


def _selected(nodeid: str, keep_prefixes: tuple[str, ...], phase: str) -> bool:
    return not phase or is_kept(nodeid, keep_prefixes) == (phase == Phase.KEPT)


@dataclass(frozen=True)
class _Settings:
    out: Path
    shard: int
    shards: int
    only: tuple[str, ...]
    phase: str
    config: Path | None
    keep: Path | None


def _settings(env: Mapping[str, str]) -> _Settings:
    shard, shards = (int(part) for part in env.get("PGMUTATE_SHARD", "0/1").split("/"))
    if shards < 1 or not (0 <= shard < shards):
        raise pytest.UsageError(f"invalid PGMUTATE_SHARD={shard}/{shards}")
    config, keep = env.get("PGMUTATE_CONFIG"), env.get("PGMUTATE_KEEP")
    return _Settings(
        out=Path(env.get("PGMUTATE_OUT", ".")),
        shard=shard,
        shards=shards,
        only=parse_prefixes(env.get("PGMUTATE_ONLY", "")),
        phase=env.get("PGMUTATE_TESTS", ""),
        config=Path(config) if config else None,
        keep=Path(keep) if keep else None,
    )


@dataclass
class _Session:
    shard: int
    shards: int
    only: tuple[str, ...]
    phase: str
    config: Config
    log: TextIO
    swapper: QuerySwapper
    mutants: list[dict[str, str]]
    patches: pytest.MonkeyPatch
    hits: set[str] = field(default_factory=set)
    tables: set[str] = field(default_factory=set)
    url: str = ""
    template: str = ""
    done: set[tuple[str, str]] = field(default_factory=set)
    broken_tests: set[str] = field(default_factory=set)
    kept_killed: set[str] = field(default_factory=set)
    refused: set[str] = field(default_factory=set)
    refusal: bool = False

    def record(self, name: str, caller: str | None = None) -> None:
        self.hits.add(name)

    def note(self, row: dict[str, object]) -> None:
        test, mutant, result = str(row["test"]), str(row["mutant"]), str(row["result"])
        self.done.add((test, mutant))
        if result == Result.BROKE and not mutant:
            self.broken_tests.add(test)
        if is_kept(test, self.config.keep_prefixes) and result in KILLED:
            self.kept_killed.add(mutant)
        if result == Result.INVALID:
            self.refused.add(mutant)

    def write(self, row: dict[str, object]) -> None:
        if row["result"] != Result.STARTED:
            self.note(row)
        self.log.write(json.dumps(row) + "\n")
        self.log.flush()

    def reaches(self, mutant: dict[str, str]) -> bool:
        match mutant["kind"]:
            case Kind.PYTHON:
                return mutant["function"] in self.hits
            case Kind.PYSQL:
                return mutant["original"] in self.swapper.seen
            case _:
                return bool(self.tables)

    def owned(self, test: str, mutant: dict[str, str]) -> bool:
        mutant_id = mutant["id"]
        return (
            matches_prefix(mutant_id, self.only)
            and _bucket(mutant_id, self.shards) == self.shard
            and (test, mutant_id) not in self.done
            and mutant_id not in self.kept_killed
            and mutant_id not in self.refused
        )

    def probe(self, url: str) -> None:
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
            self.tables.update(
                table
                for (table,) in conn.execute(
                    "select relname from pg_stat_user_tables where schemaname = any(%s) and "
                    "seq_scan + coalesce(idx_scan, 0) + n_tup_ins + n_tup_upd + n_tup_del > 0",
                    (list(self.config.sql_schemas),),
                )
            )

    def define(self, text: str) -> bool:
        if not self.url or not self.template:
            raise RuntimeError(
                f"no PostgreSQL URL or template database: the {self.config.url_fixture!r} and "
                f"{self.config.template_fixture!r} fixtures must return strings before {self.config.db_fixture!r}"
            )
        with psycopg.connect(make_conninfo(self.url, dbname=self.template)) as conn:
            try:
                conn.execute(text.encode())
            except psycopg.Error:
                conn.rollback()
                return False
            conn.commit()
        return True

    def under(
        self, item: pytest.Item, after: pytest.Item | None, mutant: dict[str, str], limit: float
    ) -> tuple[Result, float]:
        match mutant["kind"]:
            case Kind.PYTHON:
                with _mutant_under_test(mutant["id"]):
                    return _run(item, after, limit)
            case Kind.PYSQL:
                self.swapper.activate(mutant)
                self.refusal = False
                try:
                    outcome = _run(item, after, limit)
                finally:
                    self.swapper.activate(None)
                return (Result.INVALID, 0.0) if self.refusal else outcome
            case _:
                if not self.define(mutant["text"]):
                    return Result.INVALID, 0.0
                try:
                    return _run(item, after, limit)
                finally:
                    if not self.define(mutant["original"]):
                        raise RuntimeError(f"could not restore {mutant['function']}")

    def broken(self, test: str, mutant: str) -> NoReturn:
        self.write({"test": test, "mutant": mutant, "result": Result.BROKE})
        _REAL_EXIT(BROKEN_EXIT)

    def mutate(self, item: pytest.Item, after: pytest.Item | None, mutants: list[dict[str, str]], limit: float) -> None:
        test = item.nodeid
        kills = 0
        for mutant in mutants:
            self.write({"test": test, "mutant": mutant["id"], "result": Result.STARTED})
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(os, "_exit", _refuse_exit)
                outcome, seconds = self.under(item, after, mutant, limit)
            self.write({"test": test, "mutant": mutant["id"], "result": outcome, "seconds": round(seconds, 2)})
            if outcome in KILLED:
                kills += 1
                if kills % CHECK_EVERY == 0 and _run(item, after)[0] != Result.SURVIVED:
                    self.broken(test, mutant["id"])


_SESSION_KEY = pytest.StashKey[_Session]()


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


def _readonly(globs: tuple[str, ...]) -> Callable[[Path, str, str | None, str | None, str | None], int]:
    original = Path.write_text

    def write_text(
        self: Path, data: str, encoding: str | None = None, errors: str | None = None, newline: str | None = None
    ) -> int:
        if any(fnmatchcase(self.as_posix(), pattern) for pattern in globs):
            return len(data)
        return original(self, data, encoding, errors, newline)

    return write_text


def pytest_configure(config: pytest.Config) -> None:
    settings = _settings(os.environ)
    out = settings.out.resolve()
    cfg = load_config(settings.config, keep_override=settings.keep)

    py_dir = out / "py"
    for name in _mutated_modules(py_dir):
        origin = getattr(importlib.import_module(name), "__file__", None) or ""
        if not origin.startswith(str(py_dir)):
            raise pytest.UsageError(f"{name} is {origin}, not the mutated copy in {py_dir}")

    listed: list[dict[str, str]] = json.loads((out / "mutants.json").read_text(encoding="utf-8"))
    swapper = QuerySwapper()
    swapper.install(py_dir, listed)
    results_path = out / f"results-{settings.shard}.jsonl"
    session = _Session(
        shard=settings.shard,
        shards=settings.shards,
        only=settings.only,
        phase=settings.phase,
        config=cfg,
        log=results_path.open("a", encoding="utf-8"),
        swapper=swapper,
        mutants=listed,
        patches=pytest.MonkeyPatch(),
    )
    for row in rows(results_path):
        session.note(row)
    session.patches.setattr(trampoline, "record_trampoline_hit", session.record)
    if cfg.readonly_globs:
        session.patches.setattr(Path, "write_text", _readonly(cfg.readonly_globs))
    config.stash[_SESSION_KEY] = session


def pytest_unconfigure(config: pytest.Config) -> None:
    session = config.stash.get(_SESSION_KEY, None)
    if session is None:
        return
    del config.stash[_SESSION_KEY]
    session.swapper.uninstall()
    session.patches.undo()
    session.log.close()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Generator[None, TestReport, TestReport]:
    report = yield
    session = item.config.stash.get(_SESSION_KEY, None)
    if session is not None and call.excinfo and session.swapper.refused(call.excinfo.value):
        session.refusal = True
    return report


def _sort_key(nodeid: str, config: Config) -> tuple[object, ...]:
    return (
        not is_kept(nodeid, config.keep_prefixes),
        *(pattern in nodeid for pattern in config.last_patterns),
        *(pattern not in nodeid for pattern in config.first_patterns),
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    session = config.stash[_SESSION_KEY]
    cfg = session.config
    chosen = [item for item in items if _selected(item.nodeid, cfg.keep_prefixes, session.phase)]
    config.hook.pytest_deselected(items=[item for item in items if item not in chosen])
    items[:] = sorted(chosen, key=lambda item: _sort_key(item.nodeid, cfg))


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef: FixtureDef[object], request: SubRequest) -> Generator[None, object, object]:
    value = yield
    session = request.config.stash[_SESSION_KEY]
    cfg = session.config
    if not isinstance(value, str):
        return value
    if fixturedef.argname == cfg.url_fixture:
        session.url = value
    elif fixturedef.argname == cfg.template_fixture:
        session.template = value
    elif fixturedef.argname == cfg.db_fixture and trampoline.get_mutant_under_test() == "stats":
        fixturedef.addfinalizer(lambda: session.probe(value))
    return value


def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> bool:
    session = item.config.stash[_SESSION_KEY]
    test = item.nodeid
    if test in session.broken_tests:
        return True
    after = _partner(item.session.items, item)
    item.ihook.pytest_runtest_logstart(nodeid=test, location=item.location)
    session.hits.clear()
    session.tables.clear()
    session.swapper.reset()
    with _mutant_under_test("stats"):
        clean, took = _run(item, after)
    reached = [m for m in session.mutants if session.reaches(m)]
    session.write(_clean_row(test, clean, took, len(reached), session.swapper.other))
    if clean == Result.SURVIVED:
        session.mutate(item, after, [m for m in reached if session.owned(test, m)], max(30.0, 5 * took))
    reports = runtestprotocol(item, log=True, nextitem=nextitem)
    if clean == Result.SURVIVED and any(r.failed for r in reports):
        session.broken(test, "")
    item.ihook.pytest_runtest_logfinish(nodeid=test, location=item.location)
    return True
