import os
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from pgmutate.config import Config
from pgmutate.records import BROKEN_EXIT, Phase


def build_shard_command(config: Config, paths: Sequence[str]) -> list[str]:
    base = list(config.pytest_cmd) if config.pytest_cmd else [sys.executable, "-m", "pytest"]
    return [*base, "-p", "pgmutate.plugin", "-p", "no:cacheprovider", "-q", *paths]


def build_shard_env(
    out: Path,
    shard_index: int,
    shards: int,
    phase: str,
    only: str,
    config_path: Path | None = None,
    keep_path: Path | None = None,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    py_dir = str(out / "py")
    existing = env.get("PYTHONPATH", "")
    env.update({
        "PGMUTATE_OUT": str(out),
        "PGMUTATE_SHARD": f"{shard_index}/{shards}",
        "PGMUTATE_TESTS": phase,
        "PGMUTATE_ONLY": only,
        "HYPOTHESIS_PROFILE": "mutate",
        "PYTHONPATH": f"{py_dir}{os.pathsep}{existing}" if existing else py_dir,
        "PYTEST_XDIST_TESTRUNUID": "mutate",
    })
    if config_path is not None:
        env["PGMUTATE_CONFIG"] = str(config_path.resolve())
    if keep_path is not None:
        env["PGMUTATE_KEEP"] = str(keep_path.resolve())
    return env


class _Exit(Enum):
    ENDED = "ended"
    STALLED = "stalled"
    RESPAWN = "respawn"


def _overdue(now: float, started: float, heard: float, timeout: float) -> bool:
    return now - max(started, heard) > timeout


def _after_exit(code: int, grew: bool, stalls: int) -> tuple[_Exit, int]:
    stalls = 0 if grew else stalls + 1
    if code not in (BROKEN_EXIT, -signal.SIGKILL):
        return _Exit.ENDED, stalls
    return (_Exit.STALLED if stalls >= 2 else _Exit.RESPAWN), stalls


def _phases(phases: Sequence[str], keep_prefixes: tuple[str, ...]) -> list[str]:
    return [phase for phase in phases if phase != Phase.KEPT or keep_prefixes]


@dataclass(frozen=True)
class _Shard:
    process: subprocess.Popen[bytes]
    started: float
    size: int
    stalls: int = 0


def _stat(path: Path) -> tuple[int, float]:
    if not path.exists():
        return 0, 0.0
    stat = path.stat()
    return stat.st_size, stat.st_mtime


def run_shards(
    out: Path,
    config: Config,
    shards: int,
    only: str,
    phases: Sequence[str],
    paths: Sequence[str],
    config_path: Path | None = None,
    keep_path: Path | None = None,
    watchdog: int | None = None,
) -> None:
    resolved_out = out.resolve()
    timeout = config.watchdog_seconds if watchdog is None else watchdog
    cmd = build_shard_command(config, paths)

    def spawn(index: int, phase: str, stalls: int = 0) -> _Shard:
        size = _stat(resolved_out / f"results-{index}.jsonl")[0]
        env = build_shard_env(resolved_out, index, shards, phase, only, config_path, keep_path)
        with (resolved_out / f"shard-{index}.log").open("a", encoding="utf-8") as log:
            process = subprocess.Popen(cmd, env=env, stdout=log, stderr=log, start_new_session=True)
        return _Shard(process, time.time(), size, stalls)

    for phase in _phases(phases, config.keep_prefixes):
        running = {n: spawn(n, phase) for n in range(shards)}
        while running:
            time.sleep(0.5)
            for n, shard in list(running.items()):
                size, heard = _stat(resolved_out / f"results-{n}.jsonl")
                process = shard.process
                if process.poll() is None and _overdue(time.time(), shard.started, heard, timeout):
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                code = process.returncode
                if code is None:
                    continue
                verdict, stalls = _after_exit(code, size > shard.size, shard.stalls)
                if verdict is _Exit.RESPAWN:
                    running[n] = spawn(n, phase, stalls)
                    continue
                del running[n]
                if verdict is _Exit.ENDED:
                    print(f"{phase} shard {n} ended with {code}")
                else:
                    print(f"{phase} shard {n} stopped after repeated exits without progress ({code})")
