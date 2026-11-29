from pgmutate import sql


def test_tokens_ignore_whitespace_and_comments():
    found = sql.tokens("SELECT /* block */ a -- line\nFROM t WHERE x = 'it''s'")
    assert [(t.kind, t.text) for t in found] == [
        ("word", "SELECT"),
        ("word", "a"),
        ("word", "FROM"),
        ("word", "t"),
        ("word", "WHERE"),
        ("word", "x"),
        ("op", "="),
        ("string", "'it''s'"),
    ]


def test_body_spans_view_function_and_stops_before_grants():
    view_sql = "CREATE OR REPLACE VIEW v AS SELECT 1 WHERE a = 2; GRANT SELECT ON v TO app;"
    found = sql.tokens(view_sql)
    span = sql.body(found)
    words = [found[i].text for i in span]
    assert words[0] == "SELECT"
    assert "GRANT" not in words

    atomic_sql = "CREATE FUNCTION f(x int) RETURNS int BEGIN ATOMIC SELECT x + 1; END; REVOKE ALL ON FUNCTION f FROM PUBLIC;"
    found_atomic = sql.tokens(atomic_sql)
    atomic_words = [found_atomic[i].text for i in sql.body(found_atomic)]
    assert atomic_words[0] == "SELECT"
    assert "REVOKE" not in atomic_words


def test_body_returns_empty_when_no_as_or_begin_atomic():
    found = sql.tokens("SELECT 1 FROM items")
    assert list(sql.body(found)) == []


def test_mutates_comparisons_arithmetic_numbers_strings_and_keywords():
    query = "SELECT min(x) FROM t WHERE a >= 10 AND b = 'ok' AND c + 1 < 5 ORDER BY d DESC"
    generated = sql.mutants(query, whole=True)
    descriptions = {m.description for m in generated}

    assert "min -> max" in descriptions
    assert ">= -> >" in descriptions
    assert ">= -> <" in descriptions
    assert "10 -> 11" in descriptions
    assert "and -> or" in descriptions
    assert "= -> <>" in descriptions
    assert "'ok' -> 'okX'" in descriptions
    assert "+ -> -" in descriptions
    assert "1 -> 2" in descriptions
    assert "< -> <=" in descriptions
    assert "< -> >=" in descriptions
    assert "desc -> asc" in descriptions


def test_skips_unary_minus_floats_and_current_setting_strings():
    query = "SELECT -1, 3.14, current_setting('app.role', true) FROM t WHERE a = 0"
    generated = sql.mutants(query, whole=True)
    descriptions = [m.description for m in generated]

    assert "- -> +" not in descriptions
    assert not any("3.14" in d for d in descriptions)
    assert not any("app.role" in d for d in descriptions)
    assert "true -> false" in descriptions


def test_string_literal_at_index_one_does_not_wrap_around():
    generated = sql.mutants("SELECT 'hello'", whole=True)
    assert any(m.text == "SELECT 'helloX'" for m in generated)


def test_null_not_and_found_mutations():
    fn = (
        "CREATE OR REPLACE FUNCTION f() RETURNS boolean LANGUAGE plpgsql AS $$\n"
        "BEGIN\n"
        "  IF a IS NULL OR b IS NOT NULL THEN\n"
        "    IF NOT FOUND THEN RETURN false; END IF;\n"
        "    IF FOUND THEN RETURN true; END IF;\n"
        "  END IF;\n"
        "END;\n"
        "$$;"
    )
    generated = sql.mutants(fn)
    descriptions = {m.description for m in generated}
    assert "is null -> is not null" in descriptions
    assert "is not -> is" in descriptions
    assert "not dropped" in descriptions
    assert "found -> not found" in descriptions
    assert all("NOT not found" not in m.text for m in generated)


def test_drops_and_or_operands_and_replaces_where_and_if_clauses():
    query = "SELECT id FROM items WHERE (a = 1 OR b = 2) AND c = 3 ORDER BY id"
    generated = sql.mutants(query, whole=True)
    by_desc = {m.description: m.text for m in generated}

    assert "left of or dropped" in by_desc
    assert "right of or dropped" in by_desc
    assert "left of and dropped" in by_desc
    assert "right of and dropped" in by_desc
    assert by_desc["where clause -> true"] == "SELECT id FROM items WHERE true ORDER BY id"


def test_reports_exact_line_numbers():
    query = "SELECT id\nFROM items\nWHERE count > 0"
    generated = sql.mutants(query, whole=True)
    gt_mutant = next(m for m in generated if m.description == "> -> >=")
    assert gt_mutant.line == 3


def test_psycopg_placeholder_without_spaces_still_mutates_comparison():
    found = sql.mutants("SELECT id FROM items WHERE a=%s AND b>=%s", whole=True)
    descriptions = {m.description for m in found}
    assert "= -> <>" in descriptions
    assert ">= -> >" in descriptions
