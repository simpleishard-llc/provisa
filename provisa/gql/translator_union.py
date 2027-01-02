# Copyright (c) 2026 Kenneth Stott
# Canary: 0c9f9931-0236-48bd-9413-69ffe826535d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""All-relationships and domain UNION-building mixin for the Cypher→SQL translator.

Methods operate on _Translator state via self; mixed into _Translator, never
instantiated alone.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.compiler.sql_types import fill_alias, key_list
from provisa.gql.label_map import (
    GRAPH_ID,
    LABELS_COLUMN,
    NODE_ID,
    PART_KEY,
    SESSION_LABELS_RELATION,
    is_session_node,
)
from provisa.gql import node_keys
from provisa.gql.node_keys import as_told, names_carried_key, told
from provisa.gql.path_walk import graph_identity
from provisa.gql.select_builder import (
    ELEMENTS_BUILT,
    NODE_KEY_PROPERTY,
    TOLD_APART_AS,
    node_identity,
    node_key,
    node_key_text,
    path_edge_json,
    value_identity,
)
from provisa.gql.translator_helpers import (
    _const_literal,
    _make_junction_joins,
    composite_key_on,
    edge_properties_column,
    edge_type_column,
    via_alias_for,
    via_column,
)

from provisa.gql.translator_types import NODE_COLUMN, CypherTranslateError, of_union_row
from provisa.gql.walks_apart import edge_name, edge_name_column

if TYPE_CHECKING:
    from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping


_INTEGERS = frozenset({"smallint", "integer", "bigint"})
_NUMBERS = _INTEGERS | {"float", "double", "numeric"}


def union_labels(lm: "CypherLabelMap", domain_name: str) -> list[str]:
    """The node types a node matched by a domain alone (or by no label, ``__all__``) is drawn
    from."""
    if domain_name != "__all__":
        return lm.domains[domain_name]
    # A session's relation of several labels' nodes (node_of_all) holds no node its first
    # label's relation does not.
    return [key for key in lm.nodes if key not in lm.label_sets]


def attribute_type(prop: str, rels: "list[RelationshipMapping]") -> exp.DataType | None:
    """The one type a relationship property read across several relationships has (as
    union_type for nodes): the type every junction holding it registers it as, integers of
    several widths a bigint, integers and floats a double; None when they disagree or one does
    not say."""
    from provisa.core.ir_types import to_ir

    registered = [
        dict(rm.via.attribute_types).get(prop)
        for rm in rels
        if rm.via is not None and prop in rm.via.attributes
    ]
    if not registered or None in registered:
        return None
    if len(set(registered)) == 1:
        return exp.DataType.build(_spelled(str(registered[0])), dialect="postgres")
    kinds = {to_ir(str(t)) for t in registered}
    if kinds <= _INTEGERS:
        return exp.DataType.build("BIGINT")
    if kinds <= _NUMBERS:
        return exp.DataType.build("DOUBLE")
    return None


def _spelled(kind: str) -> str:
    """A registered type as SQL spells it: a session's ``list<elem>`` an array of ``elem``, its
    ``zoned_time`` (a time with its offset) a ``TIMETZ``."""
    if kind.startswith("list<"):
        return f"{_spelled(kind[5:-1])}[]"
    return "TIMETZ" if kind == "zoned_time" else kind


def union_type(prop: str, labels: "list[str]", lm: "CypherLabelMap") -> exp.DataType | None:
    """The one type a property of a node drawn from several tables has: the type every table
    holding it registers it as; integers of several widths a bigint, integers and floats a
    double. None when the tables disagree or one does not say: the UNION then reads it as text."""
    registered = []
    for label in labels:
        nm = lm.nodes.get(label)
        if nm is None or not nm.physical_properties.get(prop):
            continue
        registered.append(dict(nm.property_types).get(prop))
    return _one_type(registered)


def key_type(labels: "list[str]", lm: "CypherLabelMap") -> exp.DataType | None:
    """The one type the ``_id`` (NODE_KEY_PROPERTY) of a node drawn from several tables has, as
    union_type gives a property's: each table's key column's, whatever name it is published by.
    None, text, where one's is an identity (a compound key's, a graph session's node's)."""
    registered: list[str | None] = []
    for nm in (lm.nodes[label] for label in labels):
        named = next((p for p, c in nm.properties.items() if c == nm.id_column), None)
        if named is None or is_session_node(nm) or len(nm.key_columns) > 1:
            registered.append(None)
        else:
            registered.append(dict(nm.property_types).get(named))
    return _one_type(registered)


def _one_type(registered: "list[str | None]") -> exp.DataType | None:
    """The one type values registered as each of ``registered`` have (union_type)."""
    from provisa.core.ir_types import to_ir

    if not registered or None in registered:
        return None
    if len(set(registered)) == 1:
        return exp.DataType.build(_spelled(str(registered[0])), dialect="postgres")
    kinds = {to_ir(str(t)) for t in registered}
    if kinds <= _INTEGERS:
        return exp.DataType.build("BIGINT")
    if kinds <= _NUMBERS:
        return exp.DataType.build("DOUBLE")
    return None


def held_by_any(prop: str, labels: "list[str]", lm: "CypherLabelMap") -> bool:
    """Whether a table of ``labels`` holds ``prop`` as a column of its own."""
    return any(
        nm is not None and nm.physical_properties.get(prop)
        for nm in (lm.nodes.get(label) for label in labels)
    )


def holds_session_nodes(lm: "CypherLabelMap") -> bool:
    """Whether ``lm`` reads any node of a graph session's own (provisa.ephemeral.read.overlay)."""
    return any(is_session_node(nm) for nm in lm.nodes.values())


#: The columns a UNION's rows carry beside what they answer (each_value_once): the part a row is
#: of, and what tells its n-th value apart.
_PART, _TOLD = "__part", "__told"
_TEXTS = exp.DataType.build("VARCHAR[]", dialect="postgres")


def each_value_once(
    parts: "list[tuple[exp.Select | exp.Union, list[tuple[exp.Identifier, exp.Expr]]]]",
) -> "exp.Select | exp.Union":
    """The rows of a graph session's UNION ``parts``, each part with the name and projection of its
    every column in order, and each node, edge and path in them read one way: as the first part that
    answers it reads it. Two labels of one node read it as two values -- the label named, and the
    columns of that label -- which are told apart as one (value_identity)."""
    told = [
        n for n in range(len(parts[0][1])) if any(TOLD_APART_AS in c[n][1].meta for _, c in parts)
    ]
    if not told:
        rows = parts[0][0]
        for query, _ in parts[1:]:
            rows = exp.Union(this=rows, expression=query, distinct=False)
        return rows
    union: exp.Select | exp.Union | None = None
    for at, (query, columns) in enumerate(parts):
        alias = f"_part{at}"
        selected: list[exp.Expr] = []
        identities: list[exp.Expr] = []
        for n, (name, projection) in enumerate(columns):
            value: exp.Expression = exp.column(name.copy(), table=alias)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            of = projection.meta.get(TOLD_APART_AS)
            if isinstance(projection.unalias(), exp.Null):
                # Written again: a null read from a subquery has a type (PostgreSQL's text).
                value, of = exp.null(), None
            elif of is not None and of[1]:
                # A walk's list is one of JSON values, a pattern's one JSON value: JSON, both.
                value = exp.cast(exp.Anonymous(this="to_json", expressions=[value]), "JSON")
            if n in told:
                identity = exp.null() if of is None else value_identity(value, *of)
                identities.append(
                    exp.alias_(exp.Cast(this=identity, to=_TEXTS.copy()), f"{_TOLD}{n}")
                )
            value.meta[ELEMENTS_BUILT] = True
            selected.append(exp.alias_(value, name.copy()))
        selected += [exp.alias_(exp.Literal.number(at), _PART), *identities]
        arm = exp.select(*selected).from_(
            exp.alias_(exp.Subquery(this=query), alias=alias, table=True)
        )
        union = arm if union is None else exp.Union(this=union, expression=arm, distinct=False)
    answered: list[exp.Expr] = []
    for n, (name, _) in enumerate(parts[0][1]):
        value: exp.Expression = exp.column(name.copy(), table="_read")  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if n in told:
            identity = exp.column(f"{_TOLD}{n}", table="_read")
            first = exp.Window(
                this=exp.FirstValue(this=value.copy()),
                partition_by=[identity],
                order=exp.Order(expressions=[exp.Ordered(this=exp.column(_PART, table="_read"))]),
            )
            untold = exp.Is(this=identity.copy(), expression=exp.null())
            value = exp.Case(ifs=[exp.If(this=untold, true=value)], default=first)
        value.meta[ELEMENTS_BUILT] = True
        answered.append(exp.alias_(value, name.copy()))
    return exp.select(*answered).from_(
        exp.alias_(exp.Subquery(this=union), alias="_read", table=True)
    )


def _typed(value: exp.Expression, kind: exp.DataType | None) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``value`` cast to ``kind``; as it is where the property has no type (no table holds it)."""
    return value if kind is None else exp.Cast(this=value, to=kind)


def key_names(nm: "NodeMapping") -> list[str]:
    """The columns of ``nm``'s key, in key order (select_builder.node_key_text). A graph session's
    node is told apart by its graph identity, the same under each of its labels, but where its
    relation names its table's own key (PART_KEY, REQ-2176)."""
    if is_session_node(nm) and not nm.id_column.startswith(PART_KEY):
        return [GRAPH_ID]
    return list(nm.key_columns) if len(nm.key_columns) > 1 else [nm.id_column]


#: Meta of the union of types a node of no one type is drawn from (_build_domain_union): the
#: variable it is drawn as, by which a stage's rows are read again for one type (of_one_type).
DOMAIN_UNION = "provisa_domain_union"


#: Meta of a read of every relationship that reads none (_build_all_rels_union): no relationship
#: the hop can be, so it matches no row.
READS_NOTHING = "provisa_reads_nothing"


@dataclass(frozen=True, eq=False)
class CarriedUnion:
    """A node of no one type a WITH carries as its union's columns, where a later stage may read
    it as one of its types (of_one_type): a WITH that skips or limits its rows carries none, as
    its rows of one type are not its rows."""

    #: The WITH (its CTE).
    stage: str
    #: Its place among the nodes the WITH carries so, which names the WITH's rows of one type.
    place: int
    #: The types the node may be: a graph session's own labels last, so a node of several labels
    #: is read as the first of them alone (label_map.apart_from), as _read_as_one_type reads it.
    arms: "tuple[NodeMapping, ...]"
    #: The variable its stage draws it as from its union; None where it reads it from an earlier
    #: WITH (``earlier``).
    drawn: str | None
    #: Its name in the earlier WITH it is read from, and that WITH's own.
    earlier: "tuple[str, CarriedUnion] | None"


def _branches(query: exp.Expression) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The selects a UNION ALL puts together, in its order; ``query`` alone where it is none."""
    if isinstance(query, exp.Union) and not query.args.get("distinct"):
        return [*_branches(query.this), *_branches(query.expression)]
    return [query]


def _union_all(branches: list[exp.Expression]) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    union = branches[0]
    for branch in branches[1:]:
        union = exp.Union(this=union, expression=branch, distinct=False)
    return union


def _is_arm_of(arm: exp.Expression, nm: "NodeMapping") -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``arm`` of a union of types reads ``nm``'s nodes (its ``__label``)."""
    return isinstance(arm, exp.Select) and any(
        s.alias_or_name == "__label"
        and isinstance(s.unalias(), exp.Literal)
        and s.unalias().name == nm.label
        for s in arm.expressions
    )


#: How the column a node's key is carried in to be joined on is named, alone or after the column of
#: the end it is of, however an engine reads a name's case.
_JOINED_KEY = re.compile(r"__key\d+$", re.IGNORECASE)


def names_joined_key(name: str) -> bool:
    """Whether ``name`` is one a column a node's key is joined on has."""
    return _JOINED_KEY.search(name) is not None


def not_a_joined_key(name: str) -> str:
    """``name``, which a statement reads as a property; refused where it names the column a node's
    key is joined on, whose real value the role may read masked (REQ-039)."""
    if names_joined_key(name):
        raise CypherTranslateError(f"{name} names the key a node is joined on, not a property")
    return name


def property_read(name: str) -> str:
    """``name``, which a statement reads as a property of what no label's columns answer for;
    refused where it names a column a node is carried in beside its properties (REQ-039)."""
    if not names_joined_key(name) and (of_union_row(name) or names_carried_key(name)):
        raise CypherTranslateError(f"{name} names a column a node is held in, not a property")
    return not_a_joined_key(name)


def _arm_keys(arm: exp.Select, nm: "NodeMapping") -> list[exp.Expr]:
    """Each column of ``nm``'s key as ``arm``, a read of its table, carries it to be joined on
    (``__key<i>``): its real value, which a role may read masked or not at all (told), so no
    property a statement names may be the same column."""
    read = arm.args["from_"].this.alias
    keys = {f"__key{i}": k for i, k in enumerate(key_names(nm))}
    for name in arm.named_selects:
        not_a_joined_key(name)
    return [exp.alias_(told(read, nm, k), name) for name, k in keys.items()]


def _one_type_arms(
    branch: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    var: str,
    nm: "NodeMapping",
    read: "NodeMapping",
) -> bool:
    """Each union ``var`` is drawn from in ``branch`` (a stage's rows, or one reading of them)
    narrowed in place to ``nm``'s arm, beside its key (``__key<i>``), as _build_domain_union's
    ``only`` builds it: read from ``read``'s relation, ``nm``'s without the nodes of the arms
    before it (label_map.apart_from); False where a union of them has no arm of ``nm``, so the
    branch reads no row of it."""
    unions = [
        node
        for node in branch.walk()
        if isinstance(node, (exp.Select, exp.Union)) and node.meta.get(DOMAIN_UNION) == var
    ]
    if not unions:
        raise CypherTranslateError(
            f"A WITH carries {var} as a node of several types, though its rows draw it from no "
            "union of them"
        )
    for named in [n for n in branch.walk() if isinstance(n, (exp.Select, exp.Group))]:
        # A walk's end goes on by its columns' names (_walked_columns): its key beside them.
        places = [i for i, e in enumerate(named.expressions) if e.meta.get(DOMAIN_UNION) == var]
        for at in reversed(places):
            keys = [
                exp.column(f"__key{i}", table=named.expressions[at].table)
                for i, _ in enumerate(key_names(nm))
            ]
            named.set(
                "expressions", [*named.expressions[: at + 1], *keys, *named.expressions[at + 1 :]]
            )
    for union in unions:
        arms = [arm for arm in _branches(union) if _is_arm_of(arm, nm)]
        if not arms:
            return False
        for arm in arms:
            assert isinstance(arm, exp.Select)
            if "__key0" not in arm.named_selects:
                # An arm of the whole union, not one a reading of the stage built for its type.
                if read is not nm:
                    table = arm.args["from_"].this
                    table.set("this", exp.Identifier(this=read.sql_table_name, quoted=True))
                arm.select(*_arm_keys(arm, nm), copy=False)
        narrowed = _union_all(arms)
        narrowed.meta[DOMAIN_UNION] = var
        if narrowed is not union:
            union.replace(narrowed)
    return True


def arm_place(arms: "tuple[NodeMapping, ...]", nm: "NodeMapping") -> int:
    """The place of the type ``nm`` among ``arms`` (by identity)."""
    return next(i for i, arm in enumerate(arms) if arm is nm)


def typed_stage_name(stage: str, picks: "dict[str, tuple[CarriedUnion, NodeMapping]]") -> str:
    """The name of the CTE of the WITH ``stage``'s rows of one type each node ``picks`` names is
    read as (of_one_type): each node's place among those the WITH carries so, and the place of the
    type among its arms. Never a type's name, which two types may share once made an identifier."""
    named = (
        f"{held.place}t{arm_place(held.arms, nm)}"
        for held, nm in sorted(picks.values(), key=lambda pick: pick[0].place)
    )
    return "__".join((stage, *named))


def of_one_type(
    query: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    drawn: "dict[str, tuple[NodeMapping, NodeMapping]]",
    carried: "dict[str, Callable[[str], str | None]]",
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """A WITH's rows (``query``, a CTE) of the one type ``drawn`` gives each node of no one type
    the stage draws, by its variable: each union it is drawn from narrowed to that type's arm,
    which carries its key, and a reading of the stage that draws no node of that type left out.
    ``carried``: each earlier WITH the stage reads such a node from -> what a reading of the stage
    reads in its place, by the CTE it reads under that WITH's name (the WITH's rows, or its rows of
    one type): its rows of the one type (a CTE), read under the earlier WITH's name; None for a
    reading of rows of another type, left out. A later stage reads the node's rows from it, a hop
    from the node joined on its key along its type's own relationships (REQ-603)."""
    query = query.copy()
    kept = [
        b
        for b in _branches(query)
        if all(_one_type_arms(b, v, nm, read) for v, (nm, read) in drawn.items())
        and _reads_one_type(b, carried)
    ]
    if not kept:
        raise CypherTranslateError(
            "A node a WITH carries is read as one of the types it may be, though no row of the "
            "WITH is of that type"
        )
    return _union_all(kept)


def _reads_one_type(
    branch: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    carried: "dict[str, Callable[[str], str | None]]",
) -> bool:
    """Each earlier WITH's rows ``branch`` reads (by the WITH's name) read in place as ``carried``
    gives them; False, the branch left as it is, where one is rows of another type."""
    reads = [t for t in branch.find_all(exp.Table) if not t.db and t.alias_or_name in carried]
    named = [(t, carried[t.alias_or_name](t.name)) for t in reads]
    if any(name is None for _t, name in named):
        return False
    for table, name in named:
        table.set("alias", exp.TableAlias(this=exp.to_identifier(table.alias_or_name)))
        table.set("this", exp.to_identifier(name))
    return True


def _key_column(alias: str, column: str) -> exp.Column:
    return exp.Column(
        this=exp.Identifier(this=column, quoted=True), table=exp.Identifier(this=alias)
    )


def _one_row_edge(
    rm: "RelationshipMapping",
    sa: str,
    ta: str,
    nm: "NodeMapping",
    via_alias: str | None,
    ends: "tuple[NodeMapping, NodeMapping]",
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether an edge of ``rm``, a relationship from ``nm``'s table to itself read from ``sa`` to
    ``ta``, relates a row to itself: read from one row's own columns where the relationship joins
    on the table's key -- the junction's two keys, or the row's reference and its own key -- so
    no second read of the table is compared with the first (REQ-603); else the two reads' keys.
    ``ends``: the mappings ``sa`` and ``ta`` are read by (a part of a session's label, or
    ``nm``)."""
    keys = tuple(key_names(nm))
    src_cols, tgt_cols = key_list(rm.source_read), key_list(rm.target_read)
    computed = rm.source_expr is not None or rm.target_expr is not None
    pairs: list[tuple[exp.Expression, exp.Expression]] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if rm.via is not None and via_alias is not None and src_cols == tgt_cols == keys:
        pairs = [
            (via_column(via_alias, rm.via.read_as(s)), via_column(via_alias, rm.via.read_as(t)))
            for s, t in zip(rm.via.source_columns, rm.via.target_columns, strict=True)
        ]
    elif rm.via is None and not computed and rm.source_constant is None and tgt_cols == keys:
        pairs = [(_key_column(sa, s), _key_column(sa, t)) for s, t in zip(src_cols, tgt_cols)]
    elif rm.via is None and not computed and rm.source_constant is None and src_cols == keys:
        pairs = [(_key_column(ta, t), _key_column(ta, s)) for s, t in zip(src_cols, tgt_cols)]
    if not pairs or len(pairs) != len(keys):
        if ends != (nm, nm):
            return exp.EQ(
                this=as_told(node_identity(sa, ends[0]), (sa, ends[0])),
                expression=as_told(node_identity(ta, ends[1]), (ta, ends[1])),
            )
        return _same_row(sa, ta, nm)
    same = exp.EQ(this=pairs[0][0], expression=pairs[0][1])
    for left, right in pairs[1:]:
        same = exp.And(this=same, expression=exp.EQ(this=left, expression=right))
    return as_told(same, (sa, ends[0]), (ta, ends[1]))


def _same_row(left: str, right: str, nm: "NodeMapping") -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``left`` and ``right``, two reads of ``nm``'s table, are one row: its whole key."""
    keys = [exp.EQ(this=told(left, nm, k), expression=told(right, nm, k)) for k in key_names(nm)]
    same = keys[0]
    for key in keys[1:]:
        same = exp.And(this=same, expression=key)
    return same


def tags_given(lm: "CypherLabelMap") -> bool:
    """Whether ``lm`` is a graph session's overlay in which the session gives a model node a tag:
    every tag on a model node is a label the session reads that node's type as (read_as)."""
    return lm.session_walk is not None and bool(lm.read_as)


def tags_any(lm: "CypherLabelMap", types: "Iterable[str]") -> bool:
    """Whether the session of ``lm`` tags a node of one of the model types ``types``."""
    return tags_given(lm) and not lm.tagged_types().isdisjoint(types)


def model_labels(
    lm: "CypherLabelMap", nm: "NodeMapping", identity: exp.Expression
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The labels of the model node of type ``nm`` and graph identity ``identity`` in ``lm``: its
    type's, and, where the session tags nodes of that type (:func:`tags_given`,
    CypherLabelMap.tagged_types), each tag it gives this one, from its labels relation
    (label_map.SESSION_LABELS_RELATION, REQ-2176). A type it tags none of looks nothing up, so a
    read over many types (the catalog's) does not look up each of their rows."""
    own = exp.Array(value_constructor=False, expressions=[exp.Literal.string(nm.label)])
    walk = lm.session_walk
    if walk is None or not tags_any(lm, [nm.type_name]):
        return own
    held = exp.Table(
        this=exp.to_identifier(SESSION_LABELS_RELATION),
        db=exp.to_identifier(walk.schema_name),
        catalog=exp.to_identifier(walk.catalog_name),
        alias=exp.TableAlias(this=exp.to_identifier("_tags")),
    )
    given = (
        exp.select(exp.ArrayAgg(this=exp.column("label", table="_tags")))
        .from_(held)
        .where(exp.EQ(this=exp.column("node_id", table="_tags"), expression=identity.copy()))
    )
    none = exp.Cast(
        this=exp.Array(value_constructor=False, expressions=[]),
        to=exp.DataType.build("VARCHAR[]", dialect="postgres"),
    )
    return exp.ArrayConcat(
        this=own, expressions=[exp.Coalesce(this=exp.Subquery(this=given), expressions=[none])]
    )


def labels_pair(nm: "NodeMapping", alias: str | None = None) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The key and value by which the node JSON of ``nm``'s row (read as ``alias``) names its every
    label, a graph session's node's (REQ-2176), which labels() of a node held as a value reads;
    none for a model node, whose label is its type's."""
    if not is_session_node(nm):
        return []
    table = exp.Identifier(this=alias) if alias is not None else None
    held = exp.Column(this=exp.Identifier(this=LABELS_COLUMN, quoted=True), table=table)
    # As JSON: a list is no value Trino's JSON_OBJECT takes (to_json is CAST AS JSON there).
    return [exp.Literal.string("labels"), exp.Anonymous(this="to_json", expressions=[held])]


def _node_value(nm: "NodeMapping", one_shape: bool) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``nm``'s row as the node JSON value a domain union's arm carries (NODE_COLUMN). ``one_shape``:
    as a node read by its label is (graph_rewriter._build_row_cast), key for key."""
    kv: list[exp.Expression] = [  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        exp.JSONKeyValue(
            this=exp.Literal.string("id"),
            expression=node_identity(None, nm),
        ),
        exp.JSONKeyValue(this=exp.Literal.string("label"), expression=exp.Literal.string(nm.label)),
    ]
    if one_shape:
        kv.append(
            exp.JSONKeyValue(
                this=exp.Literal.string("tableLabel"),
                expression=exp.Literal.string(nm.table_label),
            )
        )
    # In name order, as the union's property columns were; every column under its own name, ``id``
    # and ``label`` included, held apart from the node's own keys.
    props: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    for prop in nm.properties if one_shape else sorted(nm.properties):
        # Its column as the column holds it, a list a list and a number a number (each arm's
        # value is JSON, so the arms need no one type); null with none.
        value = (
            exp.Column(this=exp.Identifier(this=nm.properties[prop], quoted=True))
            if nm.physical_properties.get(prop)
            else exp.null()
        )
        props.append(exp.JSONKeyValue(this=exp.Literal.string(prop), expression=value))
    if one_shape:
        props.append(
            exp.JSONKeyValue(
                this=exp.Literal.string(NODE_KEY_PROPERTY), expression=node_key(None, nm)
            )
        )
    kv.append(
        exp.JSONKeyValue(
            this=exp.Literal.string("properties"),
            expression=exp.JSONObject(return_type=False, encoding=False, expressions=props),
        )
    )
    labels = labels_pair(nm)
    if labels:
        kv.append(exp.JSONKeyValue(this=labels[0], expression=labels[1]))
    return exp.JSONObject(return_type=False, encoding=False, expressions=kv)


class _UnionMixin:  # mixin for _Translator
    if TYPE_CHECKING:
        # State and collaborating methods this mixin reads off ``self``; they belong to
        # ``_Translator``, the only class it is mixed into. Guarded, because an unconditional stub
        # would sit ahead of the real definition in the MRO and shadow it at runtime.
        from provisa.gql.label_map import CypherLabelMap
        from provisa.gql.written_walk import WrittenWalk

        _lm: CypherLabelMap
        _all_rels_ends: dict[str, list[str]]
        _keyed_ends: dict[str, set[str | None]]
        _all_rels_name: str
        _all_rels_mappings: list[RelationshipMapping]
        _var_table: dict[str, tuple[str, NodeMapping | None]]
        _union_columns: dict[str, list[str]]
        _walks_to: dict[str, WrittenWalk | None]
        _union_arms: dict[str, list[NodeMapping]]
        _graph_id_unions: set[str]
        _one_shape: bool
        _ast: Any

        def _labels_are_read(self, var: str) -> bool: ...

        def _keys_are_read(self) -> bool: ...

        def _ids_are_answered(self, *of: str | None) -> bool: ...

        def _reads_value(self, var: str | None, *, renamed: bool = True) -> bool: ...

        def _properties_are_read(self, var: str) -> bool: ...

        def _zero_hop_paths(self) -> dict[str, str]: ...

        def _node_as_one_value(self, var: str) -> bool: ...

        def _referenced_var_props(self, var: str) -> list[str]: ...

        def _required_var_props(self, var: str) -> list[str]: ...

    def _tags_pair(
        self, nm: "NodeMapping", identity: exp.Expression, tagged: bool
    ) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The key and value by which a model node's JSON in a read of every relationship names
        its every label where the statement reads them (``tagged``): its type's and each tag the
        graph session gives it (:func:`model_labels`), read within the node's own arm, where the
        session's labels are matched with that one row; none for a session node, whose own labels
        pair names them (labels_pair)."""
        if not tagged or is_session_node(nm) or not tags_given(self._lm):
            return []
        every = model_labels(self._lm, nm, identity)
        # As JSON: a list is no value Trino's JSON_OBJECT takes (to_json is CAST AS JSON there).
        return [exp.Literal.string("labels"), exp.Anonymous(this="to_json", expressions=[every])]

    def _build_all_rels_union(
        self,
        src_var: str | None,
        rel_var: str | None,
        tgt_var: str | None,
        src_domain: str | None = None,
        tgt_domain: str | None = None,
        *,
        src_type: str | None = None,
        tgt_type: str | None = None,
        rel_type: str | None = None,
        alias: str | None = None,
        undirected: bool = False,
        src_props_of: str | None = None,
        tgt_props_of: str | None = None,
        loop: bool = False,
        src_keys: bool = False,
        tgt_keys: bool = False,
        path_var: str | None = None,
    ) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Build UNION ALL subquery over all relationship types for fully-unlabeled patterns
        (only ``rel_type``'s when it names one).

        src_domain / tgt_domain constrain the union to only include rels whose
        source / target node belongs to the named domain (PascalCase domain label).
        Pass None or "__all__" to leave that side unconstrained. src_type / tgt_type constrain it
        to the rels whose source / target is that node type (an endpoint labeled with a table).

        ``alias`` names the subquery, the statement's own name for its one read where not given: a
        statement reading several such hops reads each under its own (translator_every_rel). ``undirected``: each relationship read from either end, a
        self-loop once. ``src_props_of`` / ``tgt_props_of``: the variable whose referenced
        properties an end carries, where its column is not named by it (an end the statement
        already holds). ``loop``: only each relationship from a row to itself (a self-loop),
        that row's key on both ends. ``src_keys`` / ``tgt_keys``: each key column of an end's row
        beside it, ``<column>__key<i>``, for a node the statement already holds to be joined on,
        by its real value, which nothing the statement answers reads (node_keys.told).
        ``path_var``: the path the pattern is bound to.
        """
        # An anonymous end's column is named as no variable is, so an outer statement's variable
        # an inner statement reads (its ``n``) is never this union's column.
        src_col = src_var or "__src"
        rel_col = rel_var or "__rel"
        tgt_col = tgt_var or "__tgt"
        if alias is None:
            alias = self._all_rels_name
            self._all_rels_alias = alias
            self._all_rels_src_col = src_col
            self._all_rels_rel_col = rel_col
            self._all_rels_tgt_col = tgt_col

        src_type_set = (
            set(self._lm.domains.get(src_domain, []))
            if src_domain and src_domain != "__all__"
            else None
        )
        tgt_type_set = (
            set(self._lm.domains.get(tgt_domain, []))
            if tgt_domain and tgt_domain != "__all__"
            else None
        )

        # A node is one value wherever a statement reads it, with every property its type has: an
        # end the statement reads as a value -- itself, or in the relationship or the path it is an
        # end of -- carries them all. Any other end carries the properties the statement reads of
        # it, so a type's columns no part of the answer holds are never read.
        ends_read = self._reads_value(rel_var) or self._reads_value(path_var)

        def carried(var: str) -> "set[str] | None":
            """The properties an end carries of ``var``; None for every one its type has."""
            if ends_read or self._reads_value(var):
                return None
            return set(self._referenced_var_props(var))

        # An end read as a value (None below), and an edge, holds the identity the role may read.
        src_ids_tell = not self._ids_are_answered(src_props_of or src_col, rel_var, path_var)
        tgt_ids_tell = not self._ids_are_answered(tgt_props_of or tgt_col, rel_var, path_var)
        src_props_wanted = carried(src_props_of or src_col)
        tgt_props_wanted = carried(tgt_props_of or tgt_col)

        def tagged(var: str) -> bool:
            """Whether the end ``var`` lands in names the tags a graph session gives its model
            node: the statement reads its labels, or the node as a value a later clause may read
            them of (REQ-2176)."""
            return tags_given(self._lm) and (
                ends_read or self._reads_value(var) or self._labels_are_read(var)
            )

        src_tagged = tagged(src_props_of or src_col)
        tgt_tagged = tagged(tgt_props_of or tgt_col)

        branches: list[exp.Select] = []
        # The node types each end may be, and the relationships the edge may be, which a property
        # read of one of them takes its one type from (expr_context.resolve_property).
        # Held across the hops of a statement: each hop's columns are its own.
        self._all_rels_ends.setdefault(src_col, [])
        self._all_rels_ends.setdefault(tgt_col, [])
        required = self._required_var_props(rel_var) if rel_var else []
        # A hop of one type is a join of its ends' tables, whose nodes have an ``_id``; read as
        # values for a session's label (label_map.read_as), they have it still.
        in_parts = {*self._lm.read_as, *self._lm.parts}
        keyed = rel_type is not None and not in_parts.isdisjoint({src_type, tgt_type})
        # A distinct UNION's part gives each end the ``_id`` a node read by its label has, and so
        # does a statement that reads it (g._id).
        keyed = keyed or self._keys_are_read()
        with_key = keyed or self._one_shape
        for rm, reverse, src_nm, tgt_nm in self._rels_read(
            src_type,
            tgt_type,
            src_type_set,
            tgt_type_set,
            rel_type,
            required,
            undirected=undirected,
            loop=loop,
        ):
            sa = f"_s_{rm.rel_type.lower()[:20]}"
            ta = f"_t_{rm.rel_type.lower()[:20]}"

            # The properties each end carries are those of the column it lands in.
            s_wanted, t_wanted = (
                (tgt_props_wanted, src_props_wanted)
                if reverse
                else (src_props_wanted, tgt_props_wanted)
            )
            s_tagged, t_tagged = (tgt_tagged, src_tagged) if reverse else (src_tagged, tgt_tagged)
            # Each end's identity and key text hold every column of a compound key.
            src_compound_id, tgt_compound_id = (
                node_identity(sa, src_nm),
                node_identity(ta, tgt_nm),
            )
            s_tells, t_tells = (
                (tgt_ids_tell, src_ids_tell) if reverse else (src_ids_tell, tgt_ids_tell)
            )
            if s_tells and s_wanted is not None:
                src_compound_id = as_told(src_compound_id, (sa, src_nm))
            if t_tells and t_wanted is not None:
                tgt_compound_id = as_told(tgt_compound_id, (ta, tgt_nm))
            src_props_exprs: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]
            for prop_name, col_name in src_nm.properties.items():
                if s_wanted is not None and prop_name not in s_wanted:
                    continue
                src_props_exprs.extend(
                    [
                        exp.Literal.string(prop_name),
                        exp.Column(
                            this=exp.Identifier(this=col_name, quoted=True),
                            table=exp.Identifier(this=sa),
                        ),
                    ]
                )
            if with_key and (s_wanted is None or NODE_KEY_PROPERTY in s_wanted):
                src_props_exprs += [
                    exp.Literal.string(NODE_KEY_PROPERTY),
                    self._end_own_id(sa, src_nm),
                ]
            src_json = exp.Anonymous(
                this="JSON_OBJECT",
                expressions=[
                    exp.Literal.string("id"),
                    src_compound_id,
                    exp.Literal.string("label"),
                    exp.Literal.string(src_nm.label),
                    exp.Literal.string("tableLabel"),
                    exp.Literal.string(src_nm.table_label),
                    exp.Literal.string("properties"),
                    exp.Anonymous(this="JSON_OBJECT", expressions=src_props_exprs),
                    *labels_pair(src_nm, sa),
                    *self._tags_pair(src_nm, src_compound_id, s_tagged),
                ],
            )
            tgt_props_exprs: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]
            for prop_name, col_name in tgt_nm.properties.items():
                if t_wanted is not None and prop_name not in t_wanted:
                    continue
                tgt_props_exprs.extend(
                    [
                        exp.Literal.string(prop_name),
                        exp.Column(
                            this=exp.Identifier(this=col_name, quoted=True),
                            table=exp.Identifier(this=ta),
                        ),
                    ]
                )
            if with_key and (t_wanted is None or NODE_KEY_PROPERTY in t_wanted):
                tgt_props_exprs += [
                    exp.Literal.string(NODE_KEY_PROPERTY),
                    self._end_own_id(ta, tgt_nm),
                ]
            tgt_json = exp.Anonymous(
                this="JSON_OBJECT",
                expressions=[
                    exp.Literal.string("id"),
                    tgt_compound_id,
                    exp.Literal.string("label"),
                    exp.Literal.string(tgt_nm.label),
                    exp.Literal.string("tableLabel"),
                    exp.Literal.string(tgt_nm.table_label),
                    exp.Literal.string("properties"),
                    exp.Anonymous(this="JSON_OBJECT", expressions=tgt_props_exprs),
                    *labels_pair(tgt_nm, ta),
                    *self._tags_pair(tgt_nm, tgt_compound_id, t_tagged),
                ],
            )
            # Its type and both ends' keys, as a hop of its one type names it (path_edge_json):
            # two relationships of two types between the same rows are two (REQ-394).
            edge_id: exp.Expression = exp.DPipe(
                safe=True,
                this=exp.DPipe(
                    safe=True,
                    this=exp.DPipe(
                        safe=True,
                        this=exp.Literal.string(f"{rm.rel_type}:"),
                        expression=node_key_text(sa, src_nm),
                    ),
                    expression=exp.Literal.string("-"),
                ),
                expression=node_key_text(ta, tgt_nm),
            )
            edge_tells = (
                not self._ids_are_answered(rel_var, path_var)
                and not ends_read
                and (src_nm.key_apart or tgt_nm.key_apart)
            )
            if edge_tells:
                edge_id = as_told(edge_id, (sa, src_nm), (ta, tgt_nm))
            # REQ-1586: the junction row's own columns are this edge's properties, so an
            # all-relationships result carries them exactly as a named pattern does.
            via_alias = via_alias_for(rm, rel_var or ta) if rm.via is not None else None
            if rm.via is not None and rm.via.identity_column is not None:
                assert via_alias is not None
                edge_id = via_column(via_alias, rm.via.identity_column)  # REQ-2176
            edge_props: list[exp.Expression] = []
            if rm.via is not None:
                assert via_alias is not None
                for prop_name, col in rm.via.attributes.items():
                    edge_props.append(exp.Literal.string(prop_name))
                    edge_props.append(via_column(via_alias, rm.via.read_as(col)))
            edge_json: exp.Expression = exp.JSONObject(  # pyright: ignore[reportPrivateImportUsage]
                return_type=False,
                encoding=False,
                expressions=[
                    exp.JSONKeyValue(this=exp.Literal.string("id"), expression=edge_id),
                    exp.JSONKeyValue(
                        this=exp.Literal.string("type"),
                        expression=exp.Literal.string(rm.rel_type),
                    ),
                    exp.JSONKeyValue(this=exp.Literal.string("startNode"), expression=src_json),
                    exp.JSONKeyValue(this=exp.Literal.string("endNode"), expression=tgt_json),
                    exp.JSONKeyValue(
                        this=exp.Literal.string("properties"),
                        expression=exp.Anonymous(this="JSON_OBJECT", expressions=edge_props),
                    ),
                    # REQ-1586: a junction-backed edge names the table its attributes came from,
                    # beside properties rather than inside them so it cannot collide with a column.
                    *(
                        []
                        if rm.via is None
                        else [
                            exp.JSONKeyValue(
                                this=exp.Literal.string("junctionTable"),
                                expression=exp.Literal.string(rm.via.table_name),
                            )
                        ]
                    ),
                ],
            )

            if self._one_shape and not edge_tells:
                via = None if via_alias is None or rm.via is None else (via_alias, rm.via)
                edge_json = path_edge_json(
                    rm.rel_type, sa, src_nm, ta, tgt_nm, via=via, with_id=True
                )

            branch = exp.select(
                exp.alias_(tgt_json if reverse else src_json, src_col),
                exp.alias_(edge_json, rel_col),
                exp.alias_(src_json if reverse else tgt_json, tgt_col),
                # The edge's own properties alone, which r.<prop> reads: the edge's JSON carries
                # an id built from both endpoints' keys, and a condition on a value of it would
                # match the two tables by their keys as well as by the relationship (REQ-603).
                exp.alias_(
                    exp.Anonymous(this="JSON_OBJECT", expressions=list(edge_props)),
                    edge_properties_column(rel_col),
                ),
                exp.alias_(exp.Literal.string(rm.rel_type), edge_type_column(rel_col)),
                *(
                    [
                        exp.alias_(
                            edge_name(rm, rm.rel_type, (sa, src_nm), (ta, tgt_nm), via_alias),
                            edge_name_column(rel_col),
                        )
                    ]
                    if self._walk_beside  # type: ignore[attr-defined]
                    else []
                ),
            ).from_(
                exp.alias_(
                    exp.Table(
                        this=exp.Identifier(this=src_nm.sql_table_name, quoted=True),
                        db=exp.Identifier(this=src_nm.schema_name, quoted=True),
                        catalog=exp.Identifier(this=src_nm.catalog_name, quoted=True),
                    ),
                    alias=sa,
                )
            )
            if rm.via is not None:
                # REQ-1586: a junction-backed edge in the union reaches its target through the
                # junction table, so the branch carries the same two joins a named pattern emits.
                assert via_alias is not None
                for d in _make_junction_joins(rm, False, tgt_nm, ta, sa, "INNER", via_alias):
                    branch = branch.join(d["table"], on=d["on"], join_type=d["join_type"])
            else:
                composite = composite_key_on(rm, sa, ta)
                branch = branch.join(
                    exp.alias_(
                        exp.Table(
                            this=exp.Identifier(this=tgt_nm.sql_table_name, quoted=True),
                            db=exp.Identifier(this=tgt_nm.schema_name, quoted=True),
                            catalog=exp.Identifier(this=tgt_nm.catalog_name, quoted=True),
                        ),
                        alias=ta,
                    ),
                    on=exp.EQ(
                        this=(
                            _const_literal(rm.source_constant)
                            if rm.source_constant is not None
                            else (
                                fill_alias(rm.source_expr, sa, quoted=False)
                                if rm.source_expr is not None
                                else exp.Column(
                                    this=exp.Identifier(this=rm.source_read, quoted=True),
                                    table=exp.Identifier(this=sa),
                                )
                            )
                        ),
                        expression=(
                            fill_alias(rm.target_expr, ta, quoted=False)
                            if rm.target_expr is not None
                            else exp.Column(
                                this=exp.Identifier(this=rm.target_read, quoted=True),
                                table=exp.Identifier(this=ta),
                            )
                        ),
                    )
                    if composite is None
                    else composite,
                    join_type="INNER",
                )
            own_nm = self._lm.nodes[rm.source_label]
            if loop:
                # The relationship's two ends are one row.
                branch = branch.where(
                    _one_row_edge(rm, sa, ta, own_nm, via_alias, (src_nm, tgt_nm))
                )
            elif reverse and rm.source_label == rm.target_label:
                # A self-loop read from either end is one match, read forward.
                one_row = _one_row_edge(rm, sa, ta, own_nm, via_alias, (src_nm, tgt_nm))
                branch = branch.where(exp.Not(this=exp.paren(one_row)))
            near_alias, near_nm, far_alias, far_nm = (
                (ta, tgt_nm, sa, src_nm) if reverse else (sa, src_nm, ta, tgt_nm)
            )
            for wanted, col, a, nm in (
                (src_keys, src_col, near_alias, near_nm),
                (tgt_keys, tgt_col, far_alias, far_nm),
            ):
                if wanted:
                    branch = branch.select(
                        *(
                            exp.alias_(told(a, nm, k), f"{col}__key{i}")
                            for i, k in enumerate(key_names(nm))
                        ),
                        append=True,
                    )
            branches.append(branch)
            self._all_rels_ends[src_col].append(near_nm.type_name)
            self._all_rels_ends[tgt_col].append(far_nm.type_name)
            self._all_rels_mappings.append(rm)
            if keyed:
                self._keyed_ends.setdefault(src_col, set()).add(self._key_of(near_nm))
                self._keyed_ends.setdefault(tgt_col, set()).add(self._key_of(far_nm))

        session = self._session_arm(
            src_col,
            rel_col,
            tgt_col,
            src_domain if src_domain != "__all__" else None,
            tgt_domain if tgt_domain != "__all__" else None,
            src_type=src_type,
            tgt_type=tgt_type,
            rel_type=rel_type,
            required=required,
            undirected=undirected,
            loop=loop,
            src_keys=src_keys,
            tgt_keys=tgt_keys,
        )
        if session is not None:
            branches.append(session)
            if keyed:
                self._keyed_ends.setdefault(src_col, set()).add(None)
                self._keyed_ends.setdefault(tgt_col, set()).add(None)

        if not branches:
            # No relationship the pattern can be (an empty graph, or none between the ends'
            # labels): it matches no row -- null under an OPTIONAL MATCH -- never an error
            # (REQ-347). The read of none, with the columns a read of one has.
            def _none(name: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
                null = exp.Cast(this=exp.Null(), to=exp.DataType.build("JSON"))
                return exp.alias_(null, name)  # pyright: ignore[reportReturnType]

            # An end held as a row of one table is joined on its key columns, which the read
            # of none has too.
            held_keys = [
                exp.alias_(exp.null(), f"{col}__key{i}")
                for wanted, col, of in (
                    (src_keys, src_col, src_type),
                    (tgt_keys, tgt_col, tgt_type),
                )
                if wanted and of is not None
                for i, _ in enumerate(
                    key_names(self._lm.parts[of][1] if of in self._lm.parts else self._lm.nodes[of])
                )
            ]
            nothing = exp.select(
                _none(src_col),
                _none(rel_col),
                _none(tgt_col),
                _none(edge_properties_column(rel_col)),
                exp.alias_(
                    exp.Cast(this=exp.Null(), to=exp.DataType.build("VARCHAR")),
                    edge_type_column(rel_col),
                ),
                *(
                    [
                        exp.alias_(
                            exp.Cast(this=exp.Null(), to=exp.DataType.build("VARCHAR")),
                            edge_name_column(rel_col),
                        )
                    ]
                    if self._walk_beside  # type: ignore[attr-defined]
                    else []
                ),
                *held_keys,
            ).where(exp.false())
            nothing.meta[READS_NOTHING] = True
            return exp.alias_(exp.Subquery(this=nothing), alias=alias, table=True)  # pyright: ignore[reportReturnType]

        union: exp.Expression = branches[0]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        for b in branches[1:]:
            union = exp.Union(this=union, expression=b, distinct=False)
        return exp.alias_(exp.Subquery(this=union), alias=alias, table=True)  # pyright: ignore[reportReturnType]

    def _rels_read(
        self,
        src_type: str | None,
        tgt_type: str | None,
        src_types: set[str] | None,
        tgt_types: set[str] | None,
        rel_type: str | None,
        required: list[str],
        *,
        undirected: bool,
        loop: bool,
    ) -> "Iterator[tuple[RelationshipMapping, bool, NodeMapping, NodeMapping]]":
        """Each read of a relationship a hop of no one pair of tables takes (_build_all_rels_union):
        the relationship, whether the pattern reads it backward, and its source's and target's
        mapping. ``src_types`` / ``tgt_types``: the types of an end's domain, None for any."""
        walk = self._lm.session_walk
        for rm in self._lm.relationships.values():
            if rm.source_label not in self._lm.nodes or rm.target_label not in self._lm.nodes:
                continue
            if walk is not None and rm.via is not None and rm.via.catalog_name == walk.catalog_name:
                continue  # a graph session's relationships are one arm of their own (_session_arm)
            if rel_type is not None and rm.rel_type != rel_type:
                continue
            # Skip synthetic constant-join rels (e.g. HAS_TABLE to meta tables).
            # These are not real FK traversals and would pull in unrelated domain nodes.
            if rm.constant_source:
                continue
            # Metadata-based prune, as _build_domain_union's: a relationship lacking a property
            # the MATCH's WHERE filters the relationship on is never matched, so its tables are
            # never read.
            if any(p not in rm.properties for p in required):
                continue
            if loop and rm.source_label != rm.target_label:
                continue  # a relationship between two tables relates no row to itself
            # A self-loop read from either end is one match: read forward.
            for reverse in (False, True) if undirected and not loop else (False,):
                # The end the pattern reads first, and the one it reads last: read backward, the
                # relationship's target comes first.
                near, far = (
                    (rm.target_label, rm.source_label)
                    if reverse
                    else (rm.source_label, rm.target_label)
                )
                if src_types is not None and near not in src_types:
                    continue
                if tgt_types is not None and far not in tgt_types:
                    continue
                nears = self._end_mappings(near, src_type, free=src_types is None)
                fars = self._end_mappings(far, tgt_type, free=tgt_types is None)
                for near_nm in nears:
                    # A self-loop is one row: one part of its label on both ends.
                    for far_nm in [near_nm] if loop else fars:
                        src_nm, tgt_nm = (far_nm, near_nm) if reverse else (near_nm, far_nm)
                        yield rm, reverse, src_nm, tgt_nm

    def _end_mappings(self, end: str, named: str | None, *, free: bool) -> "list[NodeMapping]":
        """The mappings a hop's end of the type ``end`` is read by, where the pattern names the
        type ``named`` (None: none; ``free``: no domain either); none where it reads no such
        end."""
        # REQ-2135: an open hop never reads a parameterized table a label did not name.
        if named is None and not self._lm.end_reads(end):
            return []
        # REQ-2376: an end no label names (no table, no domain) is a wildcard, landing only where
        # the domain filter's selection reaches.
        if named is None and free and not self._lm.wildcard_reaches(end):
            return []
        # REQ-1132: mirror _build_domain_union — an unlabeled relationship match roots only on
        # directly-queryable nodes, so an endpoint reachable only by traversal (e.g. the
        # meta/catalog domain for a role without a meta grant) is excluded here too, or this
        # union would emit a direct FROM the role is V001-blocked on.
        return [nm for nm in self._lm.ends_read(end, named) if not nm.traversal_only]

    def _session_arm(
        self,
        src_col: str,
        rel_col: str,
        tgt_col: str,
        src_domain: str | None,
        tgt_domain: str | None,
        *,
        src_type: str | None,
        tgt_type: str | None,
        rel_type: str | None,
        required: list[str],
        undirected: bool,
        loop: bool,
        src_keys: bool,
        tgt_keys: bool,
    ) -> exp.Select | None:
        """The graph session's relationships in a read of the model's and the session's together
        (REQ-2176): every one a row of the session's one relation, once, whichever and however
        many labels its ends have. None where the session holds none the hop may be."""
        walk = self._lm.session_walk
        if walk is None or not any(
            rm.via is not None
            and rm.via.catalog_name == walk.catalog_name
            and rel_type in (None, rm.rel_type)
            and all(p in rm.properties for p in required)
            for rm in self._lm.relationships.values()
        ):
            return None
        labels: list[str | None] = []
        for named in (src_type, tgt_type):
            # A session relationship ends at the session's labels' nodes alone (read.overlay).
            of = self._lm.parts[named][0].read_as if named in self._lm.parts else named
            if of is not None and not is_session_node(self._lm.nodes[of]):
                return None
            labels.append(of)
        hop = self._build_session_hop(  # type: ignore[attr-defined]
            src_col,
            rel_col,
            tgt_col,
            types=None if rel_type is None else [rel_type],
            src_type=labels[0],
            tgt_type=labels[1],
            src_domain=src_domain,
            tgt_domain=tgt_domain,
            alias="_session",
            undirected=undirected,
            loop=loop,
            src_keys=src_keys,
            tgt_keys=tgt_keys,
        )
        return hop.this

    def _end_own_id(self, alias: str, nm: "NodeMapping") -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The ``_id`` of a hop's end ``alias``: its table's, or for a node read by a label the
        session gave it, the one a read of that label alone has."""
        held = self._lm.parts.get(nm.table_name)
        if held is None:
            return node_key(alias, nm)
        return _key_column(alias, NODE_ID if held[0].label is None else GRAPH_ID)

    def _key_of(self, nm: "NodeMapping") -> str | None:
        """The property a hop's end has as its ``_id`` (_end_own_id): its table's one key column;
        None where it is an identity."""
        if is_session_node(nm) or len(nm.key_columns) > 1:
            return None
        return next((p for p, c in nm.properties.items() if c == nm.id_column), None)

    def _walked_columns(self, var: str) -> list[exp.Column] | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The columns of ``var`` a WITH carries it by where the stage draws it as a walk's end,
        whose union has the walk's own beside them: two walks to a node are one node. None for a
        node carried as its union's whole row."""
        if self._walks_to.get(var) is None:
            return None
        named = [node_keys.held(self._var_table[var][0], None, c) for c in self._union_columns[var]]
        named[-1].meta[DOMAIN_UNION] = var
        return named

    def _build_domain_union(
        self,
        var: str,
        domain_name: str,
        only: "NodeMapping | None" = None,
        apart_from: "list[NodeMapping] | None" = None,
        walked: "WrittenWalk | None" = None,
    ) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Build UNION ALL subquery over all types in a domain. ``only``: the one arm of that type,
        its columns those of the whole union, beside each column of its key (``__key<i>``), which
        a hop from the node is joined on (_every_rel_hop); of its nodes, those of none of the arms
        ``apart_from``. ``walked``: the walk the node is the end of, which each arm reads, a row
        for each walk to each node; the one arm of a type reads the walk the union it is of did."""
        if only is None:
            # The name is bound anew: no walk an earlier clause bound it by is its own.
            self._walks_to[var] = walked
        walked = self._walks_to[var]
        type_labels = union_labels(self._lm, domain_name)
        # A node returned bare is one JSON value per arm, of that type's own properties (NODE_COLUMN),
        # beside the properties the statement reads of it (a WHERE, a WITH, an ORDER BY).
        as_one_value = self._node_as_one_value(var)
        # Whether the role does not read the key of one of its nodes as it is stored.
        types = [nm for label in type_labels if (nm := self._lm.nodes.get(label)) is not None]
        apart = any(nm.key_apart for nm in types)
        read_as_value = self._reads_value(var, renamed=not apart)
        if (
            as_one_value
            and not read_as_value
            and not any(
                node == var and self._reads_value(path)
                for path, node in self._zero_hop_paths().items()
            )
            and apart
        ):
            # A WITH carries the node on and no clause answers it: its value, which holds the key
            # as the role may read it, would be refused, or make two nodes one.
            as_one_value = self._properties_are_read(var)
        # Whether ``__id`` is answered. Where it is not, a key hidden from the role is not read for
        # it: the real identity, which tells the nodes apart, is a column of its own (union_told).
        id_answered = self._ids_are_answered(var) or (read_as_value and not as_one_value)
        props = self._referenced_var_props(var)

        # The WHERE's filter discards a type lacking a property it requires whether the node is
        # returned bare or read by property: either way that type's rows read the property as null.
        required = self._required_var_props(var)
        # A property no table holds is null in every arm, of no one type: a value of any type
        # (a number to average, a string to join) beside it, never text.
        held_as = {
            p: (
                key_type(type_labels, self._lm)
                if p == NODE_KEY_PROPERTY
                else union_type(p, type_labels, self._lm)
            )
            or (
                exp.DataType.build("VARCHAR")
                if p == NODE_KEY_PROPERTY or held_by_any(p, type_labels, self._lm)
                else None
            )
            for p in props
        }
        branches: list[exp.Select] = []
        had_resolvable = False
        walk = self._lm.session_walk
        arms: list[NodeMapping] = []
        for label in type_labels:
            nm = self._lm.nodes.get(label)
            if nm is None:
                continue
            # REQ-2135: a free node, or one a domain label names, is no parameterized table.
            if not self._lm.end_reads(label):
                continue
            # REQ-2376: a node no label names is a wildcard; one a domain label names is named.
            if domain_name == "__all__" and not self._lm.wildcard_reaches(label):
                continue
            # REQ-1132: a bare MATCH (n) roots only on directly-queryable nodes. Traversal-only nodes
            # (e.g. the meta/catalog domain for a role without a meta grant) are reachable only by
            # traversing from an owned node, never as a bare-match root — skip them from the __all__
            # union so this never emits a direct FROM the role would be V001-blocked on.
            if nm.traversal_only:
                continue
            had_resolvable = True
            # Metadata-based prune: skip a type lacking a property the MATCH's WHERE filters on,
            # whose rows that WHERE would discard, so its table is never scanned. A property only
            # read (RETURN n.p) is null for a type lacking it, never a reason to skip its nodes.
            if required and not all(nm.properties.get(p) for p in required):
                continue
            if only is not None and nm is not only:
                continue
            if walked is not None and label not in walked.ends:
                continue  # no walk to the node ends at this type
            if apart_from:
                nm = self._lm.apart_from(nm, apart_from)
            identity = (
                exp.Cast(this=exp.null(), to=exp.DataType.build("VARCHAR"))
                if nm.key_hidden and not id_answered
                else node_identity(None, nm)
            )
            select_items: list[exp.Expr] = [
                exp.alias_(exp.Literal.string(nm.label), alias="__label"),
                exp.alias_(identity, alias="__id"),
            ]
            if apart:
                row = f"_{nm.type_name.lower()}"
                identity = as_told(node_identity(row, nm), (row, nm))
                select_items.append(node_keys.union_told_as(identity, types))
            if as_one_value:
                select_items.append(exp.alias_(_node_value(nm, self._one_shape), alias=NODE_COLUMN))
            for prop in props:
                value = (
                    node_key(None, nm)
                    if prop == NODE_KEY_PROPERTY
                    else exp.Column(this=exp.Identifier(this=nm.properties[prop], quoted=True))
                    if nm.physical_properties.get(prop)
                    else exp.null()
                )
                # Each arm's value as the one type the property has in every table holding it.
                select_items.append(
                    exp.alias_(
                        _typed(value, held_as[prop]),
                        alias=exp.Identifier(this=prop, quoted=True),
                    )
                )
            branch = exp.select(*select_items).from_(
                exp.alias_(
                    exp.Table(
                        this=exp.Identifier(this=nm.sql_table_name, quoted=True),
                        db=exp.Identifier(this=nm.schema_name, quoted=True),
                        catalog=exp.Identifier(this=nm.catalog_name, quoted=True),
                    ),
                    alias=f"_{nm.type_name.lower()}",
                )
            )
            branches.append(branch)
            arms.append(nm)

        of_session = walk is not None and any(is_session_node(nm) for nm in arms)
        if walk is not None and of_session:
            # REQ-348: a union holding a graph session's nodes names each one's graph identity,
            # which the session's relationships, and a path function's walk, join it by. A union
            # of the model's nodes alone has it already: __id.
            for branch, nm in zip(branches, arms):
                branch.select(
                    exp.alias_(graph_identity(walk, nm, None), alias=GRAPH_ID), copy=False
                )
            self._graph_id_unions.add(var)
        if (
            of_session or tags_any(self._lm, [nm.type_name for nm in arms])
        ) and self._labels_are_read(var):
            # REQ-2176: a session node carries every label the session holds for it, which
            # its relation names (ephemeral.read); a model node its own and its tags.
            for branch, nm in zip(branches, arms):
                labels = (
                    exp.Column(this=exp.Identifier(this=LABELS_COLUMN, quoted=True))
                    if is_session_node(nm)
                    else model_labels(self._lm, nm, node_identity(f"_{nm.type_name.lower()}", nm))
                )
                branch.select(exp.alias_(labels, alias=LABELS_COLUMN), copy=False)

        if not branches:
            if not had_resolvable:
                # No type to draw from (a role served no tables, a session holding no nodes): the
                # match is over nothing, so it reads no rows, each column typed as an arm types it.
                text = exp.DataType.build("VARCHAR")
                typed: list[exp.Expr] = [
                    exp.alias_(exp.Cast(this=exp.null(), to=text), alias="__label"),
                    exp.alias_(exp.Cast(this=exp.null(), to=text), alias="__id"),
                    *(
                        [node_keys.union_told_as(exp.Cast(this=exp.null(), to=text.copy()), types)]
                        if apart
                        else []
                    ),
                    *(
                        [
                            exp.alias_(
                                exp.Cast(this=exp.null(), to=exp.DataType.build("JSON")),
                                alias=NODE_COLUMN,
                            )
                        ]
                        if as_one_value
                        else []
                    ),
                ] + [
                    exp.alias_(
                        _typed(exp.null(), held_as[p]),
                        alias=exp.Identifier(this=p, quoted=True),
                    )
                    for p in props
                ]
                empty = exp.select(*typed).where(exp.false())
                self._union_columns[var] = empty.named_selects
                if walked is not None:
                    empty = walked.none(empty)
                return exp.alias_(exp.Subquery(this=empty), alias=var, table=True)  # pyright: ignore[reportReturnType]
            # All types exist but none have the required properties — return zero rows without
            # scanning any tables (metadata resolved this at translation time).
            zero_items: list[exp.Expr] = [
                exp.alias_(exp.null(), alias="__label"),
                exp.alias_(exp.null(), alias="__id"),
                *([node_keys.union_told_as(exp.null(), types)] if apart else []),
                *([exp.alias_(exp.null(), alias=NODE_COLUMN)] if as_one_value else []),
            ] + [exp.alias_(exp.null(), alias=exp.Identifier(this=p, quoted=True)) for p in props]
            zero_row = exp.select(*zero_items).where(exp.false())
            self._union_columns[var] = zero_row.named_selects
            if walked is not None:
                zero_row = walked.none(zero_row)
            return exp.alias_(exp.Subquery(this=zero_row), alias=var, table=True)  # pyright: ignore[reportReturnType]

        self._union_columns[var] = branches[0].named_selects
        if only is None:
            self._union_arms[var] = arms
        else:
            branches[0].select(*_arm_keys(branches[0], only), copy=False)
        if walked is not None:
            branches = [walked.beside(b, nm) for b, nm in zip(branches, arms, strict=True)]
        union = _union_all(list(branches))
        union.meta[DOMAIN_UNION] = var
        return exp.alias_(exp.Subquery(this=union), alias=var, table=True)  # pyright: ignore[reportReturnType]
