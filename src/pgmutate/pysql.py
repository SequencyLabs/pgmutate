import ast
import re
from collections import Counter

from pgmutate import sql
from pgmutate.records import Kind

QUERY = re.compile(r"\b(select|insert\s+into|update\s+\w+\s+set|delete\s+from|with\s+\w+\s+as)\b", re.I)
PLACEHOLDER = re.compile(r"%(?:\([^)]*\))?[sbt]")
MIN_LENGTH = 25


def queries(code: str) -> list[ast.Constant]:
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
                    "kind": Kind.PYSQL,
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
