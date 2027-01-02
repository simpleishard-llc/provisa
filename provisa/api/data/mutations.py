# Copyright (c) 2026 Kenneth Stott
# Canary: 6de1b6d4-6ca1-4a45-8af7-f0c06d056cc7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""GraphQL mutation + tracked-action execution for /data/graphql (REQ-205, REQ-360).

Writable-column checks, action relationship resolution/filtering (the related rows read through
the one governed pipeline as the caller), and the mutation execute path. Extracted from
endpoint.py; leaf module.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any


from fastapi import HTTPException

from provisa.api.errors import ApiError
from provisa.compiler.mutation_gen import compile_mutation
from provisa.core.numeric_type import DecimalText
from provisa.core.settings_catalog_responses import exact_decimals
from provisa.executor import stats as _qs_mod
from provisa.api.data.action_exec import (
    bind_named_args,
    invoke_tracked_function,
    invoke_tracked_webhook,
)


log = logging.getLogger(__name__)


_ACTION_FILTER_ARGS = {"where", "order_by", "limit", "offset"}


#: The response key the related rows carry their join key under, and the variable their parents'
#: keys are bound to, in the read of a relationship's table (:func:`_related_rows`).
_JOIN_KEY = "_related_join_key"
_JOIN_KEYS_VARIABLE = "_provisa_join_keys"


async def _related_rows(  # REQ-001, REQ-361, REQ-1176
    sel, join_meta, src_values: list, ctx, state, role_id: str, variables: dict | None
) -> list[dict]:
    """The rows of a relationship's table that the parents' keys match, read as ``role_id`` reads
    any query: the related table's own root field, compiled from the selection the caller wrote,
    then the ONE pipeline (``_govern_and_route_compiled`` -> ``_execute_plan``), so the role's
    visibility, row rules and masks hold. Each row carries its join key under ``_JOIN_KEY``."""
    import json

    from graphql import FieldNode as _FieldNode
    from graphql import OperationDefinitionNode, SelectionSetNode, parse

    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.compiler.sql_gen import compile_query
    from provisa.executor.json_encoders import graphql_field, result_batches
    from provisa.executor.serialize import JsonNumber
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route_compiled

    tgt = join_meta.target
    # The join column as the role's schema names it. One the role is not shown has no such name:
    # it goes to the compiler as it is, and the pipeline refuses it as on any query.
    key_field = ctx.physical_to_gql.get(
        (tgt.table_id, join_meta.target_column), join_meta.target_column
    )
    document = parse(
        f"{{ {tgt.field_name}(where: {{{key_field}: {{in: ${_JOIN_KEYS_VARIABLE}}}}})"
        f" {{ {_JOIN_KEY}: {key_field} }} }}"
    )
    operation = document.definitions[0]
    assert isinstance(operation, OperationDefinitionNode)
    root = operation.selection_set.selections[0]
    assert isinstance(root, _FieldNode) and root.selection_set is not None
    # The key first, then what the caller selected of the related rows, as the caller wrote it.
    root.selection_set = SelectionSetNode(
        selections=(*root.selection_set.selections, *sel.selection_set.selections)
    )
    (compiled,) = compile_query(
        document, ctx, {**(variables or {}), _JOIN_KEYS_VARIABLE: src_values}
    )
    plan = await _govern_and_route_compiled(
        compiled.pipeline_statement(),
        role_id,
        state=state,
        cache_hint=NO_CACHE_HINT,
        compiled=compiled,
        sdl_joins=True,
    )
    with _qs_mod.phase("query"):  # REQ-2441
        result = await _execute_plan(plan, state)
        answer = graphql_field(result_batches(result), compiled.columns, compiled.result_limit)
    # The answer's own JSON, a number inside it kept as the text it was written as (REQ-1867).
    return json.loads(answer.body, parse_float=JsonNumber)


def _parents_key(key: Any, decimal: bool) -> Any:
    """A related row's join key as the parent rows hold it: a decimal's digits (REQ-2171)."""
    from provisa.executor.serialize import JsonNumber

    if not decimal or isinstance(key, str):
        return key
    return key.text if isinstance(key, JsonNumber) else str(key)


async def _resolve_action_relationships(  # REQ-361, REQ-362
    rows: list[dict],
    selection_set,
    return_type_name: str,
    ctx,
    state,
    role_id: str,
    variables: dict | None,
) -> list[dict]:
    """Batch-resolve nested relationship fields on action result rows, each relationship's rows
    read as the caller's role through the one governed pipeline (:func:`_related_rows`)."""
    from collections import defaultdict

    from graphql import FieldNode as _FieldNode

    for sel in selection_set.selections:
        if not isinstance(sel, _FieldNode):
            continue
        join_key = (return_type_name, sel.name.value)
        if join_key not in ctx.joins:
            continue

        join_meta = ctx.joins[join_key]
        src_col = join_meta.source_column
        rel_field = sel.alias.value if sel.alias else sel.name.value
        _is_singular = join_meta.cardinality in ("many-to-one", "one-to-one")

        src_values = list({r[src_col] for r in rows if r.get(src_col) is not None})
        if not sel.selection_set or not src_values:
            # No parent holds a key: there is no related row to read.
            for r in rows:
                r[rel_field] = None if _is_singular else []
            continue

        # REQ-2171: a decimal key is the same digits on both sides, whichever form the related
        # rows' JSON gives them.
        decimal_key = any(isinstance(r.get(src_col), DecimalText) for r in rows)
        matched: dict = defaultdict(list)
        for child in await _related_rows(
            sel, join_meta, src_values, ctx, state, role_id, variables
        ):
            matched[_parents_key(child.pop(_JOIN_KEY), decimal_key)].append(child)

        if join_meta.cardinality == "many-to-one":
            for r in rows:
                found = matched.get(r.get(src_col))
                r[rel_field] = found[-1] if found else None
        elif join_meta.cardinality == "one-to-one":
            # Same physical shape as one-to-many (matched by the target's join key, which may
            # collect several physical rows), but the field is singular: take the head of the
            # matched rows, per spec, rather than assuming a single physical match.
            for r in rows:
                found = matched.get(r.get(src_col))
                r[rel_field] = found[0] if found else None
        elif join_meta.cardinality == "one-to-many":
            for r in rows:
                r[rel_field] = matched.get(r.get(src_col), [])
        else:
            raise ValueError(f"unhandled relationship cardinality {join_meta.cardinality!r}")

    return rows


_WHERE_OPS = {
    "_eq": lambda v, c: v == c,
    "_neq": lambda v, c: v != c,
    "_gt": lambda v, c: v is not None and v > c,
    "_gte": lambda v, c: v is not None and v >= c,
    "_lt": lambda v, c: v is not None and v < c,
    "_lte": lambda v, c: v is not None and v <= c,
    "_in": lambda v, c: v in c,
    "_nin": lambda v, c: v not in c,
    "_like": lambda v, c: isinstance(v, str) and _like_match(v, c),
    "_ilike": lambda v, c: isinstance(v, str) and _like_match(v.lower(), c.lower()),
}

_ORDERING_OPS = {"_gt", "_gte", "_lt", "_lte"}
_LIST_OPS = {"_in", "_nin"}
_PATTERN_OPS = {"_like", "_ilike"}
_UNORDERED_KINDS = {"object", "array"}
_ARTICLE = {"array": "an", "object": "an"}


def _json_kind(value: Any) -> str | None:
    """The type a filter value or a row value is, as a client names it; None for null."""
    import datetime
    from decimal import Decimal

    if value is None:
        return None
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float, Decimal)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, datetime.datetime):
        return "timestamp"
    if isinstance(value, datetime.date):
        return "date"
    if isinstance(value, datetime.time):
        return "time"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, (list, tuple)):
        return "array"
    return type(value).__name__


def _a(kind: str | None) -> str:
    if kind is None:
        return "null"
    return f"{_ARTICLE.get(kind, 'a')} {kind}"


def _check_filter_value(  # REQ-360
    rows: list[dict], column: str, op: str, value: Any, field: str
) -> None:
    """Refuse by name a ``where`` value the column's values cannot be compared with: the type it
    must be is the type the column's rows hold, and a value of another type is never coerced."""
    kinds = sorted({k for k in (_json_kind(r.get(column)) for r in rows) if k is not None})
    expected = " or ".join(_a(k) for k in kinds)

    def refuse(wanted: str, got: Any) -> ApiError:
        return _filter_refused(
            field, f"where {op!r} on {column!r} expects {wanted}, not {_a(_json_kind(got))}"
        )

    if op in _LIST_OPS:
        items = f"an array of {' or '.join(kinds)} values" if kinds else "an array of values"
        if not isinstance(value, list):
            raise refuse(items, value)
        for item in value:
            if item is not None and kinds and _json_kind(item) not in kinds:
                raise refuse(items, item)
        return
    if op in _PATTERN_OPS:
        if not isinstance(value, str):
            raise refuse("a string pattern", value)
        if kinds and kinds != ["string"]:
            raise _filter_refused(
                field, f"where {op!r} on {column!r} matches strings; the column holds {expected}"
            )
        return
    kind = _json_kind(value)
    if op in _ORDERING_OPS:
        if len(kinds) > 1 or (kinds and kinds[0] in _UNORDERED_KINDS):
            raise _filter_refused(
                field, f"where {op!r} on {column!r} cannot order a column holding {expected}"
            )
        if kind is None or kind in _UNORDERED_KINDS or (kinds and kind != kinds[0]):
            raise refuse(expected or "a string, number, boolean, date or time", value)
        return
    # _eq / _neq: null is a value either compares with.
    if kind is not None and kinds and kind not in kinds:
        raise refuse(f"{expected} or null", value)


def _filter_refused(field: str, message: str) -> ApiError:
    return ApiError(
        400, "data.command_filter_refused", f"{field}: {message}", field=field, reason=message
    )


def _numbered(value: Any) -> Any:
    """A command row's value as a number where it is a decimal's digits."""
    return Decimal(value) if isinstance(value, DecimalText) else value


def _compared(rows: list[dict]) -> list[dict]:
    """``rows`` as a filter compares them: where a decimal is a JSON number (REQ-2171, JSON FORM
    SETTINGS), each is its exact number, as the client reads it. The rows answered are ``rows``."""
    if exact_decimals():
        return rows
    return [{c: _numbered(v) for c, v in r.items()} for r in rows]


def _exact_constant(value: Any) -> Any:
    """A filter's value by the digits it was written in: a float equals no decimal but its own
    binary expansion."""
    if isinstance(value, list):
        return [_exact_constant(v) for v in value]
    return Decimal(repr(value)) if type(value) is float else value


def _require_column(rows: list[dict], column: str, field: str) -> None:
    if rows and column not in rows[0]:
        raise _filter_refused(
            field, f"{column!r} is not a column the command returns ({', '.join(rows[0])})"
        )


def _apply_action_filters(  # REQ-360
    rows: list[dict], args: dict, field: str = "command"
) -> list[dict]:
    """Apply where/order_by/limit/offset to a command's rows. What cannot be applied as written —
    an operator it does not know, a column the command does not return, an ordering it cannot
    read — is refused by name, never skipped."""
    where = args.get("where")
    if where is not None:
        if not isinstance(where, dict):
            raise _filter_refused(field, "where takes an object of column conditions")
        tests: list[tuple[str, Any, Any]] = []
        compared = _compared(rows)
        for column, condition in where.items():
            _require_column(rows, column, field)
            if not isinstance(condition, dict):
                _check_filter_value(compared, column, "_eq", condition, field)
                tests.append((column, _WHERE_OPS["_eq"], condition))
                continue
            for op, cmp in condition.items():
                if op not in _WHERE_OPS:
                    raise _filter_refused(
                        field,
                        f"where operator {op!r} on {column!r} is not one of "
                        f"{', '.join(sorted(_WHERE_OPS))}",
                    )
                _check_filter_value(compared, column, op, cmp, field)
                tests.append((column, _WHERE_OPS[op], cmp))
        decimals = {c for r in compared for c, v in r.items() if isinstance(v, Decimal)}
        tests = [(c, t, _exact_constant(v) if c in decimals else v) for c, t, v in tests]
        rows = [
            r
            for r, held in zip(rows, compared, strict=True)
            if all(test(held.get(col), cmp) for col, test, cmp in tests)
        ]

    from provisa.compiler.sql_where import _as_list

    order_by = _as_list(args.get("order_by"))
    if order_by:
        import re

        sort_keys: list[tuple[str, bool]] = []
        for spec in order_by:
            m = re.match(r"^(\w+)\s*(asc|desc)?$", str(spec).strip(), re.IGNORECASE)
            if m is None:
                raise _filter_refused(
                    field, f"order_by {spec!r} is not '<column>', '<column> asc' or '<column> desc'"
                )
            _require_column(rows, m.group(1), field)
            sort_keys.append((m.group(1), (m.group(2) or "asc").lower() == "desc"))
        for col, reverse in reversed(sort_keys):
            rows = sorted(
                rows, key=lambda r, c=col: (r.get(c) is None, _numbered(r.get(c))), reverse=reverse
            )

    offset = args.get("offset")
    if offset:
        rows = rows[int(offset) :]

    limit = args.get("limit")
    if limit is not None:
        rows = rows[: int(limit)]

    return rows


def _like_match(value: str, pattern: str) -> bool:
    import re

    # re.escape leaves % and _ as they are, so each is translated before the rest is escaped.
    wildcard = {"%": ".*", "_": "."}
    regex = "".join(wildcard.get(ch) or re.escape(ch) for ch in pattern)
    return bool(re.fullmatch(regex, value, re.DOTALL))


async def _execute_action_field(  # REQ-205, REQ-208, REQ-209, REQ-360, REQ-869
    field_name: str, field_node, state, variables: dict | None, *, ctx=None, role_id=None
) -> list:
    """Execute a command field (a tracked function or webhook), return rows list.

    One path for both kinds (REQ-205): a query command's field is a read field, a mutation
    command's an action field."""
    from provisa.compiler.sql_where import _extract_value

    raw_args: dict = {}
    if hasattr(field_node, "arguments") and field_node.arguments:
        for arg in field_node.arguments:
            raw_args[arg.name.value] = _extract_value(arg.value, variables)

    filter_args = {k: raw_args.pop(k) for k in list(raw_args) if k in _ACTION_FILTER_ARGS}
    args = raw_args
    # REQ-005: the role's row cap bounds the field's answer, after its where, order_by and limit
    # choose from the command's rows, as it bounds a table read. A field that skips rows
    # (offset) is answered from the command's capped rows, as before. A command that declares no
    # column contract is not governed, so no cap applies to its rows (action_governance).
    capped = bool(filter_args.get("offset"))

    def answered(rows: list[dict], command: dict) -> list[dict]:
        from provisa.api.data.action_governance import answer_cap, contract_columns

        rows = _apply_action_filters(rows, filter_args, field_name)
        if capped or contract_columns(command) is None:
            return rows
        assert role_id is not None  # the command admitted it (action_exec.admit_command)
        cap = answer_cap(state, role_id)
        return rows if cap is None else rows[:cap]

    # The related rows are read for the rows the field answers, once they are chosen and capped.
    fn = state.tracked_functions.get(field_name)
    if fn:
        bound = bind_named_args(field_name, args, state, role_id)
        with _qs_mod.phase("query"):  # REQ-2441
            rows = await invoke_tracked_function(field_name, bound, state, role_id, capped=capped)
        return await _maybe_resolve_relationships(
            answered(rows, fn), field_node, fn.get("returns", ""), ctx, state, role_id, variables
        )

    wh = state.tracked_webhooks.get(field_name)
    if wh:
        bound = bind_named_args(field_name, args, state, role_id)
        with _qs_mod.phase("query"):  # REQ-2441
            rows = await invoke_tracked_webhook(field_name, bound, state, role_id, capped=capped)
        return await _maybe_resolve_relationships(
            answered(rows, wh), field_node, wh.get("returns", ""), ctx, state, role_id, variables
        )

    raise ApiError(
        400,
        "data.unknown_command_field",
        f"Unknown command field: {field_name!r}",
        field=field_name,
    )


async def _maybe_resolve_relationships(
    rows, field_node, returns_str: str, ctx, state, role_id, variables: dict | None
) -> list:
    """Resolve nested relationship fields on action rows if ctx and return type are known."""
    if not ctx or not rows or not field_node.selection_set or not returns_str:
        return rows
    if "." not in returns_str:
        return rows
    parts = returns_str.split(".", 1)
    ret_schema, ret_table = parts[0], parts[-1]
    return_type_name = None
    for meta in ctx.tables.values():
        if meta.schema_name == ret_schema and meta.table_name == ret_table:
            return_type_name = meta.type_name
            break
    if return_type_name:
        rows = await _resolve_action_relationships(
            rows, field_node.selection_set, return_type_name, ctx, state, role_id, variables
        )
    return rows


def _split_action_fields(document, state) -> tuple[list, list]:
    """Return (command_sel_list, regular_field_names) from document root selections.

    A command field of a query is a read field; of a mutation, an action field (REQ-205)."""
    from provisa.compiler.operation_function import has_table_form

    action_sels = []
    regular_names = []
    for defn in document.definitions:
        if not hasattr(defn, "selection_set"):
            continue
        for sel in defn.selection_set.selections:
            from graphql import FieldNode as _FieldNode

            if not isinstance(sel, _FieldNode):
                continue
            fname = sel.name.value
            function = state.tracked_functions.get(fname)
            # REQ-1986 (ONE FIELD): a read whose one form is its parameterized table is read as
            # the table, never as a command field.
            if (function is not None and not has_table_form(function)) or (
                fname in state.tracked_webhooks
            ):
                action_sels.append(sel)
            else:
                regular_names.append(fname)
    return action_sels, regular_names


async def _planned_write(mutation, role_id, state):
    """The governed plan of ``mutation``'s statement. A refusal is its 403: the approval hook's
    denial under its own code and reason (REQ-203), as a read's is; any other as not admitted."""
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.pgwire._pipeline import ApprovalDenied, _govern_and_route_compiled

    try:
        return await _govern_and_route_compiled(
            mutation.pipeline_statement(),
            role_id,
            state=state,
            cache_hint=NO_CACHE_HINT,
            sdl_joins=True,
        )
    except ApprovalDenied as exc:
        raise ApiError(403, exc.code, str(exc), reason=exc.reason) from exc
    except PermissionError as exc:
        raise ApiError(403, "data.write_not_admitted", str(exc), role=role_id) from exc


async def _handle_mutation(
    document, ctx, state, variables, role_id, request=None
):  # REQ-032, REQ-033, REQ-034, REQ-035, REQ-036, REQ-172, REQ-173, REQ-176
    """Handle a GraphQL mutation operation."""
    from provisa.compiler.conditional_selection import selects_nothing

    if selects_nothing(document):
        return {"data": {}}
    action_sels, regular_names = _split_action_fields(document, state)

    # Pure action mutation(s)
    if action_sels and not regular_names:
        data = {}
        for sel in action_sels:
            data[sel.name.value] = await _execute_action_field(
                sel.name.value, sel, state, variables, role_id=role_id
            )
        return {"data": data}

    # REQ-205: action fields (mutation commands) are not mixed with table mutations.
    if action_sels and regular_names:
        raise ApiError(
            400, "data.mixed_action_table_mutation", "Cannot mix action fields with table mutations"
        )

    try:
        mutations = compile_mutation(document, ctx, state.source_types, variables)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if not mutations:
        raise ApiError(400, "data.no_mutation_fields", "No mutation fields found")

    # ONE write path: each mutation's statement goes through the pipeline every surface's write
    # goes through — the admission (the role's write right and its write grant: columns,
    # presets, rows touched and rows left behind, REQ-2074), the lowering to the source,
    # the execution, and the steps after a write (pgwire._pipeline._after_write).
    from provisa.pgwire._pipeline import _execute_plan

    from provisa.compiler.mutation_gen import mutation_answer
    from provisa.executor.serialize import result_records

    data: dict = {}
    for mutation in mutations:
        plan = await _planned_write(mutation, role_id, state)
        try:
            with _qs_mod.phase("query"):  # REQ-2441
                result = await _execute_plan(plan, state)
        except PermissionError as e:
            # REQ-1386: refused while it ran (a write a Reversible environment cannot keep): the
            # caller's 403, as a refusal before it ran is (_planned_write).
            raise ApiError(403, "data.write_not_admitted", str(e), role=role_id) from e
        except Exception as e:  # allow-ble: request boundary — a source or driver error of any type is this mutation's outcome, answered as a 500
            log.exception("Mutation execution failed")
            raise HTTPException(status_code=500, detail=str(e))
        affected = result.rowcount if result.rowcount is not None else len(result.rows)
        # REQ-194: each field answers in its own shape -- Provisa's {affected_rows}, Hasura's
        # mutation_response or one row -- from the rows its statement returned, JSON-safe.
        returned = [tuple(record.values()) for record in result_records(result)]
        data[mutation.response_key] = mutation_answer(mutation, returned, affected)

    return {"data": data}
