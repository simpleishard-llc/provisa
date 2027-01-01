# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8c1a6e-7b24-4d95-a0e3-9c5d2f1b8e47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A tag on any kind of model object survives an environment's tree (REQ-1919, REQ-1548).

An environment is written to its files (:func:`provisa.core.env_project.project`), those files are
deployed to another environment (:func:`provisa.core.env_deploy.deploy_tree`), and the tag is read
back there on the same object. Every kind a tag may be put on is tried, so a kind whose tag the
projection gives no file, or the deploy refuses, is caught: a domain's tag once was both.
"""

# Requirements: REQ-1919, REQ-1548, REQ-1375, REQ-2208

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert, select

from provisa.core.database import Database
from provisa.core.env_deploy import deploy_tree
from provisa.core.env_project import project
from provisa.core.environments import org_schema
from provisa.core.models import MODEL_TAG_OBJECT_TYPES, TagAssignment
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import (
    agents,
    data_products,
    domains,
    glossary_terms,
    metrics,
    registered_tables,
    relationships,
    rls_rules,
    roles,
    sources,
    table_columns,
    tag_assignments,
    tags,
    tracked_functions,
)
from tests.unit.test_library_tags_stay_with_their_environment import DEV, ORG, envs  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _model(db: Database) -> dict[str, Any]:
    """One object of every taggable kind, in the domain ``sales``; the serials a tag names."""
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        await conn.execute_core(insert(domains).values(id="sales"))
        await conn.execute_core(insert(roles).values(id="reader", description="reader"))
        table_ids: dict[str, int] = {}
        for table_name in ("orders", "customers"):
            table_ids[table_name] = (
                await conn.execute_core(
                    insert(registered_tables)
                    .values(
                        source_id="pg",
                        domain_id="sales",
                        schema_name="public",
                        table_name=table_name,
                    )
                    .returning(registered_tables.c.id)
                )
            ).scalar_one()
            for column in ("id", "amount"):
                await conn.execute_core(
                    insert(table_columns).values(
                        table_id=table_ids[table_name],
                        column_name=column,
                        data_type="integer",
                        visible_to=[],
                    )
                )
        await conn.execute_core(
            insert(relationships).values(
                relation_kind="identity",  # REQ-2371
                id="placed_by",
                source_table_id=table_ids["orders"],
                target_table_id=table_ids["customers"],
                source_column="id",
                target_column="id",
                cardinality="many-to-one",
            )
        )
        await conn.execute_core(insert(tracked_functions).values(name="refund", domain_id="sales"))
        await conn.execute_core(
            insert(data_products).values(id="orders_product", name="Orders", domain_id="sales")
        )
        term_id = (
            await conn.execute_core(
                insert(glossary_terms).values(name="Customer").returning(glossary_terms.c.id)
            )
        ).scalar_one()
        rule_id = (
            await conn.execute_core(
                insert(rls_rules)
                .values(
                    table_id=table_ids["orders"],
                    role_id="reader",
                    filter_expr=b"amount > 0",
                    description="paid orders only",
                    rights="R",
                )
                .returning(rls_rules.c.id)
            )
        ).scalar_one()
        await conn.execute_core(
            insert(metrics).values(name="revenue", expression="SUM(orders.amount)")
        )
        await conn.execute_core(
            insert(agents).values(
                name="helper", domain_id="sales", roles=["reader"], chat_page=True
            )
        )
    return {"tables": table_ids, "term_id": term_id, "rule_id": rule_id}


def _on(kind: str, ids: dict[str, Any]) -> dict[str, Any]:
    """The columns that name the one object of ``kind`` :func:`_model` made."""
    orders = ids["tables"]["orders"]
    return {
        "source": {"source_id": "pg"},
        "domain": {"domain_id": "sales"},
        "table": {"table_id": orders},
        "column": {"table_id": orders, "column_name": "amount"},
        "relationship": {"relationship_id": "placed_by"},
        "command": {"command_name": "refund"},
        "command_column": {"command_name": "refund", "column_name": "amount"},
        "product": {"product_id": "orders_product"},
        "term": {"term_id": ids["term_id"]},
        "rls_rule": {"rls_rule_id": ids["rule_id"]},
        "role": {"role_id": "reader"},
        "metric": {"metric_name": "revenue"},
        "agent": {"agent_name": "helper"},
    }[kind]


#: The columns of a held assignment that say which object it is on by name, not by serial: a
#: serial is the environment's own and means nothing in another (an orders table, a term and a rule
#: are named here by what the serial points at).
_NAMED_BY = ("source_id", "domain_id", "column_name", "relationship_id", "command_name")
_NAMED_BY += ("product_id", "role_id", "metric_name", "agent_name")


async def _held(db: Database) -> set[tuple[Any, ...]]:
    """Every tag held, with the object it is on, serials replaced by what they name."""
    async with db.acquire() as conn:
        tables = {
            r.id: r.table_name
            for r in await conn.execute_core(
                select(registered_tables.c.id, registered_tables.c.table_name)
            )
        }
        terms = {
            r.id: r.name
            for r in await conn.execute_core(select(glossary_terms.c.id, glossary_terms.c.name))
        }
        rules = {
            r.id: (tables[r.table_id], r.role_id, r.rights)
            for r in await conn.execute_core(
                select(
                    rls_rules.c.id, rls_rules.c.table_id, rls_rules.c.role_id, rls_rules.c.rights
                )
            )
        }
        held = (await conn.execute_core(select(tag_assignments))).mappings().all()
    return {
        (
            row["tag_id"],
            row["object_type"],
            *(row[c] for c in _NAMED_BY),
            tables.get(row["table_id"]),
            terms.get(row["term_id"]),
            rules.get(row["rls_rule_id"]),
        )
        for row in held
    }


def _may_define(agent: str, in_domains: frozenset[str]) -> None:
    return None


@pytest.mark.parametrize("kind", MODEL_TAG_OBJECT_TYPES)
async def test_a_tag_on_every_kind_is_written_deployed_and_read_back(envs, kind):  # noqa: F811
    prod, dev = envs
    ids = await _model(dev)
    tag = f"on_{kind}"
    async with dev.acquire() as conn:
        await conn.execute_core(insert(tags).values(id=tag, applies_to=[kind]))
        await tag_repo.assign(
            conn, TagAssignment(tag_id=tag, object_type=kind, reason="kept", **_on(kind, ids))
        )
    written = await _held(dev)
    assert {(t, k) for t, k, *_ in written} == {(tag, kind)}

    async with dev.acquire() as conn:
        tree = await project(conn, org_schema(ORG, DEV))
    # seed: the roles travel too, as an environment's creation carries them (REQ-1539). The
    # deployer may define the agent (REQ-2465): who may is that right's own tests.
    await deploy_tree(prod, ORG, None, tree, ref="test", seed=True, agent_right=_may_define)

    assert await _held(prod) == written
