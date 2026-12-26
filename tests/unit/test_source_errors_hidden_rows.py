# Copyright (c) 2026 Kenneth Stott
# Canary: fd32d53d-d03e-42ae-9f00-850defca1012
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a role is told of a failed statement depends on no row it is not served (REQ-2087).

The words told are fixed, and which of them is told is read from nothing a row holds: a DuckDB
error raised as rows are read, the cast type a statement chose by a row's value, Trino's error name
a statement chose, a grouped error's members, a note, the order Spark lists names in. An
administrator is still told why a connection failed.
"""

# Requirements: REQ-2087

from __future__ import annotations

import asyncio
import json
import traceback
from types import SimpleNamespace

import duckdb
import psycopg
import pytest

from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.stage2 import GovernanceContext
from provisa.executor.errors import FederationError
from provisa.security.source_errors import postgres_said, source_errors, spark_said, told
from provisa.transpiler.bind_style import BoundStatement
from tests.helpers import stand_in_plan
from tests.sql_text import validate_sql

_SECRET = "zqsecret"
_LOST = "the connection to the source failed"


def _role(sql: str) -> BoundStatement:
    return BoundStatement(sql, (), None, of_a_role=True)


def _of(module: str, name: str) -> type[Exception]:
    return type(name, (Exception,), {"__module__": module})


def _postgres(sqlstate: str, message: str) -> psycopg.Error:
    info = {ord(b"C"): sqlstate.encode(), ord(b"M"): message.encode()}
    return psycopg.errors.lookup(sqlstate)(message, info=info, encoding="utf-8")


def _shown(exc: BaseException) -> str:
    return "".join(traceback.format_exception(exc))


# -- C: DuckDB's bound class, raised as rows are read ---------------------------------------------


def _duckdb_raised(sql: str, value: str) -> Exception:
    with duckdb.connect() as connection:
        connection.execute("CREATE TABLE t AS SELECT ? AS note", [value])
        with pytest.raises(duckdb.Error) as raised, source_errors(_role(sql)):
            connection.execute(sql).fetchall()
    return raised.value


@pytest.mark.parametrize(
    "value",
    [_SECRET, f'{_SECRET} violates unique constraint "uq_{_SECRET}"', "overflow", "x' to INT"],
)
def test_a_json_path_read_from_a_row_is_told_by_its_condition(value):
    sql = "SELECT t.note FROM t CROSS JOIN LATERAL json_each('{}', '$' || t.note) j"
    said = _duckdb_raised(sql, value)
    assert str(said) == "Binder Error: JSON path error"
    assert _SECRET not in _shown(said)


def test_a_limit_computed_from_a_row_is_told_by_its_condition():
    sql = "SELECT 1 LIMIT (SELECT 9223372036854775000 + length(note) FROM t)"
    said = _duckdb_raised(sql, "abcdefg")
    assert str(said) == "Binder Error: the value of LIMIT or OFFSET is past its maximum"
    assert "9223372036854775007" not in _shown(said)


def test_a_json_path_error_in_a_later_batch_is_told_by_its_condition():
    from provisa.executor.drivers.duckdb_arrow import answered_batches
    from provisa.security.source_errors import SourceBatches

    def reader():
        yield "a batch"
        raise OSError(f"Binder Error: JSON path error near '{_SECRET} violates unique constraint'")

    batches = SourceBatches(answered_batches(reader()), None)
    assert next(batches) == "a batch"
    with pytest.raises(duckdb.BinderException) as raised:
        next(batches)
    assert str(raised.value) == "Binder Error: JSON path error"
    assert _SECRET not in _shown(raised.value)


def test_a_column_the_statement_names_is_still_told_whole():
    said = _duckdb_raised("SELECT nope FROM t", _SECRET)
    assert str(said).startswith('Binder Error: Referenced column "nope" not found')


# -- H: no cast type told to a role ---------------------------------------------------------------

_TYPED = [
    (
        "22P02",
        f'invalid input syntax for type integer: "{_SECRET}"',
        "a value could not be converted",
    ),
    ("22P02", f'invalid input syntax for type uuid: "{_SECRET}"', "a value could not be converted"),
    ("22007", f'invalid input syntax for type date: "{_SECRET}"', "a value could not be converted"),
    ("22003", "smallint out of range", "value out of range"),
    ("22003", "bigint out of range", "value out of range"),
    ("22008", "timestamp out of range", "value out of range"),
    ("22001", "value too long for type character varying(3)", "string data right truncation"),
    ("22P02", f'invalid input value for enum mood: "{_SECRET}"', "a value could not be converted"),
    ("22P02", f'malformed range literal: "{_SECRET}"', "a value could not be converted"),
    ("22023", "cannot cast jsonb string to type integer", "invalid parameter value"),
]


@pytest.mark.parametrize(("sqlstate", "message", "said"), _TYPED)
def test_a_role_is_told_no_type_a_value_could_not_be_converted_to(sqlstate, message, said):
    statement = _role("SELECT id FROM t WHERE CAST(note AS int) > 0 OR CAST(note AS date) IS NULL")
    told_role = str(told(_postgres(sqlstate, message), statement))
    assert told_role.startswith(said)
    assert postgres_said({b"C": sqlstate, b"M": message}, statement) == told_role
    for word in ("integer", "uuid", "date", "smallint", "bigint", "timestamp", "varying", "enum"):
        assert word not in told_role.replace("SQLSTATE", "")
    assert _SECRET not in told_role


#: PostgreSQL's messages of a value, several under one SQLSTATE, as a cast of a row's value to
#: one type or another raises them.
_ONE_STATE = {
    "22P02": [
        'invalid input syntax for type integer: "z"',
        'invalid input syntax for type uuid: "z"',
        '"z" is not a valid binary digit',
        'malformed array literal: "z"',
        'invalid input value for enum mood: "z"',
    ],
    "22003": [
        "smallint out of range",
        "integer out of range",
        "numeric field overflow",
        "value overflows numeric format",
        '"1e400" is out of range for type double precision',
        'value "99999999999" is out of range for type integer',
    ],
    "22008": ["timestamp out of range", "date/time field value out of range"],
    "22007": ['invalid input syntax for type date: "z"', 'invalid input syntax for type time: "z"'],
    "2201E": ["cannot take logarithm of zero", "cannot take logarithm of a negative number"],
}


@pytest.mark.parametrize("sqlstate", sorted(_ONE_STATE))
def test_a_role_is_told_one_text_for_each_sqlstate_of_a_value(sqlstate):
    statement = _role("SELECT id FROM t WHERE CAST(note AS int) > 0 OR CAST(note AS bit) = '1'")
    said = set()
    for message in _ONE_STATE[sqlstate]:
        said.add(str(told(_postgres(sqlstate, message), statement)))
        said.add(postgres_said({b"C": sqlstate, b"M": message}, statement))
    assert len(said) == 1, said


def test_one_cast_type_or_many_a_role_is_told_the_same():
    message = 'invalid input syntax for type integer: "x"'
    one = told(_postgres("22P02", message), _role("SELECT CAST(note AS int) FROM t"))
    many = told(_postgres("22P02", message), _role("SELECT CAST(note AS int), note::date FROM t"))
    assert str(one) == str(many) == "a value could not be converted"


def test_provisas_own_statement_is_told_no_type_either():
    """A statement of Provisa's own can cast a value it read too: the type is told to none."""
    for type_ in ("integer", "uuid"):
        said = told(_postgres("22P02", f'invalid input syntax for type {type_}: "x"'))
        assert str(said) == "a value could not be converted"


# -- D: Trino's fail of two arguments, Oracle's number --------------------------------------------


def _gov() -> GovernanceContext:
    return GovernanceContext(
        rls_rules={},
        masking_rules={},
        visible_columns={1: frozenset({"id", "note"})},
        table_map={"bank.people": 1},
        all_columns={1: [("id", "integer"), ("note", "varchar")]},
        limit_ceiling=None,
        sample_size=None,
    )


def _violations(sql: str) -> list[str]:
    role = {"id": "teller", "capabilities": [], "domain_access": ["*"]}
    found = validate_sql(
        sql, CompilationContext(), _gov(), role, [], bypass_relationship_guard=True
    )
    return [v.code for v in found]


@pytest.mark.parametrize(
    "call",
    ["fail(1, 'line 1:1: ' || note)", "FAIL(44, note)", '"fail"(1, note)', "fail(1, note, 2)"],
)
def test_a_fail_that_names_its_error_is_refused_by_name(call):
    assert "V007" in _violations(f"SELECT id FROM bank.people WHERE {call} IS NULL")


def test_a_fail_of_one_argument_is_served():
    assert "V007" not in _violations("SELECT id FROM bank.people WHERE fail(note) IS NULL")


@pytest.mark.parametrize("module", ["some_driver.errors", "psycopg.errors", "pymysql.err"])
def test_oracles_number_is_read_of_no_other_driver(module):
    said = str(told(_of(module, "DatabaseError")("ORA-77777: x"), _role("SELECT a FROM t")))
    assert "77777" not in said


def test_oracles_number_is_read_of_oracles_driver():
    said = str(told(_of("oracledb.exceptions", "DatabaseError")("ORA-01476: x"), _role("SELECT 1")))
    assert said.startswith("ORA-01476: ")


def test_trinos_name_a_client_could_choose_is_told_as_generic():
    raised = FederationError("USER_ERROR", "GENERIC_USER_ERROR", f"line 1:1: {_SECRET}", "q")
    assert _SECRET not in str(told(raised, _role("SELECT a FROM t")))


# -- E: grouped errors ----------------------------------------------------------------------------


def _leaking() -> Exception:
    return _of("some_driver.errors", "IntegrityError")(
        1062, f"Duplicate entry '{_SECRET}' for key 'people.uq_people'"
    )


def test_each_member_of_a_raised_group_is_told():
    group = ExceptionGroup("connects failed", [_leaking(), OSError(61, "Connection refused")])
    said = told(group)
    assert isinstance(said, ExceptionGroup) and len(said.exceptions) == 2
    assert "uq_people" in str(said.exceptions[0])
    assert _SECRET not in _shown(said)


def test_a_nested_group_is_told():
    said = told(ExceptionGroup("outer", [ExceptionGroup("inner", [_leaking()])]))
    assert _SECRET not in _shown(said)


def test_a_group_as_cause_or_context_is_told():
    for link in ("__cause__", "__context__"):
        own = RuntimeError("the load failed")
        setattr(own, link, ExceptionGroup("g", [_leaking()]))
        assert told(own) is own
        assert _SECRET not in _shown(own)


def test_a_member_of_provisas_own_whose_cause_is_a_databases_is_told():
    own = RuntimeError("the load failed")
    own.__cause__ = _leaking()
    said = told(ExceptionGroup("g", [own]))
    assert _SECRET not in _shown(said)


def test_a_group_raised_under_source_errors_holds_no_value():
    with pytest.raises(ExceptionGroup) as raised, source_errors():
        raise ExceptionGroup("g", [_leaking()])
    assert _SECRET not in _shown(raised.value)


def test_a_group_that_is_its_own_cause_is_told_once():
    group = ExceptionGroup("g", [_leaking()])
    group.__cause__ = group
    assert _SECRET not in _shown(told(group))


@pytest.mark.parametrize("link", ["__cause__", "__context__"])
def test_a_member_raised_from_its_own_group_leads_to_the_group_told(link):
    own = RuntimeError("the load failed")
    group = ExceptionGroup("g", [_leaking(), own])
    setattr(own, link, group)
    said = told(group)
    assert getattr(said.exceptions[1], link) is said
    assert _SECRET not in _shown(said)


@pytest.mark.parametrize("link", ["__cause__", "__context__"])
def test_a_base_exception_group_as_cause_or_context_is_told(link):
    own = RuntimeError("the load failed")
    setattr(own, link, BaseExceptionGroup("g", [_leaking(), KeyboardInterrupt()]))
    assert told(own) is own
    assert isinstance(getattr(own, link), BaseExceptionGroup)
    assert _SECRET not in _shown(own)


def test_a_base_exception_group_nested_in_one_is_told():
    inner = BaseExceptionGroup("inner", [_leaking(), KeyboardInterrupt()])
    own = RuntimeError("the load failed")
    own.__cause__ = BaseExceptionGroup("outer", [inner, KeyboardInterrupt()])
    told(own)
    assert _SECRET not in _shown(own)


# -- F: notes -------------------------------------------------------------------------------------


def test_a_note_on_an_error_told_as_it_is_is_dropped():
    bound = duckdb.BinderException('Binder Error: Referenced column "nope" not found')
    bound.add_note(_SECRET)
    assert told(bound) is bound
    assert _SECRET not in _shown(bound)


def test_a_note_on_provisas_own_error_and_its_cause_is_dropped():
    own = RuntimeError("the load failed")
    own.add_note(_SECRET)
    cause = RuntimeError("an earlier step failed")
    cause.add_note(_SECRET)
    own.__cause__ = cause
    assert told(own) is own
    assert _SECRET not in _shown(own)


def test_a_note_on_a_group_and_its_members_is_dropped():
    member = RuntimeError("one")
    member.add_note(_SECRET)
    group = ExceptionGroup("g", [member])
    group.add_note(_SECRET)
    assert _SECRET not in _shown(told(group))


# -- G: Spark's names in the statement's order ----------------------------------------------------


@pytest.mark.parametrize("order", [("z", "q", "s"), ("s", "q", "z"), ("q", "s", "z")])
def test_sparks_names_are_told_in_the_statements_order(order):
    details = "[UNRESOLVED_COLUMN] " + " ".join(f"`{name}`" for name in order)
    said = spark_said("INTERNAL", details, "SELECT s, q, z FROM t")
    assert said == "[UNRESOLVED_COLUMN] `s`, `q`, `z`"


# -- what an administrator is told of a connection ------------------------------------------------


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (
            'connection failed: FATAL:  database "sales" does not exist',
            "the database does not exist",
        ),
        (
            'connection failed: FATAL:  no pg_hba.conf entry for host "10.0.0.1", user "u", '
            'database "d", no encryption',
            "no pg_hba.conf entry allows the connection",
        ),
        ('connection failed: FATAL:  role "u" does not exist', "the role does not exist"),
        (
            "connection failed: FATAL:  the database system is starting up",
            "the server is starting up",
        ),
    ],
)
def test_an_administrator_is_told_why_a_connection_failed(text, reason):
    said = str(told(psycopg.OperationalError(text)))
    assert said == f"{_LOST}: {reason}"


# -- Cypher over HTTP: the compiled SQL -----------------------------------------------------------


def _cypher_failure(monkeypatch, error: BaseException, *, sql_shown: bool) -> dict:
    import provisa.pgwire._pipeline as pipeline
    from provisa.api.rest.cypher_router import _run_plan

    async def _refused(_plan, _state):
        raise error

    class _Engine:
        name = "duckdb"

        def refusal_of(self, _exc):
            return None

        def classify_error(self, _exc):
            return "other"

    monkeypatch.setattr(pipeline, "_execute_plan", _refused)
    monkeypatch.setattr(pipeline, "require_governed_plan", lambda _plan: None)
    monkeypatch.setattr("provisa.api.app.state", SimpleNamespace(federation_engine=_Engine()))
    plan = stand_in_plan(physical_sql=f"SELECT id FROM people WHERE note <> '{_SECRET}'")
    answered = asyncio.run(
        _run_plan(plan, SimpleNamespace(federation_engine=_Engine()), sql_shown=sql_shown)
    )
    return json.loads(bytes(answered.body))


def test_a_failed_cypher_answer_holds_no_sql_for_a_role_that_may_not_read_it(monkeypatch):
    body = _cypher_failure(monkeypatch, RuntimeError("engine failed"), sql_shown=False)
    assert "sql" not in body
    assert _SECRET not in json.dumps(body)


def test_a_failed_cypher_answer_holds_the_sql_for_a_role_that_may_read_it(monkeypatch):
    body = _cypher_failure(monkeypatch, RuntimeError("engine failed"), sql_shown=True)
    assert _SECRET in body["sql"]


@pytest.mark.parametrize(("capabilities", "shown"), [(["query_development"], True), ([], False)])
def test_whether_a_role_may_read_sql_is_its_query_development_right(capabilities, shown):
    from provisa.api.rest.cypher_router import sql_shown_to

    state = SimpleNamespace(roles={"r": {"id": "r", "capabilities": capabilities}})
    assert sql_shown_to(state, "r") is shown
