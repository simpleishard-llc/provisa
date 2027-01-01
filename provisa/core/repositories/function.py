# Copyright (c) 2026 Kenneth Stott
# Canary: 229d5d49-651c-4f41-aaa0-8228d1376c74
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Function/webhook repository — CRUD for tracked functions and webhooks, via SQLAlchemy Core."""

# Requirements: REQ-205, REQ-206, REQ-207, REQ-208, REQ-209, REQ-210, REQ-211, REQ-304, REQ-305, REQ-306, REQ-360, REQ-361, REQ-362

from __future__ import annotations

from provisa.core import model_change, model_uri

from typing import TYPE_CHECKING, Any

from sqlalchemy import Table, delete as _delete, func as _sa_func, select, update as _update

from provisa.core import builtin_commands, domain_policy, freshness_contract
from provisa.core.freshness_contract import FreshnessContract
from provisa.core.models import CommandBinding, Function, FunctionArgument, InlineType, Webhook
from provisa.core.host_code import refuse_host_code
from provisa.core.repositories import data_product as data_product_repo
from provisa.core.repositories.command_template import refuse_unreturned_column
from provisa.core.repositories.consequences import admit_delete
from provisa.core.repositories.integrity import Dependent, ObjectRef, remove_parts
from provisa.core.repositories.mask_lists import refuse_unreachable_masks
from provisa.security.masking import refuse_non_text_constant
from provisa.core.schema_org import tracked_functions, tracked_webhooks

if TYPE_CHECKING:
    from provisa.core.database import Connection


def stored_bindings(bindings: dict[str, CommandBinding]) -> dict[str, dict]:  # REQ-2168
    """A command's bindings as stored: each language's, what it declares alone."""
    return {k: v.model_dump(exclude_defaults=True) for k, v in bindings.items()}


def stored_contract(contract: FreshnessContract | None) -> dict | None:  # REQ-858
    """A command's freshness contract as its row holds it; None for one that declares none."""
    return None if contract is None else contract.model_dump()


async def upsert_function(  # REQ-205, REQ-206, REQ-207, REQ-304, REQ-305, REQ-306
    conn: "Connection",
    func: Function,
    return_schema: dict | None = None,
) -> int | None:
    """Upsert a tracked DB function. Returns the row id. A system command's grant override, as a
    configuration declares it, is saved by :func:`set_system_grant`; any other function named as a
    system command changes its definition and is refused (REQ-1008)."""
    if func.impl_kind == builtin_commands.SYSTEM_GRANT:
        _refuse_definition_in_grant(func)
        return await set_system_grant(conn, func.name, func.visible_to)
    if builtin_commands.shipped(func.name) is not None:
        raise builtin_commands.SystemCommandReadOnly(func.name)
    refuse_host_code(func.name, func.impl_kind)  # REQ-2134: config load and the admin API alike
    await refuse_unreachable_masks(  # REQ-2059
        conn, {c.name: c.model_dump()["masks"] for c in func.output_columns or []}
    )
    for _col in func.output_columns or []:  # REQ-2131
        refuse_non_text_constant(_col.name, _col.model_dump()["masks"], _col.type)
    model_change.name("upsert", model_change.uri(model_uri.command_uri, func.name))  # REQ-1524
    domain_id = domain_policy.command_domain_id(func.domain_id, func.name)  # REQ-1531
    # REQ-1634: a command keeps to the domain of every product it is a member of.
    await data_product_repo.require_domain_of_products(
        conn,
        await data_product_repo.products_of_command(conn, func.name),
        domain_id,
        f"command {func.name}",
    )
    vals = {
        "name": func.name,
        "source_id": func.source_id,
        "schema_name": func.schema_name,
        "function_name": func.function_name,
        "returns": func.returns,
        # JSON columns take Python objects directly.
        "arguments": [a.stored() for a in func.arguments],
        "visible_to": func.visible_to,
        "domain_id": domain_id,
        "description": func.description,
        "kind": func.kind,
        "return_schema": return_schema,
        # REQ-1159: canonical IR-typed output dataset contract (return_schema is its GraphQL projection).
        # An empty list declares no outputs (a VOID command, REQ-2001); None declares none.
        "output_columns": [c.model_dump() for c in func.output_columns]
        if func.output_columns is not None
        else None,
        # REQ-885: implementation kind + swappable binding (JSON), decoupled from addressing.
        "impl_kind": func.impl_kind,
        "binding": func.binding,
        "materialize": func.materialize,
        "requires_approval": func.requires_approval,  # REQ-1924
        "writes_table": func.writes_table,  # REQ-1924, REQ-871
        "language_bindings": stored_bindings(func.language_bindings),  # REQ-2168
        "source_type": func.source_type,  # REQ-1986
        "exposed_as_table": func.exposed_as_table,  # REQ-1986
        "hints": func.hints.model_dump(),  # REQ-2478
        "freshness_contract": stored_contract(func.freshness_contract),  # REQ-858
    }
    await refuse_unreturned_column(conn, vals)  # REQ-2466
    update_cols = [
        "source_id",
        "schema_name",
        "function_name",
        "returns",
        "arguments",
        "visible_to",
        "domain_id",
        "description",
        "kind",
        "return_schema",
        "output_columns",
        "impl_kind",
        "binding",
        "materialize",
        "requires_approval",
        "writes_table",
        "language_bindings",
        "source_type",
        "exposed_as_table",
        "hints",
        "freshness_contract",
    ]
    function_id = await conn.upsert_returning(
        tracked_functions,
        vals,
        index_elements=["name"],
        returning="id",
        update_columns=update_cols,
        set_extra={"updated_at": _sa_func.now()},
    )
    return function_id


def _refuse_definition_in_grant(func: Function) -> None:  # REQ-1008
    """A grant override holds the roles only: one declaring anything of a definition is refused."""
    command = builtin_commands.require_system(func.name)
    grant = Function(
        name=func.name,
        source_id="",
        function_name="",
        returns="",
        visible_to=func.visible_to,
        domain_id=command["domain_id"],
        impl_kind=builtin_commands.SYSTEM_GRANT,
    )
    if func.model_dump() != grant.model_dump():
        raise builtin_commands.SystemCommandReadOnly(func.name)


async def set_system_grant(  # REQ-1008 (amended 2026-12-02)
    conn: "Connection", name: str, visible_to: list[str]
) -> int | None:
    """Grant the system command ``name`` to ``visible_to`` in this org, in place of its shipped
    grant: a tracked_functions row of impl_kind ``system_grant`` holding only the roles. Its
    domain is the shipped command's, written so the row sits where the command does."""
    command = builtin_commands.require_system(name)
    model_change.name("update", model_change.uri(model_uri.command_uri, name))  # REQ-1524
    return await conn.upsert_returning(
        tracked_functions,
        {
            "name": name,
            "visible_to": list(visible_to),
            "domain_id": command["domain_id"],
            "impl_kind": builtin_commands.SYSTEM_GRANT,
        },
        index_elements=["name"],
        returning="id",
        update_columns=["visible_to"],
        set_extra={"updated_at": _sa_func.now()},
    )


async def remove_system_grant(conn: "Connection", name: str) -> bool:  # REQ-1008
    """Drop the org's grant override of the system command ``name``: its shipped grant applies
    again. False when there was none."""
    builtin_commands.require_system(name)
    model_change.name("update", model_change.uri(model_uri.command_uri, name))  # REQ-1524
    result = await conn.execute_core(
        _delete(tracked_functions).where(
            tracked_functions.c.name == name,
            tracked_functions.c.impl_kind == builtin_commands.SYSTEM_GRANT,
        )
    )
    return bool(result.rowcount)


async def _update_one(conn: "Connection", table: Table, name: str, values: dict[str, Any]) -> int:
    """Set ``values`` on the command or webhook ``name`` and stamp ``updated_at``. Returns the
    row count changed, 0 when there is no such object."""
    model_change.name("update", model_change.uri(model_uri.command_uri, name))  # REQ-1524
    result = await conn.execute_core(
        _update(table).where(table.c.name == name).values(**values, updated_at=_sa_func.now())
    )
    return int(result.rowcount or 0)


async def update_function(
    conn: "Connection", name: str, values: dict[str, Any]
) -> int:  # REQ-205, REQ-1919
    """Change the stored columns of tracked function ``name``: the admin edit. Returns the row
    count changed, 0 when there is no such function. A system command's definition is refused:
    its grant is changed by :func:`set_system_grant` (REQ-1008)."""
    if builtin_commands.shipped(name) is not None:
        raise builtin_commands.SystemCommandReadOnly(name)
    await refuse_unreturned_column(conn, {**values, "name": name})  # REQ-2466
    return await _update_one(conn, tracked_functions, name, values)


async def update_webhook(
    conn: "Connection", name: str, values: dict[str, Any]
) -> int:  # REQ-209, REQ-1919
    """Change the stored columns of tracked webhook ``name``: the admin edit. Returns the row
    count changed, 0 when there is no such webhook."""
    return await _update_one(conn, tracked_webhooks, name, values)


async def freshness_contracts(conn: "Connection") -> dict[tuple[str, str], dict[str, Any]]:
    """Every stored command and webhook that declares a freshness contract (REQ-858), its row:
    read before a load writes, for :func:`ask_for_freshness_contracts` after."""
    held: dict[tuple[str, str], dict[str, Any]] = {}
    for table in (tracked_functions, tracked_webhooks):
        rows = await conn.execute_core(
            select(table).where(table.c.freshness_contract.is_not(None)).order_by(table.c.name)
        )
        held |= {(table.name, r.name): dict(r._mapping) for r in rows.fetchall()}
    return held


async def ask_for_freshness_contracts(
    conn: "Connection",
    held: dict[tuple[str, str], dict[str, Any]],
    right: freshness_contract.ContractRight | None,
) -> None:
    """Asked by every load of a model once it has written, in its transaction: each freshness
    contract stored now is one the store ``held`` before, or one ``right`` admits
    (``freshness_contract.require_right``). A refusal takes back what the load wrote."""
    for key, stored in (await freshness_contracts(conn)).items():
        freshness_contract.require_right(held.get(key), stored, right)


async def set_kind(
    conn: "Connection", table: Table, name: str, kind: str
) -> int:  # REQ-870, REQ-1944, REQ-1919
    """Reclassify the command or webhook ``name`` (``table`` is tracked_functions or
    tracked_webhooks). Returns the row count changed."""
    if table is not tracked_functions and table is not tracked_webhooks:
        raise ValueError(f"set_kind writes a command or a webhook, not {table.name}")
    return await _update_one(conn, table, name, {"kind": kind})


async def save_webhook(conn: "Connection", row: dict[str, Any]) -> None:  # REQ-209, REQ-1919
    """Create tracked webhook ``row["name"]``, or replace every other column of the stored one:
    the admin registration, whose ``row`` is already validated. Stamps ``updated_at``."""
    model_change.name("upsert", model_change.uri(model_uri.command_uri, row["name"]))  # REQ-1524
    await conn.upsert(
        tracked_webhooks,
        {**row, "updated_at": _sa_func.now()},
        index_elements=["name"],
        update_columns=[c for c in row if c != "name"] + ["updated_at"],
    )


async def get_function(conn: "Connection", name: str) -> dict | None:  # REQ-205, REQ-304
    """Get a tracked function by name."""
    result = await conn.execute_core(
        select(tracked_functions).where(tracked_functions.c.name == name)
    )
    row = result.fetchone()
    if row is None:
        return None
    r = dict(row._mapping)
    r["arguments"] = r["arguments"] or []
    return r


async def list_functions(conn: "Connection") -> list[dict]:  # REQ-205, REQ-360
    """List all tracked functions."""
    result = await conn.execute_core(select(tracked_functions).order_by(tracked_functions.c.id))
    out = []
    for row in result.fetchall():
        r = dict(row._mapping)
        r["arguments"] = r["arguments"] or []
        out.append(r)
    return out


class CommandDeleteRefused(Exception):
    """A command or webhook that may not be deleted because other objects refer to it;
    ``dependents`` lists them."""

    def __init__(self, name: str, dependents: list[Dependent]) -> None:
        self.name = name
        self.dependents = dependents
        # What a refusal says before naming its dependents (REQ-2152: the API layer names only
        # those its caller may read).
        self.lead = f"{name!r} is still referred to by"
        named = ", ".join(f"{d.ref.kind} {d.ref.id}" for d in dependents)
        super().__init__(f"{self.lead}: {named}")


async def _delete_one(conn: "Connection", kind: str, table, name: str) -> bool:  # REQ-1918
    """Delete one command or webhook through the dependency guard: an agent that features it
    blocks it and is named (REQ-2465). What goes with it is its parts — the row filters
    defined on it and its tag assignments — which no foreign key would remove. One transaction."""
    ref = ObjectRef(kind, name)
    async with conn.transaction():
        found = await conn.execute_core(select(table.c.name).where(table.c.name == name))
        if found.fetchone() is None:
            return False
        await admit_delete(conn, ref, lambda blocking: CommandDeleteRefused(name, blocking))
        await remove_parts(conn, ref)
        await conn.execute_core(_delete(table).where(table.c.name == name))
    return True


async def delete_function(conn: "Connection", name: str) -> bool:  # REQ-205, REQ-1918
    """Delete a tracked function by name: THE delete, for every surface. A system command is not
    deleted: its grant override is removed by :func:`remove_system_grant` (REQ-1008)."""
    if builtin_commands.shipped(name) is not None:
        raise builtin_commands.SystemCommandReadOnly(name)
    model_change.name("delete", model_change.uri(model_uri.command_uri, name))  # REQ-1524
    return await _delete_one(conn, "command", tracked_functions, name)


async def upsert_webhook(
    conn: "Connection", wh: Webhook
) -> int | None:  # REQ-209, REQ-210, REQ-211, REQ-1919
    """Upsert a tracked webhook. Returns the row id."""
    await refuse_unreachable_masks(  # REQ-2059
        conn, {c.name: c.model_dump()["masks"] for c in wh.inline_return_type}
    )
    for _col in wh.inline_return_type:  # REQ-2131
        refuse_non_text_constant(_col.name, _col.model_dump()["masks"], _col.type)
    model_change.name("upsert", model_change.uri(model_uri.command_uri, wh.name))  # REQ-1524
    vals = {
        "name": wh.name,
        "url": wh.url,
        "method": wh.method,
        "timeout_ms": wh.timeout_ms,
        "returns": wh.returns,
        # JSON columns take Python objects directly.
        "inline_return_type": [t.model_dump() for t in wh.inline_return_type],
        "arguments": [a.stored() for a in wh.arguments],
        "visible_to": wh.visible_to,
        "domain_id": domain_policy.command_domain_id(wh.domain_id, wh.name),  # REQ-1531
        "description": wh.description,
        "kind": wh.kind,
        "requires_approval": wh.requires_approval,  # REQ-209, REQ-1924
        "hints": wh.hints.model_dump(),  # REQ-2478
        "freshness_contract": stored_contract(wh.freshness_contract),  # REQ-858
    }
    webhook_id = await conn.upsert_returning(
        tracked_webhooks,
        vals,
        index_elements=["name"],
        returning="id",
        update_columns=[
            "url",
            "method",
            "timeout_ms",
            "returns",
            "inline_return_type",
            "arguments",
            "visible_to",
            "domain_id",
            "description",
            "kind",
            "requires_approval",
            "hints",
            "freshness_contract",
        ],
    )
    return webhook_id


async def get_webhook(conn: "Connection", name: str) -> dict | None:  # REQ-209, REQ-210
    """Get a tracked webhook by name."""
    result = await conn.execute_core(
        select(tracked_webhooks).where(tracked_webhooks.c.name == name)
    )
    row = result.fetchone()
    if row is None:
        return None
    r = dict(row._mapping)
    r["arguments"] = r["arguments"] or []
    r["inline_return_type"] = r["inline_return_type"] or []
    return r


async def list_webhooks(conn: "Connection") -> list[dict]:  # REQ-209, REQ-360
    """List all tracked webhooks."""
    result = await conn.execute_core(select(tracked_webhooks).order_by(tracked_webhooks.c.id))
    out = []
    for row in result.fetchall():
        r = dict(row._mapping)
        r["arguments"] = r["arguments"] or []
        r["inline_return_type"] = r["inline_return_type"] or []
        out.append(r)
    return out


async def delete_webhook(conn: "Connection", name: str) -> bool:  # REQ-209, REQ-1918
    """Delete a tracked webhook by name: THE delete, for every surface."""
    model_change.name("delete", model_change.uri(model_uri.command_uri, name))  # REQ-1524
    return await _delete_one(conn, "webhook", tracked_webhooks, name)


async def remove_all(conn: "Connection") -> None:
    """Remove every command and webhook: the config loader's full replace, which declares them
    as a set. It is not a deletion of one object and does not ask the dependency guard."""
    await conn.execute_core(_delete(tracked_functions))
    await conn.execute_core(_delete(tracked_webhooks))


def function_from_dict(d: dict) -> Function:  # REQ-205, REQ-304
    """Reconstruct a Function model from a DB row dict."""
    return Function(
        name=d["name"],
        source_id=d["source_id"],
        schema_name=d["schema_name"],
        function_name=d["function_name"],
        returns=d["returns"],
        arguments=[FunctionArgument(**a) for a in d.get("arguments", [])],
        visible_to=d.get("visible_to", []),
        domain_id=d.get("domain_id", ""),
        description=d.get("description"),
        kind=d.get("kind", "mutation"),
        impl_kind=d.get("impl_kind", "source_procedure"),
        binding=d.get("binding") or {},
        materialize=bool(d.get("materialize", False)),
        requires_approval=bool(d.get("requires_approval", False)),
        writes_table=d.get("writes_table"),
        language_bindings=d["language_bindings"],  # REQ-2168
        source_type=d.get("source_type"),  # REQ-1986
        exposed_as_table=d.get("exposed_as_table"),  # REQ-1986
        hints=d["hints"],  # REQ-2478
        freshness_contract=d["freshness_contract"],  # REQ-858
    )


def webhook_from_dict(d: dict) -> Webhook:  # REQ-209, REQ-210
    """Reconstruct a Webhook model from a DB row dict."""
    return Webhook(
        name=d["name"],
        url=d["url"],
        method=d.get("method", "POST"),
        timeout_ms=d.get("timeout_ms", 5000),
        returns=d.get("returns"),
        inline_return_type=[InlineType(**t) for t in d.get("inline_return_type", [])],
        arguments=[FunctionArgument(**a) for a in d.get("arguments", [])],
        visible_to=d.get("visible_to", []),
        domain_id=d.get("domain_id", ""),
        description=d.get("description"),
        kind=d.get("kind", "mutation"),
        requires_approval=bool(d["requires_approval"]),  # REQ-209, REQ-1924
        hints=d["hints"],  # REQ-2478
        freshness_contract=d["freshness_contract"],  # REQ-858
    )
