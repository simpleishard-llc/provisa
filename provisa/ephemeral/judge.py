# Copyright (c) 2026 Kenneth Stott
# Canary: 372faaf9-c308-473e-a6e0-1d4bb8d3a67e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement judged whole before its first write of model data (REQ-2176, REQ-665).

Model data a statement wrote stays written when a later part of it is refused (REQ-883), so what a
later part may be refused for is found first. Each write of a pattern asks a :class:`Judge` before
it writes:

- :meth:`Judge.writes`: each governed write it makes is admitted, and none is done
  (:func:`judging`, which the one governed write statement stops at);
- :meth:`Judge.rest`: every clause after it is read as it will be (then.rest_read), over the rows
  the write will give with no node of them found. Two tables are read together by a statement's
  text, never by what its rows hold, so the relationship guard (REQ-603) judges it as it will.

What a later clause is refused for once it is run -- a value of a row not yet written, a source's
own constraint -- is not known here.
"""

# Requirements: REQ-2176, REQ-665, REQ-603, REQ-883

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable, Collection, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from provisa.core.statement_warnings import collecting_apart
from provisa.cypher.counters import counting_apart
from provisa.cypher.parser import CypherParseError
from provisa.ephemeral import store
from provisa.ephemeral.classify import classify_create, matched_end, model_pairs
from provisa.ephemeral.then import (
    _FLAG,
    LINK,
    PARAM,
    ROW,
    BoundRows,
    Found,
    Split,
    given_by,
    names_in,
    rest_read,
    split_of,
)

if TYPE_CHECKING:
    from provisa.ephemeral.classify import CreateKind
    from provisa.ephemeral.merge import MergeOf
    from provisa.ephemeral.pattern import CreatePattern
    from provisa.ephemeral.write import Read, RowIds, Write

_judging: ContextVar[bool] = ContextVar("provisa_cypher_judging", default=False)


def judging() -> bool:
    """Whether the statement now made is only judged: a write is admitted and not done."""
    return _judging.get()


class NotJudged(Exception):
    """A judged statement would call a command, which does its work as it is called."""


class _Unknown(Exception):
    """What a later clause reads is not known before the write: it is judged no further."""


@contextmanager
def _only_judged() -> Generator[None]:
    token = _judging.set(True)
    try:
        with counting_apart(), collecting_apart():
            yield
    finally:
        _judging.reset(token)


def _denied(exc: Exception) -> bool:
    """Whether ``exc`` is a refusal of what the role may read or write, or of two tables read
    together: a surface's own, or its answer of one."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return isinstance(exc, PermissionError) or status == 403


def _variables(expr: Any) -> set[str]:
    """Every variable an expression names, wherever in it."""
    from provisa.gql.expr_ast import Variable

    if isinstance(expr, Variable):
        return {expr.name}
    if isinstance(expr, (list, tuple)):
        return set().union(*map(_variables, expr)) if expr else set()
    if not dataclasses.is_dataclass(expr) or isinstance(expr, type):
        return set()
    return set().union(*(_variables(getattr(expr, f.name)) for f in dataclasses.fields(expr)))


def as_made(
    p: CreatePattern,
    kind: CreateKind,
    row: dict[str, Any],
    keep: Collection[str],
    label_map: Any,
    graph: store.Graph,
) -> dict[str, Any]:
    """What ``keep`` is bound to (then.Bound) once ``p`` is made from ``row`` (the bindings of its
    leading clauses): a model row it makes by its table, its key not yet known. One of the
    session's own is null: a read after the write finds it by itself, beside no table."""
    from provisa.ephemeral.write import bound_rel, links

    made = {p.nodes[c.index].variable or c.index: c for c in kind.created}
    ids: RowIds = {}
    for i, node in enumerate(p.nodes):
        c = made.get(node.variable or i)
        if c is not None:
            if c.governed:
                nm = label_map.nodes[c.labels.models[0]]
                ids[i] = (f"{nm.label}|", (nm.type_name,))
        else:
            assert node.variable is not None, "an unnamed node is one the pattern makes"
            held = row.get(node.variable)
            if held is not None and held[0] == "n" and held[1] not in graph.node_keys:
                ids[i] = (held[1], held[2])
    of_model = {
        j: None
        for j, r in enumerate(p.rels)
        if r.source in ids
        and r.target in ids
        and (ids[r.source][1][0], ids[r.target][1][0]) in model_pairs(label_map, r.rel_type)
    }
    node_at = {n.variable: i for i, n in reversed(list(enumerate(p.nodes))) if n.variable}
    rel_at = {r.variable: j for j, r in enumerate(p.rels) if r.variable}
    out: dict[str, Any] = {}
    for var in keep:
        if var in row:
            out[var] = row[var]
        elif var in rel_at:
            j = rel_at[var]
            out[var] = bound_rel(p.rels[j], None, ids, label_map) if j in of_model else None
        else:
            at = node_at.get(var)
            out[var] = ("n", *ids[at]) if at in ids else None
    return out | links(p, of_model, ids, label_map)


@dataclass
class Judge:
    """Judges one statement over ``params``; ``split``: it as its first write and the rest, None
    where that write ends it."""

    split: Split | None
    params: dict[str, Any]
    label_map: Any
    session: Any
    read: Read
    write: Write
    #: Whether the statement is judged already, by an earlier write of it.
    done: bool = False
    #: Whether the statement makes anything of the session's own, whose labels and types a read
    #: before it does not know: only a refusal of the guard's or the role's then says anything.
    _own: bool = False
    #: The variables whose value is not read before the write.
    _unread: set[str] = field(default_factory=set)

    @property
    def graph(self) -> store.Graph:
        return store.graph(self.session)

    async def writes(self, every: Collection[Callable[[], Awaitable[Any]]]) -> None:
        """Each of ``every`` (a governed write of the statement's first write) admitted, and none
        done. One alone is admitted as it is done."""
        if self.done or len(every) < 2:
            return
        with _only_judged():
            for write in every:
                await write()

    async def rest(self, rows: BoundRows) -> None:
        """Judge the clauses after the statement's first write over the ``rows`` it will give."""
        if self.done:
            return
        self.done = True
        if self.split is None or not rows:
            return
        held = self.session.extensions.get(_FLAG)
        self.session.extensions[_FLAG] = True
        try:
            with _only_judged():
                await self._rest(self.split, rows, self.params)
        except _Unknown:
            return
        finally:
            if held is None:
                self.session.extensions.pop(_FLAG, None)

    async def _judged(self, one: Awaitable[Any]) -> Any:
        """What ``one`` answers; None where it is no refusal of the statement's that it fails."""
        try:
            return await one
        except NotJudged:
            return None
        except Exception as exc:  # allow-ble: raised on unless only the write makes it readable
            if self._own and not _denied(exc):
                return None
            raise

    async def _rest(self, split: Split, rows: BoundRows, params: dict[str, Any]) -> None:
        if any(v is None for row in rows for v in row.values()):
            self._own = True
        tail, bound = rest_read(split, rows, self.graph)
        given = given_by(split.leading, params)
        await self._clause(
            tail, {**params, PARAM: Found([_unfound(bound[0], rows[0])], given)}, rows
        )

    async def _clause(self, text: str, params: dict[str, Any], rows: BoundRows) -> None:
        """Judge ``text`` (a rest), its first write and then the clauses after that."""
        from provisa.cypher.parser import parse_cypher_statement
        from provisa.gql import ir

        ast = parse_cypher_statement(text)
        if (
            ast.union_parts
            or ast.call_subqueries
            or any(isinstance(s, ir.ProcedureCall) for s in ast.pipeline)
        ):
            raise _Unknown
        if not ast.writes:
            await self._judged(self.read(text, params))
            return
        split = split_of(text)
        head = text if split is None else split.head
        keep = () if split is None else split.scope
        at = next(i for i, s in enumerate(ast.pipeline) if s is ast.writes[0])
        first: Any = ast.pipeline[at]
        held = self._after(ast.pipeline[:at], rows)
        prefix = text[: first.start].strip()
        if isinstance(first, ir.CreateClause):
            after = await self._create(head, params, held, keep)
        elif isinstance(first, ir.MergeClause):
            after = await self._merge(head, params, held, keep)
        else:
            after = await self._change(first, prefix, params, held, keep)
        if split is not None:
            await self._rest(split, after, params)

    def _after(self, steps: list[Any], rows: BoundRows) -> BoundRows:
        """``rows`` (each variable a rest finds again) as they are after the rest's own leading
        clauses: a node matched is a row of the one table its label names."""
        from provisa.gql import expr_ast as e
        from provisa.gql import ir

        out = [{v: b for v, b in row.items() if not v.startswith(LINK)} for row in rows]

        def put(var: str, bound: Any) -> None:
            for row in out:
                row[var] = bound

        def unread(var: str) -> None:
            self._unread.add(var)
            put(var, ("v", None))

        unknown: set[str] = set()
        for step in steps:
            if isinstance(step, ir.MatchStep):
                for m in step.matches:
                    for n in getattr(m.pattern, "nodes", []):
                        if not n.variable or n.variable in out[0]:
                            continue
                        labels = () if n.label_alternation else tuple(n.labels)
                        label = matched_end(labels, self.label_map, self.graph).label
                        if label is None:
                            unknown.add(n.variable)
                        else:
                            nm = self.label_map.nodes[label]
                            put(n.variable, ("n", f"{nm.label}|", (label,)))
            elif isinstance(step, ir.UnwindClause):
                if step.variable != ROW:
                    unread(step.variable)
            elif isinstance(step, ir.WithClause):
                every = any(item.name == "*" for item in step.items)
                before = [dict(row) for row in out]
                if not every:
                    out = [{} for _ in out]
                for item in step.items:
                    name, of = item.alias or item.name, item.expression
                    if name == "*":
                        continue
                    again = name in before[0] and (
                        (isinstance(of, e.Literal) and of.kind == "null")
                        or (
                            isinstance(of, e.Property)
                            and isinstance(of.obj, e.Variable)
                            and of.obj.name == ROW
                        )
                    )
                    source = name if again else of.name if isinstance(of, e.Variable) else None
                    if source is not None and source in before[0]:
                        if source in self._unread:
                            self._unread.add(name)
                        for row, was in zip(out, before, strict=True):
                            row[name] = was[source]
                    elif isinstance(of, (e.Property, e.Literal, e.Parameter)) or not _variables(of):
                        unread(name)
                    else:
                        unknown.add(name)
            else:
                raise _Unknown
        if unknown:
            raise _Unknown
        return out

    async def _values(self, items: dict[str, str], rows: BoundRows) -> list[dict[str, Any]] | None:
        """The value of each of ``items`` (a name -> its expression) in each of ``rows``; None
        where one is of a row read, or of a value not read yet."""
        if not items:
            return [{} for _ in rows]
        named = sorted(set().union(*map(names_in, items.values())) & rows[0].keys())
        if any(
            v in self._unread or row[v] is None or row[v][0] != "v" for row in rows for v in named
        ):
            return None
        written = ", ".join(f"{value} AS {name}" for name, value in items.items())
        if not named:
            read = await self._judged(self.read(f"RETURN {written}", self.params))
            return None if read is None else read * len(rows)
        given = [{v: row[v][1] for v in named} for row in rows]
        carried = ", ".join(f"{ROW}.{v} AS {v}" for v in named)
        return await self._judged(
            self.read(
                f"UNWIND ${PARAM} AS {ROW} WITH {carried} RETURN {written}",
                {**self.params, PARAM: given},
            )
        )

    async def _made(
        self, p: CreatePattern, index: int, type_name: str, row: dict[str, Any]
    ) -> None:
        """Admit the model row node ``index`` of ``p`` makes of ``row`` (its values, by what a read
        names them)."""
        from provisa.ephemeral.write import _governed_row, node_value

        node = p.nodes[index]
        props = {k: row[node_value(index, at)] for at, (k, _) in enumerate(node.properties)}
        await self.write(_governed_row(node, (self.label_map.nodes[type_name].label,)), props)

    async def _create(
        self, text: str, params: dict[str, Any], rows: BoundRows, keep: tuple[str, ...]
    ) -> BoundRows:
        from provisa.ephemeral import pattern
        from provisa.ephemeral.write import created_items, node_value, read_rows

        c = pattern.create_of(text)
        assert c is not None, "a CREATE creates"
        kind = classify_create(c.pattern, c.bound, self.label_map, self.graph)
        items = created_items(c, kind, keep)
        reading = read_rows(
            self.read, c.prefix, items, params, c.pattern, self.label_map, self.graph
        )
        await self._judged(reading)
        for made in kind.created:
            if made.governed:
                stated = enumerate(c.pattern.nodes[made.index].properties)
                values = await self._values(
                    {node_value(made.index, at): v for at, (_, v) in stated}, rows
                )
                if values:
                    await self._made(c.pattern, made.index, made.labels.models[0], values[0])
        return [as_made(c.pattern, kind, r, keep, self.label_map, self.graph) for r in rows]

    async def _merge(
        self, text: str, params: dict[str, Any], rows: BoundRows, keep: tuple[str, ...]
    ) -> BoundRows:
        from provisa.ephemeral import merge
        from provisa.ephemeral.write import read_rows

        m, scope = merge.scoped(text, keep)
        kind = classify_create(m.pattern, m.bound, self.label_map, self.graph)
        if await self._judged(merge.governed(text, params, self.label_map, self.graph, self.read)):
            merge.refuse_renamed(m)
        matchable = merge.matchable(m, kind, self.label_map, self.graph)
        if matchable and merge.by_rows(m, params, self.label_map, self.graph):
            reading = read_rows(
                self.read, m.prefix, m.items, params, m.pattern, self.label_map, self.graph
            )
        else:
            reading = self.read(m.read if matchable else m.read_unmatched, params)
        await self._judged(reading)
        if not m.pattern.rels and kind.created[0].governed:
            await self._merge_row(m, kind.created[0].labels.models[0], rows, keep)
        if any(labels for _, labels in (*m.on_create, *m.on_match)):
            self._own = True
        return [as_made(m.pattern, kind, r, scope, self.label_map, self.graph) for r in rows]

    async def _merge_row(
        self, m: MergeOf, type_name: str, rows: BoundRows, keep: tuple[str, ...]
    ) -> None:
        """Judge a MERGE of one model row by what it matches now, where its values are known."""
        from provisa.ephemeral import merge
        from provisa.ephemeral.write import _model_identity, bound_as, node_value

        [node] = m.pattern.nodes
        stated = enumerate(node.properties)
        values = await self._values({node_value(0, at): v for at, (_, v) in stated}, rows)
        if values is None:
            return
        given = [{**row, bound_as(node.variable): None} for row in values]
        for row in given:
            merge.refuse_null(m, row)
        found = await merge.matched_rows(
            m, given, self.params, self.label_map, self.graph, self.read
        )
        for row in found:
            if row[bound_as(node.variable)] is not None:
                continue
            if node.variable in keep:
                props = {k: row[node_value(0, at)] for at, (k, _) in enumerate(node.properties)}
                _model_identity(self.label_map.nodes[type_name], props)
            await self._made(m.pattern, 0, type_name, row)
            return

    async def _change(
        self, clause: Any, prefix: str, params: dict[str, Any], rows: BoundRows, keep: Any
    ) -> BoundRows:
        """Judge a SET, a REMOVE or a DELETE: what it reads, and each column of a model row it
        writes."""
        from provisa.ephemeral.merge import _name
        from provisa.ephemeral.props import _governed_property, prop_items
        from provisa.ephemeral.write import bound_as
        from provisa.gql import ir

        if isinstance(clause, ir.DeleteClause):
            deleted = {v for of in clause.expressions for v in _variables(of)}
            read = ", ".join(f"{v} AS {bound_as(v)}" for v in sorted({*deleted, *keep} - {ROW}))
            await self._judged(self.read(f"{prefix} RETURN {read}", params))
            if any(row.get(v, ("n",))[0] != "n" for row in rows for v in deleted if row.get(v)):
                raise _Unknown  # a relationship deleted is read on by its type, as it was read
            return [{v: None if v in deleted else b for v, b in row.items()} for row in rows]
        named = {item.variable for item in clause.items}
        read = ", ".join(f"{v} AS {bound_as(v)}" for v in sorted({*named, *keep} - {ROW}))
        await self._judged(self.read(f"{prefix} RETURN {read}", params))
        items = prop_items(clause.items)
        if items is None:
            self._own = True  # a label of the session's
            return rows
        for item in items:
            held = rows[0].get(item.variable)
            if held is None or held[0] != "n" or held[1] in self.graph.node_keys:
                continue
            nm = self.label_map.nodes[held[2][0]]
            if item.property is None or not _governed_property(nm, item.property):
                continue
            if item.value is None:
                raise CypherParseError(
                    f"A REMOVE of a property is not written on a model node ({item.variable}): "
                    f"a property its table declares is a governed column, written only by SET"
                )
            values = await self._values({"_s": item.value}, rows)
            if values:
                columns = nm.key_columns or (nm.id_column,)
                key = ", ".join(f"{_name(nm.property_of(c))}: $k{i}" for i, c in enumerate(columns))
                await self.write(
                    f"MATCH (n:{nm.label} {{{key}}}) SET n.{_name(item.property)} = $v0",
                    {f"k{i}": None for i in range(len(columns))} | {"v0": values[0]["_s"]},
                )
        return rows


def _unfound(row: dict[str, Any], bindings: dict[str, Any]) -> dict[str, Any]:
    """A rest's ``row`` with each node and relationship of it one no read finds."""

    def of(name: str) -> bool:
        if name.startswith(LINK):
            return True
        if name.startswith("__") or name.endswith("__of"):
            return False
        bound = bindings.get(name)
        return bound is None or bound[0] != "v"

    return {
        k: v if not of(k) else None if k.endswith("__e") and not k.startswith(LINK) else ""
        for k, v in row.items()
    }


__all__ = ["Judge", "NotJudged", "as_made", "judging"]
