"""Command-line entry point for pgmutate (`generate`, `run`, `report`)."""

import argparse
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from pgmutate.config import load_config, parse_prefixes
from pgmutate.generate import generate
from pgmutate.report import build_report, format_report
from pgmutate.run import run_shards


def _parse_package_arg(raw: str, root: Path) -> tuple[str, Path]:
    name, sep, path = raw.partition("=")
    if not sep or not name or not path:
        raise argparse.ArgumentTypeError(f"expected NAME=PATH, got {raw!r}")
    return name, (root / path).resolve()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="pgmutate")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate")
    gen.add_argument("out", type=Path)
    gen.add_argument("--config", type=Path, default=None)
    gen.add_argument("--package", action="append", default=[], metavar="NAME=PATH")
    gen.add_argument("--sql-glob", action="append", default=[], metavar="PATTERN")
    gen.add_argument("--sql-package", default=None)

    run = sub.add_parser("run")
    run.add_argument("out", type=Path)
    run.add_argument("--config", type=Path, default=None)
    run.add_argument("--keep", type=Path, default=None)
    run.add_argument("--shards", type=int, default=4)
    run.add_argument("--only", default="")
    run.add_argument("--phases", default="kept,rest")
    run.add_argument("--watchdog", type=int, default=None)
    run.add_argument("paths", nargs="*")

    rep = sub.add_parser("report")
    rep.add_argument("out", type=Path)
    rep.add_argument("--config", type=Path, default=None)
    rep.add_argument("--keep", type=Path, default=None)
    rep.add_argument("--only", default="")
    rep.add_argument("--drop", nargs="*", default=[])

    args = parser.parse_args(argv)
    if args.command == "generate":
        cfg = load_config(args.config)
        packages = dict(cfg.packages)
        for spec in args.package:
            name, path = _parse_package_arg(spec, cfg.root)
            packages[name] = path
        effective = replace(
            cfg,
            packages=packages,
            sql_globs=(*cfg.sql_globs, *args.sql_glob),
            sql_package=cfg.sql_package if args.sql_package is None else args.sql_package,
        )
        listed = generate(args.out, effective)
        print(f"{len(listed)} mutants in {args.out.resolve()}")
        return

    if args.command == "run":
        if args.shards < 1:
            parser.error("--shards must be at least 1")
        cfg = load_config(args.config, keep_override=args.keep)
        paths = tuple(args.paths) if args.paths else cfg.tests
        if not paths:
            parser.error("no test paths specified on the command line or in config `tests`")
        phases = [part.strip() for part in args.phases.split(",") if part.strip()]
        if not phases or any(part not in ("kept", "rest") for part in phases):
            parser.error("--phases must be a comma-separated subset of kept,rest")
        run_shards(args.out, cfg, args.shards, args.only, phases, paths, args.config, args.keep, args.watchdog)
        return

    cfg = load_config(args.config, keep_override=args.keep)
    summary = build_report(args.out.resolve(), cfg.keep_prefixes, parse_prefixes(args.only), tuple(args.drop))
    print(format_report(summary))


if __name__ == "__main__":
    main()
