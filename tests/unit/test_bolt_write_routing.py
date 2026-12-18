# Copyright (c) 2026 Kenneth Stott
# Canary: 6f8e1574-7870-4357-a8d9-7c085625c1c7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A model write over Bolt with nothing in the connection's session reaches the governed write
path as it did before the ephemeral layer (REQ-2176, REQ-670): the driver examples' cleanup
DELETE and their CREATE ... SET ... RETURN. Only the parse decides that a statement is a write;
an error the write itself raises is its answer, never sent on to the read path."""

# Requirements: REQ-2176, REQ-670

from __future__ import annotations

from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from provisa.compiler import temp_tables
from provisa.cypher.write_translator import CypherWriteParseError
from provisa.gql.label_map import CypherLabelMap, JunctionMapping, RelationshipMapping
from tests.unit.ephemeral_harness import model_node

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

_KNOWS = RelationshipMapping(
    rel_type="KNOWS",
    source_label="Person",
    target_label="Person",
    join_source_column="id",
    join_target_column="id",
    field_name="knows",
    via=JunctionMapping(
        catalog_name="",
        schema_name="conformance",
        table_name="knows",
        type_name="knows",
        source_columns=("from_id",),
        target_columns=("to_id",),
        source_types=(("integer", "integer"),),
        target_types=(("integer", "integer"),),
        attributes={"from": "from"},
    ),
)

_MODEL = CypherLabelMap(
    nodes={
        "Person": model_node("Person", {"id": "integer", "name": "text"}),
        "Greeting": model_node("Greeting", {"id": "integer", "message": "text"}),
    },
    relationships={"KNOWS": _KNOWS},
    aliases={"KNOWS": [_KNOWS]},
    nodes_by_table={"Person": ["Person"], "Greeting": ["Greeting"]},
)


class _Kept:
    def __init__(self, *_args, cypher, params, **_kwargs) -> None:
        self._sent = (cypher, params)

    async def planned(self, translate):
        return (await translate(*self._sent))[0]


async def _run(cypher: str, governed_write) -> object:
    from provisa.bolt.session import _execute_cypher

    held = temp_tables.TempSession()  # the connection's session, holding nothing
    token = temp_tables.bind(held)
    try:
        with ExitStack() as stack:
            for p in (
                patch("provisa.api.app.state", SimpleNamespace(contexts={"org_admin": object()})),
                patch("provisa.bolt.session._system_query", return_value=None),
                patch("provisa.bolt.session._maybe_invoke_metric_call", return_value=None),
                patch("provisa.bolt.session._maybe_invoke_command_call", return_value=None),
                patch("provisa.bolt.session._bolt_label_map", return_value=_MODEL),
                patch("provisa.bolt.session._bolt_domain_access", return_value=["*"]),
                patch("provisa.api.rest.cypher_plan.TranslationRequest", _Kept),
                patch("provisa.bolt.session._execute_write_cypher", governed_write),
            ):
                stack.enter_context(p)
            return await _execute_cypher(cypher, {"message": "hello"}, "org_admin")
    finally:
        temp_tables.unbind(token)


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (_:Person) WHERE _.id IS NOT NULL DELETE _",
        "CREATE (a:Greeting) SET a.message = $message RETURN a.message + ', from node ' + id(a)",
        # REQ-665 (amended 2026-10-28): the driver's introduction example, its relationship
        # ending on the rows the statement creates.
        "CREATE (p1:Person {name: $message}) CREATE (p2:Person {name: $message}) "
        "CREATE (p1)-[k:KNOWS {from: $message}]->(p2) RETURN p1, p2, k",
    ],
)
async def test_a_model_write_with_an_empty_session_reaches_the_governed_write_path(cypher):
    written: list[str] = []

    async def governed_write(statement, *_args):
        written.append(statement)
        return ["n"], [[1]]

    assert await _run(cypher, governed_write) == (["n"], [[1]], None)
    assert written == [cypher]


async def test_an_error_the_governed_write_raises_is_its_answer():
    async def governed_write(statement, *_args):
        raise CypherWriteParseError("Label 'Person' is not registered in the label map")

    with pytest.raises(CypherWriteParseError, match="not registered"):
        await _run("MATCH (_:Person) WHERE _.id IS NOT NULL DELETE _", governed_write)
