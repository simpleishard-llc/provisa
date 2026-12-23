# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1e4a92-3b58-4d06-9f71-2a8e5d0b6c34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2176: Polly's Cypher reads and writes the asking user's own graph session, the one the
Cypher page and Bolt use for that principal.

A node the user made on the Cypher page is matched by Polly's check of a Graph page statement and
by its drawing, under the user's own rights; another principal's session is never reached. A
session write Polly hands the Graph page opens in its editor, unrun, for the user to run.
"""

# Requirements: REQ-2176

from __future__ import annotations

import json

import pytest

from provisa.api import graph_session
from provisa.api.mcp import tools
from provisa.api.mcp.cypher_check import check_graph_read
from provisa.api.rest import cypher_session
from provisa.api.rest.cypher_exec import _build_label_map
from provisa.compiler import temp_tables
from provisa.ephemeral import seam
from provisa.gql.translator_types import CypherMistake
from tests.unit.ephemeral_harness import Session
from tests.unit.test_cache_before_route import pipe  # noqa: F401  (the shared pipeline fixture)
from tests.unit.test_cypher_cache_before_route import graph  # noqa: F401
from tests.unit.test_cypher_page_session import _request, dbs, ended  # noqa: F401
from tests.unit.test_mcp_graph_session import served  # noqa: F401
from tests.unit.test_polly_graph_cypher import _ROLE, _state as _shop_state

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

_BO = ("bo", ["analyst"])


async def _made_on_the_page(h: Session, state, statement: str) -> None:
    """``statement`` run in ``h``'s session over the role's own label map, as the page's write
    lands it."""
    model = _build_label_map(state.contexts[_ROLE], _ROLE, state)
    made = await seam.write(statement, {}, model, h.session, h.state, h.read, h.write)
    assert made is not None, "a CREATE of a label the model does not hold is the session's"


async def test_a_session_label_is_matched_by_pollys_graph_check_in_the_users_session(monkeypatch):
    state = _shop_state()
    h = Session(monkeypatch, {})
    await _made_on_the_page(h, state, "CREATE (:TEST {name: 'made on the page'})")
    query = "MATCH (t:TEST) RETURN t"
    token = temp_tables.bind(h.session)
    try:
        read = await check_graph_read(state, _ROLE, query)
    finally:
        temp_tables.unbind(token)
    assert read.problem is None
    assert read.columns == {"t": "node"}


async def test_outside_the_session_the_label_is_not_the_models(monkeypatch):
    """The same statement checked in no graph session names no label of the model: only the
    user's session holds TEST."""
    read = await check_graph_read(_shop_state(), _ROLE, "MATCH (t:TEST) RETURN t")
    assert read.problem is not None


async def test_a_page_node_is_matched_by_mcp_run_cypher_for_its_principal_alone(served):  # noqa: F811
    """A node made over /data/cypher by ada is matched by MCP's run_cypher run as ada, and not
    by one run as bo: each principal's session is its own."""
    h = served.harness
    async with cypher_session.statement(_request(), "CREATE (:Draft {text: 'page'})") as held:
        h.session = held.session
        await seam.write(
            "CREATE (:Draft {text: 'page'})", {}, h.model, h.session, h.state, h.read, h.write
        )
    body = json.loads(bytes((await cypher_session.describe(_request())).body))
    assert [entry["label"] for entry in body["labels"]] == ["Draft"]
    ada = graph_session.principal(served.state, _request().state.identity)
    read = await tools.run_cypher(
        served.state, "analyst", "MATCH (d:Draft) RETURN d.text AS t", principal=ada
    )
    assert read["rows"] == [{"t": "page"}]
    # bo's session holds no Draft, and the model none: the label is no label of bo's.
    with pytest.raises(CypherMistake, match="There is no label :Draft"):
        await tools.run_cypher(
            served.state, "analyst", "MATCH (d:Draft) RETURN d.text AS t", principal=_BO
        )
