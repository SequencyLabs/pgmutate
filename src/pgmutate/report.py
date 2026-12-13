import csv
import json
from dataclasses import dataclass
from pathlib import Path

from pgmutate.config import is_kept, matches_prefix
from pgmutate.records import Result

KILLS = {Result.KILLED: "K", Result.TIMEOUT: "T"}
KILLED = tuple(KILLS)


@dataclass(frozen=True)
class PackageStats:
    package: str
    generated: int
    invalid: int
    run: int
    killed: int
    survived: int


@dataclass(frozen=True)
class ReportSummary:
    tests: list[str]
    seconds: dict[str, float]
    package_stats: list[PackageStats]
    survivors: list[dict[str, object]]
    redundant: dict[str, dict[str, list[str]]]
    unmeasured: list[str]


def rows(path: Path) -> list[dict[str, object]]:
    return _rows(path.read_text(encoding="utf-8")) if path.exists() else []


def _rows(text: str) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    started: dict[tuple[object, object], dict[str, object]] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        pair = (row["test"], row["mutant"])
        if row["result"] == Result.STARTED:
            started[pair] = row
            continue
        started.pop(pair, None)
        if row["result"] == Result.BROKE:
            last = max((i for i, r in enumerate(found) if r["test"] == row["test"] and r["mutant"] == ""), default=-1)
            if last >= 0:
                found = found[:last] + [r for r in found[last:] if r["test"] != row["test"]]
        found.append(row)
    return found + [row | {"result": Result.UNFINISHED} for row in started.values()]


def build_report(
    out: Path,
    keep_prefixes: tuple[str, ...] = (),
    only: tuple[str, ...] = (),
    drop: tuple[str, ...] = (),
) -> ReportSummary:
    raw_mutants: list[dict[str, object]] = json.loads((out / "mutants.json").read_text(encoding="utf-8"))
    mutants = {str(m["id"]): m for m in raw_mutants if matches_prefix(str(m["id"]), only)}
    results = [row for shard in sorted(out.glob("results-*.jsonl")) for row in rows(shard)]
    summary, matrix = _summarize(mutants, results, keep_prefixes, drop)
    with (out / "matrix.csv").open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerows(matrix)
    (out / "survivors.json").write_text(json.dumps(summary.survivors, indent=1), encoding="utf-8")
    (out / "redundant.json").write_text(json.dumps(summary.redundant, indent=1), encoding="utf-8")
    return summary


def _summarize(
    mutants: dict[str, dict[str, object]],
    results: list[dict[str, object]],
    keep_prefixes: tuple[str, ...],
    drop: tuple[str, ...],
) -> tuple[ReportSummary, list[list[object]]]:
    outcomes: dict[str, dict[str, str]] = {}
    seconds: dict[str, float] = {}
    invalid: set[str] = set()
    for row in results:
        test, mutant, result = str(row["test"]), str(row["mutant"]), str(row["result"])
        if test.startswith(drop) or (mutant and mutant not in mutants):
            continue
        if not mutant:
            seconds[test] = float(str(row.get("seconds", 0)))
        elif result == Result.INVALID:
            invalid.add(mutant)
        elif result in (*KILLED, Result.SURVIVED):
            outcomes.setdefault(mutant, {})[test] = result

    tests = sorted(seconds)
    matrix: list[list[object]] = [["mutant", "package", "file", "line", "change", *tests]]
    matrix.extend(
        [mid, m["package"], m["file"], m["line"], m["change"], *(_cell(outcomes.get(mid, {}).get(t)) for t in tests)]
        for mid, m in mutants.items()
        if mid not in invalid
    )

    killers = {m: {t for t, result in by.items() if result in KILLED} for m, by in outcomes.items()}
    package_stats: list[PackageStats] = []
    for package in sorted({str(m["package"]) for m in mutants.values()}):
        ids = [mid for mid, m in mutants.items() if str(m["package"]) == package]
        run_ids = [mid for mid in ids if mid in outcomes and mid not in invalid]
        killed = sum(1 for mid in run_ids if killers[mid])
        package_stats.append(PackageStats(package, len(ids), len(set(ids) & invalid), len(run_ids), killed, len(run_ids) - killed))

    survivors = [mutants[m] | {"text": None, "original": None} for m, by in killers.items() if not by and m not in invalid]

    remaining = set(tests)
    redundant: dict[str, dict[str, list[str]]] = {}
    unmeasured = [t for t in tests if not is_kept(t, keep_prefixes) and not any(t in by for by in killers.values())]
    for test in sorted((t for t in tests if not is_kept(t, keep_prefixes) and t not in unmeasured), key=lambda t: (-seconds[t], t)):
        mine = {m: sorted(by - {test}) for m, by in killers.items() if test in by}
        if all(set(others) & remaining for others in mine.values()):
            remaining.discard(test)
            redundant[test] = mine
    return ReportSummary(tests, seconds, package_stats, survivors, redundant, unmeasured), matrix


def _cell(result: str | None) -> str:
    if result is None:
        return ""
    return KILLS.get(Result(result), ".")


def format_report(summary: ReportSummary) -> str:
    lines = ["package    generated  invalid  run  killed  survived"]
    for s in summary.package_stats:
        lines.append(f"{s.package:10} {s.generated:9} {s.invalid:8} {s.run:4} {s.killed:7} {s.survived:9}")
    lines.append("")
    lines.append(f"{len(summary.redundant)} of {len(summary.tests)} tests kill nothing the tests that stay do not:")
    lines.extend(f"{t}  {summary.seconds[t]:.2f}s  kills {len(m)}" for t, m in summary.redundant.items())
    lines.append("")
    lines.append(f"{len(summary.unmeasured)} tests kill no mutant, so their subject is not measured:")
    lines.extend(summary.unmeasured)
    return "\n".join(lines)
