from pathlib import Path
from typing import Literal

import pytest
from _pytest.reports import TestReport

from pgmutate import plugin
from pgmutate.config import Config
from pgmutate.records import Result


def _report(outcome: Literal["passed", "failed", "skipped"]) -> TestReport:
    return TestReport("t", ("t.py", 0, "t"), {}, outcome, None, "call")


def test_settings_parse_the_shard_environment():
    settings = plugin._settings({"PGMUTATE_SHARD": "1/4", "PGMUTATE_ONLY": "a., b.", "PGMUTATE_TESTS": "kept", "PGMUTATE_KEEP": "keep.txt"})
    assert (settings.shard, settings.shards, settings.only, settings.phase) == (1, 4, ("a.", "b."), "kept")
    assert (settings.out, settings.config, settings.keep) == (Path("."), None, Path("keep.txt"))
    with pytest.raises(pytest.UsageError):
        plugin._settings({"PGMUTATE_SHARD": "4/4"})


def test_outcome_classifies_reports():
    assert plugin._outcome(True, [_report("passed")]) == Result.TIMEOUT
    assert plugin._outcome(False, []) == Result.TIMEOUT
    assert plugin._outcome(False, [_report("passed"), _report("failed")]) == Result.KILLED
    assert plugin._outcome(False, [_report("skipped")]) == Result.SKIPPED
    assert plugin._outcome(False, [_report("passed")]) == Result.SURVIVED


def test_selection_ordering_and_rows_are_pure():
    assert plugin._selected("tests/e2e/test_a.py::t", ("tests/e2e/",), "kept")
    assert not plugin._selected("tests/e2e/test_a.py::t", ("tests/e2e/",), "rest")
    assert plugin._selected("tests/test_b.py::t", ("tests/e2e/",), "")
    cfg = Config(keep_prefixes=("k/",), last_patterns=("slow",), first_patterns=("fast",))
    ids = ["slow_a", "b", "fast_c", "k/d"]
    assert sorted(ids, key=lambda nodeid: plugin._sort_key(nodeid, cfg)) == ["k/d", "fast_c", "b", "slow_a"]
    assert plugin._bucket("app.x_f__mutmut_1", 4) in range(4)
    assert plugin._clean_row("t", Result.TIMEOUT, 1.5, 3, {"b", "a"}) == {
        "test": "t", "mutant": "", "result": "clean timeout", "seconds": 1.5, "reached": 3, "unmutated_sql": ["a", "b"],
    }
