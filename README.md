# pgmutate

This repository is a read-only mirror from our internal codebase. We monitor issues, but we do not accept pull requests here.

`pgmutate` runs mutation tests on Python functions (via `mutmut`), SQL strings passed to `psycopg`, and PostgreSQL views and functions.

Install with `pip install pgmutate`.

## Usage

```bash
pgmutate generate out --config pgmutate.toml
pgmutate run out --config pgmutate.toml --shards 4
pgmutate report out --config pgmutate.toml
```

## Configuration

Save this as `pgmutate.toml`.

```toml
root = "."
sql_package = "db"
sql_globs = ["db/views/*.sql", "db/functions/*.sql"]
sql_schemas = ["public"]
tests = ["tests/"]
[packages]
app = "src"
```

## PostgreSQL fixtures

To mutate `sql_globs` definitions, your test suite must provide three pytest fixtures:

- `url_fixture` (default `postgres`): session-scoped fixture returning a PostgreSQL connection URL string.
- `template_fixture` (default `migrated_template`): session-scoped fixture returning the name of the migrated template database.
- `db_fixture` (default `scratch_db`): function-scoped fixture returning a scratch database URL cloned from that template.

## Limits

- Requires POSIX (`SIGALRM`, `os.killpg`) and synchronous `psycopg.Cursor` (`AsyncCursor` is not wrapped).
- SQL mutations do not remove locks or `FOR UPDATE` clauses.
- Dynamic SQL strings (f-strings, `%`, `.format`) receive no `pysql` mutants.
- PostgreSQL SQLSTATE class 42 errors mark a `pysql` mutant invalid. Class 22 errors count as kills.

## License

Dual-licensed under [MIT](LICENSE-MIT) and [Apache-2.0](LICENSE-APACHE).
