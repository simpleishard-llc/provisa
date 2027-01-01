# Copyright (c) 2026 Kenneth Stott
# Canary: 5b8e2d71-93c4-4f0a-b6e7-2a1d9c48f305
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent's data widgets with a source of their own, and the page values its filters set
(REQ-2465: ONE CHART WIDGET, TWO SOURCES; A FILTER IS A PAGE VALUE).

A data widget (number, chart, table) draws a part of the agent's answer, or a source the block
names (:class:`agents.contract.Source`): a view or a metric of the model, or a query kept in the
block. With a source it is read when the page opens, without a call to a model, by the rules of any
other query and with the reader's own rights: :func:`statement` makes the SQL it runs and the
values bound to it, and ``api.mcp.tools.run_sql`` runs it as the reader's role, the path the chat's
own run_sql takes.

A page value is never written into the text of a query. A view or a metric is narrowed by it as a
bound parameter: ``WHERE column = $n``, one per filter the block names. A value left empty narrows
nothing (REQ-2465: a filter with no value is no condition). A query kept in a block binds its
``$1``, ``$2``... to the page values it lists, and each of those must have a default, so that the
page opens with every placeholder bound (:func:`sources_refusal`).

The agent is told the page values with each message, and a message changes them through
``update_results`` (``agents.chat_page``); :func:`values_refusal` holds what either side gives to
the filters' types.
"""

# Requirements: REQ-2465, REQ-913

from __future__ import annotations

import itertools
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from provisa.agents.contract import (
    AgentContract,
    AgentResult,
    LayoutBlock,
    Source,
    draws_a_source,
    page_values,
    value_refusal,
)

_DIALECT = "postgres"
#: The column a metric's value is read as (``compiler.metric_expand``: ``metrics.<name>``).
_METRIC_VALUE = "value"
_METRICS = "metrics"


@dataclass(frozen=True)
class Statement:
    """What a data widget runs: its SQL, and the values bound to its ``$1``, ``$2``..."""

    sql: str
    params: list[Any]


def source_of(block: LayoutBlock) -> Source | None:
    """The source ``block`` draws, or None for one that draws a result or no data."""
    if not draws_a_source(block.widget):
        return None
    held = block.parameters.get("source")
    return None if held is None else Source.model_validate(held)


def _read(sql: str) -> exp.Query:
    """A query kept in a block. ValueError when it is not one statement that reads."""
    try:
        # REQ-913: admin-rule the query whoever defines the agent kept in a block, read to count the
        # placeholders its page values are bound to and to name its table; it is run as written.
        parsed = sqlglot.parse(sql, read=_DIALECT)
    except SqlglotError as exc:
        raise ValueError(f"its query could not be read: {exc}") from exc
    if len(parsed) != 1 or not isinstance(parsed[0], exp.Query):
        raise ValueError("its query is one statement that reads")
    return parsed[0]


def _placeholders(sql: str) -> list[int]:
    """The numbers of the ``$n`` placeholders of a query kept in a block, each once, in order."""
    return sorted({int(p.name) for p in _read(sql).find_all(exp.Parameter) if p.name.isdigit()})


def result_name(sql: str, taken: Collection[str]) -> str:
    """What a result of the rows of ``sql`` is called: the table it reads, or ``rows`` where it
    reads none or one whose name holds no letter to start with, numbered where that is ``taken``."""
    table = _read(sql).find(exp.Table)
    words = re.sub(r"[^a-z0-9]+", "_", table.name.lower() if table else "").strip("_")
    name = words if words[:1].isalpha() else "rows"
    numbered = (f"{name}_{n}" for n in itertools.count(2))
    return next(n for n in itertools.chain([name], numbered) if n not in taken)


def opening_source(layout: Sequence[LayoutBlock], result: str) -> Source | None:
    """What a block of ``layout`` that draws ``result`` opens on, or None."""
    drawn = (source_of(b) for b in layout if b.parameters.get("result") == result)
    return next((source for source in drawn if source is not None), None)


def with_answer(
    contract: AgentContract,
    layout: Sequence[LayoutBlock],
    widget: str,
    sql: str,
    question: str,
    result: str | None,
) -> tuple[AgentContract, list[LayoutBlock]]:
    """``contract`` and ``layout`` with an answer added to the page as ``widget`` (REQ-2465): it is
    one of the agent's results, which the conversation changes with the others, and opens on the
    rows of ``sql``. ``result`` names the one it already is; a query added before is the result it
    became then. ValueError when ``sql`` is not one statement that reads."""
    source = Source(kind="query", sql=sql)
    if result is None:
        result = next(
            (
                r.name
                for r in contract.results
                if r.type == "rows" and opening_source(layout, r.name) == source
            ),
            None,
        )
    if result is None:
        returned = contract.returned()
        result = result_name(sql, {r.name for r in returned})
        added = AgentResult(
            name=result,
            type="rows",
            description=f"The rows that answered: {question.strip()} -- A message that asks for "
            "them with other columns, other rows or in another order changes them.",
        )
        contract = AgentContract(ask=contract.ask, results=[*returned, added])
        opening: Source | None = source
    else:
        opening = opening_source(layout, result)
    parameters: dict[str, Any] = {"result": result}
    if opening is not None:
        parameters["source"] = opening.model_dump()
    # With the other results: over the conversation, which holds the one place to type.
    at = next((i for i, b in enumerate(layout) if b.widget == "conversation"), len(layout))
    block = LayoutBlock(widget=widget, parameters=parameters)
    return contract, [*layout[:at], block, *layout[at:]]


def sources_refusal(layout: Sequence[LayoutBlock]) -> str | None:
    """Why the sources of ``layout`` cannot be read when its page opens, or None when they can: a
    query that is not one statement that reads, whose placeholders are not ``$1`` to ``$n`` for
    the ``n`` page values it lists, or that binds a page value with no default."""
    values = page_values(layout)
    for at, block in enumerate(layout, start=1):
        source = source_of(block)
        if source is None or source.kind != "query":
            continue
        try:
            numbers = _placeholders(source.sql)
        except ValueError as exc:
            return f"layout block {at} ({block.widget}) {exc}"
        if numbers != list(range(1, len(source.values) + 1)):
            written = ", ".join(f"${n}" for n in numbers) if numbers else "none"
            return (
                f"layout block {at} ({block.widget}) binds {len(source.values)} page values, and "
                f"its query's placeholders are {written}"
            )
        unset = [v for v in source.values if values[v]["default"] is None]
        if unset:
            return (
                f"layout block {at} ({block.widget}) binds the page value {unset[0]!r}, which has "
                "no default; the page opens with each of its query's placeholders bound"
            )
    return None


def opening_values(layout: Sequence[LayoutBlock]) -> dict[str, Any]:
    """The page values the page opens with: each filter's default (None for one with none)."""
    return {name: held["default"] for name, held in page_values(layout).items()}


def values_in_force(layout: Sequence[LayoutBlock], given: Mapping[str, Any]) -> dict[str, Any]:
    """The page values of ``layout`` with ``given``, checked (:func:`values_refusal`), in the
    place of the ones it opens with. ValueError says why ``given`` cannot be."""
    refusal = values_refusal(layout, given)
    if refusal is not None:
        raise ValueError(refusal)
    return {**opening_values(layout), **given}


def bound_values(layout: Sequence[LayoutBlock]) -> set[str]:
    """The page values a query kept in a block of ``layout`` binds: each always has a value."""
    return {
        name
        for block in layout
        if (source := source_of(block)) is not None and source.kind == "query"
        for name in source.values
    }


def values_refusal(layout: Sequence[LayoutBlock], values: Mapping[str, Any]) -> str | None:
    """Why ``values`` cannot be the page values of ``layout``, or None when they can: each is one
    its filters set, of that filter's type, or None, no value, where no query binds it."""
    declared = page_values(layout)
    bound = bound_values(layout)
    for name, value in values.items():
        held = declared.get(name)
        if held is None:
            known = ", ".join(declared) if declared else "none"
            return f"the page has no value {name!r}; its values are {known}"
        if value is None and name in bound:
            return f"the page value {name!r} is bound in a query of the page, and needs a value"
        if value is None:
            continue
        refusal = value_refusal(held["type"], value, held["options"])
        if refusal is not None:
            return f"the page value {name!r} {refusal}"
    return None


def _bound(
    query: exp.Select, filters: Mapping[str, str], values: Mapping[str, Any]
) -> tuple[exp.Select, list[Any]]:
    """``query`` narrowed by each column of ``filters`` that has a page value, as a bound
    parameter."""
    params: list[Any] = []
    for column, name in filters.items():
        value = values[name]
        if value is None:
            continue  # REQ-2465: a filter with no value narrows nothing
        params.append(value)
        placeholder = exp.Parameter(this=exp.Literal.number(len(params)))
        query = query.where(exp.column(column, quoted=True).eq(placeholder))
    return query, params


def _table(name: str) -> exp.Table:
    """The view a source names as SQL reads it: ``domain.view``, or ``view``."""
    *db, table = name.split(".")
    return exp.table_(table, db=".".join(db) if db else None, quoted=True)


def statement(block: LayoutBlock, values: Mapping[str, Any]) -> Statement:
    """What the data widget ``block``, which draws a source, runs with the page ``values``, every
    one of the page's (:func:`values_in_force`)."""
    source = source_of(block)
    if source is None or source.kind == "entity":
        raise ValueError(f"the {block.widget} block draws no rows of a source of its own")
    if source.kind == "query":
        return Statement(source.sql, [values[v] for v in source.values])
    # A block saved without filters narrows by none (contract: the widget's default, {}).
    filters: Mapping[str, str] = block.parameters.get("filters", {})
    if source.kind == "view":
        query = exp.select(exp.Star()).from_(_table(source.name))
    else:
        columns = [exp.column(c, quoted=True) for c in source.by]
        query = exp.select(*columns, exp.column(_METRIC_VALUE)).from_(
            exp.table_(source.name, db=_METRICS, quoted=True)
        )
    query, params = _bound(query, filters, values)
    return Statement(query.sql(dialect=_DIALECT), params)
