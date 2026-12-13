import json
from pathlib import Path, PurePath

from mutmut.mutation.file_mutation import mutate_file_contents

from pgmutate import cli, generate
from pgmutate.config import Config


def test_starts_maps_functions_async_functions_and_methods():
    code = (
        "def top(x):\n"
        "    return x + 1\n"
        "\n"
        "async def fetch():\n"
        "    return 1\n"
        "\n"
        "class Worker:\n"
        "    def run(self):\n"
        "        return 2\n"
    )
    assert generate.starts(code) == {
        "x_top": 1,
        "x_fetch": 4,
        "xǁWorkerǁrun": 8,
    }


def test_generate_creates_python_pysql_and_sql_mutants_and_restores_cwd(tmp_path: Path):
    pkg_dir = tmp_path / "src" / "demo"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "repo.py").write_text(
        'QUERY = "SELECT id FROM items WHERE active = true"\n'
        "\n"
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n",
        encoding="utf-8",
    )

    sql_dir = tmp_path / "sql"
    sql_dir.mkdir()
    (sql_dir / "active_items.sql").write_text(
        "CREATE OR REPLACE VIEW active_items AS\nSELECT id FROM items WHERE active = true;\n",
        encoding="utf-8",
    )
    (sql_dir / "count_items.sql").write_text(
        "CREATE OR REPLACE FUNCTION count_items() RETURNS int LANGUAGE plpgsql AS $$\n"
        "BEGIN\n"
        "  IF 1 = 1 THEN RETURN 1; END IF;\n"
        "END;\n"
        "$$;\n",
        encoding="utf-8",
    )

    out = tmp_path / "out"
    cwd_before = Path.cwd()
    cfg = Config(
        root=tmp_path,
        packages={"demo": tmp_path / "src"},
        sql_globs=("sql/*.sql",),
        sql_package="db",
    )
    listed = generate.generate(out, cfg)
    assert Path.cwd() == cwd_before

    kinds = {str(m["kind"]) for m in listed}
    assert kinds == {"python", "pysql", "sql"}
    assert (out / "py" / "demo" / "repo.py").is_file()
    assert "__mutmut_" in (out / "py" / "demo" / "repo.py").read_text(encoding="utf-8")

    saved = json.loads((out / "mutants.json").read_text(encoding="utf-8"))
    assert len(saved) == len(listed)

    sql_languages = {m["function"]: m["language"] for m in saved if m["kind"] == "sql"}
    assert sql_languages == {"active_items": "view", "count_items": "plpgsql"}


def test_generate_cli_with_explicit_flags(tmp_path: Path):
    src = tmp_path / "pkg"
    (src / "sample").mkdir(parents=True)
    (src / "sample" / "__init__.py").write_text("def double(n: int) -> int:\n    return n * 2\n", encoding="utf-8")
    out = tmp_path / "out"

    cli.main(["generate", str(out), "--package", f"sample={src}"])
    saved = json.loads((out / "mutants.json").read_text(encoding="utf-8"))
    assert any(m["kind"] == "python" and m["package"] == "sample" for m in saved)


def test_sql_file_mutants_build_records_from_text():
    text = "CREATE OR REPLACE VIEW v AS SELECT id FROM t WHERE a = 1;"
    records = generate._sql_file_mutants("v", "sql/v.sql", text, "db")
    assert [r["id"] for r in records] == [f"v#{n}" for n in range(1, len(records) + 1)]
    assert {r["language"] for r in records} == {"view"}
    assert all(r["original"] == text and r["file"] == "sql/v.sql" for r in records)


def test_file_mutants_build_python_and_pysql_records_from_code(tmp_path: Path, monkeypatch):
    (tmp_path / "src").mkdir()
    monkeypatch.chdir(tmp_path)
    code = 'QUERY = "SELECT id FROM items WHERE active = true"\n\ndef add(a, b):\n    return a + b\n'
    mutated = mutate_file_contents("demo/repo.py", code)
    records = generate._file_mutants("demo", PurePath("demo/repo.py"), "src/demo/repo.py", code, mutated)
    python = [r for r in records if r["kind"] == "python"]
    assert {r["kind"] for r in records} == {"pysql", "python"}
    assert all(r["function"] == "demo.repo.x_add" and r["line"] == 4 for r in python)
    assert any(r["change"] == "-     return a + b / +     return a - b" for r in python)
