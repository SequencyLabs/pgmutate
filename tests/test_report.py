import csv
import json
from pathlib import Path

from pgmutate import report


def _write_jsonl(path: Path, entries: list[dict[str, object]]) -> None:
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")


def test_rows_marks_dangling_started_unfinished_and_rolls_back_broken_process(tmp_path: Path):
    shard = tmp_path / "results-0.jsonl"
    _write_jsonl(
        shard,
        [
            {"test": "t_ok", "mutant": "", "result": "clean", "seconds": 0.1},
            {"test": "t_ok", "mutant": "m1", "result": "started"},
            {"test": "t_ok", "mutant": "m1", "result": "killed", "seconds": 0.1},
            {"test": "t_bad", "mutant": "", "result": "clean", "seconds": 0.2},
            {"test": "t_bad", "mutant": "m1", "result": "killed", "seconds": 0.2},
            {"test": "t_bad", "mutant": "m2", "result": "broke the process"},
            {"test": "t_hang", "mutant": "m3", "result": "started"},
        ],
    )
    parsed = report.rows(shard)
    by_pair = {(r["test"], r["mutant"]): r["result"] for r in parsed}

    assert by_pair[("t_ok", "m1")] == "killed"
    assert ("t_bad", "m1") not in by_pair
    assert by_pair[("t_bad", "m2")] == "broke the process"
    assert by_pair[("t_hang", "m3")] == "unfinished"


def test_build_report_matrix_survivors_redundancy_keep_and_unmeasured(tmp_path: Path):
    mutants = [
        {"id": "app.m1", "package": "app", "file": "a.py", "line": 1, "change": "+ -> -"},
        {"id": "app.m2", "package": "app", "file": "a.py", "line": 2, "change": "= -> <>"},
        {"id": "app.m3", "package": "app", "file": "a.py", "line": 3, "change": "1 -> 2"},
        {"id": "app.m4", "package": "app", "file": "a.py", "line": 4, "change": "bad"},
    ]
    (tmp_path / "mutants.json").write_text(json.dumps(mutants), encoding="utf-8")
    _write_jsonl(
        tmp_path / "results-0.jsonl",
        [
            {"test": "test_kept", "mutant": "", "result": "clean", "seconds": 5.0},
            {"test": "test_slow_dup", "mutant": "", "result": "clean", "seconds": 3.0},
            {"test": "test_fast_dup", "mutant": "", "result": "clean", "seconds": 1.0},
            {"test": "test_unmeasured", "mutant": "", "result": "clean", "seconds": 0.5},
            {"test": "test_kept", "mutant": "app.m1", "result": "killed", "seconds": 0.2},
            {"test": "test_slow_dup", "mutant": "app.m1", "result": "timeout", "seconds": 1.0},
            {"test": "test_slow_dup", "mutant": "app.m2", "result": "killed", "seconds": 0.2},
            {"test": "test_fast_dup", "mutant": "app.m2", "result": "killed", "seconds": 0.1},
            {"test": "test_fast_dup", "mutant": "app.m3", "result": "survived", "seconds": 0.1},
            {"test": "test_fast_dup", "mutant": "app.m4", "result": "invalid", "seconds": 0.0},
            {"test": "test_unmeasured", "mutant": "app.m3", "result": "survived", "seconds": 0.1},
        ],
    )

    summary = report.build_report(tmp_path, keep_prefixes=("test_kept",))

    assert len(summary.package_stats) == 1
    stats = summary.package_stats[0]
    assert (stats.generated, stats.invalid, stats.run, stats.killed, stats.survived) == (4, 1, 3, 2, 1)

    assert [s["id"] for s in summary.survivors] == ["app.m3"]
    assert list(summary.redundant) == ["test_slow_dup"]
    assert summary.unmeasured == ["test_unmeasured"]

    with (tmp_path / "matrix.csv").open(encoding="utf-8") as handle:
        matrix = list(csv.DictReader(handle))
    assert [row["mutant"] for row in matrix] == ["app.m1", "app.m2", "app.m3"]
    assert matrix[0]["test_kept"] == "K"
    assert matrix[0]["test_slow_dup"] == "T"
    assert matrix[2]["test_fast_dup"] == "."

    formatted = report.format_report(summary)
    assert "1 of 4 tests kill nothing" in formatted
    assert "test_slow_dup" in formatted
    assert "test_unmeasured" in formatted


def test_build_report_only_and_drop_filters(tmp_path: Path):
    mutants = [
        {"id": "a.m1", "package": "a", "file": "a.py", "line": 1, "change": "x"},
        {"id": "b.m1", "package": "b", "file": "b.py", "line": 1, "change": "y"},
    ]
    (tmp_path / "mutants.json").write_text(json.dumps(mutants), encoding="utf-8")
    _write_jsonl(
        tmp_path / "results-0.jsonl",
        [
            {"test": "t_keep", "mutant": "", "result": "clean", "seconds": 1.0},
            {"test": "t_drop", "mutant": "", "result": "clean", "seconds": 1.0},
            {"test": "t_keep", "mutant": "a.m1", "result": "survived", "seconds": 0.1},
            {"test": "t_drop", "mutant": "a.m1", "result": "killed", "seconds": 0.1},
            {"test": "t_keep", "mutant": "b.m1", "result": "killed", "seconds": 0.1},
        ],
    )

    summary = report.build_report(tmp_path, only=("a.",), drop=("t_drop",))
    assert [s.package for s in summary.package_stats] == ["a"]
    assert summary.package_stats[0].killed == 0
    assert summary.package_stats[0].survived == 1
    assert summary.tests == ["t_keep"]


def test_unrun_mutants_are_not_counted_as_run_or_survived(tmp_path: Path):
    mutants = [
        {"id": "db.v#1", "kind": "sql", "package": "db", "file": "v.sql", "line": 1, "change": "= -> <>"},
        {"id": "app.f#1", "kind": "python", "package": "app", "file": "a.py", "line": 2, "change": "+ -> -"},
    ]
    (tmp_path / "mutants.json").write_text(json.dumps(mutants), encoding="utf-8")
    (tmp_path / "results-0.jsonl").write_text(
        "\n".join([
            json.dumps({"test": "test_a", "mutant": "", "result": "clean", "seconds": 0.1}),
            json.dumps({"test": "test_a", "mutant": "app.f#1", "result": "killed", "seconds": 0.1}),
        ])
        + "\n",
        encoding="utf-8",
    )

    summary = report.build_report(tmp_path)
    by_pkg = {s.package: s for s in summary.package_stats}
    assert by_pkg["db"].generated == 1
    assert by_pkg["db"].run == 0
    assert by_pkg["db"].survived == 0
    assert summary.survivors == []


def test_rows_parses_text_and_skips_blank_lines():
    text = json.dumps({"test": "t", "mutant": "m", "result": "started"}) + "\n\n"
    assert report._rows(text) == [{"test": "t", "mutant": "m", "result": "unfinished"}]
