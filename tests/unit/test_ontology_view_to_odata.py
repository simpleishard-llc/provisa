# Copyright (c) 2026 Kenneth Stott
# Canary: ae12a582-2faf-4730-9f83-1f46bcc47aa9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Ontology View's own queries on OData (REQ-2136, OPEN AS QUERY): the text
provisa-ui/src/components/graph3d builds, over the system schemas' tables and their relationships
(META_RELATIONSHIPS). The view as it opens has a request; a view kept by what its terms are
related to (Unconnected off, a search's hops, Data's products) has none, and says which part."""

# Requirements: REQ-2136, REQ-2193

from __future__ import annotations

import pytest

from provisa.api._meta_seed import META_RELATIONSHIPS
from provisa.api.odata.request import odata_writer
from provisa.api.role_surface import RoleSurface
from provisa.compiler.context import build_context
from provisa.compiler.graphql_to_api import api_requests
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.parser import coerce_variable_defaults, parse_query
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_to_api import Equivalent

_COLUMNS: dict[tuple[str, str], str] = {
    ("ontology", "_terms"): "id:integer name definition deprecated:boolean retired:boolean status "
    "grounding identity_gap:boolean term_domains",
    ("ontology", "_term_edges"): "id:integer from_term_id:integer to_term_id:integer rel_type",
    ("ontology", "_domains"): "id term_id:integer domain_id",
    ("ontology", "_term_refs"): "id term_id:integer column_key table_id:integer domain_id "
    "table_name column_name",
    ("meta", "registered_tables"): "id:integer domain_id table_name class_term_id:integer",
    ("meta", "table_columns"): "id:integer table_id:integer column_name column_key",
    ("meta", "data_products"): "id name domain_id",
    ("meta", "data_product_tables"): "id product_id table_id:integer",
}
_IDS = {name: i for i, (_domain, name) in enumerate(_COLUMNS, 1)}
_TYPED = {
    name: [(c.partition(":")[0], c.partition(":")[2] or "varchar") for c in columns.split()]
    for (_domain, name), columns in _COLUMNS.items()
}


@pytest.fixture(scope="module")
def surface() -> RoleSurface:
    si = SchemaInput(
        tables=[
            {
                "id": _IDS[name],
                "source_id": "provisa-admin",
                "domain_id": domain,
                "schema_name": "public",
                "table_name": name,
                "columns": [
                    {"column_name": c, "visible_to": ["admin"], "is_primary_key": c == "id"}
                    for c, _type in _TYPED[name]
                ],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
            for domain, name in _COLUMNS
        ],
        relationships=[
            {
                "id": rid,
                "source_table_id": _IDS[source],
                "target_table_id": _IDS[target],
                "source_column": source_column,
                "target_column": target_column,
                "cardinality": cardinality,
                "alias": alias,
                "graphql_alias": field,
            }
            for (
                rid,
                _source_id,
                source,
                source_column,
                target_column,
                cardinality,
                _target_id,
                target,
                alias,
                field,
            ) in META_RELATIONSHIPS
            if source in _IDS
            and target in _IDS
            and source_column in dict(_TYPED[source])
            and target_column in dict(_TYPED[target])
        ],
        column_types={
            _IDS[name]: [
                ColumnMetadata(column_name=c, data_type=t, is_nullable=c != "id")
                for c, t in columns
            ]
            for name, columns in _TYPED.items()
        },
        naming_rules=[],
        role={
            "id": "admin",
            "capabilities": ["query_development"],
            "domain_access": ["*", "meta", "ontology", "ops"],
        },
        domains=[
            {"id": "ontology", "description": "Ontology"},
            {"id": "meta", "description": "Meta"},
        ],
        domain_prefix=True,
    )
    context = build_context(si)
    return RoleSurface(
        schema=generate_schema(si),
        context=context,
        rls=RLSContext.empty(),
        table_path_map={
            meta.field_name: {"domain_id": meta.domain_id, "path_name": meta.table_name}
            for meta in context.tables.values()
        },
    )


#: Each view that has a request, as ontologyQuery.ts writes its query.
_OPENS = {
    "ontology": (
        "query Ontology { _terms: on_terms { id name definition deprecated retired status "
        "grounding identityGap edgesOut { id fromTermId toTermId relType targetTerm { id } } "
        'tables(where: { _not: { domainId: { in: ["entities","meta","ontology","ops"] } } }) { id '
        "tableName domainId } } }"
    ),
    "domains_columns": (
        "query Ontology { _terms: on_terms { id name definition deprecated retired status "
        "grounding identityGap edgesOut { id fromTermId toTermId relType targetTerm { id } } "
        'tables(where: { _not: { domainId: { in: ["entities","meta","ontology","ops"] } } }) { id '
        "tableName domainId } domains(where: { _not: { domainId: { in: "
        '["entities","meta","ontology","ops"] } } }) { domainId } refs(where: { _not: { domainId: '
        '{ in: ["entities","meta","ontology","ops"] } } }) { columnKey tableId domainId tableName '
        "columnName registeredTable { id tableColumns { columnKey } dataProductTables { "
        "dataProduct { id } } } } } }"
    ),
    "hidden": (
        "query Ontology { _terms: on_terms(where: { status: { in: "
        '["approved","draft","deprecated"] } }) { id name definition deprecated retired status '
        "grounding identityGap edgesOut { id fromTermId toTermId relType targetTerm { id } } "
        'tables(where: { _not: { domainId: { in: ["entities","meta","ontology","ops"] } } }) { id '
        "tableName domainId } } }"
    ),
    "one_domain": (
        'query Ontology { _terms: on_terms(where: { _or: [{ termDomains: { like: "%|sales|%" } }, '
        '{ termDomains: { like: "%|*|%" } }] }) { id name definition deprecated retired status '
        "grounding identityGap edgesOut { id fromTermId toTermId relType targetTerm { id } } "
        'tables(where: { _and: [{ _not: { domainId: { in: ["entities","meta","ontology","ops"] } '
        '} }, { domainId: { in: ["sales"] } }] }) { id tableName domainId } domains(where: { '
        '_and: [{ _not: { domainId: { in: ["entities","meta","ontology","ops"] } } }, { domainId: '
        '{ in: ["sales","*"] } }] }) { domainId } refs(where: { _and: [{ _not: { domainId: { in: '
        '["entities","meta","ontology","ops"] } } }, { domainId: { in: ["sales"] } }] }) { '
        "columnKey tableId domainId tableName columnName registeredTable { id tableColumns { "
        "columnKey } dataProductTables { dataProduct { id } } } } } }"
    ),
    "edge_types": (
        "query Ontology { _terms: on_terms { id name definition deprecated retired status "
        'grounding identityGap edgesOut(where: { relType: { in: ["KIND_OF","PART_OF"] } }) { id '
        "fromTermId toTermId relType targetTerm { id } } tables(where: { _not: { domainId: { in: "
        '["entities","meta","ontology","ops"] } } }) { id tableName domainId } refs(where: { '
        '_not: { domainId: { in: ["entities","meta","ontology","ops"] } } }) { columnKey tableId '
        "domainId tableName columnName registeredTable { id tableColumns { columnKey } "
        "dataProductTables { dataProduct { id } } } } } }"
    ),
    "search_all_hops": (
        'query Ontology { _terms: on_terms(where: { _or: [{ name: { ilike: "%cust%" } }, { '
        'definition: { ilike: "%cust%" } }] }) { id name definition deprecated retired status '
        "grounding identityGap edgesOut { id fromTermId toTermId relType targetTerm { id } } "
        "edgesIn { id fromTermId toTermId relType sourceTerm { id } } tables(where: { _not: { "
        'domainId: { in: ["entities","meta","ontology","ops"] } } }) { id tableName domainId } } '
        "}"
    ),
}
#: Each view that has none, and the relationship it is kept by.
_REFUSED = {
    "every_layer": (
        (
            "query Ontology { _terms: on_terms { id name definition deprecated retired status "
            "grounding identityGap edgesOut { id fromTermId toTermId relType targetTerm { id } } "
            'tables(where: { _not: { domainId: { in: ["entities","meta","ontology","ops"] } } }) { id '
            "tableName domainId dataProductTables(where: { dataProduct: { _not: { domainId: { in: "
            '["entities","meta","ontology","ops"] } } } }) { dataProduct { id name domainId } } } '
            'domains(where: { _not: { domainId: { in: ["entities","meta","ontology","ops"] } } }) { '
            'domainId } refs(where: { _not: { domainId: { in: ["entities","meta","ontology","ops"] } '
            "} }) { columnKey tableId domainId tableName columnName registeredTable { id tableColumns "
            "{ columnKey } dataProductTables(where: { dataProduct: { _not: { domainId: { in: "
            '["entities","meta","ontology","ops"] } } } }) { dataProduct { id name domainId } } } } } '
            "}"
        ),
        "dataProduct",
    ),
    "unconnected_off": (
        (
            "query Ontology { _terms: on_terms(where: { _or: [{ edgesOut: { } }, { edgesIn: { } }, { "
            'tables: { _not: { domainId: { in: ["entities","meta","ontology","ops"] } } } }, { refs: '
            '{ _not: { domainId: { in: ["entities","meta","ontology","ops"] } } } }] }) { id name '
            "definition deprecated retired status grounding identityGap edgesOut { id fromTermId "
            "toTermId relType targetTerm { id } } tables(where: { _not: { domainId: { in: "
            '["entities","meta","ontology","ops"] } } }) { id tableName domainId } refs(where: { '
            '_not: { domainId: { in: ["entities","meta","ontology","ops"] } } }) { columnKey tableId '
            "domainId tableName columnName registeredTable { id tableColumns { columnKey } "
            "dataProductTables { dataProduct { id } } } } } }"
        ),
        "edgesOut",
    ),
    "search_two_hops": (
        (
            'query Ontology { _terms: on_terms(where: { _or: [{ _or: [{ name: { ilike: "%cust%" } }, '
            '{ definition: { ilike: "%cust%" } }] }, { edgesIn: { sourceTerm: { _or: [{ _or: [{ name: '
            '{ ilike: "%cust%" } }, { definition: { ilike: "%cust%" } }] }, { edgesIn: { sourceTerm: '
            '{ _or: [{ name: { ilike: "%cust%" } }, { definition: { ilike: "%cust%" } }] } } }, { '
            'edgesOut: { targetTerm: { _or: [{ name: { ilike: "%cust%" } }, { definition: { ilike: '
            '"%cust%" } }] } } }] } } }, { edgesOut: { targetTerm: { _or: [{ _or: [{ name: { ilike: '
            '"%cust%" } }, { definition: { ilike: "%cust%" } }] }, { edgesIn: { sourceTerm: { _or: [{ '
            'name: { ilike: "%cust%" } }, { definition: { ilike: "%cust%" } }] } } }, { edgesOut: { '
            'targetTerm: { _or: [{ name: { ilike: "%cust%" } }, { definition: { ilike: "%cust%" } }] '
            "} } }] } } }] }) { id name definition deprecated retired status grounding identityGap "
            "edgesOut { id fromTermId toTermId relType targetTerm { id } } edgesIn { id fromTermId "
            "toTermId relType sourceTerm { id } } tables(where: { _not: { domainId: { in: "
            '["entities","meta","ontology","ops"] } } }) { id tableName domainId } } }'
        ),
        "edgesIn",
    ),
}


def _request(surface: RoleSurface, text: str) -> Equivalent:
    document = parse_query(surface.schema, text, None, ctx=surface.context)
    (requests,) = api_requests(
        document,
        coerce_variable_defaults(document, {}),
        surface.schema,
        surface.context,
        surface.table_path_map,
        {"odata": odata_writer(surface)},
    )
    return requests["odata"]


@pytest.mark.parametrize("view", _OPENS)
def test_a_view_opens_as_an_odata_request(surface, view):
    request = _request(surface, _OPENS[view])
    assert request.query is not None, f"{request.clause}: {request.reason}"
    assert request.query.startswith("/data/odata/on_terms?")


@pytest.mark.parametrize("view", _REFUSED)
def test_a_view_kept_by_a_relationship_names_it(surface, view):
    text, clause = _REFUSED[view]
    request = _request(surface, text)
    assert request.query is None
    assert request.clause == clause
