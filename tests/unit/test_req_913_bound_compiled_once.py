# Copyright (c) 2026 Kenneth Stott
# Canary: 6d2b8f41-3e7c-4a95-b0d6-1c9e4f7a2b58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913, REQ-1877: a kept statement is written for its driver's bind style once. A repeated
request binds its own values into that written statement: it tokenizes no SQL and copies no
tree. A style that writes a value into the text (inline literals, a type named from the value,
EXECUTE IMMEDIATE's literals) is written per request, from its own copy."""

# Requirements: REQ-913, REQ-1877

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
import sqlglot
from sqlglot.expressions import Expression
from sqlglot.tokens import Tokenizer

from provisa.transpiler import bind_style
from provisa.transpiler.bind_style import BindStyle, bound_text
from provisa.transpiler.transpile import Lowered, lowered_statement

_SQL = "SELECT a FROM t WHERE b = $2 AND c = $1 AND d LIKE 'x%' LIMIT $3"


@contextmanager
def _sqlglot_work() -> Iterator[list[str]]:
    """Each tokenization and tree copy made inside the block."""
    calls: list[str] = []
    real_tokenize, real_copy = Tokenizer.tokenize, Expression.__deepcopy__

    def tokenize(self, sql):  # type: ignore[no-untyped-def]
        calls.append("tokenize")
        return real_tokenize(self, sql)

    def deepcopy(self, memo):  # type: ignore[no-untyped-def]
        calls.append("copy")
        return real_copy(self, memo)

    Tokenizer.tokenize = tokenize  # type: ignore[method-assign]
    Expression.__deepcopy__ = deepcopy  # type: ignore[method-assign]
    try:
        yield calls
    finally:
        Tokenizer.tokenize = real_tokenize  # type: ignore[method-assign]
        Expression.__deepcopy__ = real_copy  # type: ignore[method-assign]


def _fresh(lowered: Lowered, style: BindStyle, values: list[object]):  # noqa: ANN202
    """The statement as one render from a copy of the tree writes it."""
    return bound_text(lowered.tree.copy(), lowered.dialect, lowered.identify, style, values)


@pytest.mark.parametrize(
    ("dialect", "style"),
    [
        ("postgres", bind_style.PYFORMAT),
        ("mysql", bind_style.FORMAT),
        ("trino", bind_style.QMARK),
        ("oracle", bind_style.NUMERIC),
        ("duckdb", bind_style.DOLLAR),
        ("duckdb", bind_style.DIALECT),
        ("postgres", bind_style.NAMED),
    ],
)
def test_a_repeated_request_binds_into_the_statement_written_once(
    dialect: str, style: BindStyle
) -> None:
    lowered = lowered_statement(_SQL, dialect, generated=False)
    first = lowered.bound(style, [1, "b", 10])
    with _sqlglot_work() as calls:
        repeats = [lowered.bound(style, [n, f"v{n}", n + 100]) for n in range(5)]
    assert calls == []
    for n, bound in enumerate(repeats):
        fresh = _fresh(lowered, style, [n, f"v{n}", n + 100])
        assert (bound.text, bound.values, bound.style) == (fresh.text, fresh.values, fresh.style)
        assert bound.text == first.text


def test_the_engine_tree_kept_by_a_plan_is_written_once_across_its_requests() -> None:
    """The ENGINE terminal wraps the plan's kept physical tree in a new ``Lowered`` per request
    (``EngineBackend.bound_physical``): the statement written for it is still the tree's own."""
    tree = sqlglot.parse_one("SELECT a FROM t WHERE b = $1 LIMIT $2", read="duckdb")
    Lowered(tree, "duckdb").bound(bind_style.DIALECT, ["x", 5])
    with _sqlglot_work() as calls:
        bound = Lowered(tree, "duckdb").bound(bind_style.DIALECT, ["y", 6])
    assert calls == []
    assert (bound.text, bound.values) == ("SELECT a FROM t WHERE b = $1 LIMIT $2", ("y", 6))


def test_a_statement_with_no_values_is_written_once_and_binds_none() -> None:
    lowered = lowered_statement("SELECT a FROM t WHERE d LIKE 'x%'", "postgres", generated=False)
    lowered.bound(bind_style.PYFORMAT, [])
    with _sqlglot_work() as calls:
        bound = lowered.bound(bind_style.PYFORMAT, [])
    assert calls == []
    assert (bound.text, bound.values, bound.style) == (
        "SELECT a FROM t WHERE d LIKE 'x%'",  # run unformatted: the % is not doubled
        (),
        None,
    )


def test_another_count_of_values_is_written_for_that_count() -> None:
    lowered = lowered_statement("SELECT a FROM t WHERE b = $1", "postgres", generated=False)
    lowered.bound(bind_style.PYFORMAT, [1])
    with pytest.raises(Exception, match=r"placeholder \$1 has no value"):
        lowered.bound(bind_style.PYFORMAT, [])


@pytest.mark.parametrize(
    "style",
    [bind_style.INLINE, bind_style.clickhouse_typed(lambda v: type(v).__name__)],
    ids=["inline", "typed"],
)
def test_a_style_writing_its_values_into_the_text_writes_each_requests_own(
    style: BindStyle,
) -> None:
    lowered = lowered_statement("SELECT a FROM t WHERE b = $1", "duckdb", generated=False)
    first = lowered.bound(style, ["x"])
    second = lowered.bound(style, [7])
    assert first.text != second.text
    assert (second.text, second.values) == (
        _fresh(lowered, style, [7]).text,
        _fresh(lowered, style, [7]).values,
    )


def test_a_wrapped_statement_is_written_inside_its_wrapper() -> None:
    lowered = lowered_statement("SELECT a FROM t WHERE b = $1", "duckdb", generated=False)
    plain = lowered.bound(bind_style.DIALECT, [1])
    explained = lowered.bound(
        bind_style.DIALECT, [1], wrap=lambda t: bind_style.explained(t, "EXPLAIN ", analyze=False)
    )
    assert explained.text == "EXPLAIN " + plain.text
    assert (
        plain.wrapped(lambda t: bind_style.explained(t, "EXPLAIN ", analyze=False)).text
        == explained.text
    )
