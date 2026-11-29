"""SQL held in Python strings, which mutmut cannot mutate meaningfully: mutmut skips module-level constants and only
garbles strings inside functions. `mutants` finds each string literal of a source file that holds a SQL query and
produces `sql.mutants` of it. A test run swaps a query for its mutant where the code hands it to psycopg (`swap.py`).

A mutant that adds or drops a placeholder is left out, since psycopg refuses it for every test. A query built at
runtime (an f-string, `%`, or `.format`) matches no literal, so it gets no mutant.
"""

import ast
import re
from collections import Counter

from pgmutate import sql

QUERY = re.compile(r"\b(select|insert\s+into|update\s+\w+\s+set|delete\s+from|with\s+\w+\s+as)\b", re.I)
PLACEHOLDER = re.compile(r"%(?:\([^)]*\))?[sbt]")
MIN_LENGTH = 25


def queries(code: str) -> list[ast.Constant]:
    """The string literals of `code` that hold a query, leaving out docstrings and the parts of f-strings."""
    tree = ast.parse(code)
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            skip.update(id(v) for v in node.values)
        elif isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr):
                skip.add(id(first.value))
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in skip
        and len(node.value) >= MIN_LENGTH
        and QUERY.search(node.value)
    ]


def mutants(path: str, code: str, package: str) -> list[dict[str, object]]:
    """Generate `pysql` mutant records for every distinct SQL string literal in `code`."""
    found: list[dict[str, object]] = []
    seen: set[str] = set()
    for node in queries(code):
        original = str(node.value)
        if original in seen:
            continue
        seen.add(original)
        holders = Counter(PLACEHOLDER.findall(original))
        compatible = (
            mutant for mutant in sql.mutants(original, whole=True) if Counter(PLACEHOLDER.findall(mutant.text)) == holders
        )
        for index, mutant in enumerate(compatible, 1):
            found.append(
                {
                    "id": f"pysql:{path}:{node.lineno}#{index}",
                    "kind": "pysql",
                    "package": package,
                    "file": path,
                    "line": node.lineno + mutant.line - 1,
                    "function": f"{path}:{node.lineno}",
                    "change": mutant.description,
                    "text": mutant.text,
                    "original": original,
                }
            )
    return found
