"""Builds the kill matrix from shard results and identifies redundant or unmeasured tests."""

import csv
import json
from dataclasses import dataclass
from pathlib import Path

from pgmutate.config import is_kept, matches_prefix

KILLS = {"killed": "K", "timeout": "T"}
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
    if not path.exists():
        return []
    found: list[dict[str, object]] = []
    started: dict[tuple[object, object], dict[str, object]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        pair = (row["test"], row["mutant"])
        if row["result"] == "started":
            started[pair] = row
            continue
        started.pop(pair, None)
        if row["result"] == "broke the process":
            last = max((i for i, r in enumerate(found) if r["test"] == row["test"] and r["mutant"] == ""), default=-1)
            if last >= 0:
                found = found[:last] + [r for r in found[last:] if r["test"] != row["test"]]
        found.append(row)
    return found + [row | {"result": "unfinished"} for row in started.values()]


def build_report(
    out: Path,
    keep_prefixes: tuple[str, ...] = (),
    only: tuple[str, ...] = (),
    drop: tuple[str, ...] = (),
) -> ReportSummary:
    raw_mutants: list[dict[str, object]] = json.loads((out / "mutants.json").read_text(encoding="utf-8"))
    mutants = {str(m["id"]): m for m in raw_mutants if matches_prefix(str(m["id"]), only)}
    cells: dict[str, dict[str, str]] = {}
    seconds: dict[str, float] = {}
    invalid: set[str] = set()

    for shard in sorted(out.glob("results-*.jsonl")):
        for row in rows(shard):
            test, mutant, result = str(row["test"]), str(row["mutant"]), str(row["result"])
            if (drop and test.startswith(drop)) or (mutant and mutant not in mutants):
                continue
            if not mutant:
                seconds[test] = float(str(row.get("seconds", 0)))
            elif result == "invalid":
                invalid.add(mutant)
            elif result in (*KILLED, "survived"):
                cells.setdefault(mutant, {})[test] = KILLS.get(result, ".")

    tests = sorted(seconds)
    with (out / "matrix.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["mutant", "package", "file", "line", "change", *tests])
        for mutant_id, mutant in mutants.items():
            if mutant_id not in invalid:
                row_cells = cells.get(mutant_id, {})
                writer.writerow([
                    mutant_id, mutant["package"], mutant["file"], mutant["line"], mutant["change"],
                    *(row_cells.get(test, "") for test in tests),
                ])

    killers = {m: {t for t, cell in row.items() if cell in ("K", "T")} for m, row in cells.items()}
    package_stats: list[PackageStats] = []
    for package in sorted({str(m["package"]) for m in mutants.values()}):
        ids = [mid for mid, m in mutants.items() if str(m["package"]) == package]
        run_ids = [mid for mid in ids if mid in cells and mid not in invalid]
        killed_ids = [mid for mid in run_ids if killers[mid]]
        package_stats.append(PackageStats(package, len(ids), len(set(ids) & invalid), len(run_ids), len(killed_ids), len(run_ids) - len(killed_ids)))

    survivors = [mutants[m] | {"text": None, "original": None} for m, by in killers.items() if not by and m not in invalid]
    (out / "survivors.json").write_text(json.dumps(survivors, indent=1), encoding="utf-8")

    remaining = set(tests)
    redundant: dict[str, dict[str, list[str]]] = {}
    unmeasured = [t for t in tests if not is_kept(t, keep_prefixes) and not any(t in by for by in killers.values())]
    for test in sorted((t for t in tests if not is_kept(t, keep_prefixes) and t not in unmeasured), key=lambda t: (-seconds[t], t)):
        mine = {m: sorted(by - {test}) for m, by in killers.items() if test in by}
        if all(set(others) & remaining for others in mine.values()):
            remaining.discard(test)
            redundant[test] = mine

    (out / "redundant.json").write_text(json.dumps(redundant, indent=1), encoding="utf-8")
    return ReportSummary(tests, seconds, package_stats, survivors, redundant, unmeasured)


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
