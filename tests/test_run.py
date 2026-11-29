import json
import sys
from pathlib import Path

from pgmutate import cli
from pgmutate.config import Config
from pgmutate.run import run_shards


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
    assert captured["phases"] == ["rest"]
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
