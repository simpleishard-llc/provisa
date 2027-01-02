# Copyright (c) 2026 Kenneth Stott
# Canary: 7a3e9c1d-5b8f-4d2a-9e6c-0f4b7a1d3e85
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A tracked function's or webhook's response, governed like a table's rows (REQ-1679).

The rows an action returns are bound as a relation whose columns are the action's declared
output contract, and that relation goes through the ONE governance stage
(:func:`provisa.compiler.stage2.apply_governance`) exactly as a hot-table CTE does (REQ-233):
the governed SELECT is written over a VALUES CTE holding the rows (many rows are bound to it as one
value, and the CTE reads them: :mod:`provisa.compiler.given_rows`), session variables are
resolved the way the pipeline resolves them for the federation engine, and the engine evaluates
it. Row filters come from the role's RLS rule for the action (or its domain's rule), column
visibility and masks from the contract's per-column settings, inheritance from the role chain
(REQ-1677). No second implementation of RLS, masking or visibility exists here — the SQL is
governed by the same function every table read is governed by.

A response that does not fit the declared contract is refused: an off-contract row is a
data-integrity fault, not something to pass through ungoverned. An action that declares no
column contract returns a scalar (or nothing) and has no columns to bind; it is returned as is.
"""

# Requirements: REQ-1679, REQ-2278

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
import zlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from provisa.compiler import given_rows
from provisa.compiler.ontology_classes import action_table_id
from provisa.compiler.rls import action_relation_names, rule_text
from provisa.core.models import queried_name

from provisa.api.errors import ApiError
from provisa.api.governed_model import model_in_force

if TYPE_CHECKING:
    from provisa.audit.pipeline import PendingAudit
    from provisa.cache.values_cte import InlineRows

_JSON_TO_IR = {
    "integer": "integer",
    "number": "double",
    "string": "varchar",
    "boolean": "boolean",
    "object": "json",
    "array": "json",
}


#: The functions Provisa puts in a Cypher statement for a node a command's row names, by their
#: lower-cased names (gql/translator_types); each is replaced by the node before the statement runs.
_MARKERS = frozenset(
    n.lower() for n in ("gds.util.asNode", "gds.util.asNodes", "provisa.asNodeItems")
)


@dataclass
class ActionEnforcement:
    """What governance did to the response — surfaced by the admin test-invoke and the audit."""

    role_used: str
    rls_filters_applied: list[str] = field(default_factory=list)
    columns_excluded: list[str] = field(default_factory=list)
    masking_applied: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "role_used": self.role_used,
            "rls_filters_applied": list(self.rls_filters_applied),
            "columns_excluded": list(self.columns_excluded),
            "masking_applied": list(self.masking_applied),
        }


def _as_list(value: Any) -> list:
    """A JSON list column read back as a string (raw SQL on SQLite/asyncpg) or as a list."""
    if value is None:
        return []
    if isinstance(value, str):
        return json.loads(value) if value.strip() else []
    return list(value)


def _as_dict(value: Any) -> dict:
    if value is None:
        return {}
    if isinstance(value, str):
        return json.loads(value) if value.strip() else {}
    return dict(value)


def contract_columns(action: dict) -> list[dict] | None:
    """The action's declared output columns as ``{name, type, …governance}`` dicts, or None when
    the action declares no column contract (a scalar return).

    A function's contract is ``output_columns`` (REQ-1159); when it declares none but its
    ``return_schema`` is a JSON-schema array of objects, that object's properties are the contract
    (the demo functions declare their datasets that way). A webhook's is ``inline_return_type``.
    """
    from provisa.core.models import DatasetColumn, InlineType

    # Each column as its model reads it, so its governance fields are all there (a column posted
    # with no mask list has an empty one, REQ-2059).
    cols = _as_list(action.get("output_columns"))
    if cols:
        return [DatasetColumn(**c).model_dump() for c in cols]
    inline = _as_list(action.get("inline_return_type"))
    if inline:
        return [InlineType(**c).model_dump() for c in inline]
    schema = _as_dict(action.get("return_schema"))
    items = schema.get("items") if schema.get("type") == "array" else None
    props = (items or {}).get("properties") if isinstance(items, dict) else None
    if props:
        return [
            {
                "name": name,
                "type": _JSON_TO_IR.get((spec or {}).get("type", "string"), "varchar"),
                "masks": [],  # a JSON schema declares no masks
            }
            for name, spec in props.items()
        ]
    return None


def relation_name(action_name: str) -> str:
    """The relation governance binds ``action_name``'s response rows as."""
    return action_relation_names(action_name)[0]


def synthetic_table_id(action_name: str) -> int:
    """A stable id for the action's relation in the governance context, in the action range
    (:func:`provisa.compiler.ontology_classes.action_table_id`): never a registered table's, a
    Class table's or another synthetic table's."""
    return action_table_id(zlib.crc32(action_name.encode("utf-8")) & 0x7FFFFFFF)


def _off_contract(action_name: str, rows: list[dict], names: list[str]) -> str | None:
    declared = set(names)
    for row in rows:
        if not isinstance(row, dict):
            return f"{action_name!r} returned a non-object row"
        extra = sorted(set(row) - declared)
        if extra:
            return f"{action_name!r} returned columns outside its contract: {', '.join(extra)}"
    return None


def _governance_context(
    action: dict, cols: list[dict], role_id: str, state: Any
) -> tuple[Any, ActionEnforcement]:
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.security.inheritance import expand_grants
    from provisa.security.masking import resolve, validate_masking_rule
    from provisa.security.meta_role import reader_chain
    from provisa.security.rights import column_served, reaches_domain

    name = action["name"]
    tid = synthetic_table_id(name)
    model = model_in_force(state)
    role = model.roles.get(role_id) or {}
    chains = getattr(model, "role_chains", None) or {}
    enforcement = ActionEnforcement(role_used=role_id)

    gov = GovernanceContext()
    # REQ-1676: the relation, and the action's name a rule reads its rows by, as the save takes
    # them (rls_validate.validate_action_rls_predicate).
    for said in action_relation_names(name):
        gov.table_map[said] = tid
    gov.all_columns[tid] = [(c["name"], c.get("type") or "varchar") for c in cols]

    # REQ-2152: a contract column is served by the one column rule (rights.column_served), read
    # in the action's domain; its grant list is expanded down the role chains as the schema
    # build expands a table column's. A column that declares no grant is the command's public
    # shape (REQ-1679): it is read by the roles the command itself is assigned to (REQ-2153: a
    # list names its roles). A contract column declares no scope, so the rule reads it as a
    # domain column.
    # REQ-2278: a tag- or classification-keyed column rule reaching the column narrows its grant
    # and floors its masks through the one evaluator a table column goes through, once the grant
    # is folded down the role chains; the stricter result holds.
    from provisa.security.column_rules import govern_column

    ruled = model.ruled_columns
    domain_id = action["domain_id"]
    reaches = reaches_domain(role["domain_access"], domain_id)
    visible: set[str] = set()
    masks: dict[str, list[dict]] = {}
    for c in cols:
        declared = c.get("visible_to")
        column = {"visible_to": list(action["visible_to"] if declared is None else declared)}
        expand_grants([column], chains)
        column = govern_column(
            {**column, "masks": c["masks"]},
            ruled.get(("command_column", name, c["name"]), ()),
            chains,
        )
        masks[c["name"]] = column["masks"]
        if column_served({"id": role_id}, domain_id, column, reaches=reaches):
            visible.add(c["name"])
        else:
            enforcement.columns_excluded.append(c["name"])
    gov.visible_columns[tid] = frozenset(visible)

    # REQ-2059: each column through the first entry of its mask list the reader's chain holds.
    reader = reader_chain(model, role_id)
    for c in cols:
        dtype = c.get("type") or "varchar"
        rule = resolve(masks[c["name"]], reader, dtype)
        if rule is None:
            continue
        validate_masking_rule(rule, c["name"], dtype)
        gov.masking_rules[(tid, c["name"])] = (rule, dtype)
        enforcement.masking_applied.append(f"{c['name']} -> {rule.mask_type.value}")

    rls = model.rls_contexts.get(role_id)
    if rls is not None:
        expr = rls.action_rules.get(name)
        if expr is None and action.get("domain_id"):
            expr = rls.domain_rules.get(action["domain_id"])
        if expr is not None:
            gov.rls_rules[tid] = expr
            # Rendered for the record of what was applied; nothing reads it back (REQ-913).
            enforcement.rls_filters_applied.append(rule_text(expr))

    gov.limit_ceiling = answer_cap(state, role_id)
    return gov, enforcement


def capped_by_its_statement(tree: Any) -> bool:
    """Whether a statement that composes a command's rows is one the role's row cap bounds as the
    final answer, after it orders and limits them, as it bounds a table read (REQ-005): a read
    that filters, projects, orders or limits the rows, and nothing else. Its rows are then read
    whole by the command (:func:`govern_action_rows` ``capped=False``) and the statement's own
    governance caps its answer. A statement that writes, aggregates (a count, a collected list),
    groups, deduplicates, numbers rows in a window, skips rows, or computes a value over a
    subquery is answered over the command's capped rows, as before: none learns of the rows past
    the cap through such a form. A function the statement calls that is not known to compute one
    value of one row counts as aggregating: the cap is lifted only where it is known to hold."""
    import sqlglot.expressions as exp

    if not isinstance(tree, (exp.Select, exp.SetOperation)):
        return False  # a write, or a statement that is no query
    if tree.find(
        exp.AggFunc,
        exp.Group,
        exp.Window,
        exp.Distinct,
        exp.Offset,
        exp.Insert,
        exp.Update,
        exp.Delete,
        exp.Merge,
    ):
        return False
    for node in tree.find_all(exp.SetOperation, exp.Func):
        if isinstance(node, exp.SetOperation):
            if node.args.get("distinct"):
                return False
            continue
        if isinstance(node.parent, exp.Table) and node.parent.this is node:
            continue  # a relation: a command's call, whose rows the statement reads
        if node.find(exp.Select) is not None:
            return False  # a value computed over a subquery's rows: ARRAY(SELECT …), EXISTS
        if isinstance(node, exp.List):
            return False  # DuckDB's list(): an aggregate sqlglot does not class as one
        if isinstance(node, exp.Anonymous) and not _one_rows_value(node.name):
            return False
    return True


def _one_rows_value(name: str) -> bool:
    """Whether a function a statement calls by ``name`` computes one value of one row: one SQL
    knows that is no aggregate, a marker Provisa puts in a statement for a command's call or a
    node, or a per-row function the Cypher translator writes."""
    import sqlglot.expressions as exp

    from provisa.transpiler.engine_functions import _NAMED  # pyright: ignore[reportPrivateUsage]

    low = name.lower()
    if low.startswith("__provisa") or low in _MARKERS or low in _NAMED:
        return True
    known = exp.FUNCTION_BY_NAME.get(name.upper())
    return known is not None and not issubclass(known, exp.AggFunc)


def answer_cap(state: Any, role_id: str) -> int | None:
    """The role's row cap on an answer (REQ-005), as a command's rows are governed under it."""
    from provisa.compiler.stage2 import resolve_row_cap

    role = model_in_force(state).roles.get(role_id) or {}
    return resolve_row_cap(role, role.get("max_rows"))


async def govern_action_rows(
    rows: list[dict], action: dict, role_id: str, state: Any, *, capped: bool = True
) -> tuple[list[dict], ActionEnforcement | None]:
    """The response ``rows`` of ``action`` as ``role_id`` may see them, plus what was applied.

    ``None`` enforcement means the action declares no column contract, so there was nothing to
    bind; the rows are returned unchanged.

    ``capped``: the role's row cap bounds these rows, which are the answer. False only where the
    rows feed a statement whose own governance caps its answer after it orders and limits them
    (:func:`capped_by_its_statement`): row rules, visibility and masks still apply here.
    """
    cols = contract_columns(action)
    if cols is None:
        return rows, None
    names = [c["name"] for c in cols]
    problem = _off_contract(action["name"], rows, names)
    if problem is not None:
        raise ApiError(502, "actions.response_off_contract", problem, action=action["name"])

    from provisa.cache.values_cte import InlineRows, with_values_ctes
    from provisa.compiler.stage2 import govern
    from provisa.core.ir_types import to_ir
    from provisa.executor.declared_rows import engine_rows
    from provisa.pgwire._pipeline import resolve_settings

    import sqlglot.expressions as exp

    gov, enforcement = _governance_context(action, cols, role_id, state)
    if not capped:
        # REQ-005: the composing statement's governance applies the cap to its final answer.
        gov.limit_ceiling = None
    rel = relation_name(action["name"])
    # REQ-039: the read names only the columns the role is served -- a column it is not served
    # does not exist in its governed relation. The governed relation exposes each served column,
    # masked or not, under the name consumers query it by (REQ-1159: its alias, else its name).
    # REQ-913: the statement is built as an expression.
    served = gov.visible_columns[synthetic_table_id(action["name"])]
    read = exp.select(
        *(
            exp.alias_(exp.column(c["name"], quoted=True), queried_name(c), quoted=True)
            if c.get("alias")
            else exp.column(c["name"], quoted=True)
            for c in cols
            if c["name"] in served
        )
    ).from_(exp.table_(rel, quoted=True))
    given = engine_rows(rows, {c["name"]: c["type"] for c in cols})
    # The governed relation reads its source's columns by their own names, as it does a table's. A
    # column declared JSON is typed so, its value written as JSON, and is read back as the map,
    # list or value it is, not as its text.
    as_json = {c["name"] for c in cols if to_ir(c["type"]) == "json"}
    inline = InlineRows(
        rows=[
            {
                n: json.dumps(value) if n in as_json and value is not None else value
                for n, value in row.items()
            }
            for row in given
        ]
        if as_json
        else given,
        column_names=names,
        column_types=dict.fromkeys(as_json, "json"),
    )
    values: tuple[str, ...] = ()
    if given_rows.many(inline.rows, state):
        # REQ-2448: on a thread, so that no other request waits for it.
        bound = await asyncio.to_thread(_bound_rows, inline, state.federation_engine.dialect)
        if bound is not None:
            inline, text = bound
            values = (text,)
    governed = with_values_ctes(govern(read, gov), {rel: inline})
    from provisa.core.request_context import session_vars_for

    resolved = resolve_settings(governed, session_vars_for(state.roles.get(role_id)))  # REQ-1682
    # REQ-913: built, governed and resolved as a tree; written once, where it goes to the engine.
    sql = resolved.sql(dialect="postgres")  # REQ-2236: Provisa's own, of a GraphQL action

    # REQ-2302: the statement reads no table. Its only relation is the response's own rows, inlined
    # by Provisa and governed above as ``role_id``, so it runs as the system's, pinned to this text.
    from provisa.federation.execution_auth import run_as_system

    engine = state.federation_engine
    from provisa.audit.provenance import enforced_summary

    pending = _begin_audit(sql, role_id, state, enforced_summary(gov, None))
    try:
        result = await run_as_system(
            engine,
            engine.physical_tree(sql, generated=True),
            f"command response: {action['name']}",
            values,
        )
    except Exception:
        # REQ-2410: a start the log holds gets its outcome. With none, the call's own record is
        # the request's.
        if pending is not None and pending.start is not None:
            from provisa.audit.pipeline import write_audit

            await write_audit(pending, 500, state, route="engine")
        raise
    # The engine hands back its own scalar types (Decimal for a numeric literal, date objects);
    # convert them the way every data surface converts a query result.
    from provisa.executor.serialize import result_records

    out = result_records(result)
    await _audit(pending, state, len(out))
    return out, enforcement


def _bound_rows(inline: "InlineRows", dialect: str) -> "tuple[InlineRows, str] | None":
    """``inline``'s rows as one bound value, ``$1``, the query that reads them in their place
    (:mod:`provisa.compiler.given_rows`): each column of the type the engine reads its literals
    as. None where they are written as literals."""
    import sqlglot.expressions as exp

    types: list[exp.DataType] = []
    for name in inline.column_names:
        kind = (
            exp.DataType.build("JSON")
            if name in inline.column_types
            else given_rows.value_type([row.get(name) for row in inline.rows])
        )
        if kind is None:
            return None
        types.append(kind)
    text = given_rows.given(inline.rows, inline.column_names, types, dialect)
    if text is None:
        return None
    reads = given_rows.relation(inline.column_names, types, 1, dialect)
    return dataclasses.replace(inline, rows=[], bound=reads), text


def _begin_audit(
    sql: str, role_id: str, state: Any, enforced: dict[str, Any]
) -> "PendingAudit | None":
    """The governed statement's record, opened as it is about to run (REQ-2410: at Guaranteed, the
    record that it started is committed). It lands in the query audit log like a table read. No
    registered table is involved, so the usage list is empty; the statement text carries the
    relation name. It ran on the federation engine."""
    from provisa.audit.context import current_audit_identity
    from provisa.audit.pipeline import PendingAudit
    from provisa.audit.start import begin_started

    identity = current_audit_identity()
    if identity is None:
        return None
    return begin_started(
        PendingAudit(
            user_id=identity.user_id,
            surface=identity.surface,
            role_id=role_id,
            query_text=sql,
            language="sql",
            table_ids=[],
            started=time.monotonic(),
            model_stamp=state.model_stamp,
            # What the action's governance enforced on its rows (provisa/audit/provenance.py).
            enforced=enforced,
        ),
        state,
    )


async def _audit(pending: "PendingAudit | None", state: Any, rows: int) -> None:
    """Record the governed statement's outcome. This row is also the record of the request that
    invoked the action (``note_statement_audited``): the request writes no second one, except at
    Guaranteed, the outcome of its own start."""
    from provisa.audit.context import note_statement_audited
    from provisa.audit.pipeline import write_audit

    if pending is None:
        return
    await write_audit(pending, 200, state, route="engine", row_count=rows)
    note_statement_audited()
