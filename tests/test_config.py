import os
from pathlib import Path

import pytest

from pgmutate.config import Config, is_kept, load_config, matches_prefix, parse_prefixes
from pgmutate.run import build_shard_command, build_shard_env


def test_load_config_from_toml_and_keep_file(tmp_path: Path):
    (tmp_path / "keep.txt").write_text("# header\n\ntests/test_auth.py::\ntests/e2e/\n", encoding="utf-8")
    cfg_path = tmp_path / "pgmutate.toml"
    cfg_path.write_text(
        'root = "."\n'
        'sql_package = "db"\n'
        'sql_globs = ["sql/*.sql"]\n'
        'sql_schemas = ["app", "public"]\n'
        'keep_file = "keep.txt"\n'
        'keep_prefixes = ["tests/test_core.py::"]\n'
        'tests = ["tests/"]\n'
        'readonly_globs = ["**/golden/*.json"]\n'
        "watchdog_seconds = 300\n"
        "\n"
        "[packages]\n"
        'core = "src"\n',
        encoding="utf-8",
    )

    cfg = load_config(cfg_path)
    assert cfg.root == tmp_path.resolve()
    assert cfg.packages == {"core": (tmp_path / "src").resolve()}
    assert cfg.sql_package == "db"
    assert cfg.sql_globs == ("sql/*.sql",)
    assert cfg.sql_schemas == ("app", "public")
    assert cfg.keep_prefixes == ("tests/test_core.py::", "tests/test_auth.py::", "tests/e2e/")
    assert cfg.readonly_globs == ("**/golden/*.json",)
    assert cfg.watchdog_seconds == 300


def test_load_config_rejects_invalid_types(tmp_path: Path):
    bad = tmp_path / "bad.toml"
    bad.write_text("watchdog_seconds = true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="watchdog_seconds"):
        load_config(bad)


def test_prefix_helpers():
    assert parse_prefixes("") == ()
    assert parse_prefixes("a., b., ") == ("a.", "b.")
    assert matches_prefix("anything", ())
    assert matches_prefix("a.foo", ("a.", "b."))
    assert not matches_prefix("c.foo", ("a.", "b."))
    assert not is_kept("test_a", ())
    assert is_kept("tests/e2e/test_a", ("tests/e2e/",))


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
