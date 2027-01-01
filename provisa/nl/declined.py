# Copyright (c) 2027 Kenneth Stott
# Canary: 21e81abb-a118-404b-adb8-65f7047516b1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A question a query writer cannot answer with what its choice allows (REQ-603): it says so and
why, and writes no nearest query in its place. The answer names the next choice that can, when the
role may use it; the choice is never changed for the person."""

# Requirements: REQ-603, REQ-1400

from __future__ import annotations

import re
from typing import Literal

from provisa.agents.contract import ANY_JOIN, API, QUERY_CHOICES, SQL_CYPHER, QueryChoice

#: What stands in the way: tables no approved relationship joins, something the language cannot
#: express, or data the schema does not hold.
Obstacle = Literal["RELATIONSHIP", "LANGUAGE", "DATA"]

_DECLINED = re.compile(r"CANNOT ANSWER \((RELATIONSHIP|LANGUAGE|DATA)\):\s*(\S.*)", re.DOTALL)

_MEANS: dict[Obstacle, str] = {
    "RELATIONSHIP": "the question needs tables joined that no relationship given here joins: name "
    "them",
    "LANGUAGE": "the language cannot express what the question asks, such as a calculation "
    "between two aggregates: say what",
    "DATA": "no table or column given here holds what the question asks about: say what is missing",
}


def how_to_decline(*obstacles: Obstacle) -> str:
    """What a writer is told of a question it cannot answer, for the ``obstacles`` it can meet."""
    forms = "; ".join(f"'CANNOT ANSWER ({o}): <reason>' when {_MEANS[o]}" for o in obstacles)
    return (
        "Answer the whole question or none of it. Never write a query that answers another "
        "question, leaves out part of this one, or returns rows for the reader to work the answer "
        "out from. When no query can answer it, reply with one line and no query: "
        f"{forms}. The reason is one plain sentence for the person who asked. Whenever a query "
        "can answer the question, write it."
    )


#: Said with the error of an attempt: an error that no query can mend is declined, never evaded.
RETRY = (
    "If no query can answer the whole question without this error, reply with the CANNOT ANSWER "
    "line instead."
)


class CannotAnswer(Exception):
    """A question declined: ``reason`` in the user's terms, and the ``obstacle``."""

    def __init__(self, obstacle: Obstacle, reason: str) -> None:
        super().__init__(reason)
        self.obstacle: Obstacle = obstacle
        self.reason = reason


def declined(reply: str) -> CannotAnswer | None:
    """The decline a writer's ``reply`` is, or None when it is anything else."""
    found = _DECLINED.fullmatch(reply.strip())
    if found is None:
        return None
    return CannotAnswer(found[1], " ".join(found[2].split()))  # type: ignore[arg-type]


def asked_again(said: CannotAnswer) -> str:
    """The one correction a decline is given back with: most questions can be answered."""
    return (
        f"You replied that it cannot be answered: {said.reason} Read the tables, their "
        "relationships and what the language offers once more. If a query can answer the "
        "question, write it. If none can, reply with the same line again."
    )


def next_choice(choice: QueryChoice, obstacle: Obstacle, any_join: bool) -> QueryChoice | None:
    """The next choice after ``choice`` that is not stopped by ``obstacle``, or None when there is
    none the role may use (``any_join``: whether it may bypass approved relationships)."""
    if obstacle == "LANGUAGE" and choice == API:
        return SQL_CYPHER
    if obstacle == "RELATIONSHIP" and choice != ANY_JOIN and any_join:
        return ANY_JOIN
    return None


def with_next_choice(said: CannotAnswer, choice: QueryChoice, any_join: bool) -> str:
    """The reason ``said`` gives, and the choice that can answer where there is one."""
    following = next_choice(choice, said.obstacle, any_join)
    if following is None:
        return said.reason
    can = "can join them" if said.obstacle == "RELATIONSHIP" else "can express it"
    return f"{said.reason.rstrip('.')}. {QUERY_CHOICES[following]} {can}."
