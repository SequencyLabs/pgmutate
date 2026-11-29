"""Mutants of a PostgreSQL view, function, or query."""

import re
from dataclasses import dataclass

TOKEN = re.compile(
    r"""
    (?P<space>\s+) | (?P<comment>--[^\n]*|/\*.*?\*/) | (?P<string>'(?:[^']|'')*') | (?P<dollar>\$\w*\$)
  | (?P<param>\$\d+) | (?P<pyparam>%(?:\([^)]*\))?[sbt]) | (?P<word>[A-Za-z_]\w*) | (?P<quoted>"(?:[^"]|"")*")
  | (?P<number>\d+(?:\.\d+)?) | (?P<op>(?:(?!%(?:\([^)]*\))?[sbt])[<>=!:+\-*/|&~^%#@])+) | (?P<punct>.)""",
    re.X | re.S,
)
COMPARISONS = {"=": ["<>"], "<>": ["="], "!=": ["="], "<": ["<=", ">="], "<=": ["<", ">"], ">": [">=", "<="], ">=": [">", "<"]}
WORDS = {"and": "or", "or": "and", "true": "false", "false": "true", "desc": "asc", "asc": "desc", "min": "max", "max": "min", "greatest": "least", "least": "greatest"}
BOUNDS = {"where", "then", "on", "when", "else", "end", "order", "group", "limit", "loop", "if", "elsif", "select", "from", "having", "returning", "into", "using", "union", "join"}


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    start: int

    @property
    def word(self) -> str:
        return self.text.lower() if self.kind == "word" else ""


@dataclass(frozen=True)
class Mutant:
    line: int
    description: str
    text: str


def tokens(text: str) -> list[Token]:
    return [
        Token(kind, m.group(), m.start())
        for m in TOKEN.finditer(text)
        if (kind := m.lastgroup or "punct") not in ("space", "comment")
    ]


def body(found: list[Token]) -> range:
    start = next(
        (i + 1 for i, t in enumerate(found) if t.word == "as" or (t.word == "atomic" and i > 0 and found[i - 1].word == "begin")),
        None,
    )
    if start is None:
        return range(0)
    end = next((i for i, t in enumerate(found) if t.word in ("grant", "revoke") and i > 0 and found[i - 1].text == ";"), len(found))
    return range(start, end)


def operand(found: list[Token], at: int, step: int, inside: range, logical: bool = True) -> int:
    depth, i = 0, at + step
    opens, closes = ("(", ")") if step == 1 else (")", "(")
    while i in inside:
        token = found[i]
        if token.text == opens:
            depth += 1
        elif token.text == closes:
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and (token.word in BOUNDS or (logical and token.word in ("and", "or")) or token.text in (",", ";") or token.kind == "dollar"):
            break
        i += step
    return i - step


def mutants(text: str, whole: bool = False) -> list[Mutant]:
    found = tokens(text)
    inside = range(1, len(found)) if whole else body(found)
    out: list[Mutant] = []

    def swap(first: int, last: int, new: str, description: str) -> None:
        a, b = found[first].start, found[last].start + len(found[last].text)
        if text[a:b] != new:
            out.append(Mutant(text.count("\n", 0, a) + 1, description, text[:a] + new + text[b:]))

    for i in inside:
        token, before = found[i], found[i - 1]
        if token.kind == "op" and token.text in COMPARISONS:
            for new in COMPARISONS[token.text]:
                swap(i, i, new, f"{token.text} -> {new}")
        elif token.kind == "op" and token.text in ("+", "-") and (
            (before.kind in ("word", "number", "param", "quoted") and before.word not in BOUNDS and before.word not in ("and", "or", "return"))
            or before.text == ")"
        ):
            new = "-" if token.text == "+" else "+"
            swap(i, i, new, f"{token.text} -> {new}")
        elif token.kind == "number" and "." not in token.text:
            swap(i, i, str(int(token.text) + 1), f"{token.text} -> {int(token.text) + 1}")
        elif token.kind == "string" and not (i >= 2 and found[i - 2].word == "current_setting"):
            swap(i, i, token.text[:-1] + "X'", f"{token.text} -> {token.text[:-1]}X'")
        elif token.word in WORDS:
            swap(i, i, WORDS[token.word], f"{token.word} -> {WORDS[token.word]}")

        if token.word == "null" and before.word == "is":
            swap(i - 1, i, "is not null", "is null -> is not null")
        elif token.word == "not" and before.word == "is":
            swap(i - 1, i, "is", "is not -> is")
        elif token.word == "not":
            swap(i, i, "", "not dropped")
        elif token.word == "found" and before.word != "not":
            swap(i, i, "not found", "found -> not found")

        if token.word in ("and", "or"):
            left, right = operand(found, i, -1, inside), operand(found, i, 1, inside)
            if left < i and right > i:
                swap(left, i, "", f"left of {token.word} dropped")
                swap(i, right, "", f"right of {token.word} dropped")
        elif token.word in ("where", "if", "elsif"):
            last = operand(found, i, 1, inside, logical=False)
            if last > i:
                new = "true" if token.word == "where" else "false"
                swap(i + 1, last, new, f"{token.word} clause -> {new}")
    return out
