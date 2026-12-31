# Copyright (c) 2026 Kenneth Stott
# Canary: 1ca80cd8-9823-4142-9223-fe37e7d84860
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: a call's PostgreSQL name (REQ-2204) is read from a probe of the call, never from the
statement's rendered text.

``_text_name`` is the name as it was read before: off the statement's text, by a pattern over the
call as PostgreSQL writes it. It is the oracle here: every call it named, the probe names the same.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.result_shape import UnnamedCall, _pg_function_name, _pg_spelled_name
from provisa.transpiler.transpile import transpile, transpile_to_duckdb

_HEAD = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:[([]|$)")


def _text_name(node: exp.Func) -> tuple[str, int]:
    written = node.sql(dialect="postgres")
    operand = node.this if isinstance(node.this, exp.Expr) else None
    head = _HEAD.match(written)
    if head is None or (
        operand is not None and written.startswith(operand.sql(dialect="postgres"))
    ):
        return "?column?", 0
    return head.group(1).lower(), 2


def _func_classes() -> list[type[exp.Func]]:
    found: set[type[exp.Func]] = set()
    pending = [exp.Func]
    while pending:
        for sub in pending.pop().__subclasses__():
            if sub not in found:
                found.add(sub)
                pending.append(sub)
    return sorted(found, key=lambda c: c.__name__)


def _instance(cls: type[exp.Func], every_arg: bool) -> exp.Func:
    """A call of ``cls`` over columns: its required arguments, or every argument."""
    args: dict[str, object] = {}
    keys = list(cls.arg_types)
    for key, required in cls.arg_types.items():
        if not (required or every_arg):
            continue
        if key == "expressions" or (cls.is_var_len_args and key == keys[-1]):
            args[key] = [exp.column(f"c_{key}"), exp.column(f"d_{key}")]
        else:
            args[key] = exp.column(f"c_{key}")
    return cls(**args)


def _class_cases() -> list:
    """Each function class over columns, by its required arguments and by every argument. A class
    that cannot take columns (a base class, a call over a table) is no call to name."""
    cases = []
    for cls in _func_classes():
        if cls in (exp.Anonymous, exp.Case):
            continue  # named before a call is: by its own name, and as a CASE
        for every_arg in (False, True):
            try:
                node = _instance(cls, every_arg)
            except (TypeError, ValueError, KeyError, NotImplementedError):
                continue
            label = "all" if every_arg else "required"
            cases.append(pytest.param(node, id=f"{cls.__name__}-{label}"))
    return cases


@pytest.fixture(autouse=True)
def _quiet_sqlglot():
    # sqlglot logs a warning for each call it writes as PostgreSQL with an unsupported argument
    previous = logging.getLogger("sqlglot").level
    logging.getLogger("sqlglot").setLevel(logging.ERROR)
    yield
    logging.getLogger("sqlglot").setLevel(previous)


@pytest.mark.parametrize("node", _class_cases())
def test_every_function_class_named_as_before(node: exp.Func) -> None:
    try:
        written = node.sql(dialect="postgres")
    except Exception:  # noqa: BLE001  sqlglot cannot write it: the probe must raise
        written = ""
    if not written:
        # No PostgreSQL text: the text reading named it ?column?, a guess; the probe raises.
        with pytest.raises(UnnamedCall, match=type(node).__name__):
            _pg_function_name(node)
        return
    assert _pg_function_name(node) == _text_name(node)


#: Calls as a client writes them, each with the literals, keywords, types and JSON paths that
#: decide how PostgreSQL spells it.
_WRITTEN = [
    "string_agg(a, ',')",
    "string_agg(a, ',' ORDER BY b)",
    "bool_and(a)",
    "bool_or(a)",
    "every(a)",
    "date_trunc('day', ts)",
    "date_part('year', ts)",
    "extract(year from ts)",
    "array_agg(a ORDER BY b)",
    "array_length(a, 1)",
    "array_to_string(a, ',')",
    "ARRAY[1, 2]",
    "ARRAY[1] @> ARRAY[2]",
    "ARRAY[1] && ARRAY[2]",
    "lower(a) ~ b",
    "lower(a) ~* b",
    "lower(a) LIKE 'x%'",
    "substring(a from 1 for 2)",
    "substr(a, 1, 2)",
    "position('a' in b)",
    "strpos(a, 'b')",
    "trim(both 'x' from a)",
    "lpad(a, 5, '0')",
    "rpad(a, 5, '0')",
    "regexp_replace(a, 'x', 'y', 'g')",
    "split_part(a, ',', 1)",
    "concat(a)",
    "concat(a, b)",
    "concat_ws(',', a, b)",
    "round(a, 2)",
    "log(10, a)",
    "ln(a)",
    "count(*)",
    "count(DISTINCT a)",
    "percentile_cont(0.5) WITHIN GROUP (ORDER BY a)",
    "row_number() OVER (ORDER BY a)",
    "lead(a, 1) OVER (ORDER BY a)",
    "current_date",
    "current_timestamp",
    "localtimestamp",
    "current_user",
    "current_schema",
    "to_char(ts, 'YYYY')",
    "to_date(a, 'YYYY-MM-DD')",
    "to_timestamp(a)",
    "to_number(a, '999')",
    "make_date(2020, 1, 1)",
    "generate_series(1, 3)",
    "unnest(a)",
    "json_build_object('a', 1)",
    "jsonb_agg(a)",
    "json_extract_path_text(a, 'b')",
    "a -> 'b'",
    "a ->> 'b'",
    "a #> '{b}'",
    "gen_random_uuid()",
    "encode(a, 'hex')",
    "sha256(a)",
    "starts_with(a, 'x')",
    "regexp_like(a, 'x')",
    "cast(a AS int) + 1",
    "coalesce(upper(a), lower(b))",
]

_WRITTEN_CASES = [
    pytest.param(node, id=f"{item}-{type(node).__name__}-{index}")
    for item in _WRITTEN
    for index, node in enumerate(
        sqlglot.parse_one(f"SELECT {item}", read="postgres").find_all(exp.Func)
    )
    if not isinstance(node, exp.Anonymous)
]


@pytest.mark.parametrize("node", _WRITTEN_CASES)
def test_written_calls_named_as_before(node: exp.Func) -> None:
    assert _pg_function_name(node) == _text_name(node)


@pytest.mark.parametrize(
    ("item", "name"),
    [
        ("string_agg(a, ',')", "string_agg"),
        ("bool_and(a)", "bool_and"),
        ("date_trunc('day', ts)", "date_trunc"),
        ("current_date", "current_date"),
        # Named by the call written, which the text of the node read of it does not hold.
        ("now()", "now"),
        ("current_timestamp", "current_timestamp"),
        ("variance(a)", "variance"),
        ("var_samp(a)", "var_samp"),
        ("char_length(a)", "char_length"),
        ("ARRAY[1, 2]", "array"),
        ("lpad(a, 5, '0')", "lpad"),
        ("rpad(a, 5, '0')", "rpad"),
        ("json_extract_path_text(a, 'b')", "json_extract_path_text"),
        ("ARRAY[1] @> ARRAY[2]", "?column?"),
        ("lower(a) ~ b", "?column?"),
        ("a ->> 'b'", "?column?"),
    ],
)
def test_postgres_names(item: str, name: str) -> None:
    (select,) = sqlglot.parse_one(f"SELECT {item}", read="postgres").selects
    assert _pg_function_name(select)[0] == name


def test_a_clock_built_by_its_name_is_the_clock_as_written() -> None:
    """A call of no arguments built by its name is the node its call as written is, by its name."""
    built = exp.func("now", dialect="postgres")
    assert type(built) is exp.CurrentTimestamp
    assert _pg_function_name(built)[0] == "now"


@pytest.mark.parametrize(
    "written",
    [
        lambda sql: transpile_to_duckdb(sql, generated=False),
        lambda sql: transpile(sql, "clickhouse", generated=False),
        lambda sql: transpile(sql, "trino", generated=False),
    ],
    ids=["duckdb", "clickhouse", "trino"],
)
def test_the_clock_of_pg_catalog_is_written_as_the_clock(written: Callable[[str], str]) -> None:
    assert written("SELECT pg_catalog.now() AS v") == written("SELECT now() AS v")


def test_name_comes_from_the_probe_not_the_values() -> None:
    """Two calls that differ only in their values share one probe: the name is the class's and
    its argument shape's, read once."""
    _pg_spelled_name.cache_clear()
    for item in ("string_agg(a, ',')", "string_agg(customer_name, '; ')"):
        (select,) = sqlglot.parse_one(f"SELECT {item}", read="postgres").selects
        assert _pg_function_name(select) == ("string_agg", 2)
    assert _pg_spelled_name.cache_info().misses == 1
