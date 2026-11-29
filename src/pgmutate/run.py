"""Runs tests under every mutant in OUT across parallel shards, restarting dead or silent shards."""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from pgmutate.config import Config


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

    def spawn(shard_index: int, phase: str) -> subprocess.Popen[bytes]:
        env = build_shard_env(resolved_out, shard_index, shards, phase, only, config_path, keep_path)
        with (resolved_out / f"shard-{shard_index}.log").open("a", encoding="utf-8") as log:
            return subprocess.Popen(cmd, env=env, stdout=log, stderr=log, start_new_session=True)

    for phase in phases:
        if phase == "kept" and not config.keep_prefixes:
            continue
        running = {n: spawn(n, phase) for n in range(shards)}
        started = dict.fromkeys(running, time.time())
        last_size = {n: (resolved_out / f"results-{n}.jsonl").stat().st_size if (resolved_out / f"results-{n}.jsonl").exists() else 0 for n in running}
        stalled = dict.fromkeys(running, 0)
        while running:
            time.sleep(0.5)
            for n, process in list(running.items()):
                results = resolved_out / f"results-{n}.jsonl"
                size = results.stat().st_size if results.exists() else 0
                heard = max(started[n], results.stat().st_mtime if results.exists() else 0)
                if process.poll() is None and time.time() - heard > timeout:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                if process.returncode is None:
                    continue
                if process.returncode in (3, -signal.SIGKILL):
                    stalled[n] = 0 if size > last_size[n] else stalled[n] + 1
                    last_size[n] = size
                    if stalled[n] >= 2:
                        print(f"{phase} shard {n} stopped after repeated exits without progress ({process.returncode})")
                        del running[n]
                        continue
                    running[n] = spawn(n, phase)
                    started[n] = time.time()
                else:
                    print(f"{phase} shard {n} ended with {process.returncode}")
                    del running[n]
