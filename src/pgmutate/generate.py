"""Writes mutants to OUT: mutated Python sources behind mutmut trampolines in OUT/py, and OUT/mutants.json."""

import ast
import difflib
import json
import os
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from mutmut.mutation.file_mutation import mutate_file_contents

from pgmutate import pysql, sql
from pgmutate.config import Config


def starts(code: str) -> dict[str, int]:
    found: dict[str, int] = {}
    for node in ast.parse(code).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found[f"x_{node.name}"] = node.lineno
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    found[f"xǁ{node.name}ǁ{item.name}"] = item.lineno
    return found


def _display_path(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return os.path.relpath(path.resolve(), root.resolve()).replace("\\", "/")


def python_mutants(out: Path, packages: Mapping[str, Path], root: Path) -> list[dict[str, object]]:
    listed: list[dict[str, object]] = []
    py_dir = out / "py"
    for package, src in packages.items():
        resolved_src = src.resolve()
        shutil.copytree(resolved_src, py_dir, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        for path in sorted(resolved_src.rglob("*.py")):
            code = path.read_text(encoding="utf-8")
            rel_src = path.relative_to(resolved_src)
            module = ".".join(rel_src.with_suffix("").parts).removesuffix(".__init__")
            rel_file = _display_path(path, root)
            listed.extend(pysql.mutants(rel_file, code, package))

            mutated = mutate_file_contents(str(path), code)
            (py_dir / rel_src).write_text(mutated.code, encoding="utf-8")
            lines, code_lines, begin = mutated.code.splitlines(), code.splitlines(), starts(code)

            def source(name: str, function: str) -> list[str]:
                span = mutated.line_span_by_function_name[name]
                return [line.replace(f"def {name}(", f"def {function}(") for line in lines[span.start - 1 : span.end]]

            for name in mutated.mutant_names:
                function = name.rsplit("__mutmut_", 1)[0]
                original, mutant_lines = source(f"{function}__mutmut_orig", function), source(name, function)
                diff = [entry for entry in difflib.ndiff(original, mutant_lines) if entry[0] in "+-"]
                changed = next((orig for orig, mut in zip(original, mutant_lines) if orig != mut), "")
                start = begin.get(function, 1)
                line = next((n for n, text in enumerate(code_lines[start - 1 :], start) if text == changed), start)
                listed.append({
                    "id": f"{module}.{name}", "kind": "python", "package": package, "file": rel_file,
                    "line": line, "function": f"{module}.{function}", "change": " / ".join(d.strip() for d in diff),
                })
    return listed


def sql_mutants(paths: Sequence[Path], root: Path, sql_package: str) -> list[dict[str, object]]:
    listed: list[dict[str, object]] = []
    for path in paths:
        text = path.read_text(encoding="utf-8")
        language = "view" if "OR REPLACE VIEW" in text else "plpgsql" if "LANGUAGE plpgsql" in text else "sql"
        rel_file = _display_path(path, root)
        for index, mutant in enumerate(sql.mutants(text), 1):
            listed.append({
                "id": f"{path.stem}#{index}", "kind": "sql", "package": sql_package, "file": rel_file,
                "line": mutant.line, "function": path.stem, "language": language,
                "change": mutant.description, "text": mutant.text, "original": text,
            })
    return listed


def resolve_sql_paths(root: Path, globs: Sequence[str]) -> list[Path]:
    found: set[Path] = set()
    for pattern in globs:
        found.update(path.resolve() for path in root.glob(pattern) if path.is_file())
    return sorted(found)


def generate(out: Path, config: Config) -> list[dict[str, object]]:
    resolved_out = out.resolve()
    py_dir = resolved_out / "py"
    shutil.rmtree(py_dir, ignore_errors=True)
    py_dir.mkdir(parents=True)

    previous_cwd = Path.cwd()
    with tempfile.TemporaryDirectory() as sandbox:
        (Path(sandbox) / "src").mkdir()
        os.chdir(sandbox)
        try:
            listed = python_mutants(resolved_out, config.packages, config.root)
        finally:
            os.chdir(previous_cwd)

    listed.extend(sql_mutants(resolve_sql_paths(config.root, config.sql_globs), config.root, config.sql_package))
    (resolved_out / "mutants.json").write_text(json.dumps(listed, indent=1, ensure_ascii=False), encoding="utf-8")
    return listed
