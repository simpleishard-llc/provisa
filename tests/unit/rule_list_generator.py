# Copyright (c) 2026 Kenneth Stott
# Canary: 0f6f2a51-7c0e-4b8e-9a0b-5d1c7a3e9b24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Row rules with column alias lists, generated from a seed (REQ-039, REQ-263, REQ-1676).

Each is a rule on ``s.trips(id, fare)`` reading it and ``s.zones(id, name)`` through lists, derived
tables, CTEs, VALUES, joins and stars. Names are drawn from few, so that one hides another often;
most are drawn from those in scope, so that most rules mean something to PostgreSQL."""

# Requirements: REQ-039, REQ-263, REQ-1676

from __future__ import annotations

import random
from dataclasses import dataclass, field

_TABLES = {
    "s.trips": [("id", "int"), ("fare", "int")],
    "s.zones": [("id", "int"), ("name", "text")],
}
_NAMES = ["id", "fare", "name", "i", "f", "k", "max"]
_ALIASES = ["t", "u", "z", "x", "q", "trips"]

#: The name PostgreSQL gives an output that is a constant or an operator's result.
_UNNAMED = "?column?"

Columns = list[tuple[str, str]]


def _name_of(column: str) -> str:
    """The name PostgreSQL gives the output ``column``, a constant's or a column's."""
    constant = column.isdigit() or column.startswith("'")
    return _UNNAMED if constant else column.rsplit(".", 1)[-1]


@dataclass
class _Relation:
    text: str
    alias: str
    columns: Columns


@dataclass
class _Scope:
    """The relations of one SELECT and the scope around it."""

    relations: list[_Relation]
    outer: _Scope | None
    #: Columns a USING join merges: once each by a bare name.
    merged: set[str] = field(default_factory=set)

    def levels(self) -> list[_Scope]:
        return [self, *(self.outer.levels() if self.outer is not None else [])]


class Rules:
    """``Rules(seed).rule()``: the next rule. ``listed``: whether it reads a table, a derived table
    or a CTE through a column alias list. ``carries_row``: whether a SELECT or a VALUES of it may
    give a column of the row it is judged on."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)
        self.ctes: list[tuple[str, Columns]] = []
        self.listed = False
        self.carries_row = False

    def _chance(self, of: float) -> bool:
        return self.random.random() < of

    def rule(self) -> str:
        self.ctes = []
        self.listed = self.carries_row = False
        row = _Scope([_Relation("", "trips", _TABLES["s.trips"])], None)
        with_ = ""
        if self._chance(0.35):
            bodies = []
            for name in ["w", "v"][: self.random.randint(1, 2)]:
                body, columns = self._select(0, None, self.random.randint(1, 3))
                listed, columns = self._list(columns, 0.4)
                bodies.append(f"{name}{listed} AS ({body})")
                self.ctes.append((name, columns))
            with_ = f"WITH {', '.join(bodies)} "
        shape = self.random.random()
        if shape < 0.5:
            body, _ = self._select(1, row, 1, key=True)
            return f"id {self._not()}IN ({with_}{body})"
        if shape < 0.85:
            body, _ = self._select(1, row, self.random.randint(1, 2), exists=True)
            return f"{self._not()}EXISTS ({with_}{body})"
        body, columns = self._select(1, row, 2)
        name = next((n for n, kind in columns if kind == "int" and n != _UNNAMED), "id")
        return f"fare >= ({with_}SELECT min(o.{name}) FROM ({body}) AS o)"

    def _not(self) -> str:
        return "NOT " if self._chance(0.4) else ""

    def _list(self, columns: Columns, chance: float) -> tuple[str, Columns]:
        """A column alias list over ``columns``, and the columns it leaves."""
        if not self._chance(chance):
            return "", columns
        self.listed = True
        long = len(columns) if self._chance(0.7) else self.random.randint(1, len(columns))
        names = self.random.sample(_NAMES, min(long, len(_NAMES)))
        renamed = [(name, kind) for name, (_, kind) in zip(names, columns, strict=False)]
        return f"({', '.join(names)})", [*renamed, *columns[len(names) :]]

    def _relation(self, depth: int, alias: str, scope: _Scope) -> _Relation:
        shape = self.random.random()
        if self.ctes and shape < 0.4:
            name, columns = self.random.choice(self.ctes)
            listed, columns = self._list(columns, 0.6)
            return _Relation(f"{name} AS {alias}{listed}", alias, columns)
        if depth and shape < 0.65:
            body, columns = self._select(depth - 1, scope.outer, self.random.randint(1, 3))
            listed, columns = self._list(columns, 0.5)
            return _Relation(f"({body}) AS {alias}{listed}", alias, columns)
        if shape < 0.7:
            value = self._column(_Scope([], scope), "int") if self._chance(0.25) else "2"
            self.carries_row |= value != "2"
            names = self.random.sample(_NAMES, 2)
            text = f"(VALUES ({value}, 20), (3, 5)) AS {alias}({', '.join(names)})"
            return _Relation(text, alias, [(name, "int") for name in names])
        table = self.random.choice(["s.trips", "s.trips", "s.zones"])
        listed, columns = self._list(_TABLES[table], 0.7)
        return _Relation(f"{table} AS {alias}{listed}", alias, columns)

    def _from(self, depth: int, outer: _Scope | None) -> tuple[str, _Scope]:
        scope = _Scope([], outer)
        aliases = self.random.sample(_ALIASES, self.random.choice([1, 1, 1, 2, 2, 3]))
        text = ""
        for alias in aliases:
            relation = self._relation(depth, alias, scope)
            before = {name for one in scope.relations for name, _ in one.columns}
            shared = [name for name, _ in relation.columns if name in before]
            scope.relations.append(relation)
            if not text:
                text = f"FROM {relation.text}"
            elif shared and self._chance(0.6):
                using = self.random.choice(shared)
                side = "LEFT " if self._chance(0.2) else ""
                text += f" {side}JOIN {relation.text} USING ({using})"
                scope.merged.add(using)
            elif self._chance(0.6):
                condition = self._condition(scope, 0)
                text += f" JOIN {relation.text} ON {condition}"
            else:
                text += f"{self.random.choice([', ', ' CROSS JOIN '])}{relation.text}"
        return text, scope

    def _column(self, scope: _Scope, kind: str) -> str:
        """A column of ``kind`` read somewhere in ``scope``, bare or qualified."""
        if self._chance(0.02):
            return self.random.choice(_NAMES)
        near = scope.levels()
        for level in near if self._chance(0.75) else near[::-1]:
            found = [
                (relation, name)
                for relation in level.relations
                for name, of in relation.columns
                if of == kind and name != _UNNAMED
            ]
            if found:
                relation, name = self.random.choice(found)
                bare = self._chance(0.5) or not relation.alias
                return name if bare else f"{relation.alias}.{name}"
        return "2" if kind == "int" else "'b'"

    def _condition(self, scope: _Scope, depth: int) -> str:
        if depth and self._chance(0.25):
            body, _ = self._select(depth - 1, scope, 1, exists=True)
            return f"{self._not()}EXISTS ({body})"
        left = self._column(scope, "int")
        if self._chance(0.5):
            return f"{left} = {self._column(scope, 'int')}"
        if self._chance(0.2):
            return f"{self._column(scope, 'text')} = 'b'"
        return f"{left} {self.random.choice(['>', '<'])} {self.random.choice([1, 2, 5, 15])}"

    def _given(self, scope: _Scope, kind: str) -> str:
        """A column of ``kind`` for a SELECT over ``scope`` to give."""
        column = self._column(scope, kind)
        qualifier, _, name = column.rpartition(".")
        own = [
            relation
            for relation in scope.relations
            if name in [n for n, _ in relation.columns] and qualifier in ("", relation.alias)
        ]
        self.carries_row |= not own and not _name_of(column) == _UNNAMED
        return column

    def _output(self, scope: _Scope) -> tuple[str, str, str]:
        """An output as (its text, its name, its type)."""
        kind = "int" if self._chance(0.8) else "text"
        column = self._given(scope, kind)
        name = _name_of(column)
        shape = self.random.random()
        text = column
        if shape < 0.1:
            text = f"({column})"
        elif shape < 0.2 and kind == "int":
            text = f"{column}::int"
        elif shape < 0.25 and kind == "int":
            text, name = f"{column} + 0", _UNNAMED
        elif shape < 0.3 and kind == "int":
            text, name = f"abs({column})", "abs"
        if self._chance(0.3):
            name = self.random.choice(_NAMES)
            text = f"{text} AS {name}"
        return text, name, kind

    def _select(
        self,
        depth: int,
        outer: _Scope | None,
        places: int,
        *,
        key: bool = False,
        exists: bool = False,
    ) -> tuple[str, Columns]:
        text, scope = self._from(depth, outer)
        if self._chance(0.75):
            text += f" WHERE {self._condition(scope, depth)}"
            if self._chance(0.3):
                text += f" AND {self._condition(scope, 0)}"
        if self._chance(0.25 if exists else 0.08):
            return self._distinct_on(text, scope, 1 if key else places, exists=exists)
        shape = self.random.random()
        if shape < 0.3 and not key:
            distinct = "DISTINCT " if self._chance(0.3) else ""
            # How many rows an OFFSET leaves is one answer; which, without an ORDER BY, is not.
            counted = distinct and exists
            offset = f" OFFSET {self.random.randint(0, 2)}" if counted else ""
            return f"SELECT {distinct}* {text}{offset}", self._starred(scope)
        if shape < 0.45:
            return self._grouped(text, scope, places)
        outputs = [self._output(scope) for _ in range(places)]
        if key:
            column = self._given(scope, "int")
            outputs = [(column, _name_of(column), "int")]
            if self._chance(0.3):
                name = self.random.choice(_NAMES)
                outputs = [(f"{column} AS {name}", name, "int")]
        said = ", ".join(output for output, _, _ in outputs)
        columns = [(name, kind) for _, name, kind in outputs]
        distinct = "DISTINCT " if self._chance(0.15) else ""
        body = f"SELECT {distinct}{said} {text}"
        if self._chance(0.25):
            term = columns[0][0] if distinct or self._chance(0.6) else self._column(scope, "int")
            if term != _UNNAMED:
                rest = ", ".join(str(n) for n in range(1, len(outputs) + 1))
                body += f" ORDER BY {term}, {rest} LIMIT {self.random.randint(1, 3)}"
        elif self._chance(0.1):
            kinds = ", ".join("2" if kind == "int" else "'b'" for _, kind in columns)
            body += f" UNION SELECT {kinds}"
        return body, columns

    def _distinct_on(
        self, text: str, scope: _Scope, places: int, *, exists: bool
    ) -> tuple[str, Columns]:
        """A DISTINCT ON of an output's name, of a row with it or of an expression of it, over
        ``scope``: the name is most often a column's too."""
        outputs, columns = [], []
        for _ in range(places):
            column, name = self._given(scope, "int"), _name_of(self._column(scope, "int"))
            if name == _UNNAMED:
                name = self.random.choice(_NAMES)
            outputs.append(f"{column} AS {name}")
            columns.append((name, "int"))
        name = columns[0][0]
        other = self._column(scope, "text" if self._chance(0.3) else "int")
        term = self.random.choice([name, f"({name}, {other})", f"({name}, 1)", f"{name} + 0"])
        body = f"SELECT DISTINCT ON ({term}) {', '.join(outputs)} {text}"
        if exists:  # how many rows are left is one answer, whichever they are
            return f"{body} OFFSET {self.random.randint(0, 2)}", columns
        rest = ", ".join(str(n) for n in range(1, places + 1))
        return f"{body} ORDER BY {term}, {rest}", columns

    def _grouped(self, text: str, scope: _Scope, places: int) -> tuple[str, Columns]:
        """An aggregate over ``scope``, by a column of it when it has two outputs."""
        call = self.random.choice(["max", "min", "count", "sum"])
        of, name = self._given(scope, "int"), call
        aggregate = f"{call}({of})"
        if self._chance(0.6):
            name = self.random.choice(_NAMES)
            aggregate += f" AS {name}"
        if places == 1 and self._chance(0.5):
            return f"SELECT {aggregate} {text}", [(name, "int")]
        by = self._given(scope, "int")
        if by.isdigit():
            return f"SELECT {aggregate} {text}", [(name, "int")]
        outputs = [aggregate, by][:places]
        columns = [(name, "int"), (by.rsplit(".", 1)[-1], "int")][:places]
        body = f"SELECT {', '.join(outputs)} {text} GROUP BY {by}"
        if self._chance(0.6):
            rest = ", ".join(str(n) for n in range(1, len(outputs) + 1))
            body += f" ORDER BY {name}, {rest} LIMIT {self.random.randint(1, 2)}"
        return body, columns

    @staticmethod
    def _starred(scope: _Scope) -> Columns:
        """The columns of a ``*``: near PostgreSQL's order, which the names are drawn by."""
        columns: Columns = [(name, "int") for name in sorted(scope.merged)]
        for relation in scope.relations:
            columns += [c for c in relation.columns if c[0] not in scope.merged]
        return columns
