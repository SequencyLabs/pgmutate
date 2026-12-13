from pathlib import Path

import pytest

from pgmutate import config
from pgmutate.config import is_kept, load_config, matches_prefix, parse_prefixes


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


def test_load_config_without_a_file_uses_the_defaults_and_the_keep_override(tmp_path: Path, monkeypatch):
    (tmp_path / "keep.txt").write_text("tests/e2e/\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    cfg = load_config(None, keep_override=Path("keep.txt"))
    assert cfg.root == tmp_path.resolve()
    assert cfg.keep_file == (tmp_path / "keep.txt").resolve()
    assert cfg.keep_prefixes == ("tests/e2e/",)
    assert (cfg.sql_package, cfg.sql_schemas, cfg.db_fixture, cfg.watchdog_seconds) == ("sql", ("public",), "scratch_db", 900)


def test_config_resolves_paths_from_values_without_touching_the_filesystem():
    base = Path("/repo/scripts/mutate")
    data: dict[str, object] = {"root": "../..", "keep_file": "keep.txt", "keep_prefixes": ["tests/a.py::"], "packages": {"app": "src/app"}}
    keep_file = config._keep_file(data, base, None)
    assert keep_file == Path("/repo/scripts/mutate/keep.txt")
    assert config._keep_file(data, base, Path("/elsewhere/keep.txt")) == Path("/elsewhere/keep.txt")
    assert config._keep_prefixes("# note\n\n tests/b.py:: \n") == ("tests/b.py::",)

    cfg = config._config(data, base, keep_file, ("tests/b.py::",))
    assert cfg.root == Path("/repo")
    assert cfg.packages == {"app": Path("/repo/src/app")}
    assert cfg.keep_prefixes == ("tests/a.py::", "tests/b.py::")
    with pytest.raises(ValueError, match="packages"):
        config._config({"packages": {"app": 1}}, base, None, ())
