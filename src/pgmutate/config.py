import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Config:
    root: Path = field(default_factory=Path.cwd)
    packages: dict[str, Path] = field(default_factory=dict)
    sql_globs: tuple[str, ...] = ()
    sql_package: str = "sql"
    sql_schemas: tuple[str, ...] = ("public",)
    tests: tuple[str, ...] = ()
    keep_file: Path | None = None
    keep_prefixes: tuple[str, ...] = ()
    first_patterns: tuple[str, ...] = ()
    last_patterns: tuple[str, ...] = ()
    readonly_globs: tuple[str, ...] = ()
    url_fixture: str = "postgres"
    template_fixture: str = "migrated_template"
    db_fixture: str = "scratch_db"
    pytest_cmd: tuple[str, ...] = ()
    watchdog_seconds: int = 900


def load_keep_prefixes(path: Path) -> tuple[str, ...]:
    return _keep_prefixes(path.read_text(encoding="utf-8"))


def _keep_prefixes(text: str) -> tuple[str, ...]:
    return tuple(line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#"))


def parse_prefixes(raw: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def matches_prefix(value: str, prefixes: tuple[str, ...]) -> bool:
    return not prefixes or value.startswith(prefixes)


def is_kept(test: str, keep_prefixes: tuple[str, ...]) -> bool:
    return test.startswith(keep_prefixes)


def _str(data: dict[str, object], key: str, default: str) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"config key {key!r} must be a string")
    return value


def _str_tuple(data: dict[str, object], key: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    value = data.get(key)
    if value is None:
        return default
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"config key {key!r} must be a list of strings")
    return tuple(value)


def load_config(path: Path | None, keep_override: Path | None = None) -> Config:
    resolved = path.resolve() if path else None
    data = tomllib.loads(resolved.read_text(encoding="utf-8")) if resolved else {}
    base = resolved.parent if resolved else Path.cwd().resolve()
    keep_file = _keep_file(data, base, keep_override.resolve() if keep_override else None)
    return _config(data, base, keep_file, load_keep_prefixes(keep_file) if keep_file else ())


def _join(base: Path, relative: str) -> Path:
    return Path(os.path.normpath(base / relative))


def _keep_file(data: dict[str, object], base: Path, override: Path | None) -> Path | None:
    keep_raw = _str(data, "keep_file", "")
    return override or (_join(base, keep_raw) if keep_raw else None)


def _config(data: dict[str, object], base: Path, keep_file: Path | None, kept: tuple[str, ...]) -> Config:
    root = _join(base, _str(data, "root", "."))
    raw_packages = data.get("packages", {})
    if not isinstance(raw_packages, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in raw_packages.items()):
        raise ValueError("config key 'packages' must be a table mapping package names to paths")
    watchdog = data.get("watchdog_seconds", Config.watchdog_seconds)
    if isinstance(watchdog, bool) or not isinstance(watchdog, int):
        raise ValueError("config key 'watchdog_seconds' must be an integer")
    return Config(
        root=root,
        packages={name: _join(root, rel) for name, rel in raw_packages.items()},
        sql_globs=_str_tuple(data, "sql_globs"),
        sql_package=_str(data, "sql_package", Config.sql_package),
        sql_schemas=_str_tuple(data, "sql_schemas", Config.sql_schemas),
        tests=_str_tuple(data, "tests"),
        keep_file=keep_file,
        keep_prefixes=_str_tuple(data, "keep_prefixes") + kept,
        first_patterns=_str_tuple(data, "first_patterns"),
        last_patterns=_str_tuple(data, "last_patterns"),
        readonly_globs=_str_tuple(data, "readonly_globs"),
        url_fixture=_str(data, "url_fixture", Config.url_fixture),
        template_fixture=_str(data, "template_fixture", Config.template_fixture),
        db_fixture=_str(data, "db_fixture", Config.db_fixture),
        pytest_cmd=_str_tuple(data, "pytest_cmd"),
        watchdog_seconds=watchdog,
    )
