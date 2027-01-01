# Copyright (c) 2026 Kenneth Stott
# Canary: 5b7e1c94-2f0a-4d63-9a8e-c41d7f3b6e25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1387 (ENDINGS ARE PUBLISHED): an exported ontology writes a retired term owl:deprecated true,
and dcterms:isReplacedBy only when a person named a successor. Read back in, the export gives the
same endings."""

# Requirements: REQ-1387

from __future__ import annotations

import pytest
from rdflib import OWL, Graph, Literal, URIRef
from rdflib.namespace import DCTERMS

from provisa.api.admin import ontology_import_router as router
from provisa.core.repositories import glossary as glossary_repo
from provisa.ontology_import import export, parse
from tests.unit.test_ontology_import_api import _request, _terms, _upload, api  # noqa: F401

pytestmark = pytest.mark.asyncio

EX = "https://example.org/"
TURTLE = f"""
@prefix owl: <http://www.w3.org/2002/07/owl#> .
<{EX}Client> a owl:Class .
<{EX}Customer> a owl:Class .
<{EX}Fax> a owl:Class .
<{EX}Ledger> a owl:Class ; owl:deprecated false .
""".encode()


def _iri(name: str) -> URIRef:
    return URIRef(EX + name)


def _endings(graph: Graph) -> set[tuple]:
    return {
        t for p in (OWL.deprecated, DCTERMS.isReplacedBy) for t in graph.triples((None, p, None))
    }


async def _import(api, data: bytes, name: str) -> int:  # noqa: F811
    review = await router.import_ontology(_request(_upload(data, name)))
    await router.apply_import(review["import"]["id"], _request())
    return review["import"]["id"]


async def _export(import_id: int, fmt: str = "turtle"):
    return await router.export_import(import_id, _request(), format=fmt)


def _graph(response, fmt: str = "turtle") -> Graph:
    return Graph().parse(data=bytes(response.body), format=fmt)


async def _retire(api, term_id: int, successor: int | None) -> None:  # noqa: F811
    async with api.db.acquire() as conn:
        await glossary_repo.retire_term(
            conn, term_id, reason="no longer used", successor=successor, by="alice"
        )


@pytest.mark.parametrize("fmt", sorted(export.FORMATS))
async def test_a_retired_term_is_written_as_an_ending_and_reads_back_the_same(api, fmt):  # noqa: F811
    import_id = await _import(api, TURTLE, "crm.ttl")
    terms = await _terms(api)
    await _retire(api, terms["client"]["id"], terms["customer"]["id"])
    await _retire(api, terms["fax"]["id"], None)
    response = await _export(import_id, fmt)
    endings = {
        (_iri("Client"), OWL.deprecated, Literal(True)),
        (_iri("Client"), DCTERMS.isReplacedBy, _iri("Customer")),
        # No successor was named, so none is stated.
        (_iri("Fax"), OWL.deprecated, Literal(True)),
        (_iri("Ledger"), OWL.deprecated, Literal(False)),
    }
    assert _endings(_graph(response, fmt)) == endings
    assert response.headers["X-Provisa-Left-Out"] == "{}"
    # Read back in, and written out again from what the import keeps.
    suffix = {"turtle": "ttl", "xml": "rdf", "nt": "nt", "json-ld": "jsonld"}[fmt]
    again = parse.parse(f"again.{suffix}", bytes(response.body))
    rows = [
        {"id": n, "name": i.name, "iri": i.iri, "status": "draft"}
        for n, i in enumerate(again.items)
    ]
    kept = {n: i.statements for n, i in enumerate(again.items)}
    assert _endings(export.graph_of(rows, [], kept, {}).graph) == endings


async def test_a_retirement_overrides_what_the_ontology_said_of_the_term(api):  # noqa: F811
    import_id = await _import(api, TURTLE, "crm.ttl")
    await _retire(api, (await _terms(api))["ledger"]["id"], None)
    assert _endings(_graph(await _export(import_id))) == {
        (_iri("Ledger"), OWL.deprecated, Literal(True))
    }


async def test_only_the_successor_a_person_named_is_written_for_a_retired_term(api):  # noqa: F811
    """A successor the ontology stated gives way to the retirement's own, or to none."""
    stated = f"""
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix dcterms: <http://purl.org/dc/terms/> .
<{EX}Customer> a owl:Class .
<{EX}Client> a owl:Class ; dcterms:isReplacedBy <{EX}Old> .
<{EX}Fax> a owl:Class ; dcterms:isReplacedBy <{EX}Old> .
<{EX}Telex> a owl:Class ; owl:deprecated true ; dcterms:isReplacedBy <{EX}Old> .
""".encode()
    import_id = await _import(api, stated, "crm.ttl")
    terms = await _terms(api)
    await _retire(api, terms["client"]["id"], terms["customer"]["id"])
    await _retire(api, terms["fax"]["id"], None)
    assert _endings(_graph(await _export(import_id))) == {
        (_iri("Client"), OWL.deprecated, Literal(True)),
        (_iri("Client"), DCTERMS.isReplacedBy, _iri("Customer")),
        (_iri("Fax"), OWL.deprecated, Literal(True)),
        # Not retired here: what the ontology states of it is kept as it was read.
        (_iri("Telex"), OWL.deprecated, Literal(True)),
        (_iri("Telex"), DCTERMS.isReplacedBy, _iri("Old")),
    }


async def test_a_successor_from_outside_the_import_is_named_by_its_iri(api):  # noqa: F811
    import_id = await _import(api, TURTLE, "crm.ttl")
    await _import(
        api, b"<https://other.org/Buyer> a <http://www.w3.org/2002/07/owl#Class> .", "o.ttl"
    )
    terms = await _terms(api)
    await _retire(api, terms["client"]["id"], terms["buyer"]["id"])
    graph = _graph(await _export(import_id))
    buyer = URIRef("https://other.org/Buyer")
    assert (_iri("Client"), DCTERMS.isReplacedBy, buyer) in graph
    # It is named, and nothing of it is exported with this ontology.
    assert not list(graph.triples((buyer, None, None)))


async def test_a_successor_with_no_iri_is_counted_and_never_given_one(api):  # noqa: F811
    import_id = await _import(api, TURTLE, "crm.ttl")
    async with api.db.acquire() as conn:
        buyer = await glossary_repo.create_abstract_term(conn, "buyer", domains={"d"})
    await _retire(api, (await _terms(api))["client"]["id"], buyer)
    response = await _export(import_id)
    graph = _graph(response)
    assert (_iri("Client"), OWL.deprecated, Literal(True)) in graph
    assert not list(graph.triples((None, DCTERMS.isReplacedBy, None)))
    assert response.headers["X-Provisa-Left-Out"] == '{"successor with no IRI": 1}'


async def test_a_successor_the_caller_may_not_read_is_not_named(api, monkeypatch):  # noqa: F811
    import_id = await _import(api, TURTLE, "crm.ttl")
    terms = await _terms(api)
    await _retire(api, terms["client"]["id"], terms["customer"]["id"])
    readable = router._readable_terms

    async def _narrowed(conn, request):
        return [t for t in await readable(conn, request) if t["name"] != "customer"]

    monkeypatch.setattr(router, "_readable_terms", _narrowed)
    response = await _export(import_id)
    graph = _graph(response)
    assert (_iri("Client"), OWL.deprecated, Literal(True)) in graph
    assert not list(graph.triples((None, DCTERMS.isReplacedBy, None)))
    assert response.headers["X-Provisa-Left-Out"] == "{}"


async def test_a_term_in_service_is_no_ending(api):  # noqa: F811
    """A restored term, and a live one a steward related by REPLACES."""
    import_id = await _import(api, TURTLE, "crm.ttl")
    terms = await _terms(api)
    await _retire(api, terms["client"]["id"], terms["customer"]["id"])
    async with api.db.acquire() as conn:
        await glossary_repo.restore_term(conn, terms["client"]["id"], by="alice")
        await glossary_repo.add_edge(conn, terms["customer"]["id"], terms["fax"]["id"], "REPLACES")
    response = await _export(import_id)
    assert _endings(_graph(response)) == {(_iri("Ledger"), OWL.deprecated, Literal(False))}
    assert response.headers["X-Provisa-Left-Out"] == '{"REPLACES edge": 1}'
