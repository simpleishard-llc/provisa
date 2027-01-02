# Copyright (c) 2026 Kenneth Stott
# Canary: 41e19ad1-fcde-4522-b2c4-bb17a155431a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``TranslatorExprContext`` — resolves the scoped leaves of a Cypher expression against ``_Translator``
state, and addresses embedded-query nodes out as correlated subqueries (REQ-913).

This is the seam between the context-free expression visitor (``expr_visitor.ExprLowering``) and the
translator. It reads — never mutates, except the shared parameter registry — the translator's symbol
tables, so lowering an expression produces exactly what the old regex pipeline produced, but built as
``sqlglot.exp`` nodes. Embedded queries (``EXISTS/COUNT/COLLECT { … }``, pattern comprehensions) recurse
into a fresh ``_Translator`` that inherits the outer ``_var_table`` for correlation.
"""

from __future__ import annotations

import json

import contextlib
import copy
import dataclasses
import re
from collections import ChainMap
from typing import TYPE_CHECKING, Any, cast

import sqlglot.expressions as exp

from provisa.gql import node_keys, spatial, temporal, virtual
from provisa.gql.given_maps import MapKey, holds_map, holds_nothing, key_types
from provisa.gql.label_map import (
    LABELS_COLUMN,
    SESSION_REL_ID,
    NodeMapping,
    RelationshipMapping,
    own_id_column,
)
from provisa.gql.select_builder import NODE_KEY_PROPERTY, node_identity, node_key
from provisa.gql.expr_ast import (
    CypherExpr,
    MapProjection,
    Parameter,
    PatternComprehension,
    Property,
    SubqueryExpr,
    Term,
    Variable,
)
from provisa.gql.parameter_conditions import with_parameters
from provisa.gql.translator_types import (
    WRITTEN,
    AS_NODE,
    NODE_IDENTITY,
    NODE_KEY,
    NODE_NUMBER,
    NODE_COLUMN,
    UNION_NODE,
    CypherTranslateError,
    map_key_column,
    of_union_row,
)
from provisa.gql.translator_helpers import (  # REQ-1586
    RelEndpoints,
    _make_junction_joins,
    composite_key_on,
    edge_properties_column,
    never_matches,
    oriented_rel,
    refused_when_read,
    via_alias_for,
)
from provisa.gql.translator_helpers import via_column as _via_column  # REQ-1586

if TYPE_CHECKING:
    from provisa.compiler.object_columns import ServedObject
    from collections.abc import Callable, Iterator

    from provisa.gql.expr_ast import ListComprehension
    from provisa.gql.ir import CypherAST, PathPattern
    from provisa.gql.translator import _Translator


def _comprehension_hop(pattern: PathPattern) -> tuple[str, str | None, str, str | None] | None:
    """``(source var, rel type, target var, target label)`` of the first hop of ``pattern`` a
    pattern comprehension reads: ``(a[:L])-[[:T]]->(b[:L])``, both ends named, one label or none
    each, the relationship unnamed, of one type or none, one hop to the right, and nothing inline."""
    for i, rel in enumerate(pattern.rels):
        src, tgt = pattern.nodes[i], pattern.nodes[i + 1]
        if (
            src.variable
            and tgt.variable
            and len(src.labels) <= 1
            and len(tgt.labels) <= 1
            and not src.properties
            and not tgt.properties
            and rel.variable is None
            and len(rel.types) <= 1
            and rel.direction == "right"
            and not rel.variable_length
            and not rel.properties
        ):
            return (
                src.variable,
                rel.types[0] if rel.types else None,
                tgt.variable,
                (tgt.labels[0] if tgt.labels else None),
            )
    return None


#: The Cypher functions whose value is a string.
_STRING_FUNCTIONS = frozenset(
    {
        "tostring",
        "tostringornull",
        "toupper",
        "tolower",
        "upper",
        "lower",
        "trim",
        "ltrim",
        "rtrim",
        "replace",
        "substring",
        "left",
        "right",
        "type",
    }
)

#: The registered types a map literal's value of that column is read back as.
_MAP_VALUE_TYPE = re.compile(
    r"(?:tinyint|smallint|int|integer|bigint|real|double(?: precision)?|boolean|text|varchar)",
    re.IGNORECASE,
)

#: What a map the client gives is marked with: how each of its keys is read.
GIVEN_KEYS = "provisa_given_keys"

_TEXT_TYPES = ("text", "varchar", "char", "character", "string", "citext", "nvarchar", "nchar")


#: The functions whose value is a list.
_LIST_FUNCTIONS = frozenset(
    {"range", "tail", "keys", "labels", "nodes", "relationships", "collect", "split"}
)


def is_text_type(registered: str) -> bool:
    """Whether a registered column type holds text (varchar(64), character varying, ...)."""
    return registered.strip().lower().startswith(_TEXT_TYPES)


def is_list_type(registered: str) -> bool:
    """Whether a registered column type holds a list: an array (bigint[]), or a session's
    ``list<elem>`` (REQ-2176)."""
    spelled = registered.strip().lower()
    return spelled.endswith("[]") or spelled.startswith("list<")


# Graph-aware functions resolve against traversal state (var → id column, rel type, JSON shape, …).
# Their lowering is not yet ported to the AST path, so an expression using one defers to the legacy
# path via NotImplementedError (see _Translator._lower_expr).
_GRAPH_FUNCTIONS = frozenset(
    {
        "labels",
        "keys",
        "type",
        "exists",
        "relationships",
        "relationship",
        "nodes",
        "startnode",
        "endnode",
        "properties",
    }
)


#: Each function of a path held as its JSON, and the list of it the function reads.
_PATH_LISTS = {"nodes": "$.nodes", "relationships": "$.edges", "length": "$.edges"}


def _keyed(expr: CypherExpr) -> CypherExpr:
    """``expr`` without its brackets, ``m['k']`` as the ``m.k`` it is."""
    from provisa.gql.expr_ast import Index, Literal, Paren

    while isinstance(expr, Paren):
        expr = expr.inner
    if isinstance(expr, Index) and isinstance(expr.index, Literal) and expr.index.kind == "string":
        return Property(obj=expr.obj, name=str(expr.index.value), written=True)
    return expr


def _not_a_carried_column(name: str) -> str:
    """``name``, which a statement reads of a value that is no variable's own; refused where it is
    named as the columns a walk or a hop carries are (``__s0``, ``__trail``): it would be read of
    them, whose real values the role may read masked (REQ-039)."""
    if name.startswith("__"):
        raise CypherTranslateError(f"{name} names a column of the compiler's, not a property")
    return name


def _anon(name: str, *args: exp.Expression) -> exp.Anonymous:
    return exp.Anonymous(this=name, expressions=list(args))


def graph_identity(t: "_Translator", var: str) -> exp.Expression | None:
    """The graph identity (node_identity's text) of the node ``var`` in ``t``'s rows: a column of
    a read of every relationship, a node union's ``__id``, or its one table's key; None where
    ``t`` holds no such node."""
    from provisa.gql.select_builder import node_identity

    alias, nm = t._var_table.get(var, (var, None))
    if var in t._all_rels_node_vars and nm is None:
        # The node value a union of every relationship carries: the hop's union that reads it, or
        # the WITH that carries it on.
        table = (
            alias if var in t._cte_sources else t._all_rels_var_alias.get(var, t._all_rels_alias)
        )
        if table is None:
            return None
        return _anon("JSON_EXTRACT_SCALAR", _col(var, table), exp.Literal.string("$.id"))
    if nm is not None:
        return node_identity(alias, nm)
    if var in t._union_columns or var in t._domain_nodes:
        # A node of a union of labels' rows, where it is held (its union, or a WITH carrying it).
        return _col("__id", alias)
    return None


def told_identity(t: "_Translator", var: str) -> exp.Expression | None:
    """:func:`graph_identity`, read to tell the node ``var`` from another and never answered: by
    its key's real value (node_keys)."""
    identity = graph_identity(t, var)
    alias, nm = t._var_table.get(var, (var, None))
    if identity is None:
        return None
    if nm is not None:
        return node_keys.as_told(identity, (alias, nm))
    if var in t._all_rels_node_vars:
        return identity
    return node_keys.union_told(alias, t._union_columns.get(var, ())) or identity


def _cut_refused(inner: exp.Expression) -> None:  # REQ-348
    """An embedded statement's walk with no upper bound, as one value of the outer row: its
    depth-limit column (CUT_COLUMN) is no value of the list it gives. A walk that reached the
    limit and could go on fails by name there instead, as the statement's own walk does
    (assembler.take_overrun), never answered cut short."""
    from provisa.core import settings_registry
    from provisa.gql.translator_types import CUT_COLUMN, PathDepthExceeded

    if not isinstance(inner, exp.Select):
        return
    cut = [e for e in inner.expressions if e.alias_or_name == CUT_COLUMN]
    if not cut:
        return
    kept = [e for e in inner.expressions if e.alias_or_name != CUT_COLUMN]
    reached = exp.EQ(this=cut[0].unalias().copy(), expression=exp.Literal.number(1))
    refused = refused_when_read(
        str(PathDepthExceeded(settings_registry.value("graph.depth_limit"))), "JSON"
    )
    guarded = [
        exp.alias_(
            exp.Case(ifs=[exp.If(this=reached.copy(), true=refused.copy())], default=e.unalias()),
            e.alias_or_name,
        )
        if isinstance(e, exp.Alias)
        else e
        for e in kept
    ]
    inner.set("expressions", guarded)


def _walk_ends(body: CypherAST) -> set[str]:
    """The node variables at the ends of ``body``'s own variable-length patterns (its MATCH
    steps', not a statement nested deeper in it)."""
    from provisa.gql.ir import MatchStep, PathFunction, PathPattern

    ends: set[str] = set()
    for step in body.pipeline:
        if not isinstance(step, MatchStep):
            continue
        for m in step.matches:
            pattern = m.pattern.pattern if isinstance(m.pattern, PathFunction) else m.pattern
            if not isinstance(pattern, PathPattern):
                continue
            if isinstance(m.pattern, PathFunction) or any(r.variable_length for r in pattern.rels):
                ends |= {n.variable for n in (pattern.nodes[0], pattern.nodes[-1]) if n.variable}
    return ends


def _label_bare_nodes(
    node: object,  # object-ok: any IR value walked (dataclass, list, dict, scalar)
    labels: dict[str, str],
) -> None:
    """Each node pattern of ``node`` (an IR tree) written with no label whose variable
    ``labels`` holds given that label."""
    from dataclasses import fields, is_dataclass

    from provisa.gql.ir import NodePattern

    if not labels:
        return
    if isinstance(node, (list, tuple)):
        for item in node:
            _label_bare_nodes(item, labels)
        return
    if isinstance(node, dict):
        for item in node.values():
            _label_bare_nodes(item, labels)
        return
    if not is_dataclass(node) or isinstance(node, type):
        return
    if isinstance(node, NodePattern) and not node.labels and node.variable in labels:
        node.labels = [labels[node.variable]]
    for f in fields(node):
        _label_bare_nodes(getattr(node, f.name), labels)


def _rename_variables(
    node: object,  # object-ok: any IR value walked (dataclass, list, dict, scalar)
    names: dict[str, str],
) -> None:
    """Each node variable of ``node`` (an IR tree) that ``names`` holds named its new name, in its
    patterns and its expressions alike."""
    from dataclasses import fields, is_dataclass

    from provisa.gql.expr_ast import MapProjection, Variable
    from provisa.gql.ir import NodePattern

    if not names:
        return
    if isinstance(node, (list, tuple)):
        for item in node:
            _rename_variables(item, names)
        return
    if isinstance(node, dict):
        for item in node.values():
            _rename_variables(item, names)
        return
    if not is_dataclass(node) or isinstance(node, type):
        return
    if isinstance(node, NodePattern) and node.variable in names:
        node.variable = names[node.variable]
    elif isinstance(node, Variable) and node.name in names:
        node.name = names[node.name]
    elif isinstance(node, MapProjection) and node.var in names:
        node.var = names[node.var]
    for f in fields(node):
        _rename_variables(getattr(node, f.name), names)


def _union_leaves(sql: exp.Expression) -> list[exp.Select]:
    """The selects a statement's rows are the union of (itself, when it is one select)."""
    if isinstance(sql, exp.Union):
        return _union_leaves(sql.this) + _union_leaves(sql.expression)
    if isinstance(sql, exp.Subquery):
        return _union_leaves(sql.this)
    if not isinstance(sql, exp.Select):
        raise CypherTranslateError("An inner statement's rows are a select or a union of selects")
    return [sql]


def _label_names(nm: "NodeMapping", labels: list[str]) -> bool:
    """Whether the label test ``labels`` names the node type ``nm``: a bare name or
    domain:object_type."""
    identifiers = {nm.label, nm.type_name, nm.table_label, nm.domain_label} - {None}
    requested = ":".join(labels)
    single, qualified = 1, 2
    return (
        requested in identifiers
        or (len(labels) == single and labels[0] in {nm.table_label, nm.domain_label})
        or (
            len(labels) == qualified
            and labels[0] == nm.domain_label
            and labels[1] == nm.table_label
        )
    )


#: Meta key on the node object startNode(r) or endNode(r) lowers to (_path_endpoint): the read of
#: a property of it, by name, as the end's own column (oriented per row where the relationship
#: matched either way) and null where the relationship is absent.
ENDPOINT_OF = "provisa_endpoint"

#: Meta key on the row of a stage a node variable a WITH carries lowers to (resolve_variable): the
#: variable's name, which the row's alias does not say -- several variables share one stage.
VARIABLE_OF = "provisa_variable"

#: A graph function read from the JSON of a path or relationship a list holds or a WITH carries
#: (_element_part): its key in that JSON, and whether it is a list (JSON[]).
_ELEMENT_PARTS: dict[str, tuple[str, bool]] = {
    "nodes": ("$.nodes", True),
    "relationships": ("$.edges", True),
    "startnode": ("$.startNode", False),
    "endnode": ("$.endNode", False),
    "length": ("$.edges", False),
}


def _col(name: str, table: str) -> exp.Column:
    """A qualified column with a quoted name and an UNQUOTED table alias — matching the text path's
    ``alias."col"`` shape (the alias is a generated identifier, so quoting it only adds churn)."""
    return exp.Column(
        this=exp.to_identifier(name, quoted=True), table=exp.to_identifier(table, quoted=False)
    )


class TranslatorExprContext:
    """An ``ExprContext`` backed by a live ``_Translator``."""

    def __init__(self, translator: _Translator) -> None:
        self._t = translator
        #: Each variable a comprehension, a quantifier or a reduce binds to an item of a list ->
        #: whether the map it is is held as its JSON, and how its keys are read; None for no map.
        self._over_nulls: set[str] = set()  # those each item of which is null
        self._over: dict[str, tuple[bool, dict[str, MapKey]] | None] = {}

    # -- symbol leaves ----------------------------------------------------- #

    def resolve_term(self, node: Term) -> exp.Expression:
        return self._t._term_sql(node)

    def resolve_variable(self, name: str) -> exp.Expression:
        # REQ-2135: a variable a triple binds is the column of its term.
        term = self._t._term_vars.get(name)
        if term is not None:
            return term.copy()
        # REQ-751: a session walk's relationship variable is the list of relationships it took.
        if name in self._t._varlen_rel_vars and name in self._t._walk_trails:
            return self._t._walk_trails[name][1].copy()
        # A variable-length relationship variable over a path the schema resolves to fixed
        # hops: the list of its steps' relationships, as a session walk's is (JSON[]).
        path = self._t._varlen_rel_vars.get(name, "")
        steps = self._t._path_steps.get(path)
        if steps is not None:
            taken = exp.Cast(
                this=exp.Array(
                    value_constructor=False, expressions=self._t._step_edge_objects(steps[1])
                ),
                to=exp.DataType.build("JSON[]", dialect="postgres"),
            )
            return self._t._where_path_matched(path, taken)
        # A CALL-subquery return var is qualified with its CROSS JOIN LATERAL alias; otherwise a bare
        # variable denotes its query-scope alias (CTE-sourced vars keep their mapped alias).
        lateral = self._t._call_var_to_lateral.get(name)
        if lateral is not None:
            return _col(name, lateral)
        if name in self._over:
            return exp.column(name)  # a list's item, which its lambda names bare
        if name in self._t._nothing_vars:
            return exp.Null()  # an item of a list of nulls, or of none, the client gives
        alias, meta = self._t._var_table.get(name, (name, None))
        # A WITH-projected scalar (in _cte_sources, no node mapping) lives as a column named ``name``
        # inside CTE ``alias`` — resolve to that qualified column. Returning the bare CTE table alias
        # instead makes the engine read the whole-row struct (rendered client-side as [object Object]).
        if meta is None and alias != name and name in self._t._cte_sources:
            held = _col(name, alias)
            held.meta[VARIABLE_OF] = name
            return held
        # An UNWIND variable is its UNNEST's column, not the alias's whole row (a struct).
        if meta is None and alias in self._t._unwind_aliases:
            return _col(name, alias)
        row = exp.column(alias)
        if alias != name:
            row.meta[VARIABLE_OF] = name
        if isinstance(meta, NodeMapping) and meta.key_carried:
            return node_keys.whole_row(row, meta, self._t._node_columns(meta))
        if meta is None and name in self._t._union_columns:
            return node_keys.whole_union_row(row, self._t._union_columns[name])
        return row

    def _json_node_property(
        self, node: exp.Expression, name: str, labels: list[str]
    ) -> exp.Expression:
        """Property ``name`` of ``node``, a node's JSON object: of the one type the ``labels`` it
        is drawn from give it, else its text."""
        from provisa.gql.translator_union import union_type

        path = exp.Literal.string("$.properties." + json.dumps(name))
        value = _anon("JSON_EXTRACT_SCALAR", node.copy(), path)
        held = union_type(name, labels, self._t._lm)
        return value if held is None else exp.Cast(this=value, to=held)

    @staticmethod
    def _json_node_value(node: exp.Expression, name: str) -> exp.Expression:
        """Property ``name`` of ``node``, a node's JSON object, where it is of no one type (labels
        differ, or a graph session's own property): its JSON value, null where the node has
        none."""
        return TranslatorExprContext._json_value_at(node, "$.properties.", name)

    @staticmethod
    def _json_value_at(node: exp.Expression, under: str, name: str) -> exp.Expression:
        """The JSON value ``name`` of ``node`` under ``under``, null where it has none."""
        path = exp.Literal.string(under + json.dumps(name))
        text = _anon("JSON_EXTRACT_SCALAR", node.copy(), path)
        held = exp.Not(this=exp.Is(this=text, expression=exp.Null()))
        value = _anon("JSON_EXTRACT", node.copy(), path.copy())
        return exp.Case(ifs=[exp.If(this=held, true=value)])

    def _carried_node_type(self, var: str, name: str) -> exp.DataType | None:
        """The one type property ``name`` of ``var``, a node a WITH carries as its JSON object, has
        whichever label it is of; None where there is none."""
        from provisa.gql.translator_union import union_type

        return union_type(name, self._t._element_list_labels.get(var, []), self._t._lm)

    def resolve_property(self, obj: exp.Expression, name: str) -> exp.Expression:
        # Only a simple ``var.prop`` resolves against the symbol tables; anything else (nested access,
        # a computed object) falls through to a quoted member access on the lowered object.
        var = obj.name if isinstance(obj, exp.Column) and not obj.table else None
        t = self._t
        written = bool(obj.meta.get(WRITTEN))
        endpoint = obj.meta.get(ENDPOINT_OF)
        if endpoint is not None:
            # startNode(r).name, endNode(r).name: the end's own column, null where r is absent.
            return endpoint(name, written)
        if obj.meta.get(virtual.MADE):
            return self._json_node_value(obj, name)  # REQ-2168: a value it was given
        if isinstance(obj, exp.Anonymous) and obj.name.lower() == AS_NODE.lower():
            # gds.util.asNode(id).name (REQ-2448): a property of the node's JSON object.
            labels = list(t._lm.nodes)
            if self._as_node_type(name) is not None:
                return self._json_node_property(obj, name, labels)
            return self._json_node_value(obj, name)
        from provisa.gql.translator_union import names_joined_key, property_read

        if (
            of_union_row(name)
            and not names_joined_key(name)  # refused below (property_read)
            and isinstance(obj, exp.Column)
        ):
            node = obj.meta.get(VARIABLE_OF, obj.name)
            if node in t._union_columns or node in t._domain_nodes:
                return exp.Null()  # a property no label of the node has
        keys = self._map_keys_of(obj)
        if keys is not None:
            if name in keys:
                return self._map_key(obj, name, keys[name])
            if not (isinstance(obj, exp.Column) and self._holds_json_map(obj.name)):
                return self.map_key_json(obj, name)
        if isinstance(obj, exp.Column) and self._holds_json_map(obj.name):
            # A map a command answered (REQ-2448): its key, as JSON, which the answer decodes.
            from provisa.gql.expr_visitor import _element_or_map_key

            return exp.Paren(this=_element_or_map_key(obj, name))
        if (
            isinstance(obj, exp.Column)
            and obj.table
            and obj.name in t._cte_sources
            and t._element_vars.get(obj.name) in ("node", "rel", "element")
        ):
            # A node a WITH carries as its JSON object (WITH startNode(r) AS s): its property,
            # of the one type the labels it is drawn from give it.
            labels = t._element_list_labels.get(obj.name, [])
            if self._carried_node_type(obj.name, name) is None:
                return self._json_node_value(obj, name)
            return self._json_node_property(obj, name, labels)
        # A union's node or edge a WITH carries is read as a column of that WITH's rows.
        carried_in = (
            obj.table
            if isinstance(obj, exp.Column)
            and obj.table
            and t._all_rels_var_alias.get(obj.name) == obj.table
            and (obj.name in t._cte_sources or obj.table in t._unwind_aliases)
            else None
        )
        if carried_in is not None:
            var = obj.name
        if var is not None and carried_in is None:
            # The row of a node one WITH carries is that WITH's, under its name: the node's
            # properties are read as its table's all the same.
            held = t._var_table.get(obj.meta.get(VARIABLE_OF, var))
            if held is not None and held[0] == var and held[1] is not None:
                return self._node_property(var, held[1], name, written)
        if (
            carried_in is None
            and isinstance(obj, exp.Column)
            and obj.table
            and obj.name in t._union_columns
            and obj.name in t._cte_sources
            and t._var_table.get(obj.name, (None, None))[0] == obj.table
        ):
            # A node of a union of labels' rows a WITH carries (not as the JSON value a read of
            # every relationship holds, read below): its union's columns are columns of that
            # WITH's rows, a property no label of it has null (J199).
            if name in t._union_columns[obj.name]:
                return _col(name, obj.table)
            return exp.Null()
        if var is not None:
            if var in t._all_rels_rel_vars:
                # The edge's own properties, never its JSON: that carries an id built from both
                # endpoints' keys (translator_union._build_all_rels_union). Its one type, where
                # every relationship holding it agrees, else its text.
                from provisa.gql.translator_union import attribute_type

                if var in t._value_rels:
                    # One an UNWIND gave, a virtual one (REQ-2168) as any other: its value's own.
                    return self._json_value_at(t._edge_properties(var, carried_in), "$.", name)
                rels = t._all_rels_mappings
                if rels and not any(name in rm.properties for rm in rels):
                    # No relationship it may be has the property: null, of no type -- read from
                    # its JSON it is text, which an aggregate of numbers refuses.
                    return exp.Null()
                value = _anon(
                    "JSON_EXTRACT_SCALAR",
                    exp.column(
                        edge_properties_column(var), table=carried_in, quoted=carried_in is not None
                    ),
                    exp.Literal.string(f"$.{name}"),
                )
                held = attribute_type(name, t._all_rels_mappings)
                return value if held is None else exp.Cast(this=value, to=held)
            if var in t._all_rels_node_vars:
                from provisa.gql.translator_union import held_by_any, key_type, union_type

                ends = t._all_rels_ends.get(var, [])
                if name == NODE_KEY_PROPERTY and var in t._keyed_ends:
                    # The end's ``_id``, of its key's type where every table names it by one.
                    value = _anon(
                        "JSON_EXTRACT_SCALAR",
                        t._value_column(var, carried_in),
                        exp.Literal.string(f"$.properties.{name}"),
                    )
                    held = None if None in t._keyed_ends[var] else key_type(ends, t._lm)
                    return value if held is None else exp.Cast(this=value, to=held)
                if ends and not held_by_any(name, ends, t._lm):
                    # No label the node may have holds the property: null, of no type -- read
                    # from its JSON it is text, which an aggregate of numbers refuses.
                    return exp.Null()
                held = union_type(name, ends, t._lm)
                path = exp.Literal.string(f"$.properties.{name}")
                value = _anon("JSON_EXTRACT_SCALAR", t._value_column(var, carried_in), path)
                if held is not None and held.is_type(exp.DataType.Type.JSON):
                    # A property held as one JSON value (values of several kinds): that value,
                    # null where the node has none.
                    return exp.Case(
                        ifs=[
                            exp.If(this=exp.Is(this=value, expression=exp.Null()), true=exp.Null())
                        ],
                        default=_anon(
                            "JSON_EXTRACT", t._value_column(var, carried_in), path.copy()
                        ),
                    )
                return value if held is None else exp.Cast(this=value, to=held)
            # REQ-1586: an attribute of a junction-backed relationship is a column of the junction
            # row, so r.attr anchors on the junction alias — in RETURN, in expressions, and in a
            # WHERE, where it becomes a predicate on the join rather than on assembled rows.
            via_bound = t._rel_var_via.get(var)
            if via_bound is not None:
                via_alias, via_map = via_bound
                col_name = via_map.attributes.get(name)
                if col_name is not None:
                    return _via_column(via_alias, via_map.read_as(col_name))
                if via_map.type_column is not None and name == via_map.type_attribute:
                    # The row's own type, as the junction stores it.
                    return _via_column(via_alias, via_map.read_as(via_map.type_column))
                # A property the relationship has not is null, as a node's is.
                return exp.Null()
            if var in t._rel_var_types:
                # An FK/PK relationship has no properties.
                return exp.Null()
            info = t._var_table.get(var)
            if info and info[1] is not None:
                return self._node_property(info[0], info[1], name, written)
            if name not in t._referenced_var_props(var):
                # Read of it through another value ({a: n}.a.k): no column of its rows is kept
                # apart from that name, as one is from each name the statement reads of it.
                _not_a_carried_column(name)
            return _col(property_read(name), info[0] if info else var)
        if (
            isinstance(obj, exp.Column)
            and obj.table
            and obj.name in t._union_columns
            and t._var_table.get(obj.name, ("", None))[0] == obj.table
        ):
            # A node of a union of labels a WITH carries: its union's columns are that WITH's,
            # a property one of them; one no label of it has is null.
            if name not in t._union_columns[obj.name]:
                return exp.Null()
            return _col(name, obj.table)
        if isinstance(obj, exp.Column) and obj.table and obj.name in t._map_vars:
            # A map literal a WITH carries: its key is the column that WITH carries it in (#287).
            if name not in t._map_vars[obj.name]:
                return exp.Null()
            return exp.column(
                map_key_column(obj.name, t._map_vars[obj.name][name]), table=obj.table, quoted=True
            )
        if isinstance(obj, exp.Column) and obj.name in t._map_key_maps:
            # A map literal inside a map a WITH carries: its key's value, from its JSON.
            cast = exp.Cast(
                this=_anon("element_at", obj.copy(), exp.Literal.string(name)),
                to=exp.DataType.build("json"),
            )
            return _anon("JSON_EXTRACT_SCALAR", cast, exp.Literal.string("$"))
        if (
            isinstance(obj, exp.Column)
            and obj.table
            and obj.name in t._map_array_vars
            and obj.name in t._cte_sources
        ):
            # A map a WITH carries out of collected maps (head(collect({k: v}))): its values are
            # JSON-encoded, so its key is read as JSON, which the answer decodes (null where it
            # has none).
            path = "$." + json.dumps(name)
            return exp.Paren(
                this=_anon("JSON_EXTRACT", _anon("TO_JSON", obj.copy()), exp.Literal.string(path))
            )
        # Nested/computed object: attach the property as a quoted member of the lowered object.
        table = obj.name if isinstance(obj, exp.Column) else None
        return exp.column(_not_a_carried_column(property_read(name)), table=table, quoted=True)

    @staticmethod
    def _node_property(
        alias: str, nm: NodeMapping, name: str, written: bool = False
    ) -> exp.Expression:
        """Property ``name`` of the node of table ``nm`` read under ``alias``: its column.
        ``written``: the Cypher statement names it so, by a name that is never a parameter
        column's stored one (REQ-2518)."""
        if name == NODE_KEY_PROPERTY:
            return node_key(alias, nm)
        sql_alias = nm.properties.get(name)
        if sql_alias:
            return _col(sql_alias, alias)
        if written:
            shared = nm.shared_parameter(name)
            if shared is not None:
                # Another spelling of a name that is a parameter and a column: the column.
                return _col(nm.properties[shared[0]], alias)
        parameter = nm.written_parameter(name) if written else nm.parameter_column(name)
        if parameter is not None:
            # REQ-1986: the parameter's column, which the statement's binding step
            # assigns by equality or IN and refuses under any other condition.
            return _col(parameter, alias)
        # A property the label has not -- one it does not publish, or the role may not
        # see -- is null, as a graph's missing property is: a column is never read by a
        # name the label does not give it.
        return exp.Null()

    def key_is_text(self, obj: exp.Expression) -> bool:
        """Whether the ``_id`` of ``obj``, a node drawn from several tables, is text: their keys
        are of several types, or one's is an identity (translator_union.key_type)."""
        from provisa.gql.translator_union import key_type, union_labels

        t = self._t
        var = obj.name if isinstance(obj, exp.Column) else None
        if var in t._keyed_ends and var in t._all_rels_node_vars:
            return None in t._keyed_ends[var] or key_type(t._all_rels_ends[var], t._lm) is None
        domain = t._domain_nodes.get(var) if var is not None else None
        return domain is not None and key_type(union_labels(t._lm, domain), t._lm) is None

    def property_is_table_column(self, obj: exp.Expression, name: str) -> bool:
        """True exactly where :meth:`resolve_property` answers with a registered table's (or a
        junction's) own column."""
        var = obj.name if isinstance(obj, exp.Column) and not obj.table else None
        t = self._t
        if (
            var is None
            or var in t._all_rels_rel_vars
            or var in t._all_rels_node_vars
            or var in t._map_unwind_vars
            or var in t._map_vars
        ):
            return False
        via_bound = t._rel_var_via.get(var)
        if via_bound is not None:
            return via_bound[1].attributes.get(name) is not None or (
                via_bound[1].type_column is not None and name == via_bound[1].type_attribute
            )
        info = t._var_table.get(var)
        if info and info[1] is not None and name == NODE_KEY_PROPERTY:
            # A single key is the table's own column; a compound one is a string built from it.
            return len(info[1].key_columns) <= 1
        return bool(info and info[1] is not None and info[1].properties.get(name))

    def _is_map(self, var: str) -> bool:
        """Whether ``var`` is a map an UNWIND gives, or the client: one its engine holds as a map
        of JSON values, or as one JSON value."""
        t = self._t
        if var in self._over:
            return self._over[var] is not None
        return var in t._map_unwind_vars or (var in t._map_key_types and var in t._json_value_vars)

    def _as_engine_map(self, var: str) -> bool:
        """Whether ``var`` is held as an engine's own map of JSON values, not as one JSON."""
        over = self._over.get(var)
        if var in self._over:
            return over is not None and not over[0]
        return var in self._t._map_unwind_vars

    def _keys_of(self, var: str) -> dict[str, MapKey]:
        """How each key of ``var`` (:meth:`_is_map`) is read."""
        over = self._over.get(var)
        return self._t._map_key_types.get(var, {}) if over is None else over[1]

    @contextlib.contextmanager
    def over_items(self, var: str, written: CypherExpr) -> Iterator[None]:
        before = {var: self._over[var]} if var in self._over else {}
        maps = self._t._maps_listed(written)
        self._over[var] = maps
        given, value = self.given_value(written)
        held_null = var in self._over_nulls
        if given and holds_nothing(value):
            self._over_nulls.add(var)
        else:
            self._over_nulls.discard(var)
        try:
            yield
        finally:
            del self._over[var]
            self._over_nulls.discard(var)
            if held_null:
                self._over_nulls.add(var)
            self._over.update(before)

    def _map_keys_of(self, obj: exp.Expression) -> dict[str, MapKey] | None:
        """How each key of ``obj``, a map an UNWIND or the client gives, is read; None for any
        other value."""
        if isinstance(obj, exp.Column):
            return self._keys_of(obj.name) if self._is_map(obj.name) else None
        return obj.meta.get(GIVEN_KEYS)

    def reads_map(self, expr: CypherExpr) -> bool:
        """Whether ``expr`` is read from a map: one an UNWIND, a WITH or the client gives."""
        from provisa.gql.expr_ast import Index, Paren

        inner = expr
        while isinstance(inner, (Paren, Property, Index)):
            inner = inner.inner if isinstance(inner, Paren) else inner.obj
        if inner is expr:
            return False
        if isinstance(inner, Variable):
            return self._is_map(inner.name) or self._holds_json_map(inner.name)
        return self.gives_maps(inner)

    def map_key_json(self, held: exp.Expression, name: str) -> exp.Expression:
        """Key ``name`` of the map ``held`` as one JSON value, which the answer decodes."""
        if isinstance(held, exp.Column) and self._as_engine_map(held.name):
            value = _anon("element_at", held.copy(), exp.Literal.string(name))
            path = "$"
            # Cast twice: PostgreSQL holds the map as jsonb (transpile.postgres_maps), whose key
            # its json functions read only once it is json again.
            once = exp.Cast(this=value, to=exp.DataType.build("json"))
            held = exp.Cast(this=once, to=exp.DataType.build("json"))
        else:
            path = "$." + json.dumps(name)
        return exp.Paren(this=_anon("JSON_EXTRACT", held.copy(), exp.Literal.string(path)))

    def _map_key(self, held: exp.Expression, name: str, key: MapKey) -> exp.Expression:
        """Key ``name`` of the map ``held``, of the one type every map gives it: that value, null
        where a map has none. A scalar is read from its text, a list from its JSON."""
        if key.type is None:
            return exp.Null()
        if (
            key.type in ("BIGINT", "DOUBLE", "BOOLEAN")
            and not key.nulls  # PostgreSQL casts no jsonb null to a number
            and isinstance(held, exp.Column)
            and self._as_engine_map(held.name)
        ):
            # A number or a boolean an engine's map holds: its JSON cast to it, which PostgreSQL
            # does of jsonb (transpile.postgres_maps) as it does of no json text.
            value = _anon("element_at", held.copy(), exp.Literal.string(name))
            as_json = exp.Cast(this=value, to=exp.DataType.build("json"))
            return exp.Cast(this=as_json, to=exp.DataType.build(key.type))
        value = self.map_key_json(held, name).this
        inner, path = value.expressions
        if key.mark is not None:
            path = exp.Literal.string(f"{path.this}.{json.dumps(key.mark)}")
        if key.type.endswith("[]"):
            return self._map_key_list(_anon("JSON_EXTRACT", inner, path), key.type[:-2])
        read = _anon("JSON_EXTRACT_SCALAR", inner, path)
        if key.type == "VARCHAR":
            return read
        return exp.Cast(this=read, to=exp.DataType.build(key.type, dialect="postgres"))

    @staticmethod
    def _map_key_list(read: exp.Expression, item_type: str) -> exp.Expression:
        """``read``, a JSON list, as a list of ``item_type``: each item read from its text, as no
        engine but DuckDB casts a JSON list to an array; null where a map has no such key."""
        item = _anon("JSON_EXTRACT_SCALAR", exp.column("_item"), exp.Literal.string("$"))
        if item_type != "VARCHAR":
            item = exp.Cast(this=item, to=exp.DataType.build(item_type, dialect="postgres"))
        each = exp.Lambda(this=item, expressions=[exp.to_identifier("_item")])
        listed = _anon("transform", _anon("json_items", read.copy()), each)
        absent = exp.Is(this=read, expression=exp.Null())
        return exp.Case(ifs=[exp.If(this=absent, true=exp.Null())], default=listed)

    def map_itself(self, expr: CypherExpr) -> CypherExpr:
        """``expr`` with ``properties(m)`` of a map ``m`` an UNWIND, a WITH or the client gives as
        the ``m`` it is (openCypher); any other expression as it is."""
        from provisa.gql.expr_ast import FunctionCall

        if not (
            isinstance(expr, FunctionCall)
            and expr.name.lower() == "properties"
            and len(expr.args) == 1
        ):
            return expr
        (held,) = expr.args
        if isinstance(held, Variable):
            is_map = self._is_map(held.name) or self._holds_json_map(held.name)
        else:
            found, value = self.given_value(held)
            is_map = found and isinstance(value, dict)
        return held if is_map else expr

    def _keyed_map(self, expr: CypherExpr) -> CypherExpr:
        """``expr`` as :func:`_keyed` reads it, a map's ``properties(m)`` as ``m`` itself."""
        expr = self.map_itself(_keyed(expr))
        if isinstance(expr, Property):
            held = self.map_itself(expr.obj)
            if held is not expr.obj:
                return dataclasses.replace(expr, obj=held)
        return expr

    def _bound_name(self, held: exp.Expression) -> str | None:
        """The variable ``held``, lowered, is: a column of its name, of the table that variable is
        read from or of none; None for any other expression."""
        if not isinstance(held, exp.Column):
            return None
        bound = self._t._var_table.get(held.name)
        if held.table and (bound is None or bound[0] != held.table):
            return None
        return held.name

    def map_key(self, expr: CypherExpr) -> MapKey | None:
        """How ``expr``, a key of a map an UNWIND or the client gives, is read; None for one read
        as its JSON and for any other expression."""
        expr = self._keyed_map(expr)
        if not isinstance(expr, Property):
            return None
        if isinstance(expr.obj, Variable):
            if not self._is_map(expr.obj.name):
                return None
            return self._keys_of(expr.obj.name).get(expr.name)
        found, value = self.given_value(expr.obj)
        return key_types(value).get(expr.name) if found and isinstance(value, dict) else None

    def is_map_value(self, expr: CypherExpr) -> bool:
        """Whether ``expr`` is what a map an UNWIND or the client gives holds, read as its JSON."""
        from provisa.gql.expr_ast import Index, Paren, Property

        inner = expr
        while isinstance(inner, (Paren, Property, Index)):
            inner = inner.inner if isinstance(inner, Paren) else inner.obj
        if inner is expr or not self.is_json_value(expr):
            return False
        if isinstance(inner, Variable) and self._is_map(inner.name):
            return True
        return self.gives_maps(inner)

    def gives_maps(self, expr: CypherExpr) -> bool:
        """Whether ``expr`` is a map, or a list holding one, the client gives."""
        found, value = self.given_value(expr)
        return found and holds_map(value)

    def value_type(self, expr: CypherExpr) -> MapKey | None:
        """The type of ``expr``, a value a map literal holds, where it is known when the statement
        is read: a parameter's, a registered column's, or a string's; else None."""
        from provisa.gql.expr_ast import Property

        found, value = self.given_value(expr)
        if found:
            held = key_types({"value": value}).get("value")
            return None if held is None or held.mark is not None else held
        if self.is_text(expr):
            return MapKey("VARCHAR")
        kind = self.temporal_kind(expr)
        if kind in temporal.POINTS_IN_TIME:
            # The zone it names, which a node it is written to keeps (REQ-2173, REQ-2176), as a
            # client's date time in a map keeps its own (given_maps.key_types).
            return MapKey(temporal.SQL_TYPES[kind], zone=self.temporal_zone(expr))
        if kind == temporal.DURATION:
            return MapKey(temporal.SQL_TYPES[kind])
        if kind == spatial.POINT:
            return MapKey(spatial.SQL_TYPE, point=True)
        if isinstance(expr, Property) and isinstance(expr.obj, Variable):
            registered = self.property_type(exp.column(expr.obj.name), expr.name)
            if registered is not None and _MAP_VALUE_TYPE.fullmatch(registered.strip()):
                return MapKey(registered.strip(), nulls=True)  # a column may hold null
        return None

    def property_type(self, obj: exp.Expression, name: str) -> str | None:
        """The registered data type of ``var.name`` where ``var`` is bound to one registered table
        (REQ-778), or the type a node drawn from several tables reads it as; None where the
        property is no such table's column."""
        keys = self._map_keys_of(obj)
        if keys is not None:
            return keys[name].type if name in keys else None
        var = obj.name if isinstance(obj, exp.Column) and not obj.table else None
        domain = self._t._domain_nodes.get(var) if var else None
        if domain is not None:
            # A node drawn from several tables: the one type its UNION reads the property as.
            from provisa.gql.translator_union import union_labels, union_type

            held = union_type(name, union_labels(self._t._lm, domain), self._t._lm)
            return held.sql(dialect="postgres") if held is not None else None
        if var is not None and var in self._t._all_rels_node_vars:
            # A node a read of every relationship holds as its value: the one type the labels
            # it is drawn from read the property as.
            from provisa.gql.translator_union import union_type

            held = union_type(name, self._t._all_rels_ends.get(var, []), self._t._lm)
            return held.sql(dialect="postgres") if held is not None else None
        if not self.property_is_table_column(obj, name):
            return None
        info = self._t._var_table.get(obj.name)
        if not info or info[1] is None:
            return None
        return dict(info[1].property_types).get(name)

    def temporal_kind(self, expr: CypherExpr) -> str | None:
        """The temporal kind ``expr`` has (REQ-2173), or None."""
        from provisa.gql import temporal

        return temporal.kind_of(
            expr, ChainMap(self._t._temporal_kinds, self._t._param_kinds), self._property_kind
        )

    def temporal_element_kind(self, expr: CypherExpr) -> str | None:
        """The temporal kind every item of a list literal has (an UNWIND's variable), or None."""
        from provisa.gql import temporal

        return temporal.element_kind(
            expr, ChainMap(self._t._temporal_kinds, self._t._param_kinds), self._property_kind
        )

    def temporal_list_kind(self, expr: CypherExpr) -> str | None:
        """The temporal kind every item of a list has (REQ-2173): a list literal's, or a list
        column's (a registered ``elem[]``, a session's ``list<elem>``); None for any other."""
        from provisa.gql import temporal
        from provisa.gql.expr_ast import Property

        if isinstance(expr, Property) and isinstance(expr.obj, Variable):
            held = self.property_type(exp.column(expr.obj.name), expr.name) or ""
            if held.endswith("[]"):
                return temporal.kind_of_type(held[:-2])
            if held.startswith("list<") and held.endswith(">"):
                return temporal.kind_of_type(held[5:-1])
            return None
        return self.temporal_element_kind(expr)

    def is_text(self, expr: CypherExpr) -> bool:
        """Whether ``expr`` is a string: a string literal, a string function's value, a
        concatenation with a string, a registered text column, or a variable bound to one."""
        from provisa.gql.expr_ast import Binary, FunctionCall, Literal, Paren

        if isinstance(expr, Paren):
            return self.is_text(expr.inner)
        if isinstance(expr, Literal):
            return expr.kind == "string"
        if isinstance(expr, Variable):
            return expr.name in self._t._text_vars
        if isinstance(expr, Parameter):
            # The value the client gives it, a string.
            return expr.name in self._t._params and isinstance(self._t._params[expr.name], str)
        key = self.map_key(expr)
        if key is not None:
            return key.type == "VARCHAR"
        if isinstance(expr, Property):
            if not isinstance(expr.obj, Variable):
                return False
            registered = self.property_type(exp.column(expr.obj.name), expr.name)
            return registered is not None and is_text_type(registered)
        if isinstance(expr, FunctionCall):
            name = expr.name.lower()
            if name in _STRING_FUNCTIONS or name.startswith("apoc.text."):
                return True
            # reverse() of a string is a string, of a list a list.
            return name == "reverse" and len(expr.args) == 1 and self.is_text(expr.args[0])
        if isinstance(expr, Binary) and expr.op == "+":
            return self.is_text(expr.left) or self.is_text(expr.right)
        return False

    def is_list(self, expr: CypherExpr) -> bool:
        """Whether ``expr`` is a list as the query writes it: a list literal, a comprehension, a
        slice, a function answering a list, a list + anything, a CASE every branch of which is a
        list, a registered list column, or a variable bound to one."""
        from provisa.gql.expr_ast import (
            Binary,
            Case,
            FunctionCall,
            ListComprehension,
            ListLiteral,
            Paren,
            Slice,
        )

        if isinstance(expr, Paren):
            return self.is_list(expr.inner)
        if isinstance(expr, (ListLiteral, ListComprehension, Slice)):
            return True
        if isinstance(expr, Variable):
            return expr.name in self._t._list_vars
        key = self.map_key(expr)
        if key is not None:
            return key.type is not None and is_list_type(key.type)
        if isinstance(expr, Property):
            if not isinstance(expr.obj, Variable):
                return False
            registered = self.property_type(exp.column(expr.obj.name), expr.name)
            return registered is not None and is_list_type(registered)
        if isinstance(expr, Parameter):
            # The value the client gives it, a list.
            return expr.name in self._t._params and isinstance(self._t._params[expr.name], list)
        if isinstance(expr, FunctionCall):
            name = expr.name.lower()
            if name == "reverse":
                return len(expr.args) == 1 and self.is_list(expr.args[0])
            return name in _LIST_FUNCTIONS
        if isinstance(expr, Binary) and expr.op == "+":
            return self.is_list(expr.left) or self.is_list(expr.right)
        if isinstance(expr, Case):
            branches = [then for _, then in expr.whens]
            if expr.default is not None:
                branches.append(expr.default)
            return all(self.is_list(b) for b in branches)
        return False

    def given_value(self, expr: CypherExpr) -> tuple[bool, object]:
        name = None
        if isinstance(expr, Parameter):
            name = expr.name
        elif isinstance(expr, Variable):
            name = self._t._param_vars.get(expr.name)
        if name is None or name not in self._t._params:
            return False, None
        return True, self._t._params[name]

    def is_null(self, expr: CypherExpr) -> bool:
        from provisa.gql.expr_ast import Literal

        if isinstance(expr, Literal):
            return expr.kind == "null"
        if not isinstance(expr, Variable):
            return False
        if expr.name in self._over:
            return expr.name in self._over_nulls
        return expr.name in self._t._null_vars or expr.name in self._t._nothing_vars

    def graph_kind(self, name: str) -> str | None:
        """What the pattern variable ``name`` binds -- "node", "relationship", "path", or "list"
        (a variable-length relationship's relationships) -- else None."""
        t = self._t
        if name in t._path_vars:
            return "path"
        if name in t._varlen_rel_vars:
            return "list"
        if name in t._rel_var_types or name in t._all_rels_rel_vars:
            return "relationship"
        if name in t._all_rels_node_vars or name in t._union_columns:
            return "node"
        _, nm = t._var_table.get(name, (name, None))
        return "node" if nm is not None else None

    def resolve_element_rows(
        self, node: "ListComprehension", source: exp.Expression
    ) -> exp.Expression:
        """``[x IN source WHERE p | e]`` over a list of graph elements whose ``p`` or ``e`` reads
        a subquery (a pattern comprehension of ``x``): one row per item, in the list's order,
        ``x`` its node as a value a statement embedded in ``e`` is tied to by its identity."""
        from provisa.gql.expr_visitor import ExprLowering

        t = self._t
        t._element_row_count += 1
        alias = f"_lc{t._element_row_count}"
        var = node.var
        held = (t._var_table.get(var), var in t._cte_sources, var in t._all_rels_node_vars)
        t._var_table[var] = (alias, None)
        t._cte_sources.add(var)
        t._all_rels_node_vars.add(var)
        try:
            lowering = ExprLowering(self)
            kind = self.element_list_kind(node.source)
            assert kind is not None  # only a list of graph elements is read row by row
            lowering._element_vars[var] = kind
            lowering._element_sources[var] = node.source
            pred = lowering.lower(node.predicate) if node.predicate is not None else None
            proj = (
                lowering.lower(node.projection) if node.projection is not None else _col(var, alias)
            )
        finally:
            before, was_source, was_value = held
            if before is None:
                t._var_table.pop(var, None)
            else:
                t._var_table[var] = before
            if not was_source:
                t._cte_sources.discard(var)
            if not was_value:
                t._all_rels_node_vars.discard(var)
        at = exp.column("_o", table="_g")
        items = exp.select(
            exp.alias_(_anon("list_extract", source.copy(), at), var, quoted=True),
            exp.alias_(at.copy(), "_o"),
        ).from_(
            exp.Table(
                this=_anon(
                    "generate_series", exp.Literal.number(1), _anon("cardinality", source.copy())
                ),
                alias=exp.TableAlias(
                    this=exp.to_identifier("_g"), columns=[exp.to_identifier("_o")]
                ),
            )
        )
        rows = exp.select(proj).from_(exp.alias_(exp.Subquery(this=items), alias, table=True))
        if pred is not None:
            rows = rows.where(pred)
        rows = rows.order_by(exp.Ordered(this=exp.column("_o", table=alias), nulls_first=False))
        return _anon("ARRAY", rows)

    def walk_hops(self, name: str) -> exp.Expression | None:
        """How many relationships the walk that gives ``name`` its relationships took, which the
        walk counts (#309, as length(p) reads it); None for any other variable."""
        hops = self._t._walk_hops.get(self._t._varlen_rel_vars.get(name, ""))
        return None if hops is None else hops.copy()

    def is_bound(self, name: str) -> bool:
        t = self._t
        return (
            name in t._var_table
            or name in t._rel_var_types
            or name in t._all_rels_rel_vars
            or name in t._path_vars
            or name in t._varlen_rel_vars
            or name in t._call_var_to_lateral
            or name in t._lateral_bound
            or name in t._drawn_vars
        )

    def reads_object_column(self, expr: CypherExpr) -> bool:
        """Whether ``expr`` is a node's declared object column (a map property, REQ-1991) or a key
        inside one, at any depth."""
        from provisa.gql.expr_ast import Paren, Property

        while isinstance(expr, (Paren, Property)):
            if isinstance(expr, Paren):
                expr = expr.inner
                continue
            if isinstance(expr.obj, Variable):
                nm = self._t._var_table.get(expr.obj.name, (None, None))[1]
                return isinstance(nm, NodeMapping) and expr.name in nm.map_properties
            expr = expr.obj
        return False

    def served_object(self, var: str, prop: str) -> ServedObject | None:
        """What the role is served of the object column ``prop`` of the node ``var``; None for any
        other property."""
        nm = self._t._var_table.get(var, (None, None))[1]
        return dict(nm.served_objects).get(prop) if isinstance(nm, NodeMapping) else None

    def is_json_property(self, expr: CypherExpr) -> bool:
        """Whether ``expr`` is a property held as one JSON value: a column of type json, as a
        session label holds a property written with values of several kinds (REQ-2176: 0 on one
        node, 'xx' on another)."""
        from provisa.gql.expr_ast import Paren, Property

        while isinstance(expr, Paren):
            expr = expr.inner
        if not (isinstance(expr, Property) and isinstance(expr.obj, Variable)):
            return False
        held = self.property_type(exp.column(expr.obj.name), expr.name)
        return held is not None and held.lower() == "json"

    def is_session_json(self, expr: CypherExpr) -> bool:
        """Whether ``expr`` is a graph session's property held as JSON (REQ-2176), or a variable a
        WITH binds to one: never a map, which a session stores none of, so what has parts there
        is a point."""
        from provisa.gql.expr_ast import Paren, Property
        from provisa.gql.label_map import is_session_node
        from provisa.gql.translator_union import union_labels

        while isinstance(expr, Paren):
            expr = expr.inner
        if isinstance(expr, Variable):
            return expr.name in self._t._session_json_vars and expr.name not in self._over
        if not (isinstance(expr, Property) and isinstance(expr.obj, Variable)):
            return False
        if not self.is_json_property(expr):
            return False
        domain = self._t._domain_nodes.get(expr.obj.name)
        if domain is not None:
            labels = [self._t._lm.nodes[n] for n in union_labels(self._t._lm, domain)]
            return all(is_session_node(nm) for nm in labels if expr.name in nm.properties)
        nm = self._t._var_table.get(expr.obj.name, (None, None))[1]
        return isinstance(nm, NodeMapping) and is_session_node(nm)

    def element_list_kind(self, expr: CypherExpr) -> str | None:
        return self._t._element_list_kind(expr)

    def resolve_node(
        self, expr: CypherExpr, lower: "Callable[[CypherExpr], exp.Expression]"
    ) -> tuple[exp.Expression, exp.Expression] | None:
        if isinstance(expr, Variable) and self._t._element_kind(expr.name) == "node":
            identity = graph_identity(self._t, expr.name)
            value = self.resolve_element_value(expr.name)
            assert identity is not None and value is not None, f"{expr.name} is a bound node"
            return identity, value
        if self._t._element_item_kind(expr) != "node":
            return None
        value = lower(expr)
        return virtual.identity_in(value), value

    def resolve_path(
        self, expr: CypherExpr, lower: "Callable[[CypherExpr], exp.Expression]"
    ) -> exp.Expression:
        if isinstance(expr, Variable):
            if self._t._element_kind(expr.name) == "path":
                return self._t._build_path_object(expr.name)
            if self._t._element_vars.get(expr.name) == "path" or (
                expr.name in self._t._carried_paths
            ):
                return lower(expr)
        elif self._t._element_item_kind(expr) == "path":
            return lower(expr)
        raise CypherTranslateError("apoc.path.elements() takes a path the statement has bound")

    def element_property_type(self, expr: CypherExpr, name: str) -> exp.DataType | None:
        from provisa.gql.expr_ast import FunctionCall
        from provisa.gql.translator_union import attribute_type, union_type

        if (
            isinstance(expr, FunctionCall)
            and expr.name.lower() == "relationships"
            and isinstance(expr.args[0], Variable)
            and self._t._element_vars.get(expr.args[0].name) == "path"
        ):
            # Of a path held as its value: any relationship of the graph may be in it.
            return attribute_type(name, list(self._t._lm.relationships.values()))
        labels = self._t._element_list_types(expr)
        return union_type(name, labels, self._t._lm) if labels else None

    def _as_node_type(self, name: str) -> exp.DataType | None:
        """The one type property ``name`` of the node an id is (REQ-2448) has, whichever label it
        is of; None where there is none."""
        from provisa.gql.translator_union import union_type

        return union_type(name, list(self._t._lm.nodes), self._t._lm)

    def _holds_json_map(self, var: str) -> bool:
        """Whether ``var`` is held as one JSON value whose keys are read from that JSON: not a map
        the engine holds as one, each key's value its JSON."""
        if var in self._over:
            return self._is_map(var) and not self._as_engine_map(var)
        return var in self._t._json_value_vars and var not in self._t._map_unwind_vars

    def is_json_value(self, expr: CypherExpr) -> bool:
        from provisa.gql.expr_ast import Binary, FunctionCall, Index, Paren, Unary

        expr = self._keyed_map(expr)
        if isinstance(expr, Unary) and expr.op == "-":
            return self.is_json_value(expr.operand) or self.is_json_property(expr.operand)
        if isinstance(expr, Binary) and expr.op in ("+", "-", "*", "/", "%", "^"):
            # Arithmetic on one is one too, but + of a text or a list, which is that.
            sides = (expr.left, expr.right)
            return any(
                self.is_json_value(s) or self.is_json_property(s) for s in sides
            ) and not any(self.is_text(s) or self.is_list(s) for s in sides)
        if isinstance(expr, Index):
            # An item of a variable bound to a list of several types, or of a list of maps the
            # client gives.
            if self.gives_maps(expr.obj) or self.is_json_value(expr.obj):
                return True
            return isinstance(expr.obj, Variable) and expr.obj.name in self._t._json_list_vars
        if isinstance(expr, FunctionCall):
            return (
                expr.name.lower() in ("head", "last")
                and len(expr.args) == 1
                and self.gives_maps(expr.args[0])
            )
        if isinstance(expr, Parameter):
            found, value = self.given_value(expr)
            return found and isinstance(value, dict)
        if isinstance(expr, Property) and self.map_key(expr) is not None:
            return False  # read by its own type
        if (
            isinstance(expr, Property)
            and isinstance(expr.obj, Variable)
            and expr.obj.name in self._t._map_array_vars
            and expr.obj.name in self._t._cte_sources
        ):
            # A key of a map a WITH carries out of collected maps (resolve_property): its JSON.
            return True
        if isinstance(expr, Property):
            if virtual.kind_of(expr.obj) is not None:
                return True  # REQ-2168: a value a virtual node or relationship was given
            if isinstance(expr.obj, Variable) and expr.obj.name in self._t._value_rels:
                return True
            if self._t._is_as_node(expr.obj):
                return self._as_node_type(expr.name) is None
            if (
                isinstance(expr.obj, Variable)
                and self._t._element_vars.get(expr.obj.name) in ("node", "rel", "element")
                and expr.obj.name in self._t._cte_sources
            ):
                return self._carried_node_type(expr.obj.name, expr.name) is None
            if not isinstance(expr.obj, Variable) and self.reads_object_column(expr):
                return True
            # A key of a map a command answered, at any depth: its JSON.
            inner = expr.obj
            while isinstance(inner, (Property, Index, Paren)):
                inner = inner.inner if isinstance(inner, Paren) else inner.obj
            if isinstance(inner, Variable):
                return self._holds_json_map(inner.name) or self._is_map(inner.name)
            return self.gives_maps(inner)
        return isinstance(expr, Variable) and expr.name in self._t._json_value_vars

    def holds_list_items(self, expr: CypherExpr) -> bool:
        """Whether every item of a list literal is a list (an UNWIND's variable)."""
        from provisa.gql.expr_ast import ListLiteral

        return (
            isinstance(expr, ListLiteral)
            and bool(expr.items)
            and all(self.is_list(i) for i in expr.items)
        )

    def holds_text_items(self, expr: CypherExpr) -> bool:
        """Whether every item of a list literal is a string (an UNWIND's variable)."""
        from provisa.gql.expr_ast import ListLiteral

        return (
            isinstance(expr, ListLiteral)
            and bool(expr.items)
            and all(self.is_text(i) for i in expr.items)
        )

    def temporal_zone(self, expr: CypherExpr) -> str | None:
        """The zone a time or date time the query builds names (REQ-2173), or a graph session's
        date time property was written in (REQ-2176), or None."""
        from provisa.gql import temporal

        key = self.map_key(expr)
        if key is not None:
            return key.zone
        if isinstance(expr, Property) and isinstance(expr.obj, Variable):
            written = self._property_zone(expr.obj.name, expr.name)
            if written is not None:
                return written
        return temporal.zone_of(
            expr, ChainMap(self._t._temporal_zones, self._t._param_zones), self.temporal_kind
        )

    def _property_zone(self, var: str, prop: str) -> str | None:
        """The zone the session's date times of the node ``var``'s property ``prop`` were all
        written in (NodeMapping.property_zones), or None."""
        nm = self._t._var_table.get(var, (None, None))[1]
        return dict(nm.property_zones).get(prop) if isinstance(nm, NodeMapping) else None

    def temporal_element_zone(self, expr: CypherExpr) -> str | None:
        """The zone every item of a list literal names (an UNWIND's variable), or None."""
        from provisa.gql.expr_ast import ListLiteral

        if not isinstance(expr, ListLiteral) or not expr.items:
            return None
        zones = {self.temporal_zone(item) for item in expr.items}
        return zones.pop() if len(zones) == 1 else None

    def _property_kind(self, node: Property) -> str | None:
        """A registered column's temporal kind, by its registered type."""
        from provisa.gql import temporal

        key = self.map_key(node)
        if key is not None and key.point:
            return spatial.POINT
        if key is not None:
            return temporal.kind_of_type(key.type) if key.type is not None else None
        if not isinstance(node.obj, Variable):
            return None
        registered = self.property_type(exp.column(node.obj.name), node.name)
        return temporal.kind_of_type(registered) if registered else None

    def resolve_parameter(self, name: str) -> exp.Expression:
        from provisa.gql import spatial, temporal

        t = self._t
        if name not in t._param_seen:
            t._param_order.append(name)
            t._param_seen.add(name)
        idx = t._param_order.index(name) + 1
        placeholder = exp.Parameter(this=exp.Literal.number(idx))
        given = t._params.get(name)
        if holds_map(given):
            # REQ-347: bound as its JSON text, which no source's driver reads another way.
            parsed = _anon("JSON_PARSE", placeholder)
            if not isinstance(given, dict):
                return _anon("json_items", parsed)
            parsed.meta[GIVEN_KEYS] = key_types(given)
            return parsed
        # REQ-2173: a temporal value is bound as its text (temporal.bindable), read as its kind;
        # a point as its list.
        held = t._param_kinds.get(temporal.parameter_key(name))
        if held is None:
            return placeholder
        held_as = spatial.SQL_TYPE if held == spatial.POINT else temporal.SQL_TYPES[held]
        return exp.Cast(this=placeholder, to=exp.DataType.build(held_as))

    def resolve_function(
        self, name: str, args: list[exp.Expression], *, distinct: bool
    ) -> exp.Expression:
        lname = name.lower()
        if lname in _GRAPH_FUNCTIONS or lname == "length":
            return self._graph_fn(lname, args)
        if lname in ("count", "collect") and len(args) == 1:
            agg = self._agg_node(lname, args[0], distinct=distinct)
            if agg is not None:
                return agg
        if lname == "group_concat":
            # REQ-2135: SPARQL's GROUP_CONCAT, each engine's own string aggregate over the values'
            # text, the separator its second argument. Ordered by the text, since an engine
            # (Trino's LISTAGG) requires an order, and so the string is the same each time.
            if distinct:
                raise CypherTranslateError("GROUP_CONCAT(DISTINCT ...) is not supported")
            text = exp.Cast(this=args[0], to=exp.DataType.build("VARCHAR"))
            return exp.GroupConcat(
                this=exp.Order(
                    this=text, expressions=[exp.Ordered(this=text.copy(), nulls_first=False)]
                ),
                separator=args[1],
            )
        # Build the raw call; Cypher→engine renames/casts are applied once, post-lowering, by the same
        # AST transform the old path uses (`_rewrite_cypher_fn_node`). DISTINCT is carried on aggregates.
        call = exp.Anonymous(this=name, expressions=args)
        if distinct and args:
            call.set("expressions", [exp.Distinct(expressions=[args[0]]), *args[1:]])
        return call

    def _lowered_map(self, held: exp.Expression) -> bool:
        """Whether ``held`` is a map lowered: one the client gives, or a variable an UNWIND or a
        WITH binds to one."""
        if GIVEN_KEYS in held.meta:
            return True
        name = self._bound_name(held)
        return name is not None and (self._is_map(name) or self._holds_json_map(name))

    @staticmethod
    def _arg_var(arg: exp.Expression) -> str | None:
        """The variable name a graph function is applied to (its single bare-column argument)."""
        return arg.name if isinstance(arg, exp.Column) and not arg.table else None

    def _agg_node(
        self, fn: str, arg: exp.Expression, *, distinct: bool = False
    ) -> exp.Expression | None:
        """COUNT(x)/COLLECT(x) of a node, relationship or path variable (openCypher): count(x)
        counts the rows where x is bound (DISTINCT, the distinct elements), each row of a join
        once -- MATCH (a:A), (b:X) counts a once per X; collect(x) is the list of the elements
        themselves, as RETURN x answers each, the rows where x is unbound left out. None where
        ``arg`` is no such variable."""
        var = arg.meta.get(VARIABLE_OF) or self._arg_var(arg)
        if fn == "count" and distinct:
            of = self._made_identity(arg)
            if of is not None:
                return exp.Count(big_int=True, this=exp.Distinct(expressions=[of]))
        if var is None:
            return None
        found = self._element_of(var)
        if found is None:
            return None
        identity, value = found
        if fn == "count":
            if identity is None:
                absent = self.relationship_absent(var)
                if absent is not None:
                    # One an OPTIONAL MATCH binds: the rows it matched.
                    bound = exp.If(this=absent, true=exp.Null())
                    one = exp.Case(ifs=[bound], default=exp.Literal.number(1))
                    return exp.Count(big_int=True, this=one)
                return exp.Count(big_int=True, this=exp.Star())
            return exp.Count(
                big_int=True, this=exp.Distinct(expressions=[identity]) if distinct else identity
            )
        if value is None:
            return None
        if identity is not None:
            value = exp.Case(
                ifs=[
                    exp.If(
                        this=exp.Is(this=identity.copy(), expression=exp.Null()), true=exp.Null()
                    )
                ],
                default=value,
            )
        return _anon("collect", exp.Distinct(expressions=[value]) if distinct else value)

    def _made_identity(self, arg: exp.Expression) -> exp.Expression | None:
        """The identity of a virtual node or relationship (REQ-2168), made here or held as its
        JSON in a WITH's rows, by which two are told apart: not every engine compares JSON."""
        if arg.meta.get(virtual.MADE):
            return virtual.identity_made(arg)
        held = self._t._element_vars.get(arg.name) if isinstance(arg, exp.Column) else None
        if held == "node":
            return virtual.identity_in(arg)
        return virtual.edge_identity(arg) if held == "rel" else None

    def _element_of(self, var: str) -> tuple[exp.Expression | None, exp.Expression | None] | None:
        """The graph element ``var`` names in the rows: its identity (null where it is unbound;
        None where every row binds it) and its value (its JSON, as RETURN answers it); None for
        a variable that names no node, relationship or path."""
        t = self._t
        if var in t._path_vars:
            return None, t._build_path_object(var)
        if var in t._all_rels_node_vars or var in t._all_rels_rel_vars:
            # A node or edge a read of every relationship holds as its value.
            identity = graph_identity(t, var) if var in t._all_rels_node_vars else None
            alias = t._var_table.get(var, (var, None))[0]
            table = (
                alias
                if var in t._cte_sources
                else t._all_rels_var_alias.get(var, t._all_rels_alias)
            )
            column = t._value_column(var, table)
            if var in t._value_rels:
                identity = virtual.edge_identity(column)
            elif identity is None:
                identity = _anon("JSON_EXTRACT_SCALAR", column.copy(), exp.Literal.string("$.id"))
            return identity, column
        if var in t._rel_var_types:
            return None, self.relationship_value(var)
        info = t._var_table.get(var)
        nm = info[1] if info else None
        if info and nm is not None:
            identity = node_keys.as_told(node_key(info[0], nm), (info[0], nm))
            return identity, self.resolve_graph_element(var)
        if var in t._domain_nodes or var in t._union_columns:
            # A node of a union of labels' rows: its identity, null where an OPTIONAL MATCH found
            # none, and its JSON, the union's node column.
            alias = info[0] if info else var
            return told_identity(t, var), _col("__node", alias)
        return None

    def _graph_fn(self, name: str, args: list[exp.Expression]) -> exp.Expression:
        """Lower a graph-aware function against traversal state, mirroring ``_rewrite_graph_fns``.
        Reuses the translator's node/edge JSON builders. Raises NotImplementedError when the variable
        is unresolved, so the whole expression falls back to the legacy path."""
        if name == "exists":  # exists(x) → x IS NOT NULL — the only fn on an arbitrary expression
            return exp.Not(this=exp.Is(this=args[0], expression=exp.Null()))
        if name == "properties" and len(args) == 1 and self._lowered_map(args[0]):
            return args[0]  # properties() of a map is the map (openCypher)
        if args and isinstance(args[0], exp.Null):
            return exp.Null()  # nodes(null), length(null): null (openCypher)
        var = self._arg_var(args[0]) if args else None
        if var is not None:
            # A variable held under another name (a node a WITH carries as its rows) is lowered
            # to that name, and says which variable it is.
            var = args[0].meta.get(VARIABLE_OF, var)
        elif args and args[0].meta.get(VARIABLE_OF) in self._t._union_columns:
            # A node of a union of labels' rows, held as a WITH's columns: no one column is it.
            var = args[0].meta[VARIABLE_OF]
        result = None
        if var is not None:
            result = self._graph_scalar_fn(name, var)
            if result is None:
                result = self._graph_json_fn(name, var)
        element = args[0] if args and isinstance(args[0], exp.Column) else None
        if (
            var is None
            and element is not None
            and name in ("keys", "properties")
            and (
                element.name in self._t._element_vars
                or element.name in self._t._value_rels
                or element.name in self._t._all_rels_node_vars
            )
        ):
            # Of a node or relationship held as its JSON in a WITH's or an UNWIND's rows: the
            # properties it says.
            return self._properties_part(name, element)
        if result is None and name == "keys" and len(args) == 1:
            if element is not None and self._holds_json_map(element.name):
                return _anon("JSON_KEYS", _anon("TO_JSON", args[0]))
            # keys() of a map -- a literal, a parameter, a variable bound to one, or null -- is the
            # map's own keys, in order (null for null).
            return _anon("map_keys", args[0])
        if var is None and name in ("labels", "type") and len(args) == 1:
            held = "" if element is None else element.name
            t = self._t
            known = t._element_vars.get(held) == ("rel" if name == "type" else "node")
            # One a WITH or a CALL { } carries as its value, of the one kind.
            if name == "type":
                known = known or held in t._value_rels or held in t._all_rels_rel_vars
            else:
                known = known or (held in t._all_rels_node_vars and held not in t._of_any_kind)
            return self._element_fn(name, args[0], known=known)
        if var is None and name in _ELEMENT_PARTS and len(args) == 1:
            return self._element_part(name, args[0])
        if var is None:
            raise NotImplementedError(f"graph function {name!r} needs a variable argument")
        if result is None:
            raise NotImplementedError(f"graph function {name!r} unresolved for {var!r}")
        return result

    def _properties_part(self, name: str, element: exp.Expression) -> exp.Expression:
        """properties() or keys() of ``element``, a node or relationship held as its JSON."""
        held = _anon("JSON_EXTRACT", element.copy(), exp.Literal.string("$.properties"))
        return held if name == "properties" else self._set_keys(held)

    def resolve_item_function(
        self, name: str, item: exp.Expression, kind: str
    ) -> exp.Expression | None:
        if kind not in ("node", "rel"):
            return None
        if name in ("keys", "properties"):
            return self._properties_part(name, item)
        if name == ("labels" if kind == "node" else "type"):
            return self._element_fn(name, item, known=True)
        return None

    def resolve_node_id(
        self, name: str, var: str | None, lowered: exp.Expression
    ) -> exp.Expression:
        """id(x): the number every graph client knows the node ``x`` by (REQ-394), put in the
        statement by ``graph_analytics.node_numbers`` for the node's graph identity;
        elementId(x): that number as text, as Neo4j's element id is."""
        t = self._t
        if isinstance(lowered, exp.Null):
            return exp.Null()
        if var is not None and (
            var in t._rel_var_types or var in t._all_rels_rel_vars or var in t._path_vars
        ):
            raise CypherTranslateError(
                f"{name}({var}): {var} is a {'path' if var in t._path_vars else 'relationship'}; "
                "id() takes a node"
            )
        if name == NODE_KEY.lower():
            alias, nm = (var, None) if var is None else t._var_table.get(var, (var, None))
            if alias is None or nm is None:
                raise CypherTranslateError(f"{NODE_KEY}() takes a node matched by one label")
            return node_keys.answered(alias, nm, own_id_column(nm))
        identity = graph_identity(t, var) if var is not None else None
        if identity is None:
            # A node held as its JSON: an item of a list, startNode(r), gds.util.asNode(..).
            identity = _anon("JSON_EXTRACT_SCALAR", lowered, exp.Literal.string("$.id"))
            if isinstance(lowered, exp.Anonymous) and lowered.name.upper() == "JSON_OBJECT":
                key, value = lowered.expressions[:2]
                if key == exp.Literal.string("id"):
                    identity = value  # the object is written here: its id as it is written
        if name == NODE_IDENTITY.lower():
            return identity
        number = _anon(NODE_NUMBER, identity)
        if name == "id":
            return number
        return exp.Cast(this=number, to=exp.DataType.build("VARCHAR"))

    def _graph_scalar_fn(self, name: str, var: str) -> exp.Expression | None:
        """Scalar/array graph functions: length, labels, keys, type."""
        t = self._t
        if t._element_vars.get(var) == "path" and name in _PATH_LISTS:
            # A path held as its value (a CALL's ``path``, REQ-2448): the lists its JSON holds.
            held = exp.Cast(
                this=_anon(
                    "JSON_EXTRACT",
                    self.resolve_variable(var),
                    exp.Literal.string(_PATH_LISTS[name]),
                ),
                to=exp.DataType.build("JSON[]"),
            )
            return _anon("cardinality", held) if name == "length" else held
        nm = (t._var_table.get(var) or (None, None))[1]
        if name == "length":
            if var in t._path_vars and t._path_vars[var][2] and var in t._walk_hops:
                # A walk of the model counts its hops (#309). Its relationships counted would be
                # their rows' columns, which the relationship guard reads as two rows compared.
                return t._walk_hops[var].copy()
            if var in t._path_vars and var in t._walk_trails:
                # A path of a session's pattern of several hops: its relationships, counted.
                return _anon("cardinality", t._walk_trails[var][1].copy())
            # A recursive walk counts its hops (#309).
            if var in t._path_vars and t._path_vars[var][2]:
                return _col("hops", "_t")
            steps = t._path_steps.get(var)
            hops = 1 if steps is None else len(steps[1])
            return t._where_path_matched(var, exp.Literal.number(hops))
        if name == "labels":
            # REQ-2176: a graph session's node carries every label the session holds for it
            # (ephemeral.read), as its relation or its union names them.
            held = self._session_labels(var, t._var_table.get(var))
            if held is not None:
                return held
            if nm is not None:
                # A model node: its type's label and the tags the session gives it.
                from provisa.gql.translator_union import model_labels

                alias = t._var_table[var][0]
                return model_labels(t._lm, nm, node_identity(alias, nm))
            # A node matched with no label: the label of the table its row is from.
            if var in t._domain_nodes or var in t._union_columns:
                # Its union's row, or the WITH's carrying it.
                held_in = t._var_table.get(var, (var, None))[0]
                return exp.Array(value_constructor=False, expressions=[_col("__label", held_in)])
            if var in t._all_rels_node_vars:
                # An end of a read of every relationship: the label its JSON names, none where it
                # names none (a session node with no label).
                label = _anon(
                    "JSON_EXTRACT_SCALAR", t._value_column(var), exp.Literal.string("$.label")
                )
                unlabelled = exp.EQ(
                    this=exp.Coalesce(this=label.copy(), expressions=[exp.Literal.string("")]),
                    expression=exp.Literal.string(""),
                )
                return exp.Case(
                    ifs=[
                        exp.If(
                            this=unlabelled,
                            true=exp.Cast(
                                this=exp.Array(value_constructor=False, expressions=[]),
                                to=exp.DataType.build("TEXT[]"),
                            ),
                        )
                    ],
                    default=exp.Array(value_constructor=False, expressions=[label]),
                )
            return None
        if name == "keys":
            if nm is None and (var in t._domain_nodes or var in t._union_columns):
                return self._union_keys(var)
            if nm is None and var in t._all_rels_node_vars:
                # An end of a read of every relationship: those its value holds set.
                held = self.resolve_element_properties(var)
                assert held is not None, f"{var} is a node held as its value"
                return self._set_keys(held)
            if nm is None and var in t._all_rels_rel_vars:
                # A relationship of a read of every relationship: the properties it holds set.
                return self._set_keys(t._edge_properties(var), of_relationship=True)
            if nm is None:
                # REQ-1586: keys(r) on a junction-backed edge lists its attribute names.
                via_bound = t._rel_var_via.get(var)
                if via_bound is not None:
                    if self._in_session(via_bound[1].catalog_name):
                        # REQ-2176: a session relationship's columns are its type's: the keys
                        # are those it holds set.
                        return self._set_keys(self._held_properties(var))
                    return exp.Array(
                        value_constructor=False,
                        expressions=[
                            exp.Literal.string(k) for k in sorted(via_bound[1].attributes)
                        ],
                    )
                return None
            if self._in_session(nm.catalog_name):
                # REQ-2176: a session node's columns are its label's: the keys are those it holds
                # set (a property removed, or another node's, is none of its).
                return self._set_keys(self._held_properties(var))
            return exp.Array(
                value_constructor=False,
                expressions=[exp.Literal.string(k) for k in sorted(nm.properties)],
            )
        if name == "type":
            if var in t._all_rels_rel_vars:
                # A read of every relationship: the type its row's edge names, held beside it.
                return t._edge_type(var)
            return self.relationship_type(var)
        return None

    def relationship_type(self, var: str) -> exp.Expression | None:
        """type(r) of the relationship ``var`` a pattern of named types binds: its one type, the
        type its row's discriminator names (an alternation), or null where an OPTIONAL MATCH
        matched none; None for a variable no such pattern binds."""
        t = self._t
        named = t._rel_var_type_exprs.get(var)
        if named is not None:
            return named.copy()  # an alternation: the type its row's discriminator names
        rel_type = t._rel_var_types.get(var)
        if rel_type is None:
            return None
        absent = self.relationship_absent(var)
        if absent is None:
            return exp.Literal.string(rel_type)
        # An OPTIONAL MATCH that matched none binds null, whose type is null.
        if absent == exp.true():
            return exp.Null()
        return exp.Case(
            ifs=[exp.If(this=absent, true=exp.Null())], default=exp.Literal.string(rel_type)
        )

    @staticmethod
    def _element_fn(name: str, element: exp.Expression, known: bool = False) -> exp.Expression:
        """labels() or type() of a node or relationship a list or map holds: its JSON object,
        read for what it says (a node's every label where it names them, else its one label; a
        relationship's type). Of null, null; of any other value, a type error when it is read.
        ``known``: the statement says it is one, so it is read as it is."""
        key = "$.type" if name == "type" else "$.label"
        refused = refused_when_read(
            f"{name}() takes a {'relationship' if name == 'type' else 'node'}, and was given "
            f"another value",
            "JSON",
        )
        checked = (
            element.copy()
            if known
            else exp.Case(
                ifs=[
                    exp.If(
                        this=exp.Is(
                            this=_anon("JSON_EXTRACT", element.copy(), exp.Literal.string(key)),
                            expression=exp.Null(),
                        ),
                        true=refused,
                    )
                ],
                default=element.copy(),
            )
        )
        if name == "type":
            return _anon("JSON_EXTRACT_SCALAR", checked, exp.Literal.string("$.type"))
        every = exp.Cast(
            this=_anon("JSON_EXTRACT", checked.copy(), exp.Literal.string("$.labels")),
            to=exp.DataType.build("ARRAY<TEXT>"),
        )
        one = exp.Array(
            value_constructor=False,
            expressions=[_anon("JSON_EXTRACT_SCALAR", checked, exp.Literal.string("$.label"))],
        )
        return exp.Case(
            ifs=[exp.If(this=exp.Is(this=element, expression=exp.Null()), true=exp.Null())],
            default=exp.Coalesce(this=every, expressions=[one]),
        )

    @staticmethod
    def _element_part(name: str, element: exp.Expression) -> exp.Expression:
        """nodes(), relationships(), length(), startNode() or endNode() of a path or relationship
        a list holds or a WITH carries: its JSON object, read for that part (a path's ``nodes``
        and ``edges``, a relationship's ``startNode`` and ``endNode``), as the assembler reads
        it. Of null, null."""
        key, many = ("$.edges", True) if name == "length" else _ELEMENT_PARTS[name]
        part = _anon("JSON_EXTRACT", element, exp.Literal.string(key))
        if not many:
            return part
        items = exp.Cast(this=part, to=exp.DataType.build("JSON[]", dialect="postgres"))
        return _anon("cardinality", items) if name == "length" else items

    def _in_session(self, catalog: str) -> bool:
        """Whether a relation of ``catalog`` is a graph session's (REQ-2176)."""
        walk = self._t._lm.session_walk
        return walk is not None and catalog == walk.catalog_name

    def _union_properties(self, var: str) -> exp.Expression:
        """The properties of a node of a union of labels: those its row's value holds
        (NODE_COLUMN), as JSON."""
        alias = self._t._var_table.get(var, (var, None))[0]
        return _anon("JSON_EXTRACT", _col(NODE_COLUMN, alias), exp.Literal.string("$.properties"))

    def resolve_element_properties(self, name: str) -> exp.Expression | None:
        t = self._t
        of_union = name in t._domain_nodes or name in t._union_columns
        if of_union and t._var_table.get(name, (name, None))[1] is None:
            return self._union_properties(name)
        if name in self._t._all_rels_rel_vars:
            # A relationship of a read of every relationship: its own properties, held beside
            # its JSON (translator_union._build_all_rels_union).
            return self._t._edge_properties(name)
        if name in self._t._all_rels_node_vars:
            # An end of a read of every relationship: the properties its value holds.
            return _anon("JSON_EXTRACT", t._value_column(name), exp.Literal.string("$.properties"))
        return self._properties_object(name)

    def _union_keys(self, var: str) -> exp.Expression:
        """keys(n) of a node of a union of labels: the keys of the properties its row's value
        holds (NODE_COLUMN) that are set -- a property null on the row is no property of it."""
        return self._set_keys(self._union_properties(var))

    def _set_keys(self, props: exp.Expression, of_relationship: bool = False) -> exp.Expression:
        """The keys of a properties JSON object whose values are set (not null)."""
        key = exp.to_identifier("_k")
        path = exp.DPipe(
            safe=True,
            this=exp.DPipe(safe=True, this=exp.Literal.string('$."'), expression=exp.column("_k")),
            expression=exp.Literal.string('"'),
        )
        # Set: a value of any kind but null (each property keeps its type, a list one included,
        # which no engine reads as a scalar).
        is_set: exp.Expression = exp.NEQ(
            this=_anon("JSON_KIND", _anon("JSON_EXTRACT", props.copy(), path)),
            expression=exp.Literal.string("null"),
        )
        if of_relationship:
            # A session relationship's id, read as a property while a rest runs, is no key.
            is_set = exp.And(
                this=is_set,
                expression=exp.NEQ(
                    this=exp.column("_k"), expression=exp.Literal.string(SESSION_REL_ID)
                ),
            )
        return _anon(
            "filter", _anon("JSON_KEYS", props), exp.Lambda(this=is_set, expressions=[key])
        )

    def _graph_json_fn(self, name: str, var: str) -> exp.Expression | None:
        """Graph functions that build a JSON node/edge object or array: relationships, nodes,
        startNode, endNode, properties."""
        t = self._t
        trail = t._walk_trails.get(var)
        if trail is not None and name in ("relationships", "relationship", "nodes"):
            # REQ-751: a session walk's path, read from its trail.
            return (trail[0] if name == "nodes" else trail[1]).copy()
        hops = t._every_rel_paths.get(var) if hasattr(t, "_every_rel_paths") else None
        if hops and name in ("relationships", "relationship", "nodes"):
            # A path of hops read from unions of relationships: its nodes or edges, in order.
            from provisa.gql.path_walk import _json_list

            aliases = t._all_rels_var_alias
            cols = (
                [hops[0][0], *(last for _, _, last in hops)]
                if name == "nodes"
                else [edge for _, edge, _ in hops]
            )
            return _json_list([exp.column(c, table=aliases[c]) for c in cols])
        if name in ("relationships", "relationship"):
            steps = t._path_steps.get(var) or t._path_steps.get(t._varlen_rel_vars.get(var, ""))
            if steps is None:
                return exp.Null()
            edges = exp.Anonymous(
                this="JSON_ARRAY", expressions=[t._build_edge_object(*e) for e in steps[1]]
            )
            return t._where_path_matched(var, edges)
        if name == "nodes":
            if var in t._path_vars and (steps := t._path_steps.get(var)) is not None:
                nodes = exp.Anonymous(
                    this="JSON_ARRAY",
                    expressions=[t._build_node_object_expr(a, m) for a, m in steps[0]],
                )
                return t._where_path_matched(var, nodes)
            return None
        if name == "startnode":
            return self._path_endpoint(var, start=True)
        if name == "endnode":
            return self._path_endpoint(var, start=False)
        if name == "properties":
            return self.resolve_element_properties(var)
        return None

    def _held_properties(self, var: str) -> exp.Expression:
        """The properties JSON object of ``var``, a node or relationship the read resolved."""
        held = self._properties_object(var)
        assert held is not None, f"{var} is a resolved node or relationship"
        return held

    def _properties_object(self, var: str) -> exp.Expression | None:
        info = self._t._var_table.get(var)
        if info is not None and info[1] is not None:
            nm, sql_alias = info[1], info[0]
            exprs: list[exp.Expression] = []
            for prop_name, col_name in nm.properties.items():
                exprs.append(exp.Literal.string(prop_name))
                exprs.append(_col(col_name, sql_alias))
            return exp.Anonymous(this="JSON_OBJECT", expressions=exprs)
        if var in self._t._rel_var_types:
            # REQ-1586: a junction-backed edge's properties are the junction row's own columns.
            via_bound = self._t._rel_var_via.get(var)
            if via_bound is not None:
                via_alias, via_map = via_bound
                via_exprs: list[exp.Expression] = []
                for prop_name, col_name in via_map.attributes.items():
                    if prop_name == SESSION_REL_ID:
                        continue  # a session relationship's id, read while a rest runs
                    via_exprs.append(exp.Literal.string(prop_name))
                    via_exprs.append(_via_column(via_alias, via_map.read_as(col_name)))
                return exp.Anonymous(this="JSON_OBJECT", expressions=via_exprs)
            return exp.Anonymous(this="JSON_OBJECT", expressions=[])
        return None

    def _path_endpoint(self, var: str, *, start: bool) -> exp.Expression:
        """startNode(r)/endNode(r): the node-object for a relationship var's endpoint, or a path var's
        source/target node."""
        t = self._t
        endpoints = t._rel_var_endpoints.get(var)
        if endpoints:
            either_way = t._rel_var_forward_when.get(var)

            def end_of(ends: RelEndpoints) -> tuple[str, NodeMapping]:
                src_alias, src_nm, tgt_alias, tgt_nm, is_reversed = ends
                disp_start = (tgt_alias, tgt_nm) if is_reversed else (src_alias, src_nm)
                disp_end = (src_alias, src_nm) if is_reversed else (tgt_alias, tgt_nm)
                return disp_start if start else disp_end

            # Matched either way (REQ-348), the end as each row matched it, and null where the
            # OPTIONAL hop matched nothing: oriented_rel's default is that relationship's only
            # null guard.
            absent = None if either_way is not None else self.resolve_graph_absent(var)
            if isinstance(absent, exp.Boolean) and not absent.this:
                absent = None

            def guarded(value: exp.Expression) -> exp.Expression:
                if absent is None:
                    return value
                # Of a relationship an OPTIONAL MATCH found none of, null: never the node the
                # MATCH bound at its near end.
                return exp.Case(ifs=[exp.If(this=absent.copy(), true=exp.Null())], default=value)

            node = guarded(
                oriented_rel(
                    endpoints,
                    either_way,
                    lambda ends: t._build_node_object_expr(*end_of(ends)),
                )
            )
            # What a property read of it resolves against (resolve_property).
            node.meta[ENDPOINT_OF] = lambda name, written: guarded(
                oriented_rel(
                    endpoints,
                    either_way,
                    lambda ends: self._node_property(*end_of(ends), name, written),
                )
            )
            return node
        path_info = t._path_vars.get(var)
        if path_info:
            node_alias = path_info[0] if start else path_info[1]
            node_info = t._var_table.get(node_alias)
            if node_info and node_info[1] is not None:
                node = t._build_node_object_expr(node_alias, node_info[1])
                end_alias, end_nm = node_info[0], node_info[1]
                node.meta[ENDPOINT_OF] = lambda name, written: self._node_property(
                    end_alias, end_nm, name, written
                )
                return node
            return exp.Column(this=exp.Star(), table=exp.to_identifier(node_alias))
        if var in t._all_rels_rel_vars:
            # A relationship of a read of every relationship (or a session hop): the end its
            # edge's JSON carries, its own start or end whichever way the pattern read it.
            key = "$.startNode" if start else "$.endNode"
            return _anon("JSON_EXTRACT", t._value_column(var), exp.Literal.string(key))
        raise NotImplementedError(f"endpoint of {var!r} unresolved")

    def _session_labels(self, var: str | None, info: tuple | None) -> exp.Expression | None:
        """The labels column of a graph session's node ``var`` (bound as ``info``) reads, every
        label it has: its node relation's, or a union's holding session nodes; None for a model
        node, whose labels are its type's."""
        from provisa.gql.label_map import is_session_node

        if var is None or info is None:
            return None
        if var in self._t._all_rels_node_vars:
            if self._t._lm.session_walk is None and not self._t._lm.read_as:
                return None
            # A node read as its JSON value: the labels it names, else the one its type is.
            named = exp.Cast(
                this=_anon(
                    "JSON_EXTRACT", self._t._value_column(var), exp.Literal.string("$.labels")
                ),
                to=exp.DataType.build("VARCHAR[]", dialect="postgres"),
            )
            own = exp.Array(
                value_constructor=False,
                expressions=[
                    _anon(
                        "JSON_EXTRACT_SCALAR",
                        self._t._value_column(var),
                        exp.Literal.string("$.label"),
                    )
                ],
            )
            return exp.Coalesce(this=named, expressions=[own])
        alias, nm = info
        if nm is not None:
            return _col(LABELS_COLUMN, alias) if is_session_node(nm) else None
        if LABELS_COLUMN in self._t._union_columns.get(var, ()):
            # Its union's row, or the WITH's carrying it.
            return _col(LABELS_COLUMN, alias)
        return None

    def _has_labels(self, held: exp.Expression, labels: list[str]) -> exp.Expression:
        """Whether the labels column ``held`` has every one of ``labels``. A model row's column
        holds its type as one label, ``Domain:Table``, which the test may write as that pair, as
        the table alone or as the domain alone: each part of ``labels`` naming model types holds
        where the column has one of them, or the part itself as a session label."""
        lm = self._t._lm

        def has(wanted: list[str]) -> exp.Expression:
            return exp.ArrayContainsAll(
                this=held.copy(),
                expression=exp.Array(
                    value_constructor=False, expressions=[exp.Literal.string(w) for w in wanted]
                ),
            )

        def named(part: list[str]) -> list[str]:
            return sorted({m.label for m in lm.nodes.values() if _label_names(m, part)})

        plain: list[str] = []
        tests: list[exp.Expression] = []
        i = 0
        while i < len(labels):
            pair = labels[i : i + 2]
            part = pair if len(pair) > 1 and named(pair) else labels[i : i + 1]
            i += len(part)
            written = [lm.canonical_label(label) for label in part]
            types = [t for t in named(part) if [t] != written]
            if types:
                tests.append(exp.paren(exp.or_(has(written), *(has([t]) for t in types))))
            else:
                plain += written
        if plain:
            tests.insert(0, has(plain))
        return tests[0] if len(tests) == 1 else exp.paren(exp.and_(*tests))

    def resolve_label_predicate(self, operand: exp.Expression, labels: list[str]) -> exp.Expression:
        # Labels are Provisa's fixed types, and a variable's type is fixed by its MATCH binding, so a
        # label test is a compile-time constant: does the bound node's type match the requested label?
        var = operand.name if isinstance(operand, exp.Column) else None
        if var is not None and self.graph_kind(var) == "relationship":
            # A relationship's one label is its type, as written (T2 is not t2): r:T holds where
            # its type is T, r:T:U where it is each of them.
            rel_type = self._graph_scalar_fn("type", var)
            if rel_type is not None:
                is_type: exp.Expression = exp.true()
                for x in labels:
                    same = exp.EQ(this=rel_type.copy(), expression=exp.Literal.string(x))
                    is_type = (
                        same
                        if isinstance(is_type, exp.Boolean)
                        else exp.And(this=is_type, expression=same)
                    )
                return is_type
        info = self._t._var_table.get(var) if var else None
        nm = info[1] if info else None
        held = self._session_labels(var, info)
        if held is not None:
            # A graph session's node has the labels its row names, every one (REQ-2176).
            return self._has_labels(held, labels)
        if nm is None:
            # A node of no one table: its domain's name holds of every row; any other label holds
            # where the row's own type is one it names (the label a union's row carries).
            domain = self._t._domain_nodes.get(var) if var else None
            if domain is not None and ":".join(labels) == domain:
                return exp.true()
            if var in self._t._all_rels_node_vars:
                row_label = _anon(
                    "JSON_EXTRACT_SCALAR", self._t._value_column(var), exp.Literal.string("$.label")
                )
            elif var is not None and (domain is not None or var in self._t._union_columns):
                # Its union's row, or the WITH's carrying it.
                row_label = _col("__label", info[0] if info else var)
            else:
                return exp.false()
            named = sorted(m.label for m in self._t._lm.nodes.values() if _label_names(m, labels))
            if not named:
                return exp.false()
            return exp.In(
                this=row_label, expressions=[exp.Literal.string(label) for label in named]
            )
        if _label_names(nm, labels):
            return exp.true()
        from provisa.gql.translator_union import model_labels, tags_any

        if var is not None and tags_any(self._t._lm, [nm.type_name]):
            # REQ-2176: a model node also has the labels the session gives it, as labels() says.
            alias = self._t._var_table[var][0]
            return self._has_labels(model_labels(self._t._lm, nm, node_identity(alias, nm)), labels)
        return exp.false()

    # -- embedded queries → correlated subqueries (the recursion boundary) - #

    def resolve_subquery(self, node: SubqueryExpr) -> exp.Expression:
        inner_select = self._translate_embedded(node.body, node.kind)
        if node.kind == "EXISTS":
            return exp.Exists(this=inner_select)
        if node.kind == "COUNT":
            sub = exp.Subquery(
                this=inner_select, alias=exp.TableAlias(this=exp.to_identifier("_cnt_sub"))
            )
            counted = exp.select(exp.Count(big_int=True, this=exp.Star())).from_(sub)
            return exp.Subquery(this=counted)
        return _anon("ARRAY", inner_select)  # COLLECT

    def edge_object(self, name: str, ends: RelEndpoints) -> exp.Anonymous:
        """The typed relationship ``name``'s edge object, between ``ends`` read as given."""
        t = self._t
        src_alias, src_nm, tgt_alias, tgt_nm, is_reversed = ends
        edge = t._build_edge_object(
            t._rel_var_type_exprs.get(name) or t._rel_var_types[name],
            src_alias,
            src_nm,
            tgt_alias,
            tgt_nm,
            is_reversed,
            t._rel_var_via.get(name),
        )
        assert isinstance(edge, exp.Anonymous)
        return edge

    def resolve_graph_element(self, name: str) -> exp.Expression | None:
        t = self._t
        endpoints = t._rel_var_endpoints.get(name)
        if endpoints is not None and name in t._rel_var_types:
            return oriented_rel(
                endpoints,
                t._rel_var_forward_when.get(name),
                lambda ends: self.edge_object(name, ends),
            )
        if name in t._path_vars:
            # A path as a value ([n, r, p], WITH p): its object, as RETURN p answers it.
            return t._build_path_object(name)
        alias, nm = t._var_table.get(name, (name, None))
        if nm is not None:
            from provisa.gql.select_builder import node_json

            return node_json(alias, nm)
        if name in t._all_rels_rel_vars or name in t._all_rels_node_vars:
            # A node or relationship a union of relationships carries: its value, as it is.
            return t._value_column(name, t._all_rels_var_alias.get(name))
        return None

    def resolve_element_value(self, name: str) -> exp.Expression | None:
        """The JSON object of the node, relationship or path ``name`` as a list, a map or
        collect() holds it (_element_of's value); None for any other variable."""
        found = self._element_of(name)
        return None if found is None else found[1]

    def resolve_graph_identity(
        self, name: str
    ) -> tuple[tuple[str, ...], list[exp.Expression]] | None:
        t = self._t
        endpoints = t._rel_var_endpoints.get(name)
        if endpoints is not None and name in t._rel_var_types:
            src_alias, src_nm, tgt_alias, tgt_nm, is_reversed = endpoints
            if is_reversed:
                # Its ends as the relationship is registered: source first.
                src_nm, tgt_nm = tgt_nm, src_nm
            if name in t._rel_var_type_exprs:
                raise CypherTranslateError(
                    f"{name} is one of several relationship types; compare it by type(...) and "
                    "its ends"
                )
            kind = ("rel", t._rel_var_types[name], src_nm.table_name, tgt_nm.table_name)

            def registered_end(position: int) -> exp.Expression:
                def key(ends: RelEndpoints) -> exp.Expression:
                    s_alias, s_nm, t_alias, t_nm, reversed_ = ends
                    pairs = [(s_alias, s_nm), (t_alias, t_nm)]
                    if reversed_:
                        pairs.reverse()
                    return node_keys.as_told(node_key(*pairs[position]), pairs[position])

                return oriented_rel(endpoints, t._rel_var_forward_when.get(name), key)

            return kind, [registered_end(0), registered_end(1)]
        if name in t._rel_var_types:
            return None
        if name in t._path_vars:
            # A path read from unions of every relationship: its nodes and edges, in order.
            path = t._path_identity(name)
            return None if path is None else (("path",), [path])
        alias, nm = t._var_table.get(name, (name, None))
        if name in t._union_columns:
            # A node of a union of labels' rows: its graph identity, "Label|key", its real one.
            identity = told_identity(t, name)
            assert identity is not None  # a union holds its nodes' identities
            return UNION_NODE, [identity]
        if nm is None and name in t._all_rels_node_vars:
            # A node held as its value: its graph identity too, the value's id.
            identity = graph_identity(t, name)
            return None if identity is None else (UNION_NODE, [identity])
        if nm is None:
            return None
        # A node a session's label names is that label's, held as its type's or not (held_part).
        held = t._lm.parts.get(nm.table_name)
        read = nm if held is None or held[0].label is None else t._lm.nodes[held[0].label]
        kind = ("node", nm.catalog_name, nm.schema_name, read.table_name)
        return kind, [node_keys.as_told(node_key(alias, nm), (alias, nm))]

    def resolve_node_graph_identity(self, name: str) -> exp.Expression | None:
        """A node variable's graph identity, "Label|key" (as a union of labels' __id is), for a
        comparison with a node of such a union; None for anything else."""
        return told_identity(self._t, name)

    def relationship_absent(self, name: str) -> exp.Expression | None:
        """Where the relationship ``name`` an OPTIONAL MATCH binds is null; None for one every
        row binds, and for any other variable."""
        t = self._t
        if name not in t._rel_var_types or name not in t._optional_rel_vars | set(
            t._rel_var_matched
        ):
            return None
        return self.resolve_graph_absent(name)

    def relationship_value(self, name: str) -> exp.Expression | None:
        """The relationship ``name`` as RETURN answers it: null where an OPTIONAL MATCH matched
        none, not an edge of null ends."""
        value = self.resolve_graph_element(name)
        absent = self.relationship_absent(name)
        if absent is None or value is None:
            return value
        if absent == exp.true():
            return exp.Null()
        return exp.Case(ifs=[exp.If(this=absent, true=exp.Null())], default=value)

    def resolve_graph_absent(self, name: str) -> exp.Expression | None:
        t = self._t
        if name in t._path_vars and t._element_kind(name) == "path":
            one_node = t._zero_hop_paths().get(name)
            identity = None if one_node is None else told_identity(t, one_node)
            if identity is not None:
                return exp.Is(this=identity, expression=exp.Null())  # null where its node is
            # A path is no column: null where the value RETURN p answers is.
            return exp.Is(this=t._build_path_object(name), expression=exp.Null())
        if name in t._rel_var_types:
            matched = t._rel_var_matched.get(name)
            if matched is not None and never_matches(matched):
                return exp.true()
            if matched is not None:
                # Between two held nodes (#303): absent where its condition does not hold.
                return exp.Case(
                    ifs=[exp.If(this=matched.copy(), true=exp.false())], default=exp.true()
                )
            endpoints = t._rel_var_endpoints.get(name)
            if name in t._optional_rel_vars and endpoints is not None:
                # As RETURN r reads it (select_builder): absent where its far end joined no row.
                _, _, tgt_alias, tgt_nm, _ = endpoints
                return exp.Is(
                    this=node_keys.told(tgt_alias, tgt_nm, tgt_nm.id_column), expression=exp.Null()
                )
            if name not in t._optional_rel_vars:
                return exp.false()
            return None
        alias, nm = t._var_table.get(name, (name, None))
        if nm is not None:
            return exp.Is(this=node_keys.told(alias, nm, nm.id_column), expression=exp.Null())
        return None

    def resolve_map_projection(self, node: MapProjection) -> exp.Expression:
        # n{.a, x: e, .*} → MAP(ARRAY['a','x',...], ARRAY[n."a", (e), ...]) — dotted selectors use the
        # raw property name; literal entries lower their value expression (matching the text path).
        from provisa.gql.expr_visitor import ExprLowering

        info = self._t._var_table.get(node.var)
        nm = info[1] if info else None
        keys: list[exp.Expression] = []
        vals: list[exp.Expression] = []
        # Each selector read as var.prop is: the property's column, under the variable's alias;
        # each value encoded to JSON, as a map literal's are, so a map of several types is one.
        for prop in node.properties:
            keys.append(exp.Literal.string(prop))
            if self._is_map(node.var) or self._holds_json_map(node.var):
                read = self.resolve_variable(node.var)  # a map's keys, read of its column
            else:
                read = exp.column(node.var)
            read.meta[WRITTEN] = True
            vals.append(_anon("to_json", self.resolve_property(read, prop)))
        if node.all_props and nm is not None:
            for prop in sorted(nm.properties.keys()):
                keys.append(exp.Literal.string(prop))
                vals.append(_anon("to_json", self.resolve_property(exp.column(node.var), prop)))
        for key, value in node.literal_entries:
            keys.append(exp.Literal.string(key))
            vals.append(_anon("to_json", ExprLowering(self).lower(value)))
        return _anon(
            "MAP",
            exp.Array(value_constructor=False, expressions=keys),
            exp.Array(value_constructor=False, expressions=vals),
        )

    def resolve_pattern_comprehension(self, node: PatternComprehension) -> exp.Expression:
        # [ (src)-[:REL]->(tgt) WHERE p | proj ] → a correlated ARRAY subquery over the target table,
        # joined back to src — the same "embedded query addressed out as a subquery" shape.
        from provisa.gql.expr_visitor import ExprLowering

        from provisa.gql.ir import PathPattern

        if len(node.pattern.rels) == 1 and len(node.pattern.rels[0].types) > 1:
            # ``[:T|U]``: the relationships of each type, the one list after the other.
            arms = [
                dataclasses.replace(
                    node,
                    pattern=PathPattern(
                        nodes=copy.deepcopy(node.pattern.nodes),
                        rels=[dataclasses.replace(node.pattern.rels[0], types=[ty])],
                    ),
                    projection=copy.deepcopy(node.projection),
                )
                for ty in node.pattern.rels[0].types
            ]
            lowered = [self.resolve_pattern_comprehension(arm) for arm in arms]
            return exp.ArrayConcat(null_propagation=False, this=lowered[0], expressions=lowered[1:])
        hop = _comprehension_hop(node.pattern)
        if hop is None:
            return self._comprehension_as_collect(node)
        src_var, rel_type, tgt_var, tgt_label = hop
        t = self._t
        rel = self._comprehension_one_relationship(src_var, rel_type, tgt_label)
        if rel is None:
            return self._comprehension_as_collect(node)
        tgt_nm = t._lm.nodes[rel.target_label]
        named = t._resolve_node_type([tgt_label])[0] if tgt_label else None
        # REQ-2376: a hop of no type is a wildcard; its end reaches only the filter's selection.
        reads = t._lm.end_reads if rel_type else t._lm.free_end_reads
        if not reads(rel.target_label, named):
            # REQ-2135: an end no label names is no parameterized table; the embedded statement
            # reads what such an end may be.
            return self._comprehension_as_collect(node)

        src_alias, src_nm = t._var_table.get(src_var, (src_var, None))
        # Lower the projection (and predicate) with the target var -- and the path var, of the
        # source, the one edge and the target -- temporarily in scope.
        saved = t._var_table.get(tgt_var)
        # A target the statement already binds is that node: the comprehension reads its table
        # under a name of its own, tied to the bound node by its graph identity.
        bound_id = told_identity(t, tgt_var) if saved is not None else None
        if saved is not None and bound_id is None:
            raise NotImplementedError(
                f"a pattern comprehension's target is bound to no node: {tgt_var}"
            )
        tgt_alias = tgt_var if saved is None else f"__comp_{tgt_var}"
        t._var_table[tgt_var] = (tgt_alias, tgt_nm)
        path = node.path_var
        held_ends = t._path_vars.get(path) if path is not None else None
        held_steps = t._path_steps.get(path) if path is not None else None
        if path is not None:
            if src_nm is None:
                raise NotImplementedError(
                    f"a path in a pattern comprehension starts at a node of one label: {src_var}"
                )
            via = None if rel.via is None else (via_alias_for(rel, tgt_alias), rel.via)
            edge = (rel.rel_type, src_alias, src_nm, tgt_alias, tgt_nm, False, via)
            t._path_vars[path] = (src_alias, tgt_alias, False)
            t._path_steps[path] = ([(src_alias, src_nm), (tgt_alias, tgt_nm)], [edge])
        try:
            # A bare path, node or relationship is its object, as RETURN answers it.
            bare = node.projection.name if isinstance(node.projection, Variable) else None
            element = self.resolve_graph_element(bare) if bare else None
            proj = (
                ExprLowering(self).lower(node.projection)
                if element is None
                # As its JSON: the answer decodes each (GraphVarKind.JSON_LIST).
                else _anon("to_json", element)
            )
            pred = None
            if node.predicate is not None:
                condition = with_parameters(node.predicate, t.shared_parameter)
                pred = ExprLowering(self).lower(condition)
            if bound_id is not None:
                same = exp.EQ(
                    this=node_keys.as_told(node_identity(tgt_alias, tgt_nm), (tgt_alias, tgt_nm)),
                    expression=bound_id,
                )
                pred = same if pred is None else exp.And(this=same, expression=pred)
        finally:
            if saved is None:
                t._var_table.pop(tgt_var, None)
            else:
                t._var_table[tgt_var] = saved
            if path is not None:
                t._path_vars.pop(path, None)
                t._path_steps.pop(path, None)
                if held_ends is not None:
                    t._path_vars[path] = held_ends
                if held_steps is not None:
                    t._path_steps[path] = held_steps

        tgt_table = exp.table_(
            tgt_nm.sql_table_name, db=tgt_nm.schema_name, catalog=tgt_nm.catalog_name, quoted=True
        )
        if rel.via is not None:
            # REQ-1586: the comprehension correlates on the junction row, not on the target row —
            # the junction scan is the FROM, its correlation to the outer source (with the
            # discriminator) is the WHERE, and the target joins onto it.
            via_join, tgt_join = _make_junction_joins(
                rel, False, tgt_nm, tgt_alias, src_alias, "INNER", via_alias_for(rel, tgt_alias)
            )
            where: exp.Expression = (
                via_join["on"] if pred is None else exp.And(this=via_join["on"], expression=pred)
            )
            select = (
                exp.select(proj)
                .from_(via_join["table"])
                .join(tgt_join["table"], on=tgt_join["on"], join_type=tgt_join["join_type"])
                .where(where)
            )
            return _anon("ARRAY", select)
        if rel.source_constant is not None:
            src_ref: exp.Expression = cast("exp.Expression", exp.convert(rel.source_constant))
        else:
            src_ref = _col(rel.source_read, src_alias)
        join_cond = composite_key_on(rel, src_alias, tgt_alias)
        if join_cond is None:
            join_cond = exp.EQ(this=src_ref, expression=_col(rel.target_read, tgt_alias))
        where = join_cond if pred is None else exp.And(this=join_cond, expression=pred)
        select = exp.select(proj).from_(exp.alias_(tgt_table, tgt_alias)).where(where)
        return _anon("ARRAY", select)

    def _comprehension_one_relationship(
        self, src_var: str, rel_type: str | None, tgt_label: str | None
    ) -> RelationshipMapping | None:
        """The one relationship a comprehension's hop reads from its source's table; None where
        the hop is not one relationship's, and the comprehension is read as its embedded
        statement: from a node of no one table, in a graph session (its one relationships
        relation, REQ-2176), or where several relationships, or none, leave the source's table by
        that type for that label -- two of one type between the same two tables are two edges, as
        MATCH reads them, and a type that is not registered is refused there (REQ-603)."""
        from provisa.gql.label_map import is_session_node

        t = self._t
        src_nm = (t._var_table.get(src_var) or (None, None))[1]
        if src_nm is None or (t._lm.session_walk is not None and is_session_node(src_nm)):
            return None
        if rel_type is None:
            held = list(t._lm.relationships.values())
        else:
            held = t._lm.aliases.get(rel_type) or [
                m for m in (t._lm.relationships.get(rel_type),) if m is not None
            ]
        named = t._resolve_node_type([tgt_label])[0] if tgt_label else None
        reached = [
            m
            for m in held
            if m.source_label == src_nm.type_name and (tgt_label is None or m.target_label == named)
        ]
        return reached[0] if len(reached) == 1 else None

    def _comprehension_as_collect(self, node: PatternComprehension) -> exp.Expression:
        """A comprehension the one-hop read does not take (an unnamed end, a named relationship,
        several types, a path variable) is ``COLLECT { MATCH pattern WHERE p RETURN proj }``: the
        embedded statement the pattern is, correlated to the outer row."""
        from provisa.gql.ir import (
            CypherAST,
            MatchClause,
            MatchStep,
            ReturnClause,
            ReturnItem,
            WhereClause,
        )

        match = MatchClause(pattern=node.pattern, variable=node.path_var)
        where = WhereClause(node.predicate) if node.predicate is not None else None
        body = CypherAST(
            pipeline=[MatchStep(matches=[match], where=where)],
            return_clause=ReturnClause(items=[ReturnItem(expression=node.projection, name="")]),
            order_by=[],
            skip=None,
            limit=None,
        )
        inner, kinds, reader = self._translate_embedded_kinds(body, "COLLECT")
        _cut_refused(inner)
        rows = inner if isinstance(inner, exp.Select) and not inner.args.get("with_") else None
        if rows is not None and len(rows.expressions) == 1:
            (row,) = rows.expressions
            name = row.alias_or_name
            if name and name.lower() in kinds and isinstance(row, exp.Alias):
                # A path, node or relationship each row is: its JSON, which the answer decodes
                # (GraphVarKind.JSON_LIST), as a one-hop comprehension's is.
                row.set("this", _anon("to_json", reader._node_or_value(row.this)))
        return _anon("ARRAY", inner)

    # -- recursion helper -------------------------------------------------- #

    def _translate_embedded(self, body: CypherAST, kind: str) -> exp.Expression:
        return self._translate_embedded_kinds(body, kind)[0]

    def _translate_embedded_kinds(
        self, body: CypherAST, kind: str
    ) -> "tuple[exp.Expression, dict, _Translator]":
        """Translate an embedded statement against the correlated outer scope: a fresh
        ``_Translator`` over its own copy, seeded with the outer ``_var_table``, parameters merged
        back; returns the inner SELECT as an AST, its graph columns' kinds, and that reader."""
        outer = self._t
        # An outer node drawn from several tables (no label, a domain, a read of every
        # relationship, such a node a WITH carries) is no one table's row the inner statement can
        # go on from: the inner statement matches it under a name of its own, tied to the outer
        # row by its identity.
        drawn = {
            v: f"__outer_{v}"
            for v, (_, nm) in outer._var_table.items()
            if nm is None
            and (
                v not in outer._cte_sources
                or v in outer._union_columns
                or v in outer._all_rels_node_vars
            )
            and graph_identity(outer, v) is not None
        }
        inner_tr, inner_select, inner_params, inner_kinds = self._embedded(body, drawn)
        # An outer node of one table the inner statement reads as an end of a read of every
        # relationship (its pattern's other end has no label, as in [(n)--() | 1]) is matched
        # there as a node drawn from several tables is: under a name of its own, tied to the
        # outer row by its identity -- never every node of the read, nor its own name, which
        # the read's column of that name would hide.
        # So too an outer node an end of the inner statement's variable-length walk: the walk reads
        # its ends' table rows itself (its start from the walk's seed, its end joined to where the
        # walk reached), so under the outer name it would read every row of the table again, not
        # the outer row's node.
        walked = _walk_ends(body)
        reread = {
            v: f"__outer_{v}"
            for v, (_, nm) in outer._var_table.items()
            if nm is not None
            and v not in drawn
            and (v in inner_tr._all_rels_node_vars or v in walked)
        }
        if reread:
            drawn |= reread
            # A walk's end matched under its new name is still the outer node's table: written
            # bare, it keeps that table's label (REQ-347), so the walk reads that table's rows.
            body = copy.deepcopy(body)
            _label_bare_nodes(
                body,
                {
                    v: key
                    for v in walked & set(reread)
                    if (nm := outer._var_table[v][1]) is not None
                    and (key := node_keys.label_of(outer._lm.nodes, nm)) is not None
                },
            )
            inner_tr, inner_select, inner_params, inner_kinds = self._embedded(body, drawn)
        keyed = {w: self._same_key(inner_tr, v, w) for v, w in drawn.items()}
        same = [
            exp.EQ(this=inner_id, expression=e.copy())
            for w, e in inner_tr._outer_identities.items()
            if not keyed.get(w) and (inner_id := told_identity(inner_tr, w)) is not None
        ]
        same += [on for ties in keyed.values() for on in ties]
        if same:
            for arm in _union_leaves(inner_select):
                arm.where(exp.and_(*same), copy=False)

        for p in inner_params:
            if p not in self._t._param_seen:
                self._t._param_order.append(p)
                self._t._param_seen.add(p)
        return inner_select, inner_kinds, inner_tr

    def _same_key(self, inner: Any, outer_var: str, inner_var: str) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """That the node the inner statement reads as ``inner_var`` is the outer row's
        ``outer_var``, by the key of the one table both are read from: the same row, as the
        relationship guard knows it (REQ-603), where an identity is a value computed from it.
        None where either is no one table's row."""
        from provisa.gql.translator_union import key_names

        alias, nm = self._t._var_table[outer_var]
        inner_alias, inner_nm = inner._var_table.get(inner_var, (None, None))
        if (
            nm is None
            or inner_nm is None
            or nm.type_name != inner_nm.type_name
            or nm.table_name != inner_nm.table_name
            or outer_var in self._t._cte_sources
        ):
            return []
        return [
            node_keys.as_told(
                exp.EQ(
                    this=exp.column(name, table=inner_alias, quoted=True),
                    expression=exp.column(name, table=alias, quoted=True),
                ),
                (inner_alias, inner_nm),
                (alias, nm),
            )
            for name in key_names(nm)
        ]

    def _embedded(self, body: CypherAST, drawn: dict[str, str]) -> tuple[Any, Any, list[str], dict]:
        """The embedded statement ``body`` translated over the outer scope, each variable of
        ``drawn`` matched under its new name: (its translator, its SELECT, its parameters, its
        graph columns' kinds)."""
        from provisa.gql.translator import _Translator

        outer = self._t
        inner_ast = copy.deepcopy(body)
        _rename_variables(inner_ast, drawn)
        inner_tr = _Translator(inner_ast, outer._lm, outer._params)
        inner_tr._all_rels_name = outer._embedded_rels_name()
        # The outer nodes it matches under names of its own are bound where it reads them.
        inner_tr._drawn_vars = set(drawn.values()) | outer._drawn_vars
        # Each such name's outer identity, and those the outer statement was handed and binds
        # no node of: a statement nested deeper binds them, tied there to the outer row.
        tied: dict[str, exp.Expression] = {  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            w: e for w, e in outer._outer_identities.items() if graph_identity(outer, w) is None
        }
        for v, w in drawn.items():
            identity = self.resolve_node_graph_identity(v)
            assert identity is not None  # drawn holds only the nodes that have one
            tied[w] = identity
        inner_tr._outer_identities = tied
        inner_tr._var_table.update({v: b for v, b in outer._var_table.items() if v not in drawn})
        # A node a WITH carries is held in that WITH's rows, under its name there.
        inner_tr._cte_sources = set(outer._cte_sources)
        # The outer statement's nodes are its row, which the inner statement goes on from (#160),
        # a WITH's carried nodes included.
        inner_tr._lateral_bound = {
            v for v, (_, nm) in outer._var_table.items() if nm is not None and v not in drawn
        }
        inner_select, inner_params, inner_kinds = inner_tr.translate()
        return inner_tr, inner_select, inner_params, inner_kinds
