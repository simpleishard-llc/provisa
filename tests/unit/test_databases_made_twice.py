# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 2c185307-9616-485e-81ef-b6a1720ad3c8
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A test file's tests are not one after another on their worker, nor all on one (unit-tests.yml runs
xdist's worksteal): a worker that took another file's tests in between sets this file's module
fixtures up a second time, in the same process and on the same embedded PostgreSQL.

A database of one fixed name is then made twice. In run 51747317507 the second making found 34
sessions of the first still open and failed 59 tests of test_mutation_answers_by_role.py."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import psycopg
import pytest

from tests.embedded_pg import own_database
from tests.governed_pg import governed_database

_UNIT = Path(__file__).resolve().parent


def test_a_governed_database_is_made_again_while_the_first_is_in_use(embedded_postgres):
    first = governed_database(embedded_postgres, "made_twice")
    with psycopg.connect(first.dsn) as held:
        second = governed_database(embedded_postgres, "made_twice")
        with psycopg.connect(second.dsn) as conn:
            assert conn.execute("SELECT current_database()").fetchone() == (second.database,)
        assert held.execute("SELECT current_database()").fetchone() == (first.database,)
    assert first.database != second.database


def test_a_files_own_database_is_made_again_while_the_first_is_in_use_and_goes(embedded_postgres):
    def held() -> set[str]:
        with psycopg.connect(embedded_postgres.dsn()) as conn:
            return {name for (name,) in conn.execute("SELECT datname FROM pg_database")}

    with own_database(embedded_postgres, "made_twice") as first:
        with psycopg.connect(embedded_postgres.dsn(first)):
            with own_database(embedded_postgres, "made_twice") as second:
                assert first != second and {first, second} <= held()
    assert not {first, second} & held()


#: PostgreSQL's CREATE DATABASE takes no IF NOT EXISTS, so one that has it is ClickHouse's.
_CREATE = re.compile(r'\s*CREATE\s+DATABASE\s+(?!IF\b)"?([^\s"]*)', re.IGNORECASE)
_NAME = "\0"


def _constants(tree: ast.Module) -> set[str]:
    """The module's own names for a string that is the same in every process."""
    return {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def _on_its_own_server(tree: ast.Module, source: str) -> bool:
    """A file that starts its server itself and never takes the worker's: no other set-up's
    database is on it."""
    return "embedded_postgres" not in source and any(
        isinstance(node, ast.Call)
        and ast.unparse(node.func) in ("start_local_postgres", "cp.start")
        for node in ast.walk(tree)
    )


def _fixed_databases(source: str) -> list[int]:
    """The lines of ``source`` that run CREATE DATABASE with the same name each time."""
    tree = ast.parse(source)
    if _on_its_own_server(tree, source):
        return []
    constants = _constants(tree)
    found = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        if ast.unparse(call.func).rpartition(".")[2] not in (
            "execute",
            "exec_driver_sql",
            "_admin",
        ):
            continue
        parts = [p for argument in call.args for p in ast.walk(argument)]
        pieces = {id(v) for p in parts if isinstance(p, ast.JoinedStr) for v in p.values}
        for part in parts:
            if id(part) in pieces:
                continue
            if isinstance(part, ast.JoinedStr):
                text = "".join(
                    str(value.value)
                    if isinstance(value, ast.Constant)
                    else "fixed"
                    if isinstance(value, ast.FormattedValue)
                    and isinstance(value.value, ast.Name)
                    and value.value.id in constants
                    else _NAME
                    for value in part.values
                )
            elif isinstance(part, ast.Constant) and isinstance(part.value, str):
                text = part.value
            else:
                continue
            made = _CREATE.match(text)
            # ``{}`` is where psycopg's sql.SQL puts a name.
            if made and made[1] and _NAME not in made[1] and made[1] != "{}":
                found.append(part.lineno)
    return sorted(set(found))


@pytest.mark.parametrize(
    ("statement", "refused"),
    [
        ('conn.execute("CREATE DATABASE like_escape")', True),
        ("conn.execute(f'CREATE DATABASE \"{_DB}\"')", True),
        ("conn.execute(f'CREATE DATABASE {_DB}_copy')", True),
        ("_admin(pg, f'CREATE DATABASE \"{_DB}\"')", True),
        ("conn.execute(sa.text(f'CREATE DATABASE {_DB}'))", True),
        ("conn.execute(f'CREATE DATABASE \"{name}\"')", False),
        ("conn.execute(f'CREATE DATABASE nested_{name}')", False),
        ('conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))', False),
        ('client.execute("CREATE DATABASE IF NOT EXISTS public")', False),
        ("start_local_postgres(); conn.execute('CREATE DATABASE sidecar')", False),
        ("start_local_postgres(embedded_postgres); conn.execute('CREATE DATABASE x')", True),
    ],
)
def test_the_guard_refuses_a_fixed_name_and_no_other(statement, refused):
    source = f'_DB = "logical_feed"\ndef made(conn, name):\n    {statement}\n'
    assert _fixed_databases(source) == ([3] if refused else [])


def test_no_unit_test_makes_a_database_of_a_fixed_name():
    """Such a name fails the second set-up of a file's fixture on one worker, as above."""
    fixed = [
        f"{path.relative_to(_UNIT.parents[1])}:{line}"
        for path in sorted(_UNIT.rglob("*.py"))
        if "CREATE DATABASE" in (source := path.read_text())
        for line in _fixed_databases(source)
    ]
    assert not fixed, (
        "make the database with tests/embedded_pg.py own_database (or tests/governed_pg.py "
        f"governed_database), which names each one anew: {fixed}"
    )
