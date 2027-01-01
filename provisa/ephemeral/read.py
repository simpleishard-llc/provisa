# Copyright (c) 2026 Kenneth Stott
# Canary: 1b3a6e53-5c8c-4299-b83f-107a6fe06f19
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The read overlay (REQ-2176): a label with session matches, and a relationship type with
session relationships, read the session's part beside the governed compiler's own answer.

Two steps around the governed compiler, which is not changed:

1. :func:`overlay` -- before it compiles: each such label maps to a session relation named
   ``"__session__"."s"."node__<key>"`` (each such type to ``"rel__<type>"``); every other label
   keeps its model mapping, the very object it had.
2. :func:`expand` -- after it compiles, before the governed pipeline: each session relation is
   replaced by its rows. A label's are its model table's rows -- the registered table itself,
   so the pipeline governs them as any read -- beside the session's: ephemeral nodes carrying
   the label (their anchor tables, by node_labels) and model nodes the session tags with it
   (their model table joined to node_labels, governed likewise). Columns are unioned by name: a
   column a part lacks reads NULL, and two parts' types widen to one.

A node matched by no label, or by a domain, is drawn from a union of every type's relation (the
compiler's own); :func:`expand` reads such a union once per node, by ``__graph_id``, the first
arm to hold a node giving its row -- a model type's arms come before the session's labels'. The
session's unlabeled nodes are the relation of the label ``""``, which no statement can write, so
only a match of any node reads it.

A node of such a relation has ``__node_id`` (a model node's key under its own label, so its
identity in an answer is what it is without the session; its graph identity under a tag; an
ephemeral node's id) and ``__graph_id`` (``Label|key`` or the
ephemeral id), which the session's relationships join on.
"""

# Requirements: REQ-2176

from __future__ import annotations

import copy
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from types import MappingProxyType
from typing import Any

import sqlglot.expressions as exp

from provisa.compiler.sql_types import key_list
from provisa.compiler.temp_tables import TempSession
from provisa.ephemeral import store
from provisa.gql.label_map import (
    GRAPH_ID,
    NODE_ID,
    IDENTITY_COLUMN,
    LABELS_COLUMN,
    OWN_KEY,
    PART_KEY,
    SESSION_CATALOG,
    SESSION_LABELS_RELATION,
    NodesApart,
)

SESSION_SCHEMA = "s"
#: The session relation of every session relationship, which a path function walks (REQ-348).
WALK_RELATION = "rels"


def _node_relation(key: str) -> str:
    return f"node__{key}"


def _rel_relation(rel_type: str) -> str:
    return f"rel__{rel_type}"


def involved(session: TempSession | None) -> bool:
    """Whether the session holds ephemeral objects: only then is a statement read through the
    overlay."""
    return session is not None and not store.graph(session).empty


def overlaid(label_map: Any) -> tuple[frozenset[str], frozenset[str]]:
    """The node labels and relationship types ``label_map`` (an :func:`overlay`) reads from the
    session: what an answer names by them is the session's, never registered in the model's node
    and relationship ids. Every other label is read as it is without the session, and its nodes
    are registered as they are then (REQ-394)."""
    labels = frozenset(
        nm.label for nm in label_map.nodes.values() if nm.catalog_name == SESSION_CATALOG
    )
    types = frozenset(
        rm.rel_type
        for rm in label_map.relationships.values()
        if getattr(rm.via, "catalog_name", None) == SESSION_CATALOG
    )
    return labels, types


def _model_columns(nm: Any) -> list[tuple[str, str, str]]:
    """A model node's (property, the column its relation names it by, type)."""
    types = dict(nm.property_types)
    return [(prop, alias, str(types.get(prop, "text"))) for prop, alias in nm.properties.items()]


def walkable(model: Any) -> Any:
    """``model`` in a graph session holding no ephemeral object: its own maps, and the session's
    relationships for a path function with an unlabelled end to walk (REQ-348), none yet. A read
    that walks none compiles to the very SQL it compiles over ``model``."""
    from provisa.gql.label_map import SessionWalk

    out = copy.copy(model)
    out.session_walk = SessionWalk(SESSION_CATALOG, SESSION_SCHEMA, WALK_RELATION)
    return out


def overlay(model: Any, session: TempSession) -> Any:
    """``model`` (the role's label map) with each label of session matches, and each type of
    session relationships, mapped to its session relation. ``model`` itself when the session
    holds nothing."""
    from provisa.gql.label_map import (
        JunctionMapping,
        NodeMapping,
        RelationshipMapping,
        Selectivity,
        SessionWalk,
    )

    graph = store.graph(session)
    if graph.empty:
        return model
    nodes = dict(model.nodes)
    nodes_by_table = {k: list(v) for k, v in model.nodes_by_table.items()}
    # The labels the session holds matches of besides its properties of model nodes.
    otherwise = graph.labels | {end for _, *ends in graph.rel_pairs for end in ends}
    for key, resolved in sorted(graph.resolved.items()):
        held = model.nodes.get(key)
        if held is None and key in graph.model_props and key not in otherwise:
            continue  # a model type this role does not read: the session's properties of it neither
        properties = {prop: alias for prop, alias, _ in _model_columns(held)} if held else {}
        types = {alias: kind for _, alias, kind in _model_columns(held)} if held else {}
        # A tag's label reads its model nodes' columns beside its ephemeral nodes'.
        tagged = [
            (alias, kind)
            for type_name in resolved.tagged
            if type_name != key
            for _, alias, kind in _model_columns(model.nodes[type_name])
        ]
        for name, kind in [*tagged, *resolved.columns]:
            properties.setdefault(name, name)
            types[name] = store.widened_kind(types[name], kind) if name in types else kind
        nodes[key] = NodeMapping(
            label=held.label if held else key,
            type_name=key,
            domain_label=held.domain_label if held else None,
            domain_id=held.domain_id if held else None,
            table_label=held.table_label if held else key,
            table_id=held.table_id if held else -1,
            source_id=held.source_id if held else "",
            id_column=NODE_ID,
            pk_columns=[NODE_ID],
            catalog_name=SESSION_CATALOG,
            schema_name=SESSION_SCHEMA,
            table_name=_node_relation(key),
            properties=properties,
            physical_properties={prop: alias for prop, alias in properties.items()},
            property_types=tuple((prop, types[alias]) for prop, alias in properties.items()),
            property_zones=store.column_zones(
                graph, [*resolved.anchors, *store.model_props_tables(graph, key)]
            ),
        )
        if held is None:
            nodes_by_table.setdefault(key, [key])
    relationships = dict(model.relationships)
    aliases = {k: list(v) for k, v in model.aliases.items()}
    # While a read after a write runs (then.py), a relationship's id is read as a property too,
    # which the read finds the write's relationships again by.
    from provisa.ephemeral import then

    rel_id = {then.REL_ID: store.REL_ID} if then.rel_ids_read(session) else {}
    for rel_type, source, target in sorted(graph.rel_pairs):
        # Each end is a label the overlay maps: an ephemeral end's (its unlabeled nodes' "" among
        # them, store.view_keys), a model end's type name.
        assert source in nodes and target in nodes, (rel_type, source, target)
        held_rel = session.tables.get(store.rel_table(rel_type))
        columns = held_rel.columns if held_rel else []
        mapping = RelationshipMapping(
            rel_type=rel_type,
            source_label=source,
            target_label=target,
            join_source_column=GRAPH_ID,
            join_target_column=GRAPH_ID,
            field_name=f"{SESSION_CATALOG}:{rel_type}:{source}:{target}",
            directed=True,
            via=JunctionMapping(
                catalog_name=SESSION_CATALOG,
                schema_name=SESSION_SCHEMA,
                table_name=_rel_relation(rel_type),
                type_name=_rel_relation(rel_type),
                source_columns=("from_id",),
                target_columns=("to_id",),
                # Each end's __graph_id (``Label|key``) and the rel row's from_id/to_id: text.
                source_types=(("text", "text"),),
                target_types=(("text", "text"),),
                identity_column=store.REL_ID,
                attributes={
                    **{name: name for name, _ in columns if name != store.REL_ID},
                    **rel_id,
                },
                attribute_types=tuple(
                    (name, _spelled(kind)) for name, kind in columns if name != store.REL_ID
                )
                + tuple((name, "text") for name in rel_id),
            ),
        )
        relationships[mapping.field_name] = mapping
        aliases.setdefault(rel_type, []).append(mapping)
    # A copy of the model's map with its node, table and relationship maps replaced; everything
    # else it holds is the model's own.
    if then.rel_ids_read(session) and "" in nodes:
        # While a read after a write runs, the session's nodes with no label are read by a name
        # of their own (then.UNLABELED), which no model label ever unions with.
        nodes[then.UNLABELED] = nodes[""]
    out = copy.copy(model)
    out.nodes = nodes
    out.nodes_by_table = nodes_by_table
    out.relationships = relationships
    out.aliases = aliases
    # REQ-348: every session relationship in one relation, which a path function with an
    # unlabelled end walks.
    out.session_walk = SessionWalk(SESSION_CATALOG, SESSION_SCHEMA, WALK_RELATION)
    out.shared_labels = _shared_labels(graph)
    out.read_as, out.parts = _parts(graph, model, nodes)
    # The session's counts, which a read starts a path from its more selective end by: a label
    # the model also has counts model rows the session cannot, so only the session's own count.
    out.selectivity = Selectivity(
        {k: n for k, n in graph.label_counts.items() if k and k not in model.nodes}
    )
    return out


def _shared_labels(graph: store.Graph) -> dict[str, frozenset[str]]:
    """Each label the session resolves -> the other labels a node of it may have too: a type it
    is a tag on, one tagged on a type it is on, one whose created nodes are in its anchors."""
    held = {
        key: ({key, *resolved.tagged}, set(resolved.anchors))
        for key, resolved in graph.resolved.items()
    }
    shared: dict[str, set[str]] = {key: types - {key} for key, (types, _) in held.items()}
    for key, (types, anchors) in held.items():
        for other, (other_types, other_anchors) in held.items():
            if other != key and (types & other_types or anchors & other_anchors):
                shared[key].add(other)
    return {key: frozenset(others) for key, others in shared.items()}


def _parts(
    graph: store.Graph, model: Any, nodes: dict[str, Any]
) -> tuple[dict[str, tuple[Any, ...]], dict[str, tuple[NodesApart, Any]]]:
    """The parts (label_map.read_as) of each label the session gave to nodes whose relationships
    are another type's or label's, and what each is of: the model nodes a tag gives it to, and
    its own, each as their type's; the created nodes whose relationships were written under a label
    it was given beside (``rel_pairs``); and the other created ones, as its own."""
    ends: dict[str, set[tuple[str, int, str]]] = {}
    for rel_type, source, target in graph.rel_pairs:
        ends.setdefault(source, set()).add((rel_type, 0, target))
        ends.setdefault(target, set()).add((rel_type, 1, source))
    read_as: dict[str, tuple[Any, ...]] = {}
    parts: dict[str, tuple[NodesApart, Any]] = {}

    for key, resolved in graph.resolved.items():
        if key not in nodes:
            continue  # a model type this role does not read (overlay)
        types = [t for t in resolved.tagged if t != key]
        anchors = set(resolved.anchors)
        others = sorted(
            other
            for other in ends
            if other not in ("", key)
            and other in nodes
            and anchors & graph.label_anchors.get(other, set())
            and not ends[other] <= ends.get(key, set())
        )
        if not types and not others:
            continue  # its nodes have the relationships it names
        specs = [
            NodesApart(t, None if t == key else key, model=True)
            for t in ([key] if key in model.nodes else []) + types
        ]
        specs += [
            NodesApart(other, key, created=True, without=tuple(others[:i]))
            for i, other in enumerate(others)
        ]
        if anchors:
            specs.append(NodesApart(key, None, created=True, without=tuple(others)))
        held = []
        for i, spec in enumerate(specs):
            nm = nodes[spec.read_as]
            if spec.model:
                nm = _as_session_node(nm, model.nodes[spec.read_as])
            # naming-ok: an internal relation's name, which no client reads
            nm = replace(nm, table_name=f"nodes_of__{key}__{i}__{spec.read_as}")
            parts[nm.table_name] = (spec, nm)
            held.append(nm)
        read_as[key] = tuple(held)
    return read_as, parts


def _part_keys(model_nm: Any) -> list[str]:
    """The columns of a model type's key, as its table holds them (translator_union.key_names)."""
    return list(model_nm.key_columns) if len(model_nm.key_columns) > 1 else [model_nm.id_column]


def _as_session_node(nm: Any, model_nm: Any) -> Any:
    """``nm`` (a model type's mapping, or the session's of it) as a relation of the session's:
    each column by its published name, its key the table's own columns (PART_KEY) -- for a type
    the session reads, the key its own relation has."""
    if nm.catalog_name == SESSION_CATALOG:
        return nm
    columns = _model_columns(model_nm)
    keys = [f"{PART_KEY}{i}" for i in range(len(_part_keys(model_nm)))]
    return replace(
        nm,
        id_column=keys[0],
        pk_columns=keys,
        key_columns=tuple(keys) if len(keys) > 1 else (),
        catalog_name=SESSION_CATALOG,
        schema_name=SESSION_SCHEMA,
        physical_table_name="",
        physical_properties={prop: alias for prop, alias, _ in columns},
        property_types=tuple((prop, kind) for prop, _, kind in columns),
    )


# --------------------------------------------------------------------------- 2. the rows


def _col(name: str, table: str | None = None) -> exp.Column:
    return exp.Column(
        this=exp.Identifier(this=name, quoted=True),
        table=exp.Identifier(this=table, quoted=True) if table else None,
    )


def _spelled(kind: str) -> str:
    """A session type of types.py (or a registered type) as SQL spells it."""
    spelled = {"zoned_time": "TIMETZ", "json": "JSON"}.get(kind, kind)
    return f"{_spelled(spelled[5:-1])}[]" if spelled.startswith("list<") else spelled


def _typed(value: exp.Expression, kind: str) -> exp.Expression:
    """``value`` as a column of ``kind`` (a registered type, or a session type of types.py)."""
    return exp.Cast(this=value, to=exp.DataType.build(_spelled(kind), dialect="postgres"))


def _held_table(name: str) -> exp.Table:
    """The session table ``name``, quoted: named exactly as the session holds it, so neither
    PostgreSQL's folding of an unquoted name (the engine's, and governance's reading of the
    statement as the engine runs it, REQ-039) reads ``cypher__anchor__Person`` as another table.
    (``exp.to_table(name, quoted=True)`` quotes nothing: it sets an argument of the table.)"""
    return exp.Table(this=exp.to_identifier(name, quoted=True))


def _session_table(
    name: str, alias: str, session: TempSession, fixed: list[tuple[str, str]]
) -> exp.Expr:
    """The session table ``name`` as ``alias``. A table not created yet is empty by definition
    (REQ-2176: tables are created as statements write): it reads as no rows of its known columns,
    ``fixed`` (name, session type), not as an engine error."""
    if name in session.tables:
        return exp.alias_(_held_table(name), alias)
    empty = exp.select(
        *(exp.alias_(_typed(exp.null(), kind), column, quoted=True) for column, kind in fixed)
    ).where(exp.false())
    return exp.alias_(exp.Subquery(this=empty), alias, table=True)


def _labels_of(graph_id: exp.Expression, session: TempSession) -> exp.Expression:
    """Every label the session holds for the node ``graph_id`` names (node_labels), as a list:
    empty for none."""
    held = (
        exp.select(exp.ArrayAgg(this=_col("label", "_ll")))
        .from_(
            _session_table(
                store.NODE_LABELS, "_ll", session, store.fixed_columns(store.NODE_LABELS)
            )
        )
        .where(exp.EQ(this=_col(store.NODE_ID, "_ll"), expression=graph_id))
    )
    empty = exp.Cast(this=exp.Array(expressions=[]), to=exp.DataType.build("TEXT[]"))
    return exp.Coalesce(this=exp.Subquery(this=held), expressions=[empty])


def _read_columns(side: exp.Expr | None) -> set[str]:
    """The columns a relationship's computed join side reads of its table."""
    return set() if side is None else {c.name for c in side.find_all(exp.Column)}


def _join_columns(key: str, model: Any, sql: exp.Expression, alias: str) -> list[str]:
    """The model columns ``sql`` joins the label ``key``'s relation (read as ``alias``) on: a
    relationship of the model names its key columns as the table does, which the model's relation
    keeps beside its published names (translator_helpers._node_table_expr)."""
    if key not in model.nodes:
        return []
    keys: set[str] = set()
    for rm in model.relationships.values():
        if rm.source_label == key:
            keys.update(key_list(rm.source_read))
            keys.update(_read_columns(rm.source_expr))
        if rm.target_label == key:
            keys.update(key_list(rm.target_read))
            keys.update(_read_columns(rm.target_expr))
    keys -= {NODE_ID, GRAPH_ID}
    if not keys:
        return []
    return sorted({c.name for c in sql.find_all(exp.Column) if c.table == alias} & keys)


def _hidden_key(
    key: str, model: Any, joined_on: Sequence[str]
) -> tuple[Any, tuple[tuple[str, str], ...]] | None:
    """The model node the foreign key ``joined_on`` (the unpublished columns the label ``key`` is
    joined on) names one row of, and each key column with the column of that node's it equals;
    None where the role is served one of them, or no one registered key is all of them."""
    from provisa.cypher.key_relationships import by_key

    if not joined_on or not set(joined_on).isdisjoint(
        model.nodes[key].physical_properties.values()
    ):
        return None
    found = set()
    for rm in model.relationships.values():
        if not by_key(rm):
            continue
        source = rm.source_label, tuple(key_list(rm.source_read))
        target = rm.target_label, tuple(key_list(rm.target_read))
        for (mine, held), (other, named) in ((source, target), (target, source)):
            if mine == key and set(held) == set(joined_on) and other in model.nodes:
                if set(named) == set(model.nodes[other].pk_columns):
                    found.add((other, tuple(sorted(zip(held, named, strict=True)))))
    if len(found) != 1:
        return None
    [(other, pairs)] = found
    return model.nodes[other], pairs


def _node_rows(
    key: str,
    nm: Any,
    model: Any,
    session: TempSession,
    labels: bool = False,
    joined_on: Sequence[str] = (),
    part: NodesApart | None = None,
) -> exp.Expression:
    """The rows of the label ``key``'s session relation (``nm``, its overlay mapping); with
    ``labels``, each node's every label too (LABELS_COLUMN), which labels() reads; and the model
    columns ``joined_on`` (:func:`_join_columns`), null for a node not of the label's own table.
    ``part``: those of its nodes alone (label_map.NodesApart), but for the labels a created
    node has or has not, which :func:`_part_rows` keeps."""
    from provisa.gql.select_builder import node_identity, node_key_text

    graph = store.graph(session)
    held = model.nodes.get(key)
    columns = [(alias, dict(nm.property_types)[prop]) for prop, alias in nm.properties.items()]
    parts: list[exp.Select] = []
    unpublished = [c for c in joined_on if c not in {alias for alias, _ in columns}]

    def created_identity(node_id: exp.Expression) -> exp.Expression:
        # A node the session created: the first of its labels in name order, and its id.
        first = (
            exp.select(exp.Min(this=_col("label", "_lf")))
            .from_(
                _session_table(
                    store.NODE_LABELS, "_lf", session, store.fixed_columns(store.NODE_LABELS)
                )
            )
            .where(exp.EQ(this=_col(store.NODE_ID, "_lf"), expression=node_id.copy()))
        )
        named = exp.Coalesce(this=exp.Subquery(this=first), expressions=[exp.Literal.string("")])
        return exp.DPipe(
            this=exp.DPipe(this=named, expression=exp.Literal.string("|")),
            expression=node_id.copy(),
        )

    def select(
        values: Mapping[str, exp.Expression],
        node_id: exp.Expression,
        graph_id: exp.Expression,
        identity: exp.Expression,
        node_labels: exp.Expression | None = None,
        plain: Collection[str] = (),
        keys: Mapping[str, exp.Expression] = MappingProxyType({}),
    ) -> exp.Select:
        # ``plain``: the columns read as they are held, which a relationship joins on: governance
        # relates tables by their columns, not by a value made of one (REQ-603). ``keys``: the
        # node's key beside it, as its table holds it (PART_KEY).
        # ``identity``: the node's identity in an answer, the same under whichever label reads
        # it (IDENTITY_COLUMN): a model node's graph identity, a created node's created_identity.
        listed = (
            [
                exp.alias_(
                    node_labels if node_labels is not None else _labels_of(graph_id, session),
                    LABELS_COLUMN,
                    quoted=True,
                )
            ]
            if labels
            else []
        )
        return exp.select(
            exp.alias_(node_id, NODE_ID, quoted=True),
            exp.alias_(graph_id, GRAPH_ID, quoted=True),
            exp.alias_(identity, IDENTITY_COLUMN, quoted=True),
            *(
                exp.alias_(
                    values[alias]
                    if alias in plain
                    else _typed(values.get(alias, exp.null()), kind),
                    alias,
                    quoted=True,
                )
                for alias, kind in columns
            ),
            *(exp.alias_(values.get(c, exp.null()), c, quoted=True) for c in unpublished),
            *(exp.alias_(value, name, quoted=True) for name, value in keys.items()),
            *listed,
        )

    def model_rows(model_nm: Any, alias: str, own: bool) -> exp.Select:
        # The node's relation as the compiler reads it, each column by its published name. Read
        # under its own label a model node is its key; under another (a tag) its graph identity,
        # which names its type and keeps it apart from that label's own rows.
        from provisa.gql.translator_helpers import _node_table_expr

        values = {a: _col(a, alias) for _, a, _ in _model_columns(model_nm)}
        named = None
        if own or part is not None:
            values |= {c: _col(c, alias) for c in unpublished}
            named = _hidden_key(model_nm.type_name, model, unpublished)
        if named is not None:
            # REQ-039, REQ-603: a key the role is not served is read only to join its registered
            # relationship. The row it names gives the key instead, as far as the role reads that
            # row: what the relationship itself shows the role, and no more.
            values |= {held: _col(column, "_k") for held, column in named[1]}
        identity = node_identity(alias, model_nm)
        # The properties the session holds of the type's nodes, beside the row the role reads; a
        # column the model has is always the model's.
        props = store.props_table(model_nm.type_name)
        given = model_nm.type_name in graph.model_props and props in session.tables
        if given:
            for name, _ in session.tables[props].columns:
                if name != store.NODE_ID:
                    values.setdefault(name, _col(name, "_p"))
        node_id = node_key_text(alias, model_nm) if own else identity
        # A model node's labels are its own and the tags the session gives it (node_labels, by
        # its graph identity), which a label set's every label is matched against too.
        own_labels = exp.ArrayConcat(
            this=exp.Array(expressions=[exp.Literal.string(model_nm.label)]),
            expressions=[_labels_of(identity.copy(), session)],
        )
        kinds = dict(columns)
        plain = {
            a
            for prop, a, kind in _model_columns(model_nm)
            if (own or part is not None)
            and a in joined_on
            and kinds.get(a) == kind
            and model_nm.physical_properties.get(prop, a) == a
        }
        keys: dict[str, exp.Expression] = {}
        if part is not None and nm.id_column == OWN_KEY:
            keys[OWN_KEY] = node_key_text(alias, model_nm)
        elif part is not None and nm.id_column != NODE_ID:
            keys = {f"{PART_KEY}{i}": _col(c, alias) for i, c in enumerate(_part_keys(model_nm))}
        rows = select(values, node_id, identity, identity.copy(), own_labels, plain, keys).from_(
            _node_table_expr(model_nm, alias)
        )
        if named is not None:
            rows = rows.join(
                _node_table_expr(named[0], "_k"),
                on=exp.and_(
                    *(exp.EQ(this=_col(a, alias), expression=_col(b, "_k")) for a, b in named[1])
                ),
                join_type="left",
            )
        if not given:
            return rows
        return rows.join(
            exp.alias_(_held_table(props), "_p"),
            on=exp.EQ(this=_col(store.NODE_ID, "_p"), expression=identity.copy()),
            join_type="left",
        )

    def tagged(rows: exp.Select, graph_id: exp.Expression, label: str = key) -> exp.Select:
        return rows.join(
            _session_table(
                store.NODE_LABELS, "_l", session, store.fixed_columns(store.NODE_LABELS)
            ),
            on=exp.and_(
                exp.EQ(this=_col(store.NODE_ID, "_l"), expression=graph_id),
                exp.EQ(this=_col("label", "_l"), expression=exp.Literal.string(label)),
            ),
            join_type="inner",
        )

    if held is not None and part is not None and part.model and part.label is not None:
        # The nodes of this type a tag gives another label, read under that label or their own.
        rows = model_rows(held, "_t", not part.as_label)
        parts.append(tagged(rows, node_identity("_t", held), part.label))
    elif held is not None and (part is None or part.model):
        parts.append(model_rows(held, "_m", True))
    resolved = graph.resolved.get(key)
    assert resolved is not None or part is not None, key
    for type_name in resolved.tagged if resolved and (part is None or part.tagged) else ():
        if type_name == key:
            continue  # a model label's own rows are all read already
        tagged_nm = model.nodes[type_name]
        parts.append(tagged(model_rows(tagged_nm, "_t", False), node_identity("_t", tagged_nm)))

    def unlabeled(rows: exp.Select, node_id: exp.Expression) -> exp.Select:
        held_labels = (
            exp.select(_col(store.NODE_ID, "_l"))
            .from_(
                _session_table(
                    store.NODE_LABELS, "_l", session, store.fixed_columns(store.NODE_LABELS)
                )
            )
            .where(exp.EQ(this=_col(store.NODE_ID, "_l"), expression=node_id))
        )
        return rows.where(exp.Not(this=exp.Exists(this=held_labels)))

    for anchor in resolved.anchors if resolved and (part is None or part.created) else ():
        held_columns = session.tables[anchor].columns if anchor in session.tables else []
        anchor_columns = {name for name, _ in held_columns}
        values = {a: _col(a, "_a") for a, _ in columns if a in anchor_columns}
        # An anchor not created yet holds no node: the columns the statement reads, all empty.
        source = _session_table(anchor, "_a", session, [(store.NODE_ID, "text"), *columns])
        rows = select(
            values,
            _col(store.NODE_ID, "_a"),
            _col(store.NODE_ID, "_a"),
            created_identity(_col(store.NODE_ID, "_a")),
        ).from_(source)
        node_id = _col(store.NODE_ID, "_a")
        parts.append(unlabeled(rows, node_id) if key == "" else tagged(rows, node_id))
    if not parts:
        # A label no node holds now (its nodes all deleted): no rows of the columns it reads.
        none = exp.Cast(this=exp.null(), to=exp.DataType.build("TEXT[]"))
        parts.append(
            select({}, exp.null(), exp.null(), _typed(exp.null(), "text"), none).where(exp.false())
        )
    union: exp.Expression = parts[0]
    for more in parts[1:]:
        union = exp.Union(this=union, expression=more, distinct=False)
    return union


def _part_rows(
    part: NodesApart, nm: Any, model: Any, session: TempSession, joined_on: Sequence[str]
) -> exp.Expression:
    """The rows of a part of a session's label (label_map.NodesApart), ``nm`` its mapping."""
    rows = _node_rows(part.read_as, nm, model, session, True, joined_on, part)

    def has(label: str) -> exp.Expression:
        one = exp.Array(expressions=[exp.Literal.string(label)])
        return exp.ArrayContainsAll(this=_col(LABELS_COLUMN), expression=one)

    conditions = [has(part.label)] if part.label is not None and not part.model else []
    conditions += [exp.not_(has(label)) for label in part.without]
    if not conditions:
        return rows
    assert isinstance(rows, exp.Query)
    held = exp.alias_(exp.Subquery(this=rows), "_part", quoted=True, table=True)
    # Each column by name, so governance reads which table's column it is (REQ-603).
    columns = [exp.alias_(_col(c, "_part"), c, quoted=True) for c in rows.named_selects]
    return exp.select(*columns).from_(held).where(exp.and_(*conditions))


def _walk_rows(session: TempSession) -> exp.Expression:
    """The rows of the walk's relation (REQ-348): every session relationship, its type and its
    ends, read from the relationships table alone, indexed on both ends; none before the session
    holds a relationship (REQ-2176)."""
    return exp.select(
        _col(store.REL_ID, "_r"), _col("type", "_r"), _col("from_id", "_r"), _col("to_id", "_r")
    ).from_(_session_table(store.RELS, "_r", session, store.fixed_columns(store.RELS)))


def _label_rows(session: TempSession) -> exp.Expression:
    """The rows of the session's labels relation (label_map.SESSION_LABELS_RELATION): each label
    it gives a node, by the node's graph identity; none before it gives one (REQ-2176)."""
    fixed = store.fixed_columns(store.NODE_LABELS)
    return exp.select(_col(store.NODE_ID, "_ll"), _col("label", "_ll")).from_(
        _session_table(store.NODE_LABELS, "_ll", session, fixed)
    )


def _rel_rows(rel_type: str, session: TempSession) -> exp.Expression:
    """The rows of a relationship type's session relation: each relationship's ends and its
    properties."""
    held = session.tables.get(store.rel_table(rel_type))
    props = [n for n, _ in (held.columns if held else []) if n != store.REL_ID]
    return (
        exp.select(
            _col(store.REL_ID, "_r"),
            _col("from_id", "_r"),
            _col("to_id", "_r"),
            *(_col(p, "_p") for p in props),
        )
        .from_(exp.alias_(_held_table(store.RELS), "_r"))
        .join(
            _session_table(store.rel_table(rel_type), "_p", session, [(store.REL_ID, "text")]),
            on=exp.EQ(this=_col(store.REL_ID, "_p"), expression=_col(store.REL_ID, "_r")),
            join_type="inner",
        )
        .where(exp.EQ(this=_col("type", "_r"), expression=exp.Literal.string(rel_type)))
    )


_ARM = "__arm"
_RANK = "__rank"


def _union_arms(body: exp.Expression) -> list[exp.Select] | None:
    """The arms of a node union (the compiler's union of every type's relation a node matched
    by no label or a domain is drawn from): each a select of ``__label``, ``__id``, ... from one
    relation. None for anything else."""
    arms: list[exp.Expression] = []
    while isinstance(body, exp.Union) and not body.args.get("distinct"):
        arms.insert(0, body.expression)
        body = body.this
    arms.insert(0, body)
    for arm in arms:
        if not isinstance(arm, exp.Select) or arm.named_selects[:2] != ["__label", "__id"]:
            return None
        source = arm.args.get("from_")
        if arm.args.get("joins") or source is None or not isinstance(source.this, exp.Table):
            return None
    return arms  # pyright: ignore[reportReturnType]


def _arm_table(arm: exp.Select) -> exp.Table:
    """The one relation a node union's arm (:func:`_union_arms`) reads."""
    source = arm.args["from_"]
    assert isinstance(source.this, exp.Table)
    return source.this


def _session_arm(arm: exp.Select) -> bool:
    return _arm_table(arm).catalog == SESSION_CATALOG


def _once_per_node(sub: exp.Subquery, arms: list[exp.Select]) -> None:
    """``sub``'s node union read once per node: by ``__graph_id`` (a model arm's ``__id``, its
    graph identity), the first arm holding it giving the row."""
    names = arms[0].named_selects
    for i, arm in enumerate(arms):
        table = _arm_table(arm)
        graph_id = (
            _col(GRAPH_ID, table.alias or table.name)
            if _session_arm(arm)
            else arm.selects[1].this.copy()
        )
        # A union the compiler already gave its graph identity (a walk's end, REQ-348) keeps it.
        held = GRAPH_ID in arm.named_selects
        arm.select(
            *([] if held else [exp.alias_(graph_id, GRAPH_ID, quoted=True)]),
            exp.alias_(exp.Literal.number(i), _ARM, quoted=True),
            copy=False,
        )
    rank = exp.Window(
        this=exp.RowNumber(),
        partition_by=[_col(GRAPH_ID)],
        order=exp.Order(expressions=[exp.Ordered(this=_col(_ARM))]),
    )
    ranked = exp.select(*(_col(n) for n in names), exp.alias_(rank, _RANK, quoted=True)).from_(
        exp.alias_(exp.Subquery(this=sub.this.copy()), "_u", table=True)
    )
    once = (
        exp.select(*(_col(n) for n in names))
        .from_(exp.alias_(exp.Subquery(this=ranked), "_d", table=True))
        .where(exp.EQ(this=_col(_RANK), expression=exp.Literal.number(1)))
    )
    sub.set("this", once)


_CTE_ROW = "_s"


def _conjuncts(where: exp.Expression | None) -> list[exp.Expression]:
    """The conditions a WHERE (or a condition) is the AND of."""
    if where is None:
        return []
    if isinstance(where, exp.Where):
        return _conjuncts(where.this)
    if isinstance(where, exp.And):
        return _conjuncts(where.this) + _conjuncts(where.expression)
    if isinstance(where, exp.Paren):
        return _conjuncts(where.this) if isinstance(where.this, exp.And) else [where]
    return [where]


def _only_of(condition: exp.Expression, alias: str) -> bool:
    """Whether ``condition`` reads nothing but ``alias``'s own columns (no subquery, no
    parameter-free constant alone, no other row)."""
    columns = list(condition.find_all(exp.Column))
    if not columns or condition.find(exp.Subquery, exp.Select) is not None:
        return False
    return all(c.table == alias for c in columns)


def _pushable(table: exp.Table) -> tuple[exp.Select, list[exp.Expression]] | None:
    """The select ``table`` is read in, and the top-level WHERE conditions on its alias alone,
    where they filter its rows before anything is joined to them: ``table`` in the FROM or an
    inner join of that select. None where they do not (an outer join: its rows are kept)."""
    alias = table.alias
    select = table.parent
    if isinstance(select, exp.From):
        select = select.parent
    elif isinstance(select, exp.Join):
        if (select.args.get("side") or "").upper() in ("LEFT", "RIGHT", "FULL") or select.args.get(
            "kind"
        ) not in (None, "INNER", "CROSS"):
            return None
        select = select.parent
    else:
        return None
    if not isinstance(select, exp.Select) or not alias:
        return None
    mine = [c for c in _conjuncts(select.args.get("where")) if _only_of(c, alias)]
    return select, mine


def expand(sql: exp.Expression, overlaid: Any, model: Any, session: TempSession) -> exp.Expression:
    """``sql`` (compiled over ``overlaid``) with each session relation read from a CTE of its
    rows, and each node union reading one read once per node.

    Each node pattern instance reads a CTE of its label's union carrying the top-level WHERE
    conditions on its variable alone (moved there, so they filter before anything is joined);
    instances whose CTEs come out the same share one. A relationship type is one CTE. Each is
    defined once, ahead of the statement's own CTEs (a variable-length path's recursive one
    reads it too)."""
    for sub in list(sql.find_all(exp.Subquery)):
        arms = _union_arms(sub.this)
        if arms is not None and any(_session_arm(arm) for arm in arms):
            _once_per_node(sub, arms)
    graph = store.graph(session)
    # Each node's every label only where a statement reads them (labels()).
    labels_read = any(c.name == LABELS_COLUMN for c in sql.find_all(exp.Column))
    by_name = {_node_relation(key): key for key in graph.resolved if key in overlaid.nodes}
    types = {_rel_relation(t): t for t in graph.types}
    defined: dict[str, str] = {}  # a CTE's definition (its SQL) -> its name
    ctes: list[exp.CTE] = []

    def cte(stem: str, body: exp.Expression) -> str:
        text = body.sql(dialect="postgres")
        if text not in defined:
            # Engines name CTEs regardless of case: types T2 and t2 are two names, two CTEs.
            taken = {c.alias.lower() for c in ctes}
            name = stem if stem.lower() not in taken else f"{stem}__{len(ctes)}"
            defined[text] = name
            ctes.append(
                exp.CTE(this=body, alias=exp.TableAlias(this=exp.to_identifier(name, quoted=True)))
            )
        return defined[text]

    for table in list(sql.find_all(exp.Table)):
        if table.catalog != SESSION_CATALOG:
            continue
        named = _read_by(table)
        part = overlaid.parts.get(table.name)
        if part is not None or table.name in by_name or table.name in overlaid.label_sets:
            if part is not None:
                spec, nm = part
                key = spec.read_as
                joined_on = _join_columns(key, model, sql, named.name)
                body: exp.Expression = _part_rows(spec, nm, model, session, joined_on)
            elif table.name in by_name:
                key = by_name[table.name]
                nm = overlaid.nodes[key]
                joined_on = _join_columns(key, model, sql, named.name)
                body = _node_rows(key, nm, model, session, labels_read, joined_on)
            else:
                # The nodes having every label of a set (label_map.node_of_all): its first
                # label's, those having the rest too, read by their every label (LABELS_COLUMN).
                held = overlaid.label_sets[table.name]
                key = "&".join(held)
                every = exp.Array(expressions=[exp.Literal.string(label) for label in held])
                body = (
                    exp.select("*")
                    .from_(
                        exp.alias_(
                            exp.Subquery(
                                this=_node_rows(held[0], overlaid.nodes[key], model, session, True)
                            ),
                            "_all",
                            quoted=True,
                        )
                    )
                    .where(exp.ArrayContainsAll(this=_col(LABELS_COLUMN), expression=every))
                )
            pushed = _pushable(table)
            if pushed is not None and pushed[1]:
                select, mine = pushed
                conditions = [c.copy() for c in mine]
                for c in conditions:
                    for column in c.find_all(exp.Column):
                        column.set("table", exp.to_identifier(_CTE_ROW, quoted=True))
                body = (
                    exp.select("*")
                    .from_(exp.alias_(exp.Subquery(this=body), _CTE_ROW, quoted=True, table=True))
                    .where(exp.and_(*conditions))
                )
                _drop_conditions(select, mine)
            name = cte(f"__session_node__{key}", body)
        elif table.name == WALK_RELATION:
            name = cte("__session_rels", _walk_rows(session))
        elif table.name == SESSION_LABELS_RELATION:
            name = cte("__session_labels", _label_rows(session))
        else:
            rel_type = types[table.name]
            name = cte(f"__session_rel__{rel_type}", _rel_rows(rel_type, session))
        table.replace(
            exp.alias_(exp.Table(this=exp.to_identifier(name, quoted=True)), named, table=True)
        )
    if ctes:
        held = sql.args.get("with_")
        if held is not None:
            held.set("expressions", ctes + list(held.expressions))
        else:
            sql.set("with_", exp.With(expressions=ctes))
    return sql


def _read_by(table: exp.Table) -> exp.Identifier:
    """The name the statement reads ``table`` by -- its alias, else its name -- spelt as the
    statement spells it. Quoted, an alias ``newB`` read as ``newB."num"`` would be another name
    to PostgreSQL's folding (``newb``), which governance judges the statement by (REQ-039)."""
    held = table.args.get("alias") or table.this
    if isinstance(held, exp.TableAlias):
        held = held.this
    return (
        held.copy() if isinstance(held, exp.Identifier) else exp.to_identifier(table.alias_or_name)
    )


def _drop_conditions(select: exp.Select, gone: list[exp.Expression]) -> None:
    """``select``'s WHERE without the conditions ``gone`` (each one of its conjuncts). The kept
    conjuncts are the statement's own nodes, not copies: a session relation inside one (an
    EXISTS's subquery) is still found and replaced by :func:`expand`."""
    kept = [c for c in _conjuncts(select.args.get("where")) if not any(c is g for g in gone)]
    select.set("where", exp.Where(this=exp.and_(*kept, copy=False)) if kept else None)
