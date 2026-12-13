from enum import StrEnum

BROKEN_EXIT = 3


class Kind(StrEnum):
    PYTHON = "python"
    PYSQL = "pysql"
    SQL = "sql"


class Result(StrEnum):
    STARTED = "started"
    KILLED = "killed"
    TIMEOUT = "timeout"
    SURVIVED = "survived"
    SKIPPED = "skipped"
    INVALID = "invalid"
    BROKE = "broke the process"
    UNFINISHED = "unfinished"


class Phase(StrEnum):
    KEPT = "kept"
    REST = "rest"
