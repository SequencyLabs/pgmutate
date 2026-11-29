from pgmutate import pysql


def test_queries_finds_sql_literals_and_skips_docstrings_fstrings_and_short_strings():
    code = '''"""SELECT id FROM items WHERE active = true"""

SHORT = "SELECT 1 FROM t"
GOOD = "SELECT id FROM items WHERE active = true AND qty > 0"

def fetch(table: str) -> str:
    """DELETE FROM items WHERE expired = true"""
    dynamic = f"SELECT id FROM {table} WHERE active = true"
    return dynamic
'''
    found = pysql.queries(code)
    assert [node.value for node in found] == [
        "SELECT id FROM items WHERE active = true AND qty > 0",
    ]


def test_mutants_preserves_placeholder_multiset():
    code = 'SQL = "SELECT id FROM items WHERE owner_id = %s AND status = %s"\n'
    generated = pysql.mutants("app/repo.py", code, "app")
    assert generated
    descriptions = {str(m["change"]) for m in generated}

    assert "= -> <>" in descriptions
    assert "and -> or" in descriptions
    assert "left of and dropped" not in descriptions
    assert "right of and dropped" not in descriptions
    assert "where clause -> true" not in descriptions


def test_mutants_deduplicates_identical_literals_and_tracks_lines():
    code = (
        "def a():\n"
        '    return (\n'
        '        "SELECT id\\n"\n'
        '        "FROM items\\n"\n'
        '        "WHERE active = true"\n'
        "    )\n"
        "\n"
        "def b():\n"
        '    return "SELECT id\\nFROM items\\nWHERE active = true"\n'
    )
    generated = pysql.mutants("app/queries.py", code, "app")
    ids = [str(m["id"]) for m in generated]
    assert ids
    assert all(mid.startswith("pysql:app/queries.py:3#") for mid in ids)
    eq_mutant = next(m for m in generated if m["change"] == "= -> <>")
    assert eq_mutant["line"] == 5
    assert eq_mutant["package"] == "app"
    assert eq_mutant["kind"] == "pysql"
