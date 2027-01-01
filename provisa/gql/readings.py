# Copyright (c) 2026 Kenneth Stott
# Canary: dd5c04cc-328d-40cc-80d1-de706f4e95e7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ReadingsMixin — a stage of a statement over hops several relationships serve.

A stage is the MATCHes up to a WITH or the RETURN, and that clause. A hop several relationships
serve is one edge of each (#417, #418): the stage is read once per combination of one relationship
for each such hop, whole, so a reading holds the joins, properties and paths of the relationships it
reads and of no other; the readings are put together with UNION ALL.

A clause that combines rows (an aggregate; a WITH with DISTINCT, ORDER BY, SKIP or LIMIT) combines
those of every reading: the stage first carries what the clause reads of each row, as a WITH written
before it would, and the clause reads the rows put together.

An OPTIONAL MATCH matches where any of its readings does: a reading but the first holds only the
rows it matched, and the first holds a row that matched nothing only where no other matches it.

Mixed into _Translator; relies on its state (__init__) and its stage builders.
"""

from __future__ import annotations

import copy
import itertools
from collections.abc import Iterator
from dataclasses import dataclass, fields, is_dataclass
from typing import TYPE_CHECKING, Any, Callable, cast

import sqlglot.expressions as exp

from provisa.gql.expr_ast import AxiomObject, Literal, MapProjection, Variable
from provisa.gql.group_by import _has_aggregate
from provisa.gql.ir import (
    CallSubquery,
    CypherAST,
    MatchStep,
    NodePattern,
    PathFunction,
    ProcedureCall,
    RelPattern,
    ReturnItem,
    TriplePattern,
    UnwindClause,
    WithClause,
)
from provisa.gql.translator_helpers import _join_alias, one_row_condition
from provisa.gql.translator_types import CypherTranslateError

# Requirements: REQ-345, REQ-347, REQ-348
from provisa.gql.written_walk import reads_itself, with_walks

if TYPE_CHECKING:
    from provisa.gql.translator import _Translator

#: What each variable a WITH carries is known to be (_update_var_table_for_with). A reading whose
#: relationship has not the property a variable is bound to knows nothing of it (it is null there).
_KNOWN_BY_NAME = (
    "_graph_vars",
    "_temporal_kinds",
    "_temporal_zones",
    "_element_list_vars",
    "_element_vars",
    "_element_list_labels",
)
_KNOWN_NAMES = (
    "_text_vars",
    "_list_vars",
    "_json_list_vars",
    "_json_list_lists",
    "_json_value_vars",
    "_session_json_vars",
    "_map_key_maps",
)


@dataclass
class OptionalStep:
    """An OPTIONAL MATCH over a hop several relationships serve, as one reading reads it."""

    #: Which of the reading's choices (_Translator._choice) are its hops'.
    picks: list[int]
    #: The names its joins are read under.
    aliases: set[str]
    #: Where the reading matched it, and the first of its joins, which matches only where the
    #: whole pattern does (_optional_step_matches_whole). None for one read from the outer row a
    #: CALL body goes on from: its first table is the body's FROM, so the body has no row it
    #: matched nothing for, and the CALL's own outer join answers one.
    unmatched: tuple[exp.Expression, dict] | None  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__


@dataclass
class StageRows:
    """The rows one reading of a stage reads, and what it selects of them."""

    from_clause: exp.Expression | None  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    joins: list[dict]
    where: exp.Expression | None  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    #: Its select list; one per template triple for a CONSTRUCT.
    selects: list[list[exp.Expr]]
    order: list[exp.Expression]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    optionals: list[OptionalStep]


def combines_rows(clause: WithClause | None, ast: CypherAST) -> bool:
    """Whether a stage's clause, its WITH or (None) the statement's RETURN, answers rows out of
    several: what it answers of one reading's rows is not its answer over them all. A RETURN's
    DISTINCT, ORDER BY, SKIP and LIMIT are the whole statement's (_every_reading)."""
    if clause is not None:
        picks = clause.distinct or clause.order_by or clause.skip is not None
        return (
            bool(picks)
            or clause.limit is not None
            or any(_has_aggregate(i.expression) for i in clause.items)
        )
    returned = ast.return_clause
    return returned is not None and (
        returned.group_by is not None
        or any(_has_aggregate(i.expression) for i in [*returned.items, *ast.order_by])
    )


def refuse_aggregate_order(clause: WithClause | None, ast: CypherAST) -> None:
    """An aggregate in ORDER BY beside no other: the rows are not grouped, so there is none to
    order by (openCypher refuses it)."""
    returned = clause or ast.return_clause
    if returned is None or (clause is None and ast.return_clause.group_by is not None):  # type: ignore[union-attr]
        return
    order = clause.order_by if clause is not None else ast.order_by
    if any(_has_aggregate(o.expression) for o in order) and not any(
        _has_aggregate(i.expression) for i in returned.items
    ):
        raise CypherTranslateError(
            "An aggregate in ORDER BY needs one in the RETURN or WITH it orders: "
            "RETURN v, count(p) AS n ORDER BY n"
        )


def _names_in(node: Any) -> Iterator[str]:
    """Every name an IR tree reads or binds a variable by, in the order written."""
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _names_in(item)
        return
    if isinstance(node, dict):
        yield from _names_in(list(node.values()))
        return
    if not is_dataclass(node) or isinstance(node, type):
        return
    if isinstance(node, Variable):
        yield node.name
    elif isinstance(node, MapProjection):
        yield node.var
    elif isinstance(node, (NodePattern, RelPattern)) and node.variable:
        yield node.variable
    elif isinstance(node, CallSubquery):
        yield from node.imported_vars
    elif isinstance(node, AxiomObject):
        yield node.node
    for f in fields(node):
        yield from _names_in(getattr(node, f.name))


def _bound_by(matches: list[MatchStep], unwinds: list[UnwindClause | ProcedureCall]) -> set[str]:
    """The variables a stage's MATCHes, UNWINDs and calls bind."""
    bound: set[str] = set()
    for clause in (m for step in matches for m in step.matches):
        pattern = clause.pattern
        if isinstance(pattern, TriplePattern):
            bound |= {pattern.subject, pattern.predicate, pattern.object}
            continue
        if isinstance(pattern, PathFunction):
            pattern = pattern.pattern
        bound |= {p.variable for p in [*pattern.nodes, *pattern.rels] if p.variable}
        if clause.variable:
            bound.add(clause.variable)
    for source in unwinds:
        if isinstance(source, UnwindClause):
            bound.add(source.variable)
        else:
            bound |= {variable for _column, variable in source.yields}
    return bound


class ReadingsMixin:  # REQ-345, REQ-347
    """Mixin for _Translator: a stage read once per combination of the relationships that serve
    its hops."""

    if TYPE_CHECKING:
        _ast: CypherAST
        _choice: tuple[int, ...]
        _choice_sizes: list[int]
        _optional_picks: dict[int, list[tuple[int, exp.Expression]]]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        _clause_aliases: dict[int, set[str]]
        _clause: int
        _clause_from_outer: int | None
        _param_order: list[str]
        _param_seen: set[str]
        _cte_sources: set[str]
        _lateral_bound: set[str]
        _recursive_ctes: list[tuple[str, exp.Expression]]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        _cut_checks: list[exp.Expression]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        _all_rels_mappings: list

    def _choose(self, candidates: list) -> Any:
        """The one of a hop's ``candidates`` this reading of the stage takes (_stage_readings)."""
        if len(candidates) == 1:
            return candidates[0]
        at = len(self._choice_sizes)
        self._choice_sizes.append(len(candidates))
        return candidates[self._choice[at] if self._choice else 0]

    def _chose_optional(self, matched: exp.Expression) -> None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The choice just made is a hop's of the OPTIONAL MATCH being read: ``matched`` where the
        reading matched it."""
        at = len(self._choice_sizes) - 1
        self._optional_picks.setdefault(self._clause, []).append((at, matched))

    def _optional_step(self, clauses: range, aliases: set[str], joins: list[dict]) -> OptionalStep:
        """The OPTIONAL MATCH whose patterns are the stage's ``clauses``, a hop of which several
        relationships serve, its joins read under ``aliases``."""
        picked = [pick for c in clauses for pick in self._optional_picks.get(c, [])]
        picks = [at for at, _matched in picked]
        if self._clause_from_outer in clauses:
            return OptionalStep(picks, aliases, None)
        first = next(j for j in joins if _join_alias(j["table"]) in aliases)
        return OptionalStep(picks, aliases, (picked[0][1], first))

    def _state(self) -> dict[str, Any]:
        return {
            name: copy.copy(value) if isinstance(value, (dict, list, set)) else value
            for name, value in vars(self).items()
        }

    def _resume(self, state: dict[str, Any]) -> None:
        """Go back to ``state`` (_state), which stays as it is."""
        vars(self).clear()
        vars(self).update(state)
        vars(self).update(self._state())

    def _stage_readings(
        self, read: "Callable[[_Translator], StageRows]", combines: bool
    ) -> "list[tuple[_Translator, StageRows]] | None":
        """The stage ``read`` builds, read once per combination of the relationships its hops may
        be, this translator's own reading first; None, nothing read, where its clause
        ``combines`` the rows of more than one."""
        self._choice, self._choice_sizes = (), []
        self._optional_picks, self._clause_aliases, self._clause_from_outer = {}, {}, None
        before = self._state()
        rows = read(self)  # type: ignore[arg-type]
        if self._choice_sizes and combines:
            self._resume(before)
            return None
        choices = list(itertools.product(*(range(n) for n in self._choice_sizes)))
        self._choice = choices[0]
        readings: dict[tuple[int, ...], tuple[Any, StageRows]] = {choices[0]: (self, rows)}
        for choice in choices[1:]:
            reading = object.__new__(type(self))
            reading._resume(before)
            reading._choice = choice
            # One statement, one numbering of its parameters.
            reading._param_order, reading._param_seen = self._param_order, self._param_seen
            readings[choice] = (reading, read(reading))  # type: ignore[arg-type]
        _hold_unmatched_once({c: r for c, (_t, r) in readings.items()})
        return list(readings.values())

    def _put_together(
        self,
        queries: "list[tuple[_Translator, exp.Select | exp.Union]]",
        walks_before: int,
        distinct: bool = False,
    ) -> exp.Select | exp.Union:
        """The readings' rows as one query, and what each knows of the stage's variables. A walk
        every reading takes alike is the statement's; another reading's own heads that reading."""
        result = queries[0][1]
        walks = self._recursive_ctes[walks_before:]
        for n, (reading, query) in enumerate(queries[1:]):
            own = reading._recursive_ctes[walks_before:]
            if own != walks:
                query = with_walks(query, own)
                if any(reads_itself(name, walk) for name, walk in own):
                    query.args["with_"].set("recursive", True)
                query = exp.select(exp.Star()).from_(
                    exp.alias_(exp.Subquery(this=query), alias=f"_reading{n}", table=True)
                )
            result = exp.Union(this=result, expression=query, distinct=distinct)
            for held in _KNOWN_BY_NAME:
                setattr(self, held, {**getattr(reading, held), **getattr(self, held)})
            for held in _KNOWN_NAMES:
                setattr(self, held, getattr(self, held) | getattr(reading, held))
            for held in ("_all_rels_mappings", "_cut_checks"):
                mine = getattr(self, held)
                mine.extend(item for item in getattr(reading, held) if item not in mine)
        return result

    def _carrying(
        self,
        matches: list[MatchStep],
        unwinds: list[UnwindClause | ProcedureCall],
        clause: WithClause | None,
        reads: Any = None,
    ) -> WithClause:
        """The WITH that carries, of each row a stage's MATCHes read, what its ``clause`` (its
        WITH, or None for the statement's RETURN) reads, or what ``reads`` does."""
        ast = self._ast
        reads = reads or clause or [ast.return_clause, ast.order_by, ast.call_subqueries]
        bound = _bound_by(matches, unwinds) | self._cte_sources | self._lateral_bound
        names = [name for name in dict.fromkeys(_names_in(reads)) if name in bound]
        items = [ReturnItem(Variable(name), name, name=name) for name in names]
        if not items:
            items = [ReturnItem(Literal(1, "number"), "_one", name="_one")]
        return WithClause(items, nodes_apart=True)


def _matches(join: dict) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``join`` finds a row: its condition alone for one that reads no table
    (_held_far_end)."""
    if join.get("one_row"):
        return exp.Coalesce(this=exp.paren(one_row_condition(join)), expressions=[exp.false()])
    found = exp.select(exp.Literal.number(1)).from_(join["table"].copy())
    return exp.Exists(this=found.where(join["on"].copy()))


def _hold_unmatched_once(readings: dict[tuple[int, ...], StageRows]) -> None:
    """Each OPTIONAL MATCH over a hop several relationships serve: a row it matches in any reading
    is held by the readings that match it, and one it matches in none by the first alone."""
    unmatched: list[tuple[StageRows, exp.Expression]] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    for choice, rows in readings.items():
        for at, step in enumerate(rows.optionals):
            if step.unmatched is None or any(choice[p] for p in step.picks):
                rows.joins = [
                    {**j, "join_type": "INNER"} if _join_alias(j["table"]) in step.aliases else j
                    for j in rows.joins
                ]
                continue
            matched, _first = step.unmatched
            # The readings that differ from this one in this OPTIONAL MATCH's hops alone.
            others = [
                theirs[1]
                for c, other in readings.items()
                if c != choice
                and all(c[p] == choice[p] for p in range(len(c)) if p not in step.picks)
                and (theirs := other.optionals[at].unmatched) is not None
            ]
            elsewhere = exp.or_(*(_matches(join) for join in others))
            held = cast(exp.Expression, exp.or_(matched.copy(), exp.not_(elsewhere)))  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            unmatched.append((rows, held))
    for rows, held in unmatched:
        rows.where = (
            held if rows.where is None else cast(exp.Expression, exp.and_(rows.where, held))
        )  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
