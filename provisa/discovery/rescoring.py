# Copyright (c) 2026 Kenneth Stott
# Canary: 8a4e1f7c-3b62-4d95-9c0e-5f2d7b1a6e38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A second scorer for a discovery run's proposals (REQ-1789): with a Jev key configured, each
proposal the model made is put to Jev as a yes-or-no question, and Jev's calibrated confidence
is shown beside the model's own, which decides which proposals are suggestions.

Jev judges on what it is shown, so each question comes with what a run knows of the two tables
and the two columns (:func:`evidence`): their names, descriptions, tags, the table's role and
column names, the columns' classes and glossary terms. Sample values are not sent: they went to
the model the run's person chose, and Jev is another vendor.

With Key value overlap chosen, the band pairs are put to Jev once more after they are measured
(REQ-1789, amended 2026-11-30): each such question's evidence also carries the pair's measured
overlap (:meth:`provisa.discovery.measure.Measure.statistics`), counts and shares only, and that
informed score decides whether the pair is admitted (:func:`provisa.discovery.runner.judged`).
"""

# Requirements: REQ-413, REQ-1789

from __future__ import annotations

import logging
from typing import Any

from provisa.discovery import context
from provisa.discovery.columns import TableFacts
from provisa.discovery.direction import ColumnRef, Proposal

log = logging.getLogger(__name__)


def _column(tables: dict[int, TableFacts], ref: ColumnRef) -> dict[str, Any]:
    column = tables[ref[0]].column(ref[1])
    assert column is not None, f"table {ref[0]} has no column {ref[1]!r}"
    shown = context.column_context(column)
    shown.pop("sample_values", None)
    return shown


def evidence(found: list[Proposal], tables: dict[int, TableFacts]) -> dict[str, Any]:
    """What Jev is shown for ``found``: each table they name, with its context and the context
    of each of its columns they name, sample values left out."""
    named: dict[int, dict[str, dict[str, Any]]] = {}
    for p in found:
        for ref in (p.start, p.end):
            named.setdefault(ref[0], {})[ref[1]] = _column(tables, ref)
    shown: dict[str, Any] = {
        "tables": [
            {"table": _table(tables[tid]), "columns": list(columns.values())}
            for tid, columns in sorted(named.items())
        ]
    }
    measured = [
        {
            "id": str(i),
            "child": {"table_id": p.start[0], "column": p.start[1]},
            "parent": {"table_id": p.end[0], "column": p.end[1]},
            **p.measure.statistics(),
        }
        for i, p in enumerate(found)
        if p.measure is not None
    ]
    if measured:
        shown["measured_pairs"] = measured
    return shown


def _table(table: TableFacts) -> dict[str, Any]:
    """A table's context as Jev is shown it: its id, and the model's context of it without its
    comparable columns, whose sample values stay with the run's own model."""
    shown = {"id": table.table_id, **context.table_context(table, table.table_name)}
    shown.pop("comparable_columns")
    return shown


def question(index: int, p: Proposal, tables: dict[int, TableFacts]) -> dict[str, Any]:
    """The question one proposal is put as: its tables and columns by name."""
    start, end = tables[p.start[0]], tables[p.end[0]]
    return {
        "id": str(index),
        "type": "noul",
        "instructions": (
            f"Does column '{p.start[1]}' of table '{start.table_name}' (id {start.table_id}) "
            f"refer to column '{p.end[1]}' of table '{end.table_name}' (id {end.table_id}) as "
            "a foreign key refers to the key it names, many-to-one? The state holds each "
            "table's name, description, tags, role and column names, and for each of the two "
            "columns its description, classes, tags and glossary term. The proposing model "
            f"also read sample values of both columns, and reasoned: {p.reasoning}"
            f"{_measured(index, p)}"
        ),
        "criteria": {
            "true": "a real relationship: the first column's values name rows of the second's table",
            "false": "not a real relationship, or the wrong way round",
        },
    }


def _measured(index: int, p: Proposal) -> str:
    """What the question says of a measured pair's overlap (REQ-1789, amended 2026-11-30)."""
    if p.measure is None:
        return ""
    return (
        f" The pair's values were also measured: the state's measured_pairs entry with id "
        f"'{index}' holds the share of the first column's distinct values read that are found "
        "among the second's (child_in_parent), the distinct values read on each side, and "
        "whether the second column's values read are unique (parent_unique). parent_serial "
        "says the second column is a serial key, whole numbers filling nearly all of the range "
        "from its least to its greatest: any column of small whole numbers is found among such "
        "a key, so a high child_in_parent is then no evidence of a relationship (a low one still "
        "rules it out). child_beyond_parent_max counts the first column's distinct values read "
        "that are greater than the second's greatest, and child_distinct_share is the share of "
        "the first column's rows read that are distinct values: near 1 a key's spread, near 0 a "
        "few codes repeated (REQ-413, amended 2026-11-30)."
    )


async def jev_scores(
    found: list[Proposal], tables: dict[int, TableFacts], api_key: str
) -> list[float | None] | None:
    """Jev's confidence for each of ``found``, in order; None for one it gave no answer. None for
    all: the call failed."""
    from provisa.jev.client import evaluate

    questions = [question(i, p, tables) for i, p in enumerate(found)]
    try:
        result = await evaluate(api_key, evidence(found, tables), questions)
    except Exception:
        # REQ-1789 (provisa/jev/decisions.py): the second score is layered on proposals the model
        # has already made, so a failed Jev call keeps them on the model's confidence; a failed
        # informed call leaves band pairs to the measure's score (amended 2026-11-30). It is not
        # silent: the caller counts it (Tally.scoring_failed) and the run's result says so.
        log.warning("Jev could not score %d relationship proposals", len(found), exc_info=True)
        return None
    answers: dict[str, Any] = result["answers"]
    scores: list[float | None] = []
    for i in range(len(found)):
        answer = answers.get(str(i))
        scores.append(None if answer is None else float(answer["noul"]))
    return scores
