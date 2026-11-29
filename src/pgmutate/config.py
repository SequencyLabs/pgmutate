"""Configuration loading and prefix helpers for pgmutate."""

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
    return tuple(
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )


def parse_prefixes(raw: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def matches_prefix(value: str, prefixes: tuple[str, ...]) -> bool:
    return not prefixes or value.startswith(prefixes)


def is_kept(test: str, keep_prefixes: tuple[str, ...]) -> bool:
    return bool(keep_prefixes) and test.startswith(keep_prefixes)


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
    if path is None:
        return Config(
            root=Path.cwd().resolve(),
            keep_file=keep_override,
            keep_prefixes=load_keep_prefixes(keep_override) if keep_override else (),
        )
    resolved = path.resolve()
    data = tomllib.loads(resolved.read_text(encoding="utf-8"))
    base = resolved.parent
    root = (base / _str(data, "root", ".")).resolve()

    raw_packages = data.get("packages", {})
    if not isinstance(raw_packages, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in raw_packages.items()):
        raise ValueError("config key 'packages' must be a table mapping package names to paths")
    watchdog = data.get("watchdog_seconds", 900)
    if isinstance(watchdog, bool) or not isinstance(watchdog, int):
        raise ValueError("config key 'watchdog_seconds' must be an integer")

    keep_raw = data.get("keep_file")
    if keep_raw is not None and not isinstance(keep_raw, str):
        raise ValueError("config key 'keep_file' must be a string")
    keep_file = keep_override.resolve() if keep_override else ((base / keep_raw).resolve() if keep_raw else None)

    return Config(
        root=root,
        packages={name: (root / rel).resolve() for name, rel in raw_packages.items()},
        sql_globs=_str_tuple(data, "sql_globs"),
        sql_package=_str(data, "sql_package", "sql"),
        sql_schemas=_str_tuple(data, "sql_schemas", ("public",)),
        tests=_str_tuple(data, "tests"),
        keep_file=keep_file,
        keep_prefixes=_str_tuple(data, "keep_prefixes") + (load_keep_prefixes(keep_file) if keep_file else ()),
        first_patterns=_str_tuple(data, "first_patterns"),
        last_patterns=_str_tuple(data, "last_patterns"),
        readonly_globs=_str_tuple(data, "readonly_globs"),
        url_fixture=_str(data, "url_fixture", "postgres"),
        template_fixture=_str(data, "template_fixture", "migrated_template"),
        db_fixture=_str(data, "db_fixture", "scratch_db"),
        pytest_cmd=_str_tuple(data, "pytest_cmd"),
        watchdog_seconds=watchdog,
    )
