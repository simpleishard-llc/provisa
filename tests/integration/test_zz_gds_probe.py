"""Temporary probe (removed before the job ends)."""

import json

import httpx
import pytest

from tests.smoke import test_main_is_startable as smoke

pytestmark = [pytest.mark.integration, pytest.mark.isolated]

_T = "BONDED_PAIR|LITTERMATE|SHARES_ENCLOSURE"
_L = "['BONDED_PAIR', 'LITTERMATE', 'SHARES_ENCLOSURE']"
STATEMENTS = [
    "CALL gds.graph.project.cypher('a', 'MATCH (p:PetStore:Pets) RETURN p.id AS id', "
    f"'MATCH (a:PetStore:Pets)-[:{_T}]->(b:PetStore:Pets) RETURN a.id AS source, b.id AS target') "
    "YIELD graphName, nodeCount, relationshipCount",
    f"CALL gds.graph.project('b', 'PetStore:Pets', {_L})",
    f"CALL gds.graph.project('c', 'Pets', {_L})",
    "CALL gds.graph.project('d', 'PetStore:Pets', {LITTERMATE: {orientation: 'UNDIRECTED'}})",
    "CALL gds.graph.project('e', ['PetStore:Pets', 'PetStore:Vets'], '*')",
    "CALL gds.wcc.stream('a') YIELD nodeId, componentId",
    "CALL gds.wcc.stream('b')",
    "CALL gds.pageRank.stream('a') YIELD nodeId, score",
    "CALL gds.pageRank.stats('a')",
    "CALL gds.wcc.stream('a') YIELD nodeId, componentId MATCH (p:PetStore:Pets) "
    "WHERE toString(p.id) = nodeId RETURN p.name AS name, componentId ORDER BY componentId, name",
    "CALL gds.wcc.stream('a') YIELD nodeId, componentId MATCH (p:PetStore:Pets) "
    "WHERE p.id = toInteger(nodeId) RETURN p.name AS name, componentId ORDER BY componentId, name",
    "CALL gds.pageRank.stream('a') YIELD nodeId, score MATCH (p:PetStore:Pets) "
    "WHERE toString(p.id) = nodeId RETURN p.name AS name, score ORDER BY score DESC, name LIMIT 3",
    "CALL gds.pageRank.stream('b') YIELD nodeId, score MATCH (p:PetStore:Pets) "
    "WHERE 'PetStore:Pets|' + toString(p.id) = nodeId RETURN p.name AS name, score ORDER BY score DESC",
    "CALL gds.wcc.mutate('a', {mutateProperty: 'component'}) YIELD componentCount, nodePropertiesWritten",
    "CALL gds.graph.list() YIELD graphName, nodeCount, relationshipCount, schema",
    "CALL gds.louvain.stream('a')",
    "CALL gds.pageRank.write('a', {writeProperty: 'rank'})",
    "CALL gds.graph.drop('a') YIELD graphName",
]


def test_probe():
    gen = smoke.instance.__wrapped__()
    inst = next(gen)
    out = []
    try:
        for s in STATEMENTS:
            r = httpx.post(
                f"{inst.url}/data/cypher",
                json={"query": s},
                headers={"X-Provisa-Role": "org_admin"},
                timeout=120,
            )
            out.append(f"PROBE {s}\nPROBE   -> {r.status_code} {json.dumps(r.json())[:900]}")
    finally:
        gen.close()
    pytest.fail("\n".join(out))
