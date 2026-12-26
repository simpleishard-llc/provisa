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

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.compiler.sql_types import fill_alias, key_list
from provisa.gql.label_map import GRAPH_ID, LABELS_COLUMN, NODE_ID, PART_KEY, is_session_node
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
    edge_properties_column,
    via_alias_for,
    via_column,
)

from provisa.gql.translator_types import NODE_COLUMN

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
    from provisa.core.ir_types import to_ir

    registered = []
    for label in labels:
        nm = lm.nodes.get(label)
        if nm is None or not nm.physical_properties.get(prop):
            continue
        registered.append(dict(nm.property_types).get(prop))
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
            return exp.EQ(this=node_identity(sa, ends[0]), expression=node_identity(ta, ends[1]))
        return _same_row(sa, ta, nm)
    same = exp.EQ(this=pairs[0][0], expression=pairs[0][1])
    for left, right in pairs[1:]:
        same = exp.And(this=same, expression=exp.EQ(this=left, expression=right))
    return same


def _same_row(left: str, right: str, nm: "NodeMapping") -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``left`` and ``right``, two reads of ``nm``'s table, are one row: its whole key."""
    keys = [
        exp.EQ(this=_key_column(left, k), expression=_key_column(right, k)) for k in key_names(nm)
    ]
    same = keys[0]
    for key in keys[1:]:
        same = exp.And(this=same, expression=key)
    return same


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

        _lm: CypherLabelMap
        _all_rels_ends: dict[str, list[str]]
        _keyed_ends: dict[str, set[str | None]]
        _all_rels_name: str
        _all_rels_mappings: list[RelationshipMapping]
        _union_columns: dict[str, list[str]]
        _union_arms: dict[str, list[NodeMapping]]
        _graph_id_unions: set[str]
        _labels_unions: set[str]
        _one_shape: bool
        _ast: Any

        def _reads_value(self, var: str | None) -> bool: ...

        def _node_as_one_value(self, var: str) -> bool: ...

        def _referenced_var_props(self, var: str) -> list[str]: ...

        def _required_var_props(self, var: str) -> list[str]: ...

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
        beside it, ``<column>__key<i>``, for a node the statement already holds to be joined on.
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

        src_props_wanted = carried(src_props_of or src_col)
        tgt_props_wanted = carried(tgt_props_of or tgt_col)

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
        # A distinct UNION's part gives each end the ``_id`` a node read by its label has.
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
            # Each end's identity and key text hold every column of a compound key.
            src_compound_id, tgt_compound_id = (
                node_identity(sa, src_nm),
                node_identity(ta, tgt_nm),
            )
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
                ],
            )
            edge_id: exp.Expression = exp.DPipe(
                safe=True,
                this=exp.DPipe(
                    safe=True,
                    this=node_key_text(sa, src_nm),
                    expression=exp.Literal.string("-"),
                ),
                expression=node_key_text(ta, tgt_nm),
            )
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

            if self._one_shape:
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
                    ),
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
                            exp.alias_(_key_column(a, k), f"{col}__key{i}")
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
                *held_keys,
            ).where(exp.false())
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

    def _build_domain_union(
        self,
        var: str,
        domain_name: str,
        only: "NodeMapping | None" = None,
        apart_from: "list[NodeMapping] | None" = None,
    ) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Build UNION ALL subquery over all types in a domain. ``only``: the one arm of that type,
        its columns those of the whole union, beside each column of its key (``__key<i>``), which
        a hop from the node is joined on (_every_rel_hop); of its nodes, those of none of the arms
        ``apart_from``."""
        type_labels = union_labels(self._lm, domain_name)
        # A node returned bare is one JSON value per arm, of that type's own properties (NODE_COLUMN),
        # beside the properties the statement reads of it (a WHERE, a WITH, an ORDER BY).
        as_one_value = self._node_as_one_value(var)
        props = self._referenced_var_props(var)

        # The WHERE's filter discards a type lacking a property it requires whether the node is
        # returned bare or read by property: either way that type's rows read the property as null.
        required = self._required_var_props(var)
        # A property no table holds is null in every arm, of no one type: a value of any type
        # (a number to average, a string to join) beside it, never text.
        held_as = {
            p: union_type(p, type_labels, self._lm)
            or (exp.DataType.build("VARCHAR") if held_by_any(p, type_labels, self._lm) else None)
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
            if apart_from:
                nm = self._lm.apart_from(nm, apart_from)
            select_items: list[exp.Expr] = [
                exp.alias_(exp.Literal.string(nm.label), alias="__label"),
                exp.alias_(node_identity(None, nm), alias="__id"),
            ]
            if as_one_value:
                select_items.append(exp.alias_(_node_value(nm, self._one_shape), alias=NODE_COLUMN))
            for prop in props:
                value = (
                    exp.Column(this=exp.Identifier(this=nm.properties[prop], quoted=True))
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

        if walk is not None and any(nm.catalog_name == walk.catalog_name for nm in arms):
            # REQ-348: a union holding a graph session's nodes names each one's graph identity,
            # which the session's relationships, and a path function's walk, join it by. A union
            # of the model's nodes alone has it already: __id.
            for branch, nm in zip(branches, arms):
                branch.select(
                    exp.alias_(graph_identity(walk, nm, None), alias=GRAPH_ID), copy=False
                )
            self._graph_id_unions.add(var)
            from provisa.gql.translator import labels_read

            if labels_read(self._ast, var):
                # REQ-2176: a session node carries every label the session holds for it, which
                # its relation names (ephemeral.read); a model node its own.
                for branch, nm in zip(branches, arms):
                    labels = (
                        exp.Column(this=exp.Identifier(this=LABELS_COLUMN, quoted=True))
                        if nm.catalog_name == walk.catalog_name
                        else exp.Array(
                            value_constructor=False, expressions=[exp.Literal.string(nm.label)]
                        )
                    )
                    branch.select(exp.alias_(labels, alias=LABELS_COLUMN), copy=False)
                self._labels_unions.add(var)

        if not branches:
            if not had_resolvable:
                # No type to draw from (a role served no tables, a session holding no nodes): the
                # match is over nothing, so it reads no rows, each column typed as an arm types it.
                text = exp.DataType.build("VARCHAR")
                typed: list[exp.Expr] = [
                    exp.alias_(exp.Cast(this=exp.null(), to=text), alias="__label"),
                    exp.alias_(exp.Cast(this=exp.null(), to=text), alias="__id"),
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
                return exp.alias_(exp.Subquery(this=empty), alias=var, table=True)  # pyright: ignore[reportReturnType]
            # All types exist but none have the required properties — return zero rows without
            # scanning any tables (metadata resolved this at translation time).
            zero_items: list[exp.Expr] = [
                exp.alias_(exp.null(), alias="__label"),
                exp.alias_(exp.null(), alias="__id"),
                *([exp.alias_(exp.null(), alias=NODE_COLUMN)] if as_one_value else []),
            ] + [exp.alias_(exp.null(), alias=exp.Identifier(this=p, quoted=True)) for p in props]
            zero_row = exp.select(*zero_items).where(exp.false())
            self._union_columns[var] = zero_row.named_selects
            return exp.alias_(exp.Subquery(this=zero_row), alias=var, table=True)  # pyright: ignore[reportReturnType]

        self._union_columns[var] = branches[0].named_selects
        if only is None:
            self._union_arms[var] = arms
        else:
            branches[0].select(
                *(
                    exp.alias_(exp.Column(this=exp.Identifier(this=k, quoted=True)), f"__key{i}")
                    for i, k in enumerate(key_names(only))
                ),
                copy=False,
            )
        union: exp.Expression = branches[0]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        for branch in branches[1:]:
            union = exp.Union(this=union, expression=branch, distinct=False)
        return exp.alias_(exp.Subquery(this=union), alias=var, table=True)  # pyright: ignore[reportReturnType]
