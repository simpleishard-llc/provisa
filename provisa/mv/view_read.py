# Copyright (c) 2026 Kenneth Stott
# Canary: 5a8d2f61-9c34-4e07-b1f8-3e6a0d9c7b25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a view reference becomes when a role reads it.

The query compiler's order, on every surface: query -> ONE semantic SQL statement -> governance
-> optimization -> plan -> route -> native.

* Semantic stage (:func:`semantic_trees`): every view the statement reads is replaced by its
  SQL, so governance judges one statement over registered tables, as if the reader had written
  it -- every V-rule (the relationship guard included), row filters, masks, column visibility.
  The view table's own declared rules apply on top.
* Optimization (:func:`unnarrowed_view_bodies`): a view the reader sees whole -- no table, view
  or Class under it, at any depth, carries a rule narrower than "everything" -- is answered from
  its stored rows when it is materialized and fresh. Governance of its SQL changes nothing for that reader, so it stays
  the registered table it is through governance (its own rules applied), and its stored rows are
  put in after.
* A view applying a column transform (REQ-2131) or calling a code command (REQ-2249) is landed
  and read only from its stored table, by every reader, as the registered table it is; the
  V-rules judge its definition for the reader (:func:`lands_stored_read`). Right after governance
  (:func:`read_stored_view_tree`) such a view's reference is read under the reader's row rules on
  its inputs and its masks (:mod:`provisa.mv.transform_view_rules`); no transform or command runs
  on a read.
* A view declared materialized (REQ-1922) is published as a table: read from its stored rows,
  whatever their age, under its own rules alone; its inputs are judged for no reader.
* A view that names another region (REQ-1921) is read from the copy that region keeps, by every
  reader, with the view's own rules on top: its inputs are not read here. A request-level as-of
  reads a bitemporal view from its append log (REQ-1163).

The pipeline's raw-SQL and compiled stages both call these two, nothing else."""

from __future__ import annotations

import functools
import hashlib
from collections.abc import Callable, Collection, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from provisa.core.domain_policy import trusted_mark

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext
    from sqlglot import exp

    from provisa.compiler.view_expand import ViewNames
    from provisa.mv.item_names import StoredNames
    from provisa.mv.models import Definition, MVDefinition


#: On the governed relation of a view read by its stored names (:func:`_give_what_is_read`).
_GIVES_WHAT_IS_READ = trusted_mark("provisa_gives_what_is_read")


def lowered_view_catalog(state: Any) -> str:
    """The catalog a statement lowered for the active org names its views under: the derived
    source's catalog in that org (REQ-1266, REQ-1529) -- ``__derived__`` in the default org,
    prefixed in any other, by the rule the compilation context lowers a table's catalog by
    (``naming.lowered_catalog``). A view reached under it is the view; under any other catalog
    the name is another table's."""
    from provisa.compiler.naming import lowered_catalog  # noqa: PLC0415
    from provisa.core.models import DERIVED_SOURCE_ID  # noqa: PLC0415

    return lowered_catalog(state.source_catalogs, DERIVED_SOURCE_ID)


def _input_tables(sql: "str | exp.Expr") -> list[Any]:
    """The tables a view's body ``sql`` reads, as references (a CTE it names is no input)."""
    from provisa.compiler.cte_utils import physical_tables  # noqa: PLC0415
    from provisa.compiler.view_expand import parsed_view  # noqa: PLC0415

    return [t for t in physical_tables(parsed_view(sql)) if t.name]


def narrowed(table_id: int, gov: "GovernanceContext") -> bool:
    """Whether the role's rules on ``table_id`` are narrower than "everything"."""
    if table_id in gov.rls_rules:
        return True
    if any(tid == table_id for tid, _ in gov.masking_rules):
        return True
    # REQ-1620: a column a meta-role's members read differently is masked row by row, by no mask
    # of the role's own.
    reads = gov.member_reads.get(table_id)
    if reads is not None and any(reads.resolved(column) is None for column in reads.columns):
        return True
    visible = gov.visible_columns.get(table_id)
    if visible is None:
        return False
    return any(column not in visible for column, _ in gov.all_columns.get(table_id, []))


def _reads_whole(view: str, gov: "GovernanceContext") -> bool:
    """Whether the rules declared on the view's own table narrow nothing for the role. A view no
    registered table is stored under for the role cannot be judged, so it does not qualify."""
    named = _registered_view_name(view, gov)
    return named is not None and not narrowed(gov.table_map[named], gov)


def sees_everything(
    view: str,
    view_sql_map: Mapping[str, "str | exp.Expr"],
    gov: "GovernanceContext",
    view_catalog: str,
    _seen: frozenset = frozenset(),
) -> bool:
    """Whether the role may read ``view``'s stored rows: none of the tables, views and Classes the
    view reads, at any depth, carries a rule narrower than "everything" for it -- a view it reads
    is judged by its own rules as well as by its inputs'. ``view``'s own rules are not judged
    here: they are applied over its stored rows, as the registered table it is. An input that is
    neither a registered table nor a view cannot be judged, so it does not qualify.
    A view's body is lowered: a view it reads is named under ``view_catalog``
    (:func:`lowered_view_catalog`)."""
    from provisa.compiler.view_expand import view_of  # noqa: PLC0415

    if view in _seen:
        return False
    for table in _input_tables(view_sql_map[view]):
        nested = view_of(table, view_sql_map, view_catalog=view_catalog)
        if nested is not None:
            if not _reads_whole(nested, gov) or not sees_everything(
                nested, view_sql_map, gov, view_catalog, _seen | {view}
            ):
                return False
            continue
        # By its catalog-physical name: the view's body is lowered, and two sources may hold
        # tables of one name (naming.table_id_of).
        from provisa.compiler.naming import table_id_of  # noqa: PLC0415

        table_id = table_id_of(table, gov.table_map)
        if table_id is None or narrowed(table_id, gov):
            return False
    return True


def _stored_rows(view: str, state: Any) -> "exp.Select | None":
    """A read of ``view``'s stored rows, when it is materialized and its build is fresh."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.mv.models import MVStatus  # noqa: PLC0415

    mv = build_of(view, state)
    if mv is None or not mv.enabled or mv.status != MVStatus.FRESH or not mv.target_table:
        return None
    return exp.select("*").from_(mv.stored_table())


def _home_copy(view: str, state: Any) -> str | None:
    """REQ-1921, A VIEW MAY NAME A REGION: a read of the copy another region keeps of ``view`` —
    it names that region, which alone builds it — whoever reads it and whatever they could see in
    its inputs; None for a view this region builds. Whether that copy is built, and its store
    attached, is the statement's residency (``query_residency.read_home_views``)."""
    from provisa.federation.query_residency import home_view_read  # noqa: PLC0415

    mv = build_of(view, state)
    return None if mv is None else home_view_read(state, mv)


def build_of(view: str, state: Any) -> "MVDefinition | None":
    """The build registered for the view keyed ``view`` (``schema.name``), if any: the build of
    the one view it was registered for (``MVDefinition.view``) and of no other, so never of a
    Class, which no build is registered for."""
    from provisa.core.view_builds import build_id  # noqa: PLC0415

    mv = state.mv_registry.get(build_id(view))
    return mv if mv is not None and mv.view == view else None


def _with_own_rules(
    view: str,
    body: "str | exp.Expr",
    gov: "GovernanceContext",
    asked: Mapping[int, "Collection[str]"] = MappingProxyType({}),
    by_body: "Collection[str]" = (),
    *,
    by_stored_name: bool = False,
) -> "str | exp.Expr":
    """``body`` under the rules declared on the view's own table (its row filter, masks and
    column visibility), when it has any. ``asked``: the columns of each view the statement asks
    whether a row reads in clear, by table id, whose answers the body carries (REQ-259);
    ``by_body``, those of this view ``body`` itself answers for its inputs. ``by_stored_name``: its
    columns under the names ``body`` gives them, for a reference that reads it so
    (``view_expand.BY_STORED_NAME``)."""
    from provisa.compiler.in_clear import carried_columns, with_body_columns  # noqa: PLC0415
    from provisa.compiler.sql_validator import served_columns  # noqa: PLC0415
    from provisa.compiler.stage2 import govern_fragment  # noqa: PLC0415
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.view_expand import expand_view_tree, view_table  # noqa: PLC0415

    # The view map keys a view by its STORED schema and name; the reader's table map has that
    # name qualified (every registered table's, served or not), and bare only the SEMANTIC name of
    # a table of its compilation context, which the naming rules may make differ from the stored
    # one (a leading underscore dropped, an alias). So the view is found by its stored names.
    named = _registered_view_name(view, gov)
    if named is None:
        return body
    table_id = gov.table_map[named]
    # Named bare, it is a table of the reader's compilation context, which serves it. Found only
    # by its stored name, it is served what the reader's grant on it serves; a view served no
    # column is refused: its body, put in with none of its own rules, would read every column in
    # clear (REQ-2201).
    if named == view and not served_columns(table_id, gov):
        raise PermissionError(f"[V003] No column of {view_table(view)!r} is visible to this role")
    if not narrowed(table_id, gov) and table_id not in asked:
        return body
    # A view's name may be a reserved word (the Class "order"), and the fragment's alias is it.
    relation = _view_relation(named)
    if by_body:
        with_body_columns(relation, by_body)
    own = govern_fragment(
        exp.select("*", *carried_columns(gov, table_id, asked.get(table_id, ()))).from_(relation),
        gov,
    )
    if by_stored_name:
        _give_stored_names(own, table_id, gov)
    # The fragment reads only this view, by the name chosen here: bare, it is this view; under a
    # catalog, the derived source's (_qualified_view_name).
    if relation.catalog:
        return expand_view_tree(own, {view: body}, unqualified=True, view_catalog=relation.catalog)
    return expand_view_tree(own, {view: body}, unqualified=True)


def _give_stored_names(own: "exp.Expr", table_id: int, gov: "GovernanceContext") -> None:
    """Name each column of ``own`` -- a view read whole, governed as its table ``table_id`` -- as the
    view's SQL gives it, IN PLACE, and have its row rule read that SQL's outputs by those names."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.cte_utils import RULE_NAME_AS_JUDGED  # noqa: PLC0415
    from provisa.compiler.governed_relation import SOURCE_NAME  # noqa: PLC0415
    from provisa.compiler.stage2 import registered_name  # noqa: PLC0415

    relation = own.args["from_"].this.this
    for column in relation.find_all(exp.Column):
        if column.table == SOURCE_NAME and not column.meta.get(RULE_NAME_AS_JUDGED):
            stored = registered_name(gov, table_id, column.name)
            column.set("this", exp.to_identifier(stored, quoted=True))
            column.meta[RULE_NAME_AS_JUDGED] = True
    stored_names = _stored_names(gov, table_id)
    for item in relation.expressions:
        if isinstance(item, exp.Alias) and item.alias in stored_names:
            item.set("alias", exp.to_identifier(stored_names[item.alias], quoted=True))
    relation.meta[_GIVES_WHAT_IS_READ] = True


def _name_what_a_pattern_reads(tree: "exp.Expr") -> None:
    """List by name the columns each view of ``tree`` a pattern reads gives under its own rules, IN
    PLACE, where they were a star: a pattern joins it by its key, and one the view computes is judged
    as a column of the view (``join_guard``) only where the view names it. A view inside another's
    SQL, a Class's say, is left as every other statement reads it."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.view_expand import BY_STORED_NAME, marked_view  # noqa: PLC0415

    for derived in [s for s in tree.find_all(exp.Subquery) if s.meta.get(BY_STORED_NAME)]:
        around = derived.find_ancestor(exp.Subquery)
        while around is not None and marked_view(around.alias) is None:
            around = around.find_ancestor(exp.Subquery)
        own = derived.this.args["from_"].this.this  # view_expand._Expansion._finish
        source = own.args.get("from_")
        if around is not None or source is None or not isinstance(source.this, exp.Subquery):
            continue
        relation = source.this.this
        if relation.meta.get(_GIVES_WHAT_IS_READ):
            names = [item.alias_or_name for item in relation.expressions]
            held = source.this.alias
            given = [
                exp.column(name, table=held, quoted=True).as_(name, quoted=True) for name in names
            ]
            own.set("expressions", given)


def _stored_names(gov: "GovernanceContext", table_id: int) -> dict[str, str]:
    """Each name a read of table ``table_id`` exposes a column under, to its stored name."""
    from provisa.compiler.stage2 import exposed_names  # noqa: PLC0415

    return {name: stored for stored, name in exposed_names(gov, table_id).items()}


def _columns_read(table: "exp.Table | exp.Subquery") -> "list[exp.Column]":
    """The columns the SELECT that reads ``table`` reads of it. Of a statement Provisa wrote: a
    pattern's joins, which qualify every column, or a Class's branch, which reads one table."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.view_expand import BY_STORED_NAME  # noqa: PLC0415

    select = table.find_ancestor(exp.Select)
    assert select is not None
    # Not those inside a view's SQL, which reads tables of its own.
    own = select.walk(prune=lambda node: bool(node.meta.get(BY_STORED_NAME)))
    names = ("", table.alias_or_name)
    return [node for node in own if isinstance(node, exp.Column) and node.table in names]


def _read_by_stored_name(
    tree: "exp.Expr", views: Collection[str], names: ViewNames, gov: "GovernanceContext"
) -> set[str]:  # REQ-2515
    """Have each reference in ``tree`` that reads one of ``views`` -- those about to be replaced by
    their SQL -- by its registered column names (``view_expand.BY_REGISTERED_NAME``) read it by the
    names that SQL gives them, IN PLACE. The views read so."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415
    from provisa.compiler.view_expand import (  # noqa: PLC0415
        BY_REGISTERED_NAME,
        BY_STORED_NAME,
        view_of,
    )

    found: set[str] = set()
    for table in [t for t in tree.find_all(exp.Table) if t.meta.get(BY_REGISTERED_NAME)]:
        view = view_of(table, views, names)
        table_id = None if view is None else view_table_id(view, gov.table_map)
        if view is None or table_id is None:
            continue
        found.add(view)
        stored = _stored_names(gov, table_id)
        for column in _columns_read(table):
            if column.name in stored:
                column.set("this", exp.to_identifier(stored[column.name], quoted=True))
        del table.meta[BY_REGISTERED_NAME]
        table.meta[BY_STORED_NAME] = True
    return found


def _class_by_registered_name(body: str, gov: "GovernanceContext") -> "exp.Expr":
    """A Class's ``body``, which names its tables' columns as they are stored, reading each table by
    its registered names where a stored name is the one another column is registered by: a table
    read there is read by that name first."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.stage2 import exposed_names  # noqa: PLC0415
    from provisa.compiler.view_expand import BY_REGISTERED_NAME, parsed_view  # noqa: PLC0415

    tree = parsed_view(body)
    for table in tree.find_all(exp.Table):
        table_id = table_id_of(table, gov.table_map)
        if table_id is None:
            continue
        exposed = exposed_names(gov, table_id)
        taken = {name.lower(): stored for stored, name in exposed.items()}
        for column in _columns_read(table):
            if taken.get(column.name.lower(), column.name) != column.name:
                column.set("this", exp.to_identifier(exposed[column.name], quoted=True))
        table.meta[BY_REGISTERED_NAME] = True
    return tree


def _give_what_is_read(tree: "exp.Expr") -> None:
    """Leave each view of ``tree`` read by its stored names under its own rules the columns the
    statement reads of it, IN PLACE: one its SQL reads of a table that does not serve it to the
    reader is not there to give, and fails only a statement that reads it."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.view_expand import BY_STORED_NAME  # noqa: PLC0415

    for relation in [s for s in tree.find_all(exp.Select) if s.meta.get(_GIVES_WHAT_IS_READ)]:
        derived = relation.find_ancestor(exp.Subquery)
        while derived is not None and not derived.meta.get(BY_STORED_NAME):
            derived = derived.find_ancestor(exp.Subquery)
        assert derived is not None  # view_expand._Expansion._finish
        read = {column.name for column in _columns_read(derived)}
        if not any(item.alias_or_name in read for item in relation.expressions):
            # A read of its rows alone names none of them.
            read = {relation.expressions[0].alias_or_name}
            rows = exp.alias_(exp.Literal.number(1), *read, quoted=True)
            relation.set("expressions", [rows])
        given = relation.find_ancestor(exp.Select)
        assert given is not None  # _give_stored_names
        for select in (relation,) if given.is_star else (given, relation):
            kept = [item for item in select.expressions if item.alias_or_name in read]
            select.set("expressions", kept)


def _registered_view_name(view: str, gov: "GovernanceContext") -> str | None:
    """A name the reader's table map holds for the registered table stored as the view keyed
    ``view`` (``schema.name``, ``stage2.view_table_id``): the bare name when it is that table's,
    else :func:`_qualified_view_name`. None when no registered table is stored as it."""
    from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415
    from provisa.compiler.view_expand import view_table  # noqa: PLC0415

    table_id = view_table_id(view, gov.table_map)
    if table_id is None:
        return None
    if gov.table_map.get(view_table(view)) == table_id:
        return view_table(view)
    return _qualified_view_name(view, table_id, gov.table_map)


def _qualified_view_name(view: str, table_id: int, table_map: Mapping[str, int]) -> str:
    """A qualified name ``table_map`` gives the registered table ``table_id`` stored as the view
    keyed ``view``: that key, its stored name, unless the key is another table's served name
    (REQ-1366); then its catalog-physical name, which only a view the reader's compilation context
    holds has, and only such a view loses its stored name to another (``stage2.view_table_ids``)."""
    if table_map.get(view) == table_id:
        return view
    (named,) = (
        name
        for name, held in table_map.items()
        if held == table_id and name.partition(".")[2] == view
    )
    return named


def view_statement(view: str, table_id: int, table_map: Mapping[str, int]) -> "exp.Select":
    """``SELECT *`` of the view keyed ``view``, stored as the registered table ``table_id``
    (``stage2.view_table_ids``), by a name the reader's ``table_map`` gives that table."""
    from sqlglot import exp  # noqa: PLC0415

    return exp.select("*").from_(_view_relation(_qualified_view_name(view, table_id, table_map)))


def _view_relation(named: str) -> "exp.Table":
    """The table reference reading the qualified ``named`` (``[catalog.]schema.name``)."""
    from sqlglot import exp  # noqa: PLC0415

    *qualifiers, name = named.split(".")
    catalog, schema = [None, None, *qualifiers][-2:]
    return exp.table_(name, db=schema, catalog=catalog, quoted=True)


def _said_names(row: dict) -> set[str]:
    """Every name a view's SQL could give the registered table ``row``: its table name and alias,
    bare and qualified by its domain or its schema — the one rule a served table and a withdrawn
    one are named by (:mod:`provisa.compiler.naming`)."""
    from provisa.compiler.naming import (  # noqa: PLC0415
        apply_sql_name,
        semantic_relation_names,
        stored_relation_names,
    )

    domain, name, alias = row["domain_id"], row["table_name"], row.get("alias")
    said = {name, *stored_relation_names(domain, row["schema_name"], name)}
    for semantic in {apply_sql_name(alias or name), alias}:
        if semantic:
            said.update(semantic_relation_names(domain, semantic))
    return said


def require_inputs_in_service(view_sql: str, state: Any) -> None:
    """REQ-1921: a view's inputs are in service for its readers. A view is answered from the
    tables its SQL names; one of them withdrawn is offered to no reader -- through a view either.
    Raises :class:`TableIsWithdrawn` naming it. The view stays as it is: it is answered again
    once its input is put back.

    A name a table in service also answers to is that table's."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.definitions import TableIsWithdrawn  # noqa: PLC0415
    from provisa.compiler.view_expand import parsed_view  # noqa: PLC0415

    withdrawn = state.role_build_inputs["withdrawn_tables"]
    if not withdrawn:
        return
    served: set[str] = set()
    for row in state.tables:
        served |= _said_names(row)
    out_of_service = {
        said: row["table_name"] for row in withdrawn for said in _said_names(row) - served
    }
    for table in parsed_view(view_sql).find_all(exp.Table):
        qualified = f"{table.db}.{table.name}" if table.db else table.name
        if qualified in out_of_service:
            raise TableIsWithdrawn(out_of_service[qualified])


def require_inputs_registered(
    view_sql: str, commands: Mapping[str, dict], gov: "GovernanceContext"
) -> None:
    """Every unqualified name left in a view's definition is a registered table's. Definitions
    are read with the names the model has qualified (:func:`_definitions`), so one left bare is
    the model's under no one table: it is refused here, in the words a statement naming no
    registered table is (V006), before it is read into the reader's statement -- where the
    reader's temporary table, or a CTE of that name, would be taken for it."""
    from provisa.compiler.cte_utils import names_a_cte_in_scope  # noqa: PLC0415
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.sql_validator import command_table_arguments  # noqa: PLC0415
    from provisa.compiler.view_expand import parsed_view  # noqa: PLC0415
    from sqlglot import exp  # noqa: PLC0415

    named: list[exp.Table] = []
    for table in parsed_view(view_sql).find_all(exp.Table):
        if isinstance(table.this, exp.Anonymous):
            command = commands.get(table.this.name.lower())
            named += [] if command is None else command_table_arguments(table, command)
        elif isinstance(table.this, exp.Identifier) and not names_a_cte_in_scope(table):
            named.append(table)
    for table in named:
        if not table.db and table_id_of(table, gov.table_map) is None:
            raise PermissionError(f"[V006] Relation {table.name!r} is not a registered table")


def require_inputs_reached(view_sql: str, gov: "GovernanceContext") -> None:
    """Through a view a reader sees only what it could see in the view's inputs — and a table
    of which it may read nothing, it does not read through a view either. Governing the view's
    body for such a reader removes every column of that table, which leaves a statement the
    engine can only fail. So it is refused here, where the body is chosen, naming the table, in
    the words a statement that names a table outside the role's reach is refused with
    (``pgwire._pipeline``, V000).

    Judged from the reader's own governance context: a table it holds with no visible column,
    and that publishes none to it (REQ-1959). A table the reader sees some columns of is
    governed as ever — the hidden ones removed."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.compiler.view_expand import parsed_view  # noqa: PLC0415

    tree = parsed_view(view_sql)
    for table in tree.find_all(exp.Table):
        named = f"{table.db}.{table.name}" if table.db else table.name
        table_id = table_id_of(table, gov.table_map)
        if table_id is None or table_id in gov.public_tables:
            continue
        if gov.visible_columns.get(table_id) == frozenset():
            raise PermissionError(f"[V000] Table {named!r} not accessible for role {gov.role_id!r}")


def _bitemporal_reads(state: Any) -> dict:
    """The bitemporal views (REQ-1163): each answered from its own append log, whose entry in the
    view map is the reconstruction over that log, not the view's definition."""
    return getattr(state, "bitemporal_view_reads", None) or {}


def _stored_reads(state: Any) -> set[str]:
    """The views that apply a column transform (REQ-2131) or call a code command (REQ-2249): each
    answered from its stored table, whose entry in the view map reads it, since its outputs exist
    nowhere else."""
    return getattr(state, "stored_view_reads", None) or set()


def read_from_store(view: str, state: Any) -> bool:
    """Whether the view keyed ``view`` is read from its stored table alone."""
    return view in _stored_reads(state)


def _owned_reads(state: Any) -> set[str]:
    """REQ-2282: the stored views a domain owns -- its library documents and sections
    (``reference_library.domain_tables``) -- among the stored views: each read from its stored
    table as a table of the domain, under its own rules alone. Its definition reads the library's
    system tables, which it is built from as the system; nothing of them is a reader's to judge,
    and no rule on them is carried to its rows."""
    return getattr(state, "owned_view_reads", None) or set()


def _own_rules(state: Any) -> set[str]:
    """REQ-1922: the views declared materialized that have rules of their own
    (``source_rules.judged_by_their_own``): each is judged as the table it is, by its own
    domain, column visibility, masks and row rules. The rules on what it is built from are not its
    readers'."""
    return getattr(state, "own_rules_views", None) or set()


def lands_stored_read(
    semantic_sql: str, transforms: Collection[str], code_commands: Collection[str]
) -> bool:
    """Whether a view of ``semantic_sql`` is landed and read only from its stored table: it
    applies one of the column ``transforms`` (REQ-2131), or reads a call of one of the
    ``code_commands`` (REQ-2249) -- a code resolver's bridge among them. Such a view's command
    runs when it is built, never when it is read, and it is secured as the table it is; the
    V-rules judge its definition for each reader, the command's table arguments as its inputs
    (``sql_validator.view_command``)."""
    import sqlglot  # noqa: PLC0415

    from provisa.codesource.columns_fold import called, mentions  # noqa: PLC0415
    from provisa.mv.view_inputs import calls_command  # noqa: PLC0415

    if mentions(semantic_sql, transforms):
        # REQ-913: admin-rule -- the view's definition as its administrator wrote it, read once.
        tree = sqlglot.parse_one(semantic_sql, read="postgres")
        if called(tree, transforms):
            return True
    return calls_command(semantic_sql, code_commands)


def _answered_after_governance(
    view: str, view_sql_map: dict[str, str], state: Any, gov: "GovernanceContext"
) -> bool:
    """Whether ``view`` keeps its reference through governance, its body put in at optimization:
    its region's copy; a bitemporal view, current or as of a time -- its rows are what its own
    append log reconstructs, never a reading of its inputs; or a materialized view whose build is
    fresh and which the reader sees whole (for that reader, governing its SQL changes nothing)."""
    if _home_copy(view, state) is not None:
        return True
    if view in _bitemporal_reads(state):
        return True
    if view in _stored_reads(state):
        return True  # REQ-2131: its outputs are its stored table's alone
    # Only while its stored rows are fresh: a view whose build is not is read through its own
    # SQL, expanded into the statement and governed with it, so every table it reads is read as
    # a direct statement reads it (a search table under its arguments among them).
    return _stored_rows(view, state) is not None and sees_everything(
        view, view_sql_map, gov, lowered_view_catalog(state)
    )


def view_names(
    view_sql_map: Mapping[str, str], table_map: Mapping[str, int]
) -> dict[str, str | None]:
    """Each qualified name governance resolves a view's registered table by, other than the view's
    key, to that key: its domain's name and its semantic name's (``schema.name``), which a
    statement not yet lowered to the stored names calls it by, and its catalog-physical name
    (``catalog.schema.name``). Every other table's catalog-physical name maps to None: under its
    catalog the name is that table, though its ``schema.name`` is a view's -- governance reads a
    catalog-qualified reference by that name first (``naming.table_id_of``). Read from the reader's
    ``table_map`` -- the names governance itself reads the reference by -- so a name is the view's
    exactly when governance would read it as the view's table. A view's key, or its table name
    bare, that names another table (its served name, which wins, REQ-1366) maps to None: under it
    that table is read, not the view; and a view's bare served name maps to it."""
    from provisa.compiler.stage2 import view_table_ids  # noqa: PLC0415
    from provisa.compiler.view_expand import view_table  # noqa: PLC0415

    ids = {own: view for view, own in view_table_ids(table_map, view_sql_map).items()}
    bare = {view_table(view) for view in view_sql_map}
    names: dict[str, str | None] = {}
    for name, table_id in table_map.items():
        if name in view_sql_map:
            if ids.get(table_id) != name:
                names[name] = ids.get(table_id)
            continue
        dots = name.count(".")
        if dots == 0 and (table_id in ids or name in bare):
            names[name] = ids.get(table_id)
        elif dots == 1 and table_id in ids:
            names[name] = ids[table_id]
        elif dots == 2:
            names[name] = ids.get(table_id)
    return names


def views_read(
    tree: "exp.Expr", view_sql_map: dict[str, str], names: ViewNames | None = None
) -> dict[str, str]:
    """Every view the statement ``tree`` reads, directly or through another view, with its SQL;
    ``names``, each view's other qualified names (:func:`view_names`). A column named like a view
    (a shared dimension is named for its column, REQ-413) is not a read of it."""
    return _views_read_here(tree, view_sql_map, set(), names)


def _views_read_here(
    tree: "exp.Expr",
    view_sql_map: dict[str, str],
    home_copies: set[str],
    names: ViewNames | None,
) -> dict[str, str]:
    """``views_read`` stopping at a view in ``home_copies`` (another region keeps it): what its
    SQL reads is read there."""
    from provisa.compiler.view_expand import parsed_view, read_views, readable_view  # noqa: PLC0415

    read: dict[str, str] = {}
    # The statement is read as it is, never changed here (REQ-913).
    pending = [tree]
    while pending:
        here = pending.pop()
        for view in sorted(read_views(here, view_sql_map, names=names) - read.keys()):
            read[view] = view_sql_map[view]
            readable_view(read[view])  # one whose names cannot be bound is refused here
            if view not in home_copies:
                pending.append(parsed_view(view_sql_map[view]))
    return {view: read[view] for view in view_sql_map if view in read and view not in home_copies}


def semantic_trees(
    tree: "exp.Expr",
    view_sql_map: dict[str, str],
    state: Any,
    gov: "GovernanceContext",
) -> "tuple[exp.Expr, exp.Expr] | None":  # REQ-913
    """The statement ``tree`` -- read as the validator reads it (``sql_validator.READ``), read
    and never changed here -- as ONE semantic statement for governance: ``(governed,
    validated)``, each a new tree; None when it reads no view, so both are ``tree`` itself.

    ``governed`` has every view it reads, directly or through another view, replaced by its SQL
    with the view table's own rules on top -- except a view answered after governance, which stays
    the registered table it is. ``validated`` has those expanded too: the V-rules judge every
    table and every join any view reads, for this reader. A bitemporal view is judged by its
    definition there, the tables and joins it reads: its entry in the view map is a reading of its
    own log, which is no relation a reader could name. A view another region keeps is not: it is
    read from its copy there, its inputs are not read here, and its own rules are what a reader
    is held to (REQ-1921) -- it stays the registered table it is in both."""
    from provisa.compiler.served_statements import refuse_standing_pivots  # noqa: PLC0415
    from provisa.compiler.view_expand import expanded_statement  # noqa: PLC0415
    from provisa.pgwire._pipeline import view_commands  # noqa: PLC0415

    commands = view_commands(state)
    names = view_names(view_sql_map, gov.table_map)
    ruled = _ruled_classes(tree, gov)
    definitions = _class_bodies(tree, _definitions(view_sql_map, state), state, gov)
    # REQ-2282, REQ-1922: an owned view, and one declared materialized, is held like another
    # region's copy: the registered table it is, in both statements, its inputs not read here.
    read = views_read(tree, definitions, names)
    if not read:
        # REQ-2403: a statement that reads no view is governed and judged as it is: neither
        # expansion below would read one, so no copy of it is made only to be dropped.
        if not ruled:
            return None
        held = tree.copy()
        _hold_to_class_rules(held, ruled, len(_class_reads(tree, ruled)), state, gov)
        return held, tree.copy()
    owned = _owned_reads(state) | _own_rules(state)
    home_copies = {view for view in read if _home_copy(view, state) or view in owned}
    here: dict[str, str] = {}
    for view, view_sql in _views_read_here(tree, definitions, home_copies, names).items():
        refuse_standing_pivots(view_sql)
        require_inputs_in_service(view_sql, state)
        require_inputs_registered(view_sql, commands, gov)
        if not _answered_after_governance(view, view_sql_map, state, gov):
            require_inputs_reached(view_sql, gov)
            here[view] = view_sql
    unruled: dict[str, str | exp.Expr] = {}
    # REQ-2515: what a GRAPH_TABLE and a Class read of a view, which they name columns of by the
    # model: each by the name the view's SQL gives it, so none is taken for another's.
    reading = tree.copy()
    read_so = _read_by_stored_name(reading, here, names, gov)
    classes = _classes(state)
    for view, view_sql in here.items():
        body: str | exp.Expr = view_sql
        if view in classes:
            body = _class_by_registered_name(view_sql, gov)
            read_so |= _read_by_stored_name(body, here, names, gov)
        unruled[view] = body
    asked, by_body = _asked_in_clear(reading, unruled, definitions, names, state, gov)
    bodies = {
        view: _with_own_rules(view, body, gov, asked, by_body.get(view, ()))
        for view, body in unruled.items()
    }
    by_stored_name = {
        view: _with_own_rules(
            view, unruled[view], gov, asked, by_body.get(view, ()), by_stored_name=True
        )
        for view in read_so
    }
    # Every view marked where it is expanded, in the statement governed and the one validated:
    # governance reads a marked body as the administrator's (REQ-039: its select lists are judged
    # against the reader, its other clauses may read what the reader is not served) and removes
    # the marks; the guard reads each as the view it is (provisa.compiler.join_guard).
    # Each expansion changes the tree it is given in place: the statement's own is read, never
    # changed (REQ-913), so each is given a copy.
    marked = expanded_statement(
        reading,
        bodies,
        mark=True,
        views=definitions,
        names=names,
        by_stored_name=by_stored_name,
    )
    if marked is not None:
        _name_what_a_pattern_reads(marked)
    # ``reading``, not ``tree``: it holds what was answered of a view that is not expanded (REQ-259).
    governed = reading if marked is None else marked
    judged = {view: body for view, body in definitions.items() if view not in home_copies}
    judging = governed.copy()
    _read_by_stored_name(judging, judged, names, gov)
    validated = expanded_statement(judging, judged, mark=True, views=definitions, names=names)
    if marked is None and validated is None and not ruled:
        return None
    if validated is None:
        validated = governed.copy()
    governed = governed.copy() if marked is None else marked
    _hold_to_class_rules(governed, ruled, len(_class_reads(tree, ruled)), state, gov)
    _give_what_is_read(governed)
    return governed, validated


def _asked_in_clear(
    statement: "exp.Expr",
    expanded: dict[str, "str | exp.Expr"],
    definitions: Mapping[str, str],
    names: "ViewNames",
    state: Any,
    gov: "GovernanceContext",
) -> "tuple[Mapping[int, Collection[str]], Mapping[str, Collection[str]]]":  # REQ-259
    """Which rows of a view read a column in clear, where ``statement`` asks it
    (``compiler.in_clear``): answered down to the tables the view reads (``mv.view_in_clear``),
    IN PLACE in ``statement`` and in the bodies ``expanded`` puts into it. What is the same for
    every row is written so. What depends on the row the view's body carries: returned are the
    columns so asked of each view, by table id, and by view those its body answers for its inputs.
    A statement that asks nothing changes in nothing."""
    from provisa.compiler.in_clear import asked_of, read_carried, settle  # noqa: PLC0415
    from provisa.compiler.stage2 import view_table_ids  # noqa: PLC0415
    from provisa.compiler.view_expand import view_table  # noqa: PLC0415
    from provisa.mv.item_names import expands_items  # noqa: PLC0415
    from provisa.mv.plain_form import Reading, require_plain  # noqa: PLC0415
    from provisa.mv.transform_view_rules import (  # noqa: PLC0415
        named_lineage,
        read_lineage,
        tables_read,
    )
    from provisa.mv.view_in_clear import ThroughViews  # noqa: PLC0415
    from provisa.pgwire._pipeline import view_commands  # noqa: PLC0415

    if not asked_of(statement, gov):
        return {}, {}
    ids = view_table_ids(gov.table_map, definitions)
    views = {table_id: view for view, table_id in ids.items()}
    commands, owned = view_commands(state), _owned_reads(state) | _own_rules(state)
    under_masks = {v for v in _stored_views(state) if _home_copy(v, state) is None}
    histories = _bitemporal_reads(state)

    @functools.cache
    def lineage(view: str) -> "Mapping[str, frozenset[tuple[int, str]]] | None":
        if view in bodies:
            return named_lineage(ids[view], bodies[view], gov, state, commands)
        if view not in under_masks:
            return None
        build = build_of(view, state)
        if build is None:
            raise RuntimeError(f"stored view {view!r} has no build registered")
        expands = expands_items(build.read_sources, state)
        # As the read itself judges it: a definition it refuses this reader is refused here.
        reading = Reading(
            gov, state, ids[view], definitions, commands, _written_from(view, state),
            view in histories, expands,
        )  # fmt: skip
        return read_lineage(
            ids[view],
            definitions[view],
            gov,
            state,
            definitions,
            commands,
            bodies=require_plain(view_table(view), definitions[view], reading),
            expands=expands,
        )

    def behind(view: str) -> set[int]:
        return tables_read(definitions[view], gov.table_map, definitions, commands, owned)

    # As the views' SQL stands now: what it is given to carry below is none of it.
    bodies = dict(expanded)
    through = ThroughViews(gov, {**definitions, **bodies}, names, set(bodies), lineage, behind)

    def answer(table_id: int, physical: str) -> bool | None:
        # A table that is no view is governance's to answer, where it reads it.
        return through.answer(views[table_id], physical) if table_id in views else None

    settle(statement, gov, answer)
    asked: dict[int, set[str]] = {}
    by_body: dict[str, set[str]] = {}
    pending = [asked_of(statement, gov)]
    while pending:
        for table_id, columns in pending.pop().items():
            view = views.get(table_id)
            if view not in expanded or columns <= asked.get(table_id, set()):
                continue
            asked.setdefault(table_id, set()).update(columns)
            of_inputs = {c for c in asked[table_id] if through.body(view, c) is not True}
            if of_inputs:
                by_body[view] = of_inputs
                body = expanded[view] = through.carrying(view, of_inputs)
                pending.append(asked_of(body, gov))
    for tree in (statement, *(expanded[view] for view in by_body)):
        read_carried(tree, gov, asked)  # pyright: ignore[reportArgumentType]  # carrying's trees
    return asked, by_body


def expanded_views(marked: "exp.Expr", table_map: Mapping[str, int]) -> tuple[int, ...]:
    """The registered tables of the views ``marked`` -- a statement :func:`semantic_trees`
    governs -- reads through their expansion, a view nested in another's body among them: each is
    read, though the statement no longer names it (REQ-2099: a relationship whose source is one
    feeds the code table the statement joins). ``table_map``: the reader's, by which governance
    reads the view's registered table. A view no registered table is stored under for the reader
    is no table a relationship names, and is not among them."""
    import sqlglot.expressions as exp  # noqa: PLC0415

    from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415
    from provisa.compiler.view_expand import marked_view  # noqa: PLC0415

    ids: list[int] = []
    # REQ-913: the statement is a tree, walked and never changed.
    for sub in marked.find_all(exp.Subquery):
        view = marked_view(sub.alias)
        table_id = None if view is None else view_table_id(view, table_map)
        if table_id is not None and table_id not in ids:
            ids.append(table_id)
    return tuple(ids)


def tables_behind(
    tree: "exp.Expr", view_sql_map: dict[str, str], state: Any, gov: "GovernanceContext"
) -> set[int]:  # REQ-203
    """Every registered table the rows of the views ``tree`` reads come from, and those views' own
    tables, whether a view is answered from its stored rows, another region's copy or its inputs:
    what a policy that covers a table covers through a view of it. A table a view's code command
    is given is one of them, as it is for the reader's rules (``transform_view_rules.tables_read``,
    REQ-2249). An owned view is a table of its domain, whose inputs are the system's (REQ-2282)."""
    from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415
    from provisa.compiler.view_expand import read_views  # noqa: PLC0415
    from provisa.mv.transform_view_rules import tables_read  # noqa: PLC0415
    from provisa.pgwire._pipeline import view_commands  # noqa: PLC0415

    definitions = _definitions(view_sql_map, state)
    names = view_names(view_sql_map, gov.table_map)
    owned, commands = _owned_reads(state), view_commands(state)
    behind: set[int] = set()
    for view in read_views(tree, definitions, names=names) - owned:
        if (own := view_table_id(view, gov.table_map)) is not None:
            behind.add(own)
        behind |= tables_read(definitions[view], gov.table_map, definitions, commands, owned)
    return behind


def tables_copied_behind(
    table_ids: Collection[int], view_sql_map: dict[str, str], state: Any, gov: "GovernanceContext"
) -> set[int]:  # REQ-203
    """Every registered table the values of the entity tables among ``table_ids`` were copied from
    (``entities.governance.tables_copied``, REQ-2281), one that is a view with the tables behind
    it."""
    from provisa.entities.governance import tables_copied  # noqa: PLC0415

    found: set[int] = set()
    pending = tables_copied(table_ids, state)
    while pending:
        found |= pending
        behind = views_behind(pending, view_sql_map, state, gov)
        pending = (behind | tables_copied(behind, state)) - found
    return found


def views_behind(
    table_ids: Collection[int], view_sql_map: dict[str, str], state: Any, gov: "GovernanceContext"
) -> set[int]:  # REQ-203
    """Every registered table the rows of the views among ``table_ids`` come from, those views'
    own tables among them (:func:`tables_behind`): what a read of them named by id, with no
    statement of its own, reads."""
    from provisa.compiler.stage2 import view_table_ids  # noqa: PLC0415

    behind: set[int] = set()
    for view, own in view_table_ids(gov.table_map, view_sql_map).items():
        if own in table_ids:
            behind |= tables_behind(
                view_statement(view, own, gov.table_map), view_sql_map, state, gov
            )
    return behind


def statement_as_read(
    tree: "exp.Expr", view_sql_map: dict[str, str], state: Any, gov: "GovernanceContext"
) -> "exp.Expr":  # REQ-913
    """The statement ``tree`` with every view it reads replaced by its definition, whoever reads
    it: all a statement touches, read before anything judges a view for its reader (REQ-2219). A
    new tree; ``tree`` itself, read and never changed, when it reads no view. A view another region
    keeps stays: its inputs are not read here. ``gov``: the reader's context, whose names for each
    view are read as the view (:func:`view_names`)."""
    from provisa.compiler.view_expand import expanded_statement  # noqa: PLC0415

    names = view_names(view_sql_map, gov.table_map)
    definitions = _definitions(view_sql_map, state)
    # REQ-2282: an owned view's rows are its stored table's; it touches no system table for a
    # reader. REQ-1922: nor does a view judged by its own rules touch what it is built from.
    owned = _owned_reads(state) | _own_rules(state)
    home_copies = {
        view
        for view in views_read(tree, definitions, names)
        if _home_copy(view, state) or view in owned
    }
    replaced = {view: body for view, body in definitions.items() if view not in home_copies}
    reading = tree.copy()
    _read_by_stored_name(reading, replaced, names, gov)
    expanded = expanded_statement(
        reading,
        replaced,
        views=definitions,
        names=names,
    )
    # A statement that reads no view is handed back as it came.
    return tree if expanded is None else expanded


def classes_read(tree: "exp.Expr", gov: "GovernanceContext") -> dict[str, int]:  # REQ-2515
    """The ontology Classes, ruled or not, whose rows of one table a GRAPH_TABLE in ``tree`` reads
    (``ontology_classes.IN_CLASS``): view key -> table id. Read before a view of ``tree`` is
    replaced by its SQL."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.ontology_classes import IN_CLASS  # noqa: PLC0415
    from provisa.compiler.stage2 import view_table_id  # noqa: PLC0415

    read: dict[str, int] = {}
    for table in tree.find_all(exp.Table):
        view = table.meta.get(IN_CLASS)
        if view is None:
            continue
        class_id = view_table_id(view, gov.table_map)
        if class_id is None:
            raise PermissionError(f"[V001] {view!r} is not accessible to this role")
        read[view] = class_id
    return read


def _ruled_classes(tree: "exp.Expr", gov: "GovernanceContext") -> dict[str, int]:  # REQ-2515
    """Those of :func:`classes_read` with a row rule for this reader."""
    ruled: dict[str, int] = {}
    for view, class_id in classes_read(tree, gov).items():
        if any(masked == class_id for masked, _column in gov.masking_rules):
            # A column's mask is its table's (REQ-2163): the model gives a Class none of its own,
            # and one would not be read here, where the table's own columns are.
            raise PermissionError(f"[V001] {view!r} is masked for this role: read it alone")
        if class_id in gov.rls_rules:
            ruled[view] = class_id
    return ruled


def _class_reads(tree: "exp.Expr", ruled: Mapping[str, int]) -> "list[exp.Table | exp.Subquery]":
    """Each item of ``tree`` read for its rows in a Class of ``ruled``: a table, or the derived table
    a view was expanded to (``view_expand``)."""
    import sqlglot.expressions as exp  # noqa: PLC0415

    from provisa.compiler.ontology_classes import IN_CLASS  # noqa: PLC0415

    items = tree.find_all(exp.Table, exp.Subquery)
    return [item for item in items if item.meta.get(IN_CLASS) in ruled]


def _hold_to_class_rules(
    tree: "exp.Expr", ruled: Mapping[str, int], count: int, state: Any, gov: "GovernanceContext"
) -> None:  # REQ-2515
    """Hold each table or view of ``tree`` read for its rows in a Class of ``ruled`` to the Class's
    row rule too, beside its own, IN PLACE. ``count``: how many the statement reads so; ``tree`` is
    refused where it holds another number of them.

    The rule is read over the Class's columns as the Class gives them on a row of the table: masked
    where the reader is served the column masked, null where it is not served it. It is governance's
    own, as the table's is, so it is put in the statement governed and in no statement judged; and
    it stands beside the table, which the statement's joins still read by its real keys."""
    import sqlglot.expressions as exp  # noqa: PLC0415

    from provisa.compiler.ontology_classes import IN_CLASS, member_value  # noqa: PLC0415
    from provisa.compiler.stage2 import (  # noqa: PLC0415
        _table_id_for_node,
        as_governance_own,
        exposed_names,
        view_table_id,
    )
    from provisa.compiler.view_expand import expanded_view  # noqa: PLC0415
    from provisa.compiler.write_admission import over_target  # noqa: PLC0415

    def on_the_row(
        node: exp.Expr, view: str, table_id: int, alias: str, names: Mapping[str, str]
    ) -> exp.Expr:
        if not isinstance(node, exp.Column) or node.table != alias:
            return node
        if all(node.name != c["column_name"] for c in state.class_tables[view]["columns"]):
            raise PermissionError(
                f"[V006] {view!r} cannot be read: its row rule for this role names a column the "
                "Class does not have"
            )
        served = gov.visible_columns[table_id]
        value = member_value(
            state.class_tables[view],
            table_id,
            node.name,
            lambda stored: served is None or stored in served,
        )
        for column in list(value.find_all(exp.Column)):
            # A view's SQL in place of it gives its columns by their stored names.
            named = names.get(column.name, column.name)
            column.set("this", exp.to_identifier(named, quoted=True))
            column.set("table", exp.to_identifier(alias, quoted=True))
        return value

    reads = _class_reads(tree, ruled)
    if len(reads) != count:
        raise PermissionError(
            f"[V001] the row rules of {', '.join(sorted(ruled))} cannot be applied"
        )
    for table in reads:
        view = table.meta[IN_CLASS]
        table_id = (
            view_table_id(expanded_view(table), gov.table_map)
            if isinstance(table, exp.Subquery)
            else _table_id_for_node(table, gov)
        )
        select = table.find_ancestor(exp.Select)
        assert table_id is not None and select is not None  # an item of a pattern's own FROM
        class_id = ruled[view]
        row = exp.table_(table.alias, quoted=True)  # over_target reads the row's name alone
        rule = over_target(gov, class_id, gov.rls_rules[class_id], row)
        names = {} if isinstance(table, exp.Subquery) else exposed_names(gov, table_id)
        held = exp.paren(rule.transform(on_the_row, view, table_id, table.alias, names), copy=False)
        select.where(as_governance_own(held), copy=False)


def _classes(state: Any) -> Mapping[str, Any]:
    """The ontology Classes of the model ``state`` holds, by view key: none before one is built."""
    return getattr(state, "class_tables", None) or {}


def _class_bodies(
    tree: "exp.Expr", definitions: dict[str, str], state: Any, gov: "GovernanceContext"
) -> dict[str, str]:
    """``definitions`` with each Class table ``tree`` reads given the body made for this reader
    (REQ-2163): a branch for each of its tables the reader is served a column of, each column it
    is not served there read as null (provisa.compiler.ontology_classes.reader_tree). Lowered to
    the physical plan as every view's entry is, once per reader's visibility of its tables."""
    classes = _classes(state)
    names = view_names(definitions, gov.table_map)
    read = [view for view in views_read(tree, definitions, names) if view in classes]
    if not read:
        return definitions
    from provisa.compiler.ontology_classes import reader_tree  # noqa: PLC0415
    from provisa.compiler.sql_rewrite import lowered_to_catalog_physical  # noqa: PLC0415

    bodies = dict(definitions)
    for view in read:
        row = classes[view]
        seen = tuple(
            (b["table_id"], gov.visible_columns[b["table_id"]]) for b in row["class_bindings"]
        )
        memo = state.class_bodies
        key = (view, seen)
        if key not in memo:
            served = dict(seen)
            memo[key] = lowered_to_catalog_physical(
                reader_tree(row, served.__getitem__), state.view_context
            ).sql(dialect="postgres")
        bodies[view] = memo[key]
    return bodies


class _Definitions(dict[str, str]):
    """Each view's definition by its key. One that has none to read (``refused``, with why: its
    build is not registered, or a name in it is several tables') is named here: a statement that
    reads it is refused with that, and no other statement is."""

    def __init__(self, definitions: Mapping[str, str], refused: Mapping[str, Exception]) -> None:
        super().__init__(definitions)
        self._refused = refused

    def __getitem__(self, view: str) -> str:
        if view in self._refused:
            raise self._refused[view]
        return super().__getitem__(view)

    def of(self, views: Collection[str]) -> "_Definitions":
        """Those of ``views`` alone."""
        return _Definitions(
            {view: sql for view, sql in self.items() if view in views}, self._refused
        )


def _definitions(view_sql_map: dict[str, str], state: Any) -> dict[str, str]:
    """Each view's definition: its entry in the view map, but a bitemporal view's own SQL (its
    materialized view's ``semantic_sql``) in place of the reading of its log, and a view applying
    a column transform's in place of the reading of its stored table (REQ-2131). Each names its
    tables as the model does, whoever reads it: a view map's entry is lowered when the model is
    built, and a build's SQL is resolved here (``view_inputs.model_definition``)."""
    read_from_store = _bitemporal_reads(state) or _stored_reads(state)
    return _built_definitions(view_sql_map, state) if read_from_store else view_sql_map


def _built_definitions(view_sql_map: dict[str, str], state: Any) -> _Definitions:
    """:func:`_definitions` where some view is read from its store: its build's SQL for each."""
    from provisa.compiler.view_expand import RefusedView, lowered_view  # noqa: PLC0415
    from provisa.mv.view_inputs import InputUnresolved, model_definition  # noqa: PLC0415
    from provisa.pgwire._pipeline import view_commands  # noqa: PLC0415

    definitions = dict(view_sql_map)
    refused: dict[str, Exception] = {}
    commands = view_commands(state)
    for view in (*_bitemporal_reads(state), *_stored_reads(state)):
        if isinstance(view_sql_map.get(view), RefusedView):
            continue  # REQ-2320: refused by the model build, whatever its rows hold
        mv = build_of(view, state)
        if mv is None or mv.semantic_sql is None:
            kind = "bitemporal view" if view in _bitemporal_reads(state) else "view"
            refused[view] = RuntimeError(f"{kind} {view!r} has no definition registered")
            continue
        sql = mv.semantic_sql.rstrip().rstrip(";")
        if view in _owned_reads(state):
            definitions[view] = sql  # REQ-2282: Provisa's own, over its system tables
            continue
        if (named := names_stored(mv, state)) is not None:
            sql = named.text
        try:
            definitions[view] = lowered_view(
                view,
                sql,
                functools.partial(
                    model_definition, view, ctx=state.view_context, commands=commands
                ),
            )
        except InputUnresolved as unresolved:
            refused[view] = unresolved
    return _Definitions(definitions, refused)


def names_stored(
    mv: "MVDefinition", state: Any, read_sources: Collection[str] | None = None
) -> "StoredNames | None":
    """REQ-2131: the names the computed columns of ``mv`` that say none are stored under
    (``item_names.stored_names``), one result for its build, its readers' rules and its version;
    None where every column says its own, for a view not read from its stored rows alone, and for
    one built on PostgreSQL alone, which gives each its name itself. ``read_sources``: the sources
    it reads, where the model being built has not stated them on it yet."""
    import sqlglot  # noqa: PLC0415

    from provisa.compiler.sql_rewrite import context_derived  # noqa: PLC0415
    from provisa.compiler.sql_validator import READ  # noqa: PLC0415
    from provisa.mv.item_names import expands_items, stored_names  # noqa: PLC0415
    from provisa.pgwire._pipeline import view_commands  # noqa: PLC0415

    sql = mv.semantic_sql
    if sql is None or mv.view in _owned_reads(state):
        return None
    transforms, commands = getattr(state, "column_transforms", None) or {}, view_commands(state)
    if (
        mv.bitemporal is None  # one withdrawn is in no map, and its log is still of its names
        and mv.view not in _bitemporal_reads(state)
        and mv.view not in _stored_reads(state)
        and not lands_stored_read(sql, transforms, commands)
    ):
        return None
    if not expands_items(mv.read_sources if read_sources is None else read_sources, state):
        return None
    given = {
        kind: {
            name.lower(): tuple(c["name"] for c in held.get("output_columns") or [])
            for name, held in registered.items()
            if name.lower() in sql.lower()
        }
        for kind, registered in (("transforms", transforms), ("commands", commands))
    }
    key = ("names_stored", sql, *(tuple(sorted(names.items())) for names in given.values()))

    def found(model: Any) -> "StoredNames | None":
        # REQ-913: admin-rule the administrator's SQL, read once and its names kept by its text.
        return stored_names(
            sqlglot.parse_one(sql, read=READ),
            transforms,
            functools.partial(_names_in_model, model=model, commands=given["commands"]),
        )

    return context_derived(state.view_context, key, found)


def _names_in_model(
    table: "exp.Table", *, model: Any, commands: Mapping[str, Collection[str]]
) -> Collection[str] | None:
    """The names, published and stored, the model has the columns of ``table`` by; those of what a
    code command ``table`` calls returns; None for what is neither."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.sql_rewrite import physical_relations, tables_named  # noqa: PLC0415

    if isinstance(table.this, exp.Anonymous):
        return commands.get(table.this.name.lower())
    places = set(tables_named(model, table))
    if not places:
        return None
    ids = {table_id for table_id, place in physical_relations(model).items() if place in places}
    published = (*model.physical_to_sql.items(), *model.withheld_to_sql.items())
    return {
        said for (table_id, stored), name in published if table_id in ids for said in (stored, name)
    }


def defined_through(
    builds: "Collection[MVDefinition]", state: Any, *, rows: bool = False
) -> dict[str, str]:
    """A digest of each of ``builds``' definition as the model in force on ``state`` reads it, by
    its view's key: its SQL and the SQL of every view and Class it reads, directly or through
    another, lowered as each is read. It changes when any of them is defined otherwise, so rows
    built from one are not taken for the other's (``MVDefinition.through``).

    ``rows``: of what a build reading now would read. A nested view answered from its store alone
    (:func:`lands_stored_read`, or a bitemporal one) whose rows are not known to be of its own
    definition is told from one whose rows are."""
    from provisa.mv.view_rebuild import in_doubt  # noqa: PLC0415

    asked = {mv.view for mv in builds}
    marked = {
        view
        for view in (*_bitemporal_reads(state), *_stored_reads(state))
        if rows
        and view not in asked
        and (mv := build_of(view, state)) is not None
        and in_doubt(mv, state)
    }
    definitions, below = _read_through(builds, state, marked)
    held = [*builds, *(build_of(v, state) for v in frozenset().union(*below.values()) - asked)]
    named = {
        mv.view: names
        for mv in held
        if mv is not None and mv.view is not None and (names := names_stored(mv, state))
    }
    return _through(_own_definitions(builds, state, definitions), definitions, below, named)


def _through(
    own: Mapping[str, str],
    definitions: Mapping[str, str],
    below: Mapping[str, frozenset[str]],
    named: "Mapping[str, StoredNames]",
) -> dict[str, str]:
    """:func:`defined_through`, found. ``named``: the names given to the columns of each view that
    says not all of them. Rows stored under other names are of another definition: a rule read over
    a name would be read over another column's values."""
    through: dict[str, str] = {}
    for view, sql in own.items():
        said = [sql, *(f"{nested}\n{definitions[nested]}" for nested in sorted(below[view]))]
        said += [f"{v}\n{named[v].said}" for v in (view, *sorted(below[view])) if v in named]
        through[view] = hashlib.sha256("\0".join(said).encode()).hexdigest()
    return through


def restated(
    mvs: "Collection[MVDefinition]", state: Any
) -> tuple[dict[str, str], dict[str, frozenset[str]]]:
    """What the model in force on ``state`` gives each of ``mvs``: for each view's build, its
    :func:`defined_through` by its view's key; for every one, by its id, the sources it reads
    (REQ-1914): those of each table its SQL reads as lowered, down through every view and Class it
    reads, and a join pattern's inputs."""
    from provisa.compiler.naming import lowered_catalog  # noqa: PLC0415

    builds = [mv for mv in mvs if mv.view is not None and mv.semantic_sql]
    definitions, below = _read_through(builds, state)
    own = _own_definitions(builds, state, definitions)
    by_catalog = {
        lowered_catalog(state.source_catalogs, source): source for source in state.runtime_sources
    }
    sources: dict[str, frozenset[str]] = {}
    for mv in mvs:
        if mv.view is not None and mv.semantic_sql:
            bodies = [own[mv.view], *(definitions[nested] for nested in below[mv.view])]
        elif mv.semantic_sql:
            bodies = [_lowered_definition(mv, state)]
        else:
            bodies = []
        read = {
            by_catalog[table.catalog]
            for body in bodies
            for table in _input_tables(body)
            if table.catalog in by_catalog  # a store's table, or a derived one, is no source
        }
        sources[mv.id] = frozenset(read | {table.source_id for table in mv.inputs})
    named = {
        mv.view: names
        for mv in builds
        if mv.view is not None and (names := names_stored(mv, state, sources[mv.id]))
    }
    return _through(own, definitions, below, named), sources


def _lowered_definition(mv: "MVDefinition", state: Any) -> str:
    """``mv``'s own SQL lowered; as written, for one whose names cannot be bound."""
    from provisa.compiler import temp_tables  # noqa: PLC0415
    from provisa.compiler.sql_rewrite import lowered_to_catalog_physical  # noqa: PLC0415
    from provisa.compiler.view_expand import lowered_view, parsed_view  # noqa: PLC0415

    def lower(sql: str) -> str:
        with temp_tables.outside_sessions():
            tree = lowered_to_catalog_physical(parsed_view(sql), state.view_context)
            return tree.sql(dialect="postgres")

    assert mv.semantic_sql is not None  # a view's build carries its definition
    return lowered_view(mv.name, mv.semantic_sql.rstrip().rstrip(";"), lower)


def _own_definitions(
    builds: "Collection[MVDefinition]", state: Any, definitions: Mapping[str, str]
) -> dict[str, str]:
    """Each of ``builds``' own SQL by its view's key, lowered: its entry in ``definitions``."""
    own: dict[str, str] = {}
    for mv in builds:
        assert mv.view is not None  # only a view's build is asked for
        # A withdrawn view is in no map: its own SQL is its build's.
        held = definitions.get(mv.view)
        own[mv.view] = _lowered_definition(mv, state) if held is None else held
    return own


def _read_through(
    builds: "Collection[MVDefinition]", state: Any, marked: Collection[str] = ()
) -> tuple[dict[str, str], dict[str, frozenset[str]]]:
    """Every view's and Class's definition, lowered as it is read, and for each of ``builds``, by
    its view's key, every one of them it reads, directly or through another. The definition of a
    view in ``marked`` says its rows are not its own."""
    from provisa.compiler.view_expand import parsed_view, read_views  # noqa: PLC0415

    definitions = dict(state.view_sql_map)
    for view in (*_bitemporal_reads(state), *_stored_reads(state)):
        mv = build_of(view, state)
        if mv is None or mv.semantic_sql is None or view not in definitions:
            continue  # no build, or withdrawn: a statement that reads it is refused by name
        definitions[view] = _lowered_definition(mv, state)
        if view in marked:
            definitions[view] += "\n-- rows of another definition"
    catalog = lowered_view_catalog(state)
    reads: dict[str, frozenset[str]] = {}

    def read_by(sql: str) -> frozenset[str]:
        if sql not in reads:
            reads[sql] = read_views(parsed_view(sql), definitions, view_catalog=catalog)
        return reads[sql]

    below: dict[str, frozenset[str]] = {}
    for view, own in _own_definitions(builds, state, definitions).items():
        below[view] = frozenset()
        pending = [own]
        while pending:
            found = read_by(pending.pop()) - below[view]
            below[view] |= found
            pending.extend(definitions[nested] for nested in sorted(found))
    return definitions, below


def views_below(builds: "Collection[MVDefinition]", state: Any) -> dict[str, frozenset[str]]:
    """Every view and Class each of ``builds`` reads, directly or through another, by its view's
    key."""
    return _read_through(builds, state)[1]


def stored_view_sources(state: Any) -> frozenset[str]:
    """The sources read by the views whose stored rows answer a read (REQ-1914), with those of
    every view of the model, as one may read another: none when no view is read so."""
    from provisa.compiler.naming import lowered_catalog  # noqa: PLC0415

    stored = (*_bitemporal_reads(state), *_stored_reads(state))
    if not stored:
        return frozenset()
    bodies = [sql for v, sql in state.view_sql_map.items() if v not in stored]
    for view in stored:
        mv = build_of(view, state)
        if mv is not None and mv.semantic_sql is not None:
            bodies.append(_lowered_definition(mv, state))
    read = {table.catalog for body in bodies for table in _input_tables(body)}
    return frozenset(
        sid for sid in state.runtime_sources if lowered_catalog(state.source_catalogs, sid) in read
    )


def definition_read(mv: "MVDefinition", state: Any) -> "Definition":
    """The definition a build of ``mv`` starting now reads: its own SQL, through the views of the
    model in force -- which a model being built beside it has not replaced yet, though it may have
    restated ``mv``'s -- from its sources at the versions this worker knows now (REQ-1914: a
    source that moves after the build starts gives its rows another definition). Rows built from
    it are marked as of it (``MVRegistry.mark_refreshed``)."""
    from provisa.api.org_runtime import sources_of  # noqa: PLC0415
    from provisa.mv.models import sources_digest  # noqa: PLC0415

    now = mv.definition
    read = sources_of(state)
    if read is not None:  # None: a state that routes nothing, with no model built beside it
        now = now._replace(
            sources=sources_digest(mv.read_sources, read.runtime.source_versions_now)
        )
    if now.through is None or now.view is None:
        return now
    return now._replace(through=defined_through([mv], state, rows=True)[now.view])


def unnarrowed_view_bodies(
    statement: "exp.Expr", view_sql_map: dict[str, str], state: Any, *, as_of: str | None = None
) -> dict[str, "str | exp.Expr"]:
    """Optimization: what replaces each view the statement tree ``statement`` (read, never
    changed: REQ-913) still references, directly or through another
    view -- its region's copy, an as-of read of a bitemporal view's append log, its stored rows
    when it is materialized and its build is fresh, else its own SQL. For a governed statement
    these are the views :func:`semantic_trees` kept; for a read that acts for no role (an MV
    refresh builds a view whole) every view."""
    from provisa.compiler.view_expand import parsed_view, read_views  # noqa: PLC0415
    from provisa.mv.bitemporal import AsOf, view_read  # noqa: PLC0415

    # A bitemporal view is read from its log, as a tree: as of the request's time, else its
    # current state. Never its stored rows, which are the log itself.
    bitemporal = _bitemporal_reads(state)
    point = AsOf.from_key(as_of) if as_of else None
    catalog = lowered_view_catalog(state)
    bodies: dict[str, str | exp.Expr] = {}
    pending = [statement]
    while pending:
        tree = pending.pop()
        # A lowered statement: every catalog in it is a real one (no reader's names), its views
        # under the org's derived catalog.
        for view in sorted(read_views(tree, view_sql_map, view_catalog=catalog) - bodies.keys()):
            view_sql = view_sql_map[view]
            if view in bitemporal:
                log, spec = bitemporal[view]
                bodies[view] = view_read(log, spec, point)
                continue
            home = _home_copy(view, state)
            if home is None and view in _stored_reads(state):
                bodies[view] = view_sql  # REQ-2131, REQ-1922: a reading of its stored table
                continue
            stored = home or _stored_rows(view, state)
            if stored is None:
                bodies[view] = view_sql
                pending.append(parsed_view(view_sql))
            else:
                bodies[view] = stored
    return bodies


def stored_views_read(tree: "exp.Expr", state: Any) -> tuple[str, ...]:  # REQ-1920
    """The builds, by id, whose stored rows the routed statement ``tree`` reads: every way a
    statement comes to read a view's stored table -- in place of its reference, of the joins it
    answers (``view_reinject``), as the table an SDL declaration exposes -- names that table in it.
    Those this region builds: another's copy is told by the read that attaches it
    (``query_residency.read_home_views``)."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.federation.replica_converge import builds_here  # noqa: PLC0415

    stored = {
        (mv.target_schema, mv.target_table): mv.id
        for mv in state.mv_registry.all()
        if builds_here(mv.region)
    }
    read = {stored.get((table.db, table.name)) for table in tree.find_all(exp.Table)}
    return tuple(sorted(mv_id for mv_id in read if mv_id is not None))


def answered_views(
    tree: "exp.Expr", view_sql_map: dict[str, str], state: Any, *, as_of: str | None = None
) -> "exp.Expr":  # REQ-135, REQ-913
    """Optimization, applied: the statement ``tree`` -- lowered, its views named under the org's
    derived catalog (REQ-1266) -- with each view it still references replaced by what
    :func:`unnarrowed_view_bodies` answers it with, in place; the statement returned. The one
    stage every statement bound for the engine passes a view through: the query pipeline's
    raw-SQL and compiled stages, and a statement built from registered tables
    (``EngineRuntime.engine_physical``). A view a rule governance applies reads is answered as it
    is now, whatever ``as_of`` says (REQ-1893)."""
    from provisa.compiler.governed_relation import rule_queries  # noqa: PLC0415
    from provisa.compiler.view_expand import expand_view_tree  # noqa: PLC0415

    # Answered first, in place, so no reference of a rule's is left for the request's time.
    for query in rule_queries(tree) if as_of is not None else ():
        expand_view_tree(
            query,
            unnarrowed_view_bodies(query, view_sql_map, state),
            view_catalog=lowered_view_catalog(state),
        )
    return expand_view_tree(
        tree,
        unnarrowed_view_bodies(tree, view_sql_map, state, as_of=as_of),
        view_catalog=lowered_view_catalog(state),
    )


def _said_name(reference: "exp.Table", view: str) -> str:
    """The name a statement's time travel (``Travel.by_alias``) says ``reference``, one to
    ``view``, by. An unaliased view goes by its table name, which its name in the catalog need not
    be."""
    from provisa.compiler.governed_relation import read_name  # noqa: PLC0415
    from provisa.compiler.view_expand import view_table  # noqa: PLC0415

    return (read_name(reference) if reference.alias else view_table(view)).lower()


async def _refuse_earlier(
    reference: "exp.Table", view: str, travel: Any, state: Any, tree: "exp.Expr"
) -> tuple[str, ...]:
    """REQ-2131: refuse a narrowed reader's ``reference`` to the history of ``view`` where the
    time it is read at may answer versions of an earlier definition
    (``transform_view_rules.refuse_earlier_definition``). Returns the columns of the read a reader
    of such a history is not given: when the next version took effect is said by an earlier
    definition's version, where the view's valid time is not part of its key."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.governed_relation import reads_now  # noqa: PLC0415
    from provisa.mv.bitemporal import SOURCE_TO, AsOf  # noqa: PLC0415
    from provisa.mv.coordination import log_since  # noqa: PLC0415
    from provisa.mv.time_travel import as_travel  # noqa: PLC0415
    from provisa.mv.transform_view_rules import (  # noqa: PLC0415
        LOG_WHOLE,
        RowRuleUnheld,
        refuse_earlier_definition,
    )

    # REQ-1893: a rule governance applies reads the history as it is now.
    said = None if reads_now(reference) else as_travel(travel).at(_said_name(reference, view))
    _, spec = _bitemporal_reads(state)[view]
    tells_next = spec.valid_column is not None and spec.valid_column not in spec.key
    if said is None and not tells_next:
        return ()
    mv = build_of(view, state)
    if mv is None:
        raise RuntimeError(f"bitemporal view {view!r} has no build registered")
    # A log each instance keeps for itself is on no record.
    since = (
        await log_since(state.tenant_db, mv.id, definition_read(mv, state).version)
        if mv.consistency == "shared"
        else None
    )
    refuse_earlier_definition(view, spec, None if said is None else AsOf.from_key(said), since)
    if since == LOG_WHOLE or not tells_next:
        return ()
    # A star that is not COUNT's names it too.
    if any(column.name == SOURCE_TO for column in tree.find_all(exp.Column)) or any(
        not isinstance(star.parent, exp.Count) for star in tree.find_all(exp.Star)
    ):
        raise RowRuleUnheld(
            f"[V003] Column {SOURCE_TO!r} of view {view!r} may be told by a version of an earlier "
            "definition of it, which this role's rules cannot be applied to"
        )
    return (SOURCE_TO,)


def read_views_at(tree: "exp.Expr", state: Any, travel: Any) -> "exp.Expr":  # REQ-1163, REQ-913
    """The statement ``tree`` with each reference to a bitemporal view that says its own time
    (``travel``'s per-alias times, REQ-1163) replaced by the view's read over its append log at
    that time, under the reference's alias, in place; the statement returned is ``tree``. A
    reference that says none is answered at the request's time, and one a rule governance applies
    reads as it is now (REQ-1893), by :func:`answered_views`."""
    from provisa.compiler.governed_relation import reads_now  # noqa: PLC0415
    from provisa.compiler.view_expand import view_of, view_table  # noqa: PLC0415
    from provisa.mv.bitemporal import AsOf, view_read  # noqa: PLC0415
    from provisa.mv.time_travel import as_travel  # noqa: PLC0415

    travel = as_travel(travel)
    reads = _bitemporal_reads(state)
    if not travel.by_alias or not reads:
        return tree
    from sqlglot import exp  # noqa: PLC0415

    catalog = lowered_view_catalog(state)
    from provisa.compiler.join_groups import put_in_place  # noqa: PLC0415

    for node in list(tree.find_all(exp.Table)):
        view = view_of(node, reads, view_catalog=catalog)
        if view is None:
            continue
        alias = node.alias or view_table(view)
        at = travel.by_alias.get(_said_name(node, view))
        if at is None or reads_now(node):
            continue
        log, spec = reads[view]
        read = view_read(log, spec, AsOf.from_key(at))
        put_in_place(
            node, exp.Subquery(this=read, alias=exp.TableAlias(this=exp.to_identifier(alias)))
        )
    return tree


def expand_rule_views(
    tree: "exp.Expr", state: Any, gov: "GovernanceContext", versioned: Collection[int]
) -> Mapping[str, int]:  # REQ-1893, REQ-2109
    """Put in the place of each view a rule governance applied in ``tree`` reads its definition,
    in place, where that reads a table of ``versioned``, whose rows are its versions: the versions
    in force are picked in the governed statement (``bitemporal_tables.read_versions``), which a
    view answered after it would be read without. A view answered from rows of its own -- its kept
    history, its stored table, another region's copy -- is left as it is.

    Returns the names, to their ids, a rule's tables are read by: the reader's, and the
    catalog-physical ones a view's body reads a table by that the reader is not served. The
    reader's own names are not added to: what a rule reads so is told on its query
    (``governed_relation.READS_THROUGH_VIEWS``), for routing and all that counts what the
    statement reads (``stage2.read_table_ids``, REQ-1366)."""
    from sqlglot import exp  # noqa: PLC0415

    from provisa.compiler.cte_utils import (  # noqa: PLC0415
        RULE_NAME_AS_JUDGED,
        physical_tables,
    )
    from provisa.compiler.governed_relation import (  # noqa: PLC0415
        READS_THROUGH_VIEWS,
        rule_queries,
    )
    from provisa.compiler.naming import physical_relation_name, table_id_of  # noqa: PLC0415
    from provisa.compiler.stage2 import view_table_ids  # noqa: PLC0415
    from provisa.compiler.view_expand import expand_view_tree, read_views  # noqa: PLC0415
    from provisa.mv.transform_view_rules import tables_read  # noqa: PLC0415
    from provisa.pgwire._pipeline import view_commands  # noqa: PLC0415

    view_map = getattr(state, "view_sql_map", None)
    queries = rule_queries(tree) if view_map else []
    if not view_map or not queries:
        return gov.table_map
    # The context every view's body was lowered in, which holds every table.
    lowered = {
        physical_relation_name(m.catalog_name, m.schema_name, m.table_name): m.table_id
        for m in state.view_context.tables.values()
    }
    table_map = {**lowered, **gov.table_map}
    # Of every table: under its catalog, a table a view is named like is that table, served or not.
    names = view_names(view_map, table_map)
    if not any(read_views(query, view_map, names=names) for query in queries):
        return gov.table_map
    kept = {*_bitemporal_reads(state), *_stored_reads(state), *_owned_reads(state)}
    commands = view_commands(state)
    bodies = {
        view: sql
        for view, sql in view_map.items()
        if view not in kept
        and _home_copy(view, state) is None
        and not tables_read(sql, table_map, view_map, commands).isdisjoint(versioned)
    }
    view_ids = view_table_ids(table_map, view_map)
    for query in queries:
        through = views_read(query, bodies, names)
        if not through:
            continue
        expand_view_tree(query, bodies, views=view_map, names=names)
        tables = (table_id_of(table, table_map) for table in physical_tables(query))
        query.meta[READS_THROUGH_VIEWS] = tuple(
            dict.fromkeys(
                (
                    *(view_ids[v] for v in through if v in view_ids),
                    *(t for t in tables if t is not None),
                )
            )
        )
        # A definition is lowered to the stored names already: no name in it is a published one.
        for column in query.find_all(exp.Column):
            column.meta[RULE_NAME_AS_JUDGED] = True
    return table_map


def _stored_views(state: Any) -> dict[str, str]:
    """The stored views -- applying a column transform (REQ-2131) or calling a code command
    (REQ-2249), or keeping its history (REQ-1163; REQ-2131, amended 2026-12-13) -- each with its
    definition."""
    # REQ-2282, REQ-1922: an owned view's rows, and those of one declared materialized, are read as
    # they are stored, under its own rules alone.
    stored = (
        (_stored_reads(state) | set(_bitemporal_reads(state)))
        - _owned_reads(state)
        - _own_rules(state)
    )
    if not stored:
        return {}
    return _built_definitions(state.view_sql_map, state).of(stored)


def _as_written(view: str, state: Any) -> str | None:
    """The SQL of the view keyed ``view`` as its author wrote it, where a build holds it."""
    built = build_of(view, state)
    return None if built is None else built.semantic_sql


def _written_from(view: str, state: Any) -> Callable[[str | None], str | None]:
    """The SQL as its author wrote it of ``view`` (None) and of each view it reads, by its key
    (``plain_form.Reading``)."""
    return lambda below: _as_written(view if below is None else below, state)


def _narrows_history(
    view: str,
    definitions: Mapping[str, str],
    gov: "GovernanceContext",
    state: Any,
    commands: Mapping[str, dict],
    written: Callable[[str | None], str | None],
    expands: bool,
) -> bool:
    """REQ-2131 (amended 2026-12-13): whether a rule on any input of bitemporal ``view``, at any
    depth, narrows the reader. Its history was written before any reader's rules on its inputs
    applied; a reader nothing narrows reads it as it is kept. A relation or a call it cannot be
    known to read narrows any reader a rule narrows anywhere (``plain_form.narrows``)."""
    from provisa.mv.plain_form import Reading, narrows  # noqa: PLC0415
    from provisa.mv.transform_view_rules import tables_read  # noqa: PLC0415

    definition = definitions[view]
    inputs = tables_read(definition, gov.table_map, definitions, commands)
    reading = Reading(
        gov, state, gov.table_map[view], definitions, commands, written, True, expands
    )
    return any(narrowed(table_id, gov) for table_id in inputs) or narrows(definition, reading)


async def read_stored_view_tree(
    tree: "exp.Expr", state: Any, gov: "GovernanceContext", travel: Any
) -> bool:  # REQ-913
    """REQ-2131 (amended 2026-11-16), REQ-2249: the governed statement ``tree``, changed in
    place, with each reference to a stored view -- applying a column transform or calling a code command -- read under the
    reader's rules: its row rules on the view's inputs filter the stored rows, over the input
    columns its stored table holds, and an output computed from a column masked for the reader is
    masked as that column is (:func:`transform_view_rules.reader_rows`). The reference stays
    inside, so optimization answers it from the stored table as for every reader; a reader whose
    rules narrow none of the view's inputs reads its rows as they are. Every reader reads the
    view's own columns only: the input columns its build keeps are offered to none, and a
    statement naming one is refused. Applied to the governed
    statement, as a row rule is: Provisa's own read of the kept columns, which no reader is
    offered. Whether a reference was read so (the tree changed).

    REQ-2131 (amended 2026-12-13): a bitemporal view is read so too, current or as of a time
    (optimization answers the reference from its log at that time): its history was written
    before any reader's rules on its inputs applied. A row rule is read over the output column
    that holds its input column, and refused by name where none does (``reader_rows``'s
    ``history``); a reader nothing narrows reads the history as before. ``travel``: when the
    statement reads each reference (``time_travel.as_travel``). The rules are read over the view's
    definition of now, so a time that may answer versions of an earlier one is refused
    (:func:`_refuse_earlier`).

    REQ-2131 (amended 2026-12-24): a reader anything narrows reads either only when the view's
    definition is in the plain form (:func:`plain_form.require_plain`)."""
    views = _stored_views(state)
    if not views:
        return False
    from sqlglot import exp  # noqa: PLC0415

    from provisa.mv.item_names import expands_items  # noqa: PLC0415
    from provisa.mv.transform_view_rules import (  # noqa: PLC0415
        RULE_INPUT_PREFIX,
        filters_rows,
        reader_rows,
        stored_rule_inputs,
    )
    from provisa.compiler.view_expand import view_of, view_table  # noqa: PLC0415
    from provisa.pgwire._pipeline import view_commands  # noqa: PLC0415

    commands = view_commands(state)
    definitions = _definitions(state.view_sql_map, state)
    histories = _bitemporal_reads(state)
    for column in tree.find_all(exp.Column):
        if column.name.startswith(RULE_INPUT_PREFIX):
            # The input columns a build keeps for row rules are no column of any view.
            raise PermissionError(f"[V003] Column {column.name!r} is not visible to this role")
    changed = False
    names = view_names(views, gov.table_map)
    from provisa.compiler.join_groups import put_in_place  # noqa: PLC0415

    for node in list(tree.find_all(exp.Table)):
        view = view_of(node, views, names)
        if view is None:
            continue
        named = _registered_view_name(view, gov)
        if named is None:
            # Governance admitted the reference, so the reader's table map holds the view.
            raise RuntimeError(f"view {view!r} is read but registered for no table")
        definition = views[view]
        history = view in histories
        # A stored view is registered with its build (app_rebuild: landed, declared or not).
        build = build_of(view, state)
        if build is None:
            raise RuntimeError(f"stored view {view!r} has no build registered")
        expands = expands_items(build.read_sources, state)
        written = _written_from(view, state)

        # A view keeping its history that names a region stays under REQ-1921: its region's copy
        # is read under its own rules.
        if history and (
            _home_copy(view, state) is not None
            or not _narrows_history(view, definitions, gov, state, commands, written, expands)
        ):
            continue
        withheld: tuple[str, ...] = ()
        if history:
            withheld = await _refuse_earlier(node, view, travel, state, tree)
        held = None
        if not history and filters_rows(definition, gov):
            held = await stored_rule_inputs(build, state)
        read = reader_rows(
            view_table(view),
            gov.table_map[named],
            node,
            definition,
            gov,
            state,
            definitions,
            commands,
            held,
            history=history,
            as_written=written,
            key=histories[view][1].key if history else (),
            without=withheld,
            expands=expands,
        )
        alias = node.alias_or_name
        put_in_place(
            node, exp.Subquery(this=read, alias=exp.TableAlias(this=exp.to_identifier(alias)))
        )
        changed = True
    return changed
