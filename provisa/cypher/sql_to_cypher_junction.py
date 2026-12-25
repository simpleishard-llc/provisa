# Copyright (c) 2026 Kenneth Stott
# Canary: b267f22c-640a-46a6-8ed4-6e3e21f96a60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A junction a statement reads beside a node's row, as the relationships it holds (REQ-1586,
REQ-2136): ``FROM junction j WHERE j.fk = t.pk AND j.type IN (...)`` is the hop
``(t)-[:A|B]->(far)``. Used for a relationship's condition (EXISTS) and a to-many field (LATERAL)
over a junction, which is no node of the graph."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import sqlglot.expressions as exp

from provisa.cypher.sql_to_cypher_helpers import (
    UntranslatableSubquery,
    CypherText,
    _resolve_label,
    cypher_expr,
    cypher_name,
    is_true,
)
from provisa.compiler.sql_types import key_list
from provisa.cypher.sql_to_cypher_joins import conjuncts as _conjuncts
from provisa.cypher.sql_to_cypher_joins import key_equality
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping


@dataclass
class JunctionHop:
    """One junction's rows beside a node: the relationships its condition keeps, which way round,
    each junction column's role, and the conjuncts left once the hop holds them."""

    rels: list[RelationshipMapping]
    near_is_source: bool
    near_label: str
    far_label: str
    near_key: str
    far_key: str
    #: junction column -> ("near" | "far" | "rel" | "type", the property it is)
    columns: dict[str, tuple[str, str]]
    rest: list[exp.Expression]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    #: "near" | "far" -> that end node's column -> property
    props: dict[str, dict[str, str]]

    def end_props(self, role: str) -> dict[str, str]:
        return self.props[role]

    def arrow(self, rel_var: str = "") -> str:
        types = "|".join(r.rel_type for r in self.rels)
        return f"-[{rel_var}:{types}]->" if self.near_is_source else f"<-[{rel_var}:{types}]-"

    def column(self, name: str, near: str, rel: str, far: str, *, optional: bool) -> str:
        """The junction column ``name`` as Cypher, read off the hop's three variables. Beside an
        OPTIONAL hop every column is null where no relationship is, the near key included."""
        if name not in self.columns:
            raise UntranslatableSubquery(f"junction column {name}")
        role, prop = self.columns[name]
        if role == "far":
            return f"{far}.{prop}"
        if role == "rel":
            return f"{rel}.{prop}"
        if role == "near":
            if optional:
                return f"CASE WHEN {far}.{self.far_key} IS NULL THEN NULL ELSE {near}.{prop} END"
            return f"{near}.{prop}"
        stored = {r.rel_type: _stored(r) for r in self.rels}
        if all(v == t for t, v in stored.items()):
            return f"type({rel})"
        whens = " ".join(f"WHEN '{t}' THEN '{v}'" for t, v in stored.items())
        return f"CASE type({rel}) {whens} END"


def _stored(rel: RelationshipMapping) -> str:
    assert rel.via is not None
    return rel.via.type_value if rel.via.type_value is not None else rel.rel_type


def junction_type_name(
    table: exp.Table,
    ctx: object,  # object-ok: circular-import boundary -- CompilationContext lives in provisa.compiler
    domain_to_sql_name,
) -> str | None:
    """The type name of the registered table ``table`` names, or None. Semantic SQL names a table
    by its field or by its own name (before a meta view's alias), as the naming convention has it,
    or by the name semantic SQL itself writes (semantic_table_name: an ontology table's leading
    underscore is not in it, REQ-2163)."""
    from provisa.compiler.naming import bare_field_name
    from provisa.compiler.sql_rewrite import semantic_table_name

    for table_meta in ctx.tables.values():  # type: ignore[attr-defined]
        field_key = bare_field_name(table_meta.field_name, table_meta.domain_id)
        names = {
            field_key,
            table_meta.original_table_name or table_meta.table_name,
            semantic_table_name(table_meta),
        }
        if table.name in names and (
            not table.db or domain_to_sql_name(table_meta.domain_id) == table.db
        ):
            return table_meta.type_name
    return None


def junction_rels(label_map: CypherLabelMap, type_name: str) -> list[RelationshipMapping]:
    """Every relationship the role's graph declares through the junction ``type_name``."""
    found: list[RelationshipMapping] = []
    every = [
        *label_map.relationships.values(),
        *(r for rs in label_map.aliases.values() for r in rs),
    ]
    for rel in every:
        if rel.via is not None and rel.via.type_name == type_name and rel not in found:
            found.append(rel)
    return found


def _value(node: exp.Expression, params: list | None) -> str | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if isinstance(node, exp.Literal) and node.is_string:
        return node.this
    if isinstance(node, exp.Parameter) and params:
        value = params[int(node.name) - 1]
        return value if isinstance(value, str) else None
    return None


def junction_hop(
    table: exp.Table,
    where: exp.Expression | None,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    near_alias: str,
    near_label: str,
    ctx: object,  # object-ok: circular-import boundary -- CompilationContext lives in provisa.compiler
    label_map: CypherLabelMap,
    domain_to_sql_name,
    params: list | None,
) -> JunctionHop | None:
    """``table``, read under ``where`` beside the row of ``near_alias`` (a node of ``near_label``),
    as the relationships it holds; None when ``table`` is no junction of the graph. A junction
    whose condition does not keep only types the graph declares, or that is not tied to the near
    row by one of its keys, has no Cypher form (UntranslatableSubquery): a row of another type is
    no relationship, and a shorter answer is a wrong one."""
    type_name = junction_type_name(table, ctx, domain_to_sql_name)
    rels = junction_rels(label_map, type_name) if type_name is not None else []
    if not rels:
        return None
    alias = table.alias or table.name
    conjuncts = _conjuncts(where.this) if where is not None else []

    def _own(col: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        return isinstance(col, exp.Column) and col.table in ("", alias)

    first = rels[0]
    assert first.via is not None
    near_is_source: bool | None = None
    correlation = None
    for c in conjuncts:
        if not (isinstance(c, exp.EQ) and isinstance(c.this, exp.Column)):
            continue
        if not isinstance(c.expression, exp.Column):
            continue
        own, outer = (c.this, c.expression) if _own(c.this) else (c.expression, c.this)
        if not _own(own) or outer.table != near_alias:
            continue
        if (own.name,) == tuple(first.via.source_reads) and outer.name == first.source_read:
            near_is_source, correlation = True, c
        elif (own.name,) == tuple(first.via.target_reads) and outer.name == first.target_read:
            near_is_source, correlation = False, c
        if correlation is not None:
            break
    if near_is_source is None:
        raise UntranslatableSubquery(f"junction {alias} tied to no key of its row")
    rest = [c for c in conjuncts if c is not correlation]

    type_columns = {r.via.type_read for r in rels if r.via is not None}
    if type_columns != {None}:
        (type_column,) = type_columns if len(type_columns) == 1 else (None,)
        if type_column is None:
            raise UntranslatableSubquery(f"junction {alias} with several type columns")
        kept: set[str] | None = None
        for c in rest:
            target = c.this
            if not (_own(target) and target.name == type_column):
                continue
            items = [c.expression] if isinstance(c, exp.EQ) else list(c.expressions or [])
            if not isinstance(c, (exp.EQ, exp.In)) or not items:
                continue
            values = [_value(e, params) for e in items]
            if None in values:
                continue
            kept = set(values)  # type: ignore[arg-type]
            rest = [r for r in rest if r is not c]
            break
        declared = {_stored(r): r for r in rels}
        if kept is None or not kept <= set(declared):
            raise UntranslatableSubquery(f"junction {alias} not kept to declared types")
        rels = [declared[v] for v in sorted(kept)]
    elif len(rels) > 1:
        raise UntranslatableSubquery(f"junction {alias} of several types with no type column")

    near_nm = label_map.nodes.get(first.source_label if near_is_source else first.target_label)
    far_nm = label_map.nodes.get(first.target_label if near_is_source else first.source_label)
    if near_nm is None or far_nm is None or label_map.display_label(near_nm) != near_label:
        raise UntranslatableSubquery(f"junction {alias} beside no node of {near_label}")
    columns: dict[str, tuple[str, str]] = {}
    via = first.via
    sides = (
        ("near", near_nm, via.source_reads, key_list(first.source_read)),
        ("far", far_nm, via.target_reads, key_list(first.target_read)),
    )
    if not near_is_source:
        sides = (
            ("near", near_nm, via.target_reads, key_list(first.target_read)),
            ("far", far_nm, via.source_reads, key_list(first.source_read)),
        )
    keys: dict[str, str] = {}
    props: dict[str, dict[str, str]] = {}
    for role, nm, junction_cols, node_keys in sides:
        by_column = {col: prop for prop, col in nm.properties.items()}
        # A node's key column is readable as its property even where it is not listed as one.
        props[role] = {**{k: k for k in key_list(nm.id_column)}, **by_column}
        for junction_col, key in zip(junction_cols, node_keys, strict=True):
            columns[junction_col] = (role, by_column.get(key, key))
            keys[role] = by_column.get(key, key)
    for prop, col in via.attributes.items():
        columns[via.read_as(col)] = ("rel", prop)
    if via.type_read is not None:
        columns[via.type_read] = ("type", "")
    return JunctionHop(
        rels=rels,
        near_is_source=near_is_source,
        near_label=near_label,
        far_label=label_map.display_label(far_nm),
        near_key=keys["near"],
        far_key=keys["far"],
        columns=columns,
        rest=rest,
        props=props,
    )


def junction_fields(tree: exp.Select, hop_of) -> list[tuple[str, JunctionHop]] | None:
    """Take out of ``tree``'s joins each LATERAL over a junction beside the root's row -- a to-many
    field whose rows are the junction's -- as ``(its alias, its hop)``, ``hop_of(table, where)``
    reading each. None when one has no Cypher form: a condition beyond its key and types, or a
    limit on its rows."""
    kept: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    found: list[tuple[str, JunctionHop]] = []
    for join in tree.args.get("joins") or []:
        node = join.this
        sub = node.this if isinstance(node, exp.Lateral) else node
        inner = sub.this if isinstance(sub, exp.Subquery) else None
        alias = node.alias if isinstance(node, (exp.Lateral, exp.Subquery)) else None
        from_ = inner.args.get("from_") if isinstance(inner, exp.Select) else None
        if alias and from_ is not None and isinstance(from_.this, exp.Table):
            try:
                hop = hop_of(from_.this, inner.args.get("where"))  # type: ignore[union-attr]
            except UntranslatableSubquery:
                return None
            if hop is not None:
                if hop.rest or inner.args.get("limit") or inner.args.get("joins"):  # type: ignore[union-attr]
                    return None
                found.append((alias, hop))
                continue
        kept.append(join)
    if found:
        tree.set("joins", kept or None)
    return found


def junction_selections(
    select_exprs: list[exp.Expression],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    fields: list[tuple[str, JunctionHop]],
    near: str,
    label_of,
) -> tuple[list[exp.Expr], dict[str, str]] | None:
    """``select_exprs`` with each selection of a junction field's row made a named placeholder,
    and the Cypher each placeholder stands for, read off the hop beside ``near``: a junction
    column the hop's variables, and a subquery of the node at one of its ends -- tied to it by
    that end's key -- that node. None when a selection of the field is neither."""
    variables = {alias: (f"jr{i}", f"j{i}", hop) for i, (alias, hop) in enumerate(fields)}
    out: list[exp.Expr] = []
    texts: dict[str, str] = {}
    # A placeholder's name must not be another selection's: the RETURN reads it by name.
    taken = {
        e.alias_or_name
        for e in select_exprs
        if not any(c.table in variables for c in e.find_all(exp.Column))
    }
    for e in select_exprs:
        body = e.this if isinstance(e, exp.Alias) else e
        if isinstance(body, exp.Column) and body.table in variables:
            rel, far, hop = variables[body.table]
            text = hop.column(body.name, near, rel, far, optional=True)
        elif isinstance(body, exp.Subquery) and _reads(body, variables):
            text = _end_subquery(body, variables, near, label_of)
            if text is None:
                return None
        elif any(c.table in variables for c in e.find_all(exp.Column)):
            return None
        else:
            out.append(e)
            continue
        name = e.alias_or_name
        if name in texts or name in taken:
            n = 2
            while f"{name}_{n}" in taken or f"{name}_{n}" in texts:
                n += 1
            name = f"{name}_{n}"
        texts[name] = text
        out.append(exp.alias_(exp.column(f"__junction_{len(texts)}"), name))
    return out, texts


def _reads(node: exp.Expression, variables: dict) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    return any(c.table in variables for c in node.find_all(exp.Column))


def _end_subquery(sub: exp.Subquery, variables: dict, near: str, label_of) -> str | None:
    """``(SELECT json_object(KEY 'k' VALUE t.c, ...) FROM end_table t WHERE t.key = j.end_col
    LIMIT 1)``: the node at that end of the junction row, as the map of its selected values --
    null where no relationship is."""
    select = sub.this
    if not isinstance(select, exp.Select) or select.args.get("joins"):
        return None
    from_ = select.args.get("from_")
    table = from_.this if from_ is not None else None
    exprs = select.expressions
    if (
        not isinstance(table, exp.Table)
        or len(exprs) != 1
        or not isinstance(exprs[0], exp.JSONObject)
    ):
        return None
    own = table.alias or table.name
    where = select.args.get("where")
    parts = _conjuncts(where.this) if where is not None else []
    if len(parts) != 1 or not isinstance(parts[0], exp.EQ):
        return None
    a, b = parts[0].this, parts[0].expression
    if not (isinstance(a, exp.Column) and isinstance(b, exp.Column)):
        return None
    mine, theirs = (a, b) if a.table == own else (b, a)
    if mine.table != own or theirs.table not in variables:
        return None
    rel, far, hop = variables[theirs.table]
    role, key_prop = hop.columns.get(theirs.name, ("", ""))
    if role not in ("near", "far"):
        return None
    if label_of(table) != (hop.far_label if role == "far" else hop.near_label):
        return None
    var = far if role == "far" else near
    props = hop.end_props(role)
    if mine.name not in props or props[mine.name] != key_prop:
        return None
    entries = []
    for pair in exprs[0].expressions:
        key, value = pair.this, pair.expression
        if not (
            isinstance(pair, exp.JSONKeyValue)
            and isinstance(key, exp.Literal)
            and key.is_string
            and isinstance(value, exp.Column)
            and value.table == own
        ):
            return None
        prop = props.get(value.name)
        if prop is None:
            return None
        entries.append(f"{key.this}: {var}.{prop}")
    return f"CASE WHEN {far}.{hop.far_key} IS NULL THEN NULL ELSE {{{', '.join(entries)}}} END"


def _cypher_in(node: exp.In, render) -> str:
    """``x IN (a, b)`` as Cypher's ``x IN [a, b]``, each part written as Cypher by ``render``."""
    if node.args.get("query") is not None or not node.expressions:
        raise UntranslatableSubquery(f"IN over {node.sql()}")
    items = ", ".join(render(e) for e in node.expressions)
    return f"{render(node.this)} IN [{items}]"


def _junction_columns(
    columns: dict[str, tuple[str, str]],
    type_column: str | None,
    type_value: str,
    table_alias: str,
    bound: dict[str, tuple[str, dict[str, str]]],
) -> Callable[[exp.Expression], str]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """What writes an expression over a junction's columns as one relationship type's Cypher: each
    key column its end node's key, the discriminator the type's value, every other column an
    attribute of r, and a column of a joined end (``bound``) that node's property."""

    def _cypher(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if isinstance(node, exp.In):
            return CypherText(this=_cypher_in(node, _read))
        if not isinstance(node, exp.Column):
            return node
        if node.table and node.table != table_alias:
            variable, props = bound.get(node.table, ("", {}))
            if node.name not in props:
                raise UntranslatableSubquery(f"column {node.sql()}")
            return exp.column(props[node.name], table=variable)
        if type_column is not None and node.name == type_column:
            return exp.Literal.string(type_value)
        if node.name not in columns:
            raise UntranslatableSubquery(f"junction column {node.name}")
        variable, prop = columns[node.name]
        return exp.column(prop, table=variable)

    def _read(node: exp.Expression) -> str:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        return cypher_expr(node.transform(_cypher))

    return _read


def _discriminator_values(
    conditions: list[exp.Expression],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    column: str,
    table_alias: str,
) -> tuple[set[str], exp.Expression] | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The discriminator values a junction root's own condition keeps, from a top-level
    ``column = 'v'`` or ``column IN ('v', ...)``, with that conjunct; None when its condition
    keeps no such set."""
    for c in conditions:
        target = c.this
        if not (
            isinstance(target, exp.Column)
            and target.name == column
            and (not target.table or target.table == table_alias)
        ):
            continue
        if (
            isinstance(c, exp.EQ)
            and isinstance(c.expression, exp.Literal)
            and c.expression.is_string
        ):
            return {c.expression.this}, c
        if (
            isinstance(c, exp.In)
            and c.expressions
            and all(isinstance(e, exp.Literal) and e.is_string for e in c.expressions)
        ):
            return {e.this for e in c.expressions}, c
    return None


def junction_reads(rels: list[RelationshipMapping]) -> set[str]:
    """The columns a statement reads of the junction ``rels`` go through."""
    reads: set[str] = set()
    for rel in rels:
        via = rel.via
        assert via is not None
        reads |= {*via.source_reads, *via.target_reads, *map(via.read_as, via.attributes.values())}
        if via.type_read is not None:
            reads.add(via.type_read)
    return reads


def _inner_conditions(tree: exp.Select) -> list[exp.Expression] | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Every condition ``tree``'s rows meet, its joins' and its WHERE's alike; None when a join is
    no inner join of a table, whose condition is no condition on the rows."""
    found: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    for join in tree.args.get("joins") or []:
        inner = not join.side and (join.kind or "").upper() in ("", "INNER", "CROSS")
        if not inner or not isinstance(join.this, exp.Table):
            return None
        if join.args.get("on") is not None:
            found += _conjuncts(join.args["on"])
    where = tree.args.get("where")
    return found + (_conjuncts(where.this) if where is not None else [])


def _joined_ends(
    joined: list[exp.Table],
    conditions: list[exp.Expression],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ends: list[tuple[str, NodeMapping, tuple[str, ...], tuple[str, ...]]],
    table_alias: str,
    label_map: CypherLabelMap,
    domain_to_label: dict[tuple[str, str], str],
) -> tuple[dict[str, tuple[str, dict[str, str]]], list[exp.Expression]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Each joined table's alias as the end node of the relationship it is -- its Cypher variable
    and its columns' properties -- by the junction key its condition equates, and the conditions
    left. Refused (UntranslatableSubquery) for a table that is neither end, or an end joined
    twice."""
    bound: dict[str, tuple[str, dict[str, str]]] = {}
    left = list(conditions)
    free = list(ends)
    for tbl in joined:
        alias = tbl.alias or tbl.name
        for end in free:
            variable, nm, junction_cols, keys = end
            if _resolve_label(tbl, domain_to_label) != label_map.display_label(nm):
                continue
            tied = []
            for junction_col, key in zip(junction_cols, keys, strict=True):
                wanted = {(table_alias, junction_col), (alias, key)}
                tied.append(
                    next(
                        (
                            c
                            for c in left
                            if (sides := key_equality(c)) is not None
                            and {(side.table, side.name) for side in sides} == wanted
                        ),
                        None,
                    )
                )
            if None in tied:
                continue
            left = [c for c in left if not any(c is t for t in tied)]
            free.remove(end)
            by_column = {col: prop for prop, col in nm.properties.items()}
            bound[alias] = (variable, {**{k: k for k in key_list(nm.id_column)}, **by_column})
            break
        else:
            raise UntranslatableSubquery(f"{alias} is no end of junction {table_alias}")
    return bound, left


def _output_names(select_exprs: list[exp.Expression]) -> list[str]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Each selection's name, "" where it has none, a repeated one numbered: a RETURN's names are
    each their own."""
    names: list[str] = []
    for e in select_exprs:
        name = e.alias_or_name
        n = 2
        taken = name
        while taken and taken in names:
            taken, n = f"{name}_{n}", n + 1
        names.append(taken)
    return names


def _junction_root_cypher(
    tree: exp.Select,
    from_tbl: exp.Table,
    joined: list[exp.Table],
    rels: list[RelationshipMapping],
    label_map: CypherLabelMap,
    domain_to_label: dict[tuple[str, str], str],
    override_limit: int | None,
) -> str | None:
    """A read of a junction table (REQ-1586) as the relationships ``rels`` it holds (REQ-2136): one
    ``MATCH (a)-[r:TYPE]->(b)`` per relationship type the junction carries, put together with
    UNION ALL. Its two foreign keys are the end nodes' keys, its discriminator the type's own
    value, and every other column an attribute of ``r``. A table joined to one of those keys
    (``joined``) is that end node, its columns read off it (REQ-2377). None when a join is any
    other, when the statement's condition does not keep only types the role's graph declares (a
    row of another type is no relationship), or when an ORDER BY, LIMIT, DISTINCT or aggregate
    would have to apply across several types."""
    table_alias = from_tbl.alias or from_tbl.name
    select_exprs = tree.args.get("expressions") or []
    conditions = _inner_conditions(tree)
    if conditions is None:
        return None
    if any(e.is_star for e in select_exprs):
        return None  # RETURN * is the nodes and the relationship, not the tables' columns
    if any(e.find(exp.Select) for e in [*select_exprs, *conditions]):
        return None
    if tree.args.get("offset") is not None:
        return None
    type_columns = {rel.via.type_read for rel in rels if rel.via is not None}
    if type_columns != {None}:
        # A junction carrying several types is every relationship only for the rows whose type
        # is one the role's graph declares: a row of another type is a row of the SQL answer and
        # of no relationship. So the root is its relationships only when its own condition keeps
        # the declared types alone; otherwise it has no Cypher form, never a shorter answer.
        type_column = next(iter(type_columns))
        if len(type_columns) != 1 or type_column is None:
            return None
        found = _discriminator_values(conditions, type_column, table_alias)
        if found is None:
            return None
        kept, pinned = found
        # Each branch is of one kept type, so the condition that kept it holds there already.
        conditions = [c for c in conditions if c is not pinned]
        declared = {_stored(rel): rel for rel in rels}
        if not kept <= set(declared):
            return None
        rels = [declared[v] for v in sorted(kept)]
    order = tree.args.get("order")
    distinct = tree.args.get("distinct")
    if distinct is not None and distinct.args.get("on") is not None:
        return None
    grouped = tree.args.get("group") or any(e.find(exp.AggFunc) for e in select_exprs)
    across = order or distinct or grouped or tree.args.get("limit") or override_limit
    if len(rels) > 1 and across:
        return None
    names = _output_names(select_exprs)
    branches = []
    order_keys: list[str] = []
    for rel in rels:
        via = rel.via
        assert via is not None
        src = label_map.nodes.get(rel.source_label)
        tgt = label_map.nodes.get(rel.target_label)
        if src is None or tgt is None:
            return None
        ends = [
            ("a", src, via.source_reads, key_list(rel.source_read)),
            ("b", tgt, via.target_reads, key_list(rel.target_read)),
        ]
        columns: dict[str, tuple[str, str]] = {}
        for end, nm, junction_cols, keys in ends:
            by_column = {col: prop for prop, col in nm.properties.items()}
            for junction_col, key in zip(junction_cols, keys, strict=True):
                columns[junction_col] = (end, by_column.get(key, key))
        for prop, col in via.attributes.items():
            columns[via.read_as(col)] = ("r", prop)

        try:
            bound, rest = _joined_ends(
                joined, conditions, ends, table_alias, label_map, domain_to_label
            )
            read = _junction_columns(columns, via.type_read, _stored(rel), table_alias, bound)
            items = []
            for e, name in zip(select_exprs, names, strict=True):
                text = read(e.this if isinstance(e, exp.Alias) else e)
                items.append(f"{text} AS {cypher_name(name)}" if name else text)
            condition = " AND ".join(
                f"({read(c)})" if isinstance(c, exp.Or) and len(rest) > 1 else read(c) for c in rest
            )
            outputs = {e.alias for e in select_exprs if isinstance(e, exp.Alias)}
            order_keys = []
            for o in order.expressions if order is not None else []:
                desc = bool(o.args.get("desc"))
                if bool(o.args.get("nulls_first")) != desc:
                    return None  # Cypher places nulls last ascending, first descending
                key = o.this
                if isinstance(key, exp.Column) and not key.table and key.name in outputs:
                    text = cypher_name(key.name)
                elif key in select_exprs and names[select_exprs.index(key)]:
                    text = cypher_name(names[select_exprs.index(key)])
                else:
                    text = read(key)
                order_keys.append(f"{text}{' DESC' if desc else ''}")
        except UntranslatableSubquery:
            return None
        lines = [
            f"MATCH (a:{label_map.display_label(src)})-[r:{rel.rel_type}]->"
            f"(b:{label_map.display_label(tgt)})"
        ]
        if condition:
            lines.append(f"WHERE {condition}")
        lines.append(f"RETURN {'DISTINCT ' if distinct else ''}{', '.join(items)}")
        branches.append("\n".join(lines))
    statement = "\nUNION ALL\n".join(branches)
    if order_keys:
        statement += f"\nORDER BY {', '.join(order_keys)}"
    limit = override_limit
    if limit is None and tree.args.get("limit") is not None:
        limit_value = tree.args["limit"].expression
        if not isinstance(limit_value, exp.Literal):
            return None
        limit = int(limit_value.this)
    if limit is not None:
        statement += f"\nLIMIT {limit}"
    return statement


def junction_exists(
    tbl: exp.Table,
    hop: JunctionHop,
    outer: str,
    scope: dict[str, tuple[str, str]],
    domain_to_label: dict[tuple[str, str], str],
    join_to_rel: dict[tuple[str, str, str], RelationshipMapping | None],
    src_tgt_to_rel: dict[tuple[str, str], str | None],
    prop_map_for_label,
    junction_of,
    exists_pattern,
) -> str:
    """A condition over a junction beside the row of ``outer``: ``EXISTS { MATCH (o)-[r:A|B]->
    (x:Far) WHERE ... }``. A condition the junction's own columns state reads them off ``o``,
    ``r`` and ``x``; one over the far node's table, tied to it by its key, is a condition on
    ``x`` itself."""
    alias = tbl.alias or tbl.name
    outer_var, _outer_label = scope[outer]
    rel_var, far_var = f"r{len(scope)}", f"x{len(scope)}"
    far_scope = {**scope}

    def _far_conditions(node: exp.Exists) -> list[exp.Expression] | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        sub = node.this.this if isinstance(node.this, exp.Subquery) else node.this
        if not isinstance(sub, exp.Select) or sub.args.get("joins"):
            return None
        from_node = sub.args.get("from_")
        t2 = from_node.this if from_node is not None else None
        if not isinstance(t2, exp.Table) or _resolve_label(t2, domain_to_label) != hop.far_label:
            return None
        t2_alias = t2.alias or t2.name
        where = sub.args.get("where")
        parts = _conjuncts(where.this) if where is not None else []
        far_cols = {c for c, (role, _p) in hop.columns.items() if role == "far"}
        tie = next(
            (
                c
                for c in parts
                if isinstance(c, exp.EQ)
                and {c.this.table if isinstance(c.this, exp.Column) else None,
                     c.expression.table if isinstance(c.expression, exp.Column) else None}
                == {t2_alias, alias}
                and {c.this.name, c.expression.name} & far_cols
            ),
            None,
        )  # fmt: skip
        if tie is None:
            return None
        far_scope[t2_alias] = (far_var, hop.far_label)
        return [c for c in parts if c is not tie]

    def _cypher(n: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if isinstance(n, exp.Exists):
            folded = _far_conditions(n)
            if folded is not None:
                kept = _texts(folded)
                return CypherText(this=f"({' AND '.join(kept)})" if kept else "true")
            return CypherText(
                this=exists_pattern(
                    n,
                    far_scope,
                    domain_to_label,
                    join_to_rel,
                    src_tgt_to_rel,
                    prop_map_for_label,
                    junction_of,
                )
            )
        if isinstance(n, exp.In):
            return CypherText(this=_cypher_in(n, lambda e: cypher_expr(e.transform(_cypher))))
        if isinstance(n, exp.Column) and n.table in ("", alias):
            return CypherText(this=hop.column(n.name, outer_var, rel_var, far_var, optional=False))
        if isinstance(n, exp.Column) and n.table in far_scope:
            v, lbl = far_scope[n.table]
            return exp.column(prop_map_for_label(lbl).get(n.name, n.name), table=v)
        return n

    def _texts(conditions: list[exp.Expression]) -> list[str]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Each condition but TRUE, written as Cypher."""
        read = [c.transform(_cypher) for c in conditions]
        return [cypher_expr(c) for c in read if not is_true(c)]

    conditions = _texts(hop.rest)
    body = f"MATCH ({outer_var}){hop.arrow(rel_var)}({far_var}:{hop.far_label})"
    if conditions:
        body += " WHERE " + " AND ".join(conditions)
    return "EXISTS { " + body + " }"
