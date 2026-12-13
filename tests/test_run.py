import json
import os
import sys
from pathlib import Path

from pgmutate import cli, run
from pgmutate.config import Config
from pgmutate.run import build_shard_command, build_shard_env, run_shards


def test_run_shards_skips_kept_when_empty_and_stops_stalled_respawns(tmp_path: Path):
    out = tmp_path / "out"
    (out / "py").mkdir(parents=True)
    (out / "mutants.json").write_text("[]", encoding="utf-8")

    marker = tmp_path / "calls.txt"
    helper = tmp_path / "fake_pytest.py"
    helper.write_text(
        f"import os, pathlib, sys\n"
        f"with open({str(marker)!r}, 'a') as f: f.write(os.environ['PGMUTATE_TESTS'] + '\\n')\n"
        f"sys.exit(3)\n",
        encoding="utf-8",
    )

    cfg = Config(root=tmp_path, pytest_cmd=(sys.executable, str(helper)))
    run_shards(out, cfg, shards=1, only="", phases=("kept", "rest"), paths=("tests/",))
    calls = marker.read_text(encoding="utf-8").splitlines()
    assert "kept" not in calls
    assert calls == ["rest", "rest"]


def test_phases_flag_does_not_swallow_positional_paths(tmp_path: Path, monkeypatch):
    captured: dict[str, object] = {}

    def fake_run_shards(out, config, shards, only, phases, paths, *_args):
        captured["phases"] = phases
        captured["paths"] = paths

    monkeypatch.setattr(cli, "run_shards", fake_run_shards)
    cli.main(["run", str(tmp_path), "--phases", "rest", "tests/test_a.py", "tests/test_b.py"])
    assert captured["phases"] == ("rest",)
    assert captured["paths"] == ("tests/test_a.py", "tests/test_b.py")


def test_non_idempotent_test_does_not_respawn_forever(tmp_path: Path):
    src = tmp_path / "src"
    (src / "sample").mkdir(parents=True)
    (src / "sample" / "__init__.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    test_file = tmp_path / "test_once.py"
    test_file.write_text(
        "SEEN = []\n"
        "def test_only_once():\n"
        "    assert not SEEN\n"
        "    SEEN.append(1)\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    cli.main(["generate", str(out), "--package", f"sample={src}"])
    cfg = Config(root=tmp_path, tests=(str(test_file),))
    run_shards(out, cfg, shards=1, only="", phases=("rest",), paths=(str(test_file),))
    rows = [json.loads(line) for line in (out / "results-0.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(r["result"] == "broke the process" for r in rows)


def test_a_reached_python_mutant_runs_and_is_killed(tmp_path: Path):
    src = tmp_path / "src"
    (src / "sample").mkdir(parents=True)
    (src / "sample" / "__init__.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    test_file = tmp_path / "test_add.py"
    test_file.write_text("from sample import add\n\ndef test_add():\n    assert add(2, 3) == 5\n", encoding="utf-8")
    out = tmp_path / "out"
    cli.main(["generate", str(out), "--package", f"sample={src}"])
    run_shards(out, Config(root=tmp_path), shards=1, only="", phases=("rest",), paths=(str(test_file),))
    rows = [json.loads(line) for line in (out / "results-0.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[0]["reached"] > 0
    assert {r["result"] for r in rows[1:]} >= {"started", "killed"}


def test_shard_command_and_env_preserve_pythonpath(tmp_path: Path):
    cfg = Config(pytest_cmd=("uv", "run", "pytest"))
    cmd = build_shard_command(cfg, ["tests/test_a.py"])
    assert cmd == ["uv", "run", "pytest", "-p", "pgmutate.plugin", "-p", "no:cacheprovider", "-q", "tests/test_a.py"]

    env = build_shard_env(
        tmp_path,
        shard_index=1,
        shards=4,
        phase="kept",
        only="app.",
        config_path=tmp_path / "pgmutate.toml",
        base_env={"PYTHONPATH": "/existing/path"},
    )
    assert env["PYTHONPATH"] == f"{tmp_path / 'py'}{os.pathsep}/existing/path"
    assert env["PGMUTATE_SHARD"] == "1/4"
    assert env["PGMUTATE_TESTS"] == "kept"
    assert env["PGMUTATE_ONLY"] == "app."
    assert env["PGMUTATE_CONFIG"] == str((tmp_path / "pgmutate.toml").resolve())


def test_shard_restart_decisions_are_pure():
    assert run._overdue(now=100.0, started=10.0, heard=50.0, timeout=40.0)
    assert not run._overdue(now=100.0, started=10.0, heard=70.0, timeout=40.0)
    assert run._after_exit(0, grew=False, stalls=0) == (run._Exit.ENDED, 1)
    assert run._after_exit(3, grew=True, stalls=1) == (run._Exit.RESPAWN, 0)
    assert run._after_exit(-9, grew=False, stalls=0) == (run._Exit.RESPAWN, 1)
    assert run._after_exit(3, grew=False, stalls=1) == (run._Exit.STALLED, 2)
    assert run._phases(["kept", "rest"], ()) == ["rest"]
    assert run._phases(["kept", "rest"], ("tests/",)) == ["kept", "rest"]
