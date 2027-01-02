# Copyright (c) 2026 Kenneth Stott
# Canary: 5e5f0d2a-1c9b-4b6e-9a5e-1d3f7b2c8a41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Build the vendor-neutral :class:`MetadataSnapshot` from a governed config (REQ-1070).

The snapshot is derived from what Provisa already knows and enforces — sources, domains and
their stewards, tables, columns, approved relationships — plus column-level lineage resolved
from the compiled view SQL of every materialized/derived table (REQ-939, REQ-862). Nothing
here scans a warehouse or infers lineage statistically: an edge exists because a compiled
query produces that column from that column.

Every asset reference a relationship or a lineage leaf names must resolve to a table in the
config. An unresolvable or ambiguous name raises — publishing a snapshot with a silently
dropped edge would tell the external catalog that a governed derivation does not exist.
"""

# Requirements: REQ-609, REQ-862, REQ-939, REQ-1070, REQ-1375, REQ-1377, REQ-1378

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from types import EllipsisType

from provisa.api.metadata_export.governance import build_governance_tags, table_readers
from provisa.api.metadata_export.model import (
    AssetRef,
    ColumnAsset,
    DataProductAsset,
    DataQualityAssertion,
    DataQualityOutcome,
    LatestOutcomes,
    DomainAsset,
    GlossaryAxiom,
    GlossaryTermAsset,
    GlossaryTermEdge,
    GroundedTerm,
    JunctionRef,
    LineageEdge,
    MetadataSnapshot,
    ModelTag,
    OfferExport,
    OwnerRef,
    RelationshipEdge,
    ServingEndpoints,
    SourceAsset,
    TableAsset,
)
from provisa.api.metadata_export.previous_uris import model_uris
from provisa.api.metadata_export.refs import (
    SnapshotBuildError,
    TableIndex,
    UnqualifiedLineageError,
    column_ref,
    column_uri,
    data_product_ref,
    data_product_uri,
    domain_uri,
    relationship_uri,
    source_ref,
    source_uri,
    table_ref,
    table_uri,
    term_uri,
)
from provisa.core.derived_tags import derived_tags_for_table
from provisa.core.glossary import (
    agent_paths,
    agent_view,
    retired_successors,
    term_grounding,
    term_status,
)
from provisa.core.models import (
    SYSTEM_TAG_IDS,
    SYSTEM_TAGS,
    ProvisaConfig,
    Table,
    TagAssignment,
    named_in_domain,
)
from provisa.dq.contract import (
    CHECKERS,
    check_definition,
    check_severity,
    contract_checks,
    contract_dataset,
    resolve_contract_target,
)
from provisa.lineage.graph import Edge, LineageGraph, Node, build_column_graph


def _source_assets(
    config: ProvisaConfig, org_id: str | None, published_source_ids: set[str]
) -> list[SourceAsset]:
    # The Data Product filter gates sources too: a source publishes only when at least one
    # of its tables does. Publishing the whole source inventory would hand the catalog
    # internal plumbing (admin store, telemetry) and sources the admin chose not to expose.
    return [
        SourceAsset(
            ref=source_ref(source),
            id=source.id,
            source_type=source.type.value,
            description=source.description,
            semantic_uri=source_uri(org_id, source.id),
            database=source.database or "",
        )
        for source in config.sources
        if source.id in published_source_ids
    ]


def _domain_assets(
    config: ProvisaConfig,
    org_id: str | None,
    domain_stewards: Mapping[str, tuple[str, ...]],
) -> list[DomainAsset]:  # REQ-609
    from provisa.core.store_config import seeded_domains

    system = seeded_domains()
    tags: dict[str, list[str]] = {}  # REQ-1377
    for assignment in config.tag_assignments:
        if assignment.object_type == "domain" and assignment.domain_id is not None:
            tags.setdefault(assignment.domain_id, []).append(assignment.tag_id)
    assets: list[DomainAsset] = []
    for domain in config.domains:
        # REQ-1363, REQ-2219: its stewards are people whose domain_steward rows name it or a
        # domain above it.
        people = domain_stewards.get(domain.id, ())
        steward = OwnerRef(id=", ".join(people), kind="steward") if people else None
        # REQ-609: a domain with no steward is published as pending rather than omitted — the
        # catalog must show the governance gap, not a shorter list of domains. A system domain
        # needs none (REQ-2219, amended 2026-11-23).
        assets.append(
            DomainAsset(
                id=domain.id,
                description=domain.description,
                steward=steward,
                pending=steward is None and domain.id not in system,
                semantic_uri=domain_uri(org_id, domain.id),
                tags=tuple(sorted(tags.get(domain.id, []))),
            )
        )
    return assets


def _column_asset(table: Table, column, org_id: str | None) -> ColumnAsset:
    return ColumnAsset(
        ref=column_ref(table, column.name),
        name=column.name,
        data_type=column.data_type or "",
        description=column.description or "",
        aliases=(column.alias,) if column.alias else (),
        semantic_uri=column_uri(org_id, table, column.name, column.alias),
        subtype=column.subtype,  # REQ-2171
    )


def _unique_keys(table: Table) -> tuple[tuple[str, ...], ...]:  # REQ-1093, REQ-2118
    """The table's declared UNIQUE constraints, then each alternate key column on its own."""
    keys = [tuple(u.columns) for u in table.unique_constraints]
    keys += [(c.name,) for c in table.columns if c.is_alternate_key and (c.name,) not in keys]
    return tuple(keys)


def product_memberships(
    config: ProvisaConfig, product_id: str | None = None
) -> dict[tuple[str, ...], tuple[str, ...]]:
    """REQ-1634: each member table's products, any number, in id order, keyed by the table's
    physical triple: read off each product's ``tables``, which names a table by its virtual name
    (its alias, else its table name) in the product's domain, or as ``source.schema.table``.

    A name no table, or more than one of the product's domain, answers is refused. The one exception is a name in
    ``config.seeded_table_names``: a seeded table stays out of ``config.tables`` (REQ-1634 EXPORT
    KEEPS SEEDED MEMBERS) and publishes nowhere, so it has no membership to record.

    ``product_id``, when given, scopes validation to that one product: only its member
    names are resolved, so a bad reference in a different product does not raise.  A
    genuinely unresolvable name in the requested product still raises — no silent drops.
    """
    by_name: dict[str, list[Table]] = {}
    for table in config.tables:
        by_name.setdefault(table.alias or table.table_name, []).append(table)
        by_name.setdefault(".".join(table_ref(table).parts), []).append(table)
    out: dict[tuple[str, ...], list[str]] = {}
    for product in config.data_products:
        if product_id is not None and product.id != product_id:
            continue
        for name in product.tables:
            found = named_in_domain(by_name.get(name, []), product.domain_id, lambda t: t.domain_id)
            if not found and name in config.seeded_table_names:
                continue
            if len(found) != 1:
                raise ValueError(
                    f"data product {product.id!r} lists table {name!r}, which "
                    + ("no table is named" if not found else "more than one table is named")
                )
            out.setdefault(table_ref(found[0]).parts, []).append(product.id)
    return {parts: tuple(sorted(ids)) for parts, ids in out.items()}


def _table_assets(
    tables: list[Table],
    org_id: str | None,
    technical_columns: frozenset[tuple[tuple[str, ...], str]],
    product_ids: Mapping[tuple[str, ...], tuple[str, ...]],
    source_ttls: Mapping[str, int | None] | None = None,
    readers: Mapping[tuple[str, ...], tuple[str, ...]] | None = None,
) -> list[TableAsset]:
    source_ttls = source_ttls or {}
    readers = readers or {}
    return [
        TableAsset(
            ref=table_ref(table),
            name=table.table_name,
            source_id=table.source_id,
            domain_id=table.domain_id,
            description=table.description or "",
            aliases=(table.alias,) if table.alias else (),
            columns=[
                _column_asset(table, column, org_id)
                for column in table.columns
                # REQ-1375: a column tagged 'technical' is classified out of the Data Product.
                if (table_ref(table).parts, column.name) not in technical_columns
            ],
            semantic_uri=table_uri(org_id, table),
            # REQ-1592: model-report column, kept.
            data_product=bool(product_ids.get(table_ref(table).parts)),
            # REQ-1634: every product the table is a member of.
            product_ids=product_ids.get(table_ref(table).parts, ()),
            # REQ-1652: every declared key column, technical-tagged or not -- the physical table
            # carries it whether or not the Data Product exposes it.
            primary_key=tuple(c.name for c in table.columns if getattr(c, "is_primary_key", False)),
            # REQ-2118: a table with no cache_ttl of its own inherits its source's (cache_ttl.py).
            cache_ttl=(
                table.cache_ttl if table.cache_ttl is not None else source_ttls.get(table.source_id)
            ),
            is_view=table.view_sql is not None,
            unique_keys=_unique_keys(table),
            readers=readers.get(table_ref(table).parts, ()),
            writers=tuple(sorted({grant.role for grant in table.write_grants})),
        )
        for table in tables
    ]


def _contract_target(
    config: ProvisaConfig, results: Table, contract: str, contexts: Mapping
) -> tuple[str, Table]:  # REQ-1443
    """``(checker, observed)``: the checker dialect ``results``' contract is written in, and the
    config :class:`Table` its dataset resolves to.

    ``contexts`` is ``state.contexts``: the dataset names the pgwire schema/table, which only the
    compiled :class:`~provisa.compiler.sql_types.TableMeta` carries; the meta's physical triple then
    addresses the config table. A contract that fails to parse or resolve raises rather than being
    skipped — registration already refused one, so text that no longer resolves means the stored
    contract disagrees with the checker that will run it.
    """
    by_physical = {table_ref(table).parts: table for table in config.tables}
    checker = next(s.type.value for s in config.sources if s.id == results.source_id)
    meta = resolve_contract_target(contract_dataset(contract, checker), contexts)
    return checker, by_physical[(meta.source_id, meta.schema_name, meta.table_name)]


def _utc_iso(at: datetime | None) -> str | None:
    """``at`` as ODPS writes a timestamp: ISO 8601 in UTC."""
    return at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if at else None


def _data_product_assets(
    config: ProvisaConfig,
    exported: list[Table],
    org_id: str | None,
    product_ids: Mapping[tuple[str, ...], tuple[str, ...]],
    documentation_base_url: str | None = None,
    page_org_id: str = "",
    owner_emails: Mapping[str, tuple[str, ...]] | None = None,
    product_created: Mapping[str, datetime] | None = None,
    product_owners: Mapping[str, tuple[str, ...]] | None = None,
    person_emails: Mapping[str, str] | None = None,
) -> list[DataProductAsset]:
    from provisa.core.mail import admin_graphql_url, data_product_lineage_url, data_product_page_url

    # A product with no exported members does not build: publishing an empty listing would tell
    # the catalog about a product with nothing behind it. A retired one builds all the same
    # (REQ-1634 STATUS): its members went to its successor, and each catalog is told it is retired
    # rather than left listing it as it last saw it.
    members_by_product: dict[str, list[Table]] = {}
    for table in exported:
        # REQ-1634: a table is a member of each product it belongs to, any number.
        for product_id in product_ids.get(table_ref(table).parts, ()):
            members_by_product.setdefault(product_id, []).append(table)
    assets: list[DataProductAsset] = []
    for product in config.data_products:
        members = members_by_product.get(product.id, [])
        if not members and product.status != "retired":
            continue
        # REQ-2219 (amended 2026-11-23): a product's owners are people, by user id.
        owners = (product_owners or {}).get(product.id, ())
        assets.append(
            DataProductAsset(
                ref=data_product_ref(product.id),
                id=product.id,
                name=product.name,
                domain_id=product.domain_id,
                owner=OwnerRef(id=", ".join(owners), kind="data_product_owner") if owners else None,
                description=product.purpose,
                members=tuple(table_ref(t) for t in members),
                semantic_uri=data_product_uri(org_id, product.domain_id, product.id),
                support_contact=product.support_contact,
                team_role=product.team_role,
                limitations=product.limitations,
                usage=product.usage,
                version=product.version,
                status=product.status,
                support=product.support,
                custom_properties=dict(product.custom_properties),
                # An owner with no address in the directory is named by no address.
                owner_emails=tuple(
                    (person_emails or {})[u] for u in owners if u in (person_emails or {})
                ),
                team_emails=(owner_emails or {}).get(product.team_role or "", ()),
                created_at=_utc_iso((product_created or {}).get(product.id)),
                documentation_url=(
                    data_product_page_url(documentation_base_url, page_org_id, product.id)
                    if documentation_base_url
                    else None
                ),
                lineage_url=(
                    data_product_lineage_url(documentation_base_url, page_org_id, product.id)
                    if documentation_base_url
                    else None
                ),
                admin_api_url=(
                    admin_graphql_url(documentation_base_url, page_org_id)
                    if documentation_base_url
                    else None
                ),
            )
        )
    return assets


def _relationship_edges(
    config: ProvisaConfig,
    index: TableIndex,
    org_id: str | None,
    relationship_owners: Mapping[str, tuple[str, ...]],
) -> list[RelationshipEdge]:
    edges: list[RelationshipEdge] = []
    for rel in config.relationships:
        owners = relationship_owners.get(rel.id, ())
        context = f"relationship {rel.id!r}"
        source = index.resolve_published(rel.source_table_id, context)
        # A computed (function-target) relationship has no target table by design (REQ-019).
        target = (
            index.resolve_published(rel.target_table_id, context) if rel.target_table_id else None
        )
        via = index.resolve_published(rel.via_table, context) if rel.via_table else None
        # REQ-1634: an edge with a seeded table at either end, or through one, is not published.
        if (
            source is None
            or (rel.target_table_id and target is None)
            or (rel.via_table and via is None)
        ):
            continue
        edges.append(
            RelationshipEdge(
                id=rel.id,
                source=table_ref(source),
                target=table_ref(target) if target is not None else None,
                source_column=rel.source_column,
                target_column=rel.target_column,
                cardinality=rel.cardinality.value,
                alias=rel.alias,
                # REQ-2219: its owners are people holding relationship_owner rows naming it.
                owner=(
                    OwnerRef(id=", ".join(owners), kind="relationship_owner") if owners else None
                ),
                version=rel.version,
                needs_review=rel.needs_review,
                semantic_uri=relationship_uri(org_id, source, rel.alias, rel.id),
                # REQ-1586: a junction-backed edge is not a column-pair join. The declaration
                # travels out with it so a catalog can render the two hops instead of inventing a
                # direct FK between the endpoint keys.
                kind=rel.kind,
                via=(
                    JunctionRef(
                        table=table_ref(via),
                        source_column=rel.via_source_column,
                        target_column=rel.via_target_column,
                        type_column=rel.via_type_column,
                        type_value=rel.via_type_value,
                    )
                    if via is not None
                    else None
                ),
            )
        )
    return edges


def _upstream_sources(graph: LineageGraph, output_id: str) -> list[tuple[Node, tuple[str, ...]]]:
    """Walk one output column back to the real base-table columns it derives from.

    Nodes of kind ``derived`` are in-statement intermediates (a CTE or subquery column). They are
    not publishable assets, so the walk passes through them and keeps the transforms it crossed —
    the composed formula, not a bare dependency. A walk that ends on a derived node with no
    upstream is a constant projection and contributes no edge at all: it has no upstream asset,
    and inventing one would publish a derivation that does not exist.
    """
    incoming: dict[str, list[Edge]] = {}
    for edge in graph.edges:
        incoming.setdefault(edge.target, []).append(edge)

    found: list[tuple[Node, tuple[str, ...]]] = []
    # (node id, transforms crossed). ``seen`` guards a diamond (one intermediate feeding two
    # paths) from re-expanding, which a wide CTE graph would otherwise do exponentially.
    stack: list[tuple[str, tuple[str, ...]]] = [(output_id, ())]
    seen: set[tuple[str, tuple[str, ...]]] = set()
    while stack:
        node_id, transforms = stack.pop()
        if (node_id, transforms) in seen:
            continue
        seen.add((node_id, transforms))
        node = graph.nodes.get(node_id)
        if node is not None and node.kind == "source":
            found.append((node, transforms))
            continue
        for edge in incoming.get(node_id, ()):
            stack.append((edge.source, (*transforms, edge.transform)))
    return found


def _lineage_edges(
    config: ProvisaConfig, index: TableIndex, dialect: str
) -> list[LineageEdge]:  # REQ-862, REQ-939
    """Column-level lineage from each view's compiled SELECT.

    Each view is resolved on its own, so a view whose input is another view yields an edge into
    that view's column — a multi-hop derivation publishes as a chain of edges, each carrying its
    own transform, rather than one flattened claim no single query performs.
    """
    edges: list[LineageEdge] = []
    for table in config.tables:
        if table.view_sql is None:
            continue
        graph = build_column_graph(table.view_sql, dialect=dialect)
        for output_id in graph.outputs:
            output = graph.nodes[output_id]
            downstream = column_ref(table, output.column)
            for upstream_node, transforms in _upstream_sources(graph, output_id):
                if upstream_node.relation is None:
                    raise UnqualifiedLineageError(table.table_name, output.column, upstream_node.id)
                upstream_table = index.resolve_published(
                    upstream_node.relation,
                    f"view {table.table_name!r} column {output.column!r}",
                )
                if upstream_table is None:  # REQ-1634: a seeded table publishes nowhere
                    continue
                edges.append(
                    LineageEdge(
                        upstream=column_ref(upstream_table, upstream_node.column),
                        downstream=downstream,
                        transforms=transforms,
                    )
                )
    return edges


def _resolve_assignment_table(assignment: TagAssignment, index: TableIndex) -> Table | None:
    """Resolve a table/column assignment's qualified address; None if unresolvable.

    A tag assignment can outlive its target only transiently (the DB cascades deletes);
    an unresolvable address here means the config snapshot predates the cascade, so the
    assignment is withheld rather than published against a phantom asset.
    """
    if assignment.table_ref is None:
        return None
    try:
        return index.resolve(assignment.table_ref, f"tag {assignment.tag_id!r}")
    except SnapshotBuildError:
        return None


def _technical_columns(
    config: ProvisaConfig, index: TableIndex
) -> frozenset[tuple[tuple[str, ...], str]]:
    """The (table, column) pairs tagged 'technical' (REQ-1375).

    Columns only: the table-level export control is the Data Product flag itself. technical on a
    table or a domain (REQ-1375, amended 2026-12-08) leaves the table out of the ontology, not out
    of this export.
    """
    columns: set[tuple[tuple[str, ...], str]] = set()
    for assignment in config.tag_assignments:
        if assignment.tag_id != "technical" or assignment.object_type != "column":
            continue
        target = _resolve_assignment_table(assignment, index)
        if target is not None and assignment.column_name:
            columns.add((table_ref(target).parts, assignment.column_name))
    return frozenset(columns)


def _model_tags(
    config: ProvisaConfig,
    index: TableIndex,
    keep: set[tuple[str, ...]],
    published_columns: set[tuple[str, ...]],
    published_relationships: set[str],
    published_source_ids: set[str],
    glossary: dict | None = None,
) -> list[ModelTag]:  # REQ-1377, REQ-1378, REQ-2145
    """Registry tags on published assets. Tags on withheld assets are withheld with them. A tag on
    a glossary term is on every published column the term holds (REQ-2145), from ``glossary``
    (export_graph's), each saying the term it comes through."""
    tags: list[ModelTag] = []
    refs_by_term: dict[int, list[dict]] = {}
    for ref in (glossary or {}).get("refs", []):
        refs_by_term.setdefault(ref["term_id"], []).append(ref)
    names = {t["id"]: t["name"] for t in (glossary or {}).get("terms", [])}
    for assignment in config.tag_assignments:
        common = {
            "tag_id": assignment.tag_id,
            # base id: "entity:customer" is the system `entity` tag carrying a parameter (REQ-1467).
            "is_system": assignment.base_tag_id() in SYSTEM_TAG_IDS,
            "reason": assignment.reason,
            "expires_on": assignment.expires_on,
        }
        if assignment.object_type == "source":
            source = next(
                (
                    s
                    for s in config.sources
                    if s.id == assignment.source_id and s.id in published_source_ids
                ),
                None,
            )
            if source is not None:
                tags.append(ModelTag(asset=source_ref(source), **common))
        elif assignment.object_type == "table":
            target = _resolve_assignment_table(assignment, index)
            if target is not None and table_ref(target).parts in keep:
                tags.append(ModelTag(asset=table_ref(target), **common))
        elif assignment.object_type == "column":
            target = _resolve_assignment_table(assignment, index)
            if target is not None and assignment.column_name:
                ref = column_ref(target, assignment.column_name)
                if ref.parts in published_columns:
                    tags.append(ModelTag(asset=ref, **common))
        elif assignment.object_type == "relationship":
            if assignment.relationship_id in published_relationships:
                tags.append(ModelTag(relationship_id=assignment.relationship_id, **common))
        elif assignment.object_type == "term" and assignment.term_id is not None:
            for ref in refs_by_term.get(assignment.term_id, []):
                target = _resolve_assignment_table(
                    assignment.model_copy(
                        update={
                            "table_ref": f"{ref['source_id']}.{ref['schema_name']}."
                            f"{ref['table_name']}"
                        }
                    ),
                    index,
                )
                if target is None:
                    continue
                column = column_ref(target, ref["column_name"])
                if column.parts in published_columns:
                    tags.append(
                        ModelTag(
                            asset=column,
                            term=names.get(assignment.term_id, assignment.term),
                            **common,
                        )
                    )
    return tags


def _checker_tables(config: ProvisaConfig) -> list[tuple[Table, str]]:
    """Registered tables whose source is a checker, paired with their contract (REQ-1443).

    This is the same pair of facts :func:`provisa.core.derived_tags.derived_tags_for_table` reads
    for the ``data_quality`` tag, so a table cannot publish assertions without also publishing the
    tag that says where they came from.

    The contract travels with the table because carrying it is the filter — returning the tables
    alone would leave every caller re-reading an optional field this function has already proved
    is set.
    """
    checker_sources = {source.id for source in config.sources if source.type.value in CHECKERS}
    return [
        (table, table.dq_contract)
        for table in config.tables
        if table.source_id in checker_sources and table.dq_contract
    ]


def _derived_model_tags(
    config: ProvisaConfig, keep: set[tuple[str, ...]]
) -> list[ModelTag]:  # REQ-1443
    """Computed tags on published tables, published exactly like assigned ones.

    A derived tag is a system tag by construction — it is code-defined and no steward can assign
    it — so it publishes with ``is_system`` set and carries neither reason nor expiry: both are
    ``hidden`` on the registry entries, because the registration is the only thing that can change
    the fact.
    """
    source_types = {source.id: source.type.value for source in config.sources}
    tags: list[ModelTag] = []
    for table in config.tables:
        ref = table_ref(table)
        if ref.parts not in keep:
            continue
        state = {
            "modeling_role": table.modeling_role,
            "dq_contract": table.dq_contract,
            "generated_kind": config.generated_kinds.get(
                (table.source_id, table.schema_name, table.table_name)
            ),
        }
        for tag_id in derived_tags_for_table(
            state, source_types.get(table.source_id), table.columns
        ):
            tags.append(ModelTag(tag_id=tag_id, is_system=True, asset=ref))
    return tags


def _dq_assertions(
    config: ProvisaConfig,
    keep: set[tuple[str, ...]],
    published_columns: set[tuple[str, ...]],
    dq_outcomes: LatestOutcomes,
    contexts: Mapping,
    product_ids: Mapping[tuple[str, ...], tuple[str, ...]],
) -> list[DataQualityAssertion]:  # REQ-1443
    """Each registered contract's checks, published on the assets they observe.

    ``contexts`` is ``state.contexts``, resolved through :func:`_contract_target`.

    Both ends must publish: the observed asset, because that is what the assertion is about, and
    the results table, because an assertion pointing at an asset the catalog was never sent is the
    dangling reference the Data Product filter exists to prevent.

    ``dq_outcomes`` is the last scan's verdicts, keyed the way a results row identifies its check:
    (target table, column name, check type). A check the map does not name has not run — the
    contract may be newly registered, or the scan may never have fired — and publishes as
    ``never_run``, which is a state a catalog should show, not an absence it should hide. A check
    whose results table the publishing role could not read publishes that table's ``unreadable``
    outcome (REQ-392).
    """
    assertions: list[DataQualityAssertion] = []
    for results, contract in _checker_tables(config):
        results_ref = table_ref(results)
        if results_ref.parts not in keep:
            continue
        refused = dq_outcomes.unreadable.get(results_ref.parts)
        checker, observed = _contract_target(config, results, contract, contexts)
        observed_table_ref = table_ref(observed)
        if observed_table_ref.parts not in keep:
            continue
        for check in contract_checks(contract, checker):
            if check["column_name"]:
                asset = column_ref(observed, check["column_name"])
                if asset.parts not in published_columns:
                    continue
            else:
                asset = observed_table_ref
            # The results row records its target as schema.table — the same address a scan
            # is given (provisa.dq.scan.scan_table), so the two ends of
            # this join are written from one definition rather than two.
            outcome_key = (
                f"{observed.schema_name}.{observed.table_name}",
                check["column_name"] or "",
                check["check_type"],
            )
            assertions.append(
                DataQualityAssertion(
                    asset=asset,
                    checker=checker,
                    check_type=check["check_type"],
                    # The check as the checker runs it — args plus the dialect's envelope. The row
                    # carries the args alone (REQ-1443 clause 7); a consumer wants the whole check.
                    definition=check_definition(check, checker),
                    severity=check_severity(check, checker),
                    results_table=results_ref,
                    outcome=refused
                    if refused is not None
                    else dq_outcomes.by_check.get(
                        outcome_key, DataQualityOutcome(status=DataQualityOutcome.NEVER_RUN)
                    ),
                    owner_product_ids=product_ids.get(table_ref(results).parts, ()),
                )
            )
    return assertions


def _glossary_axioms(
    glossary: dict | None, terms: list[GlossaryTermAsset]
) -> list[GlossaryAxiom]:  # REQ-2163
    """The ontology's axioms (ontology._axioms) about the published terms: one about a withheld
    term, or naming one as its object, goes with it."""
    published = {term.term_id for term in terms}
    return [
        GlossaryAxiom(
            subject_term_id=row["subject_term_id"],
            predicate=row["predicate"],
            object_term_id=row["object_term_id"],
            object_iri=row["object_iri"],
            object_literal=row["object_literal"],
        )
        for row in (glossary or {}).get("axioms", [])
        if row["subject_term_id"] in published
        and (row["object_term_id"] is None or row["object_term_id"] in published)
    ]


def _published_bindings(
    glossary: dict, exported: list[Table], published_columns: set[tuple[str, ...]]
) -> tuple[dict[int, list[AssetRef]], dict[int, list[AssetRef]]]:  # REQ-1387
    """Each term's published column refs, and the published tables it grounds as a Class.

    A ref publishes only when its column does (data_product + technical filters), so the
    rootedness judged on these is narrower than the repository's. REQ-1387 (GROUNDED TO A TABLE):
    a class term is rooted by a table it grounds, when that table publishes -- the same narrowing
    its column refs get."""
    by_identity = {(t.source_id, t.schema_name, t.table_name): t for t in exported}
    refs_by_term: dict[int, list[AssetRef]] = {}
    for ref in glossary.get("refs", []):
        table = by_identity.get((ref["source_id"], ref["schema_name"], ref["table_name"]))
        if table is None:
            continue
        asset_ref = column_ref(table, ref["column_name"])
        if asset_ref.parts not in published_columns:
            continue
        refs_by_term.setdefault(ref["term_id"], []).append(asset_ref)
    tables_by_term: dict[int, list[AssetRef]] = {}
    for ref in glossary.get("table_refs", []):
        table = by_identity.get((ref["source_id"], ref["schema_name"], ref["table_name"]))
        if table is not None:
            tables_by_term.setdefault(ref["term_id"], []).append(table_ref(table))
    return refs_by_term, tables_by_term


def _published_value_terms(
    glossary: dict, exported: list[Table], published_columns: set[tuple[str, ...]]
) -> set[int]:  # REQ-2385
    """The terms bound to a value of a published column (REQ-2385, amended 2026-12-08): a value
    ref is data for its term, as a column ref is, and publishes only when its column does."""
    by_identity = {(t.source_id, t.schema_name, t.table_name): t for t in exported}
    valued: set[int] = set()
    for ref in glossary.get("value_refs", []):
        table = by_identity.get((ref["source_id"], ref["schema_name"], ref["table_name"]))
        if table is not None and column_ref(table, ref["column_name"]).parts in published_columns:
            valued.add(ref["term_id"])
    return valued


def _published_metric_terms(glossary: dict, exported: list[Table]) -> set[int]:  # REQ-1387
    """The terms a metric grounds through a published table (REQ-1387, amended 2026-12-19, A
    METRIC GROUNDS ITS TERM): a metric's table grounds its term in the export only when it
    publishes, the same narrowing a class term's tables get."""
    published = {(t.source_id, t.schema_name, t.table_name) for t in exported}
    return {
        ref["term_id"]
        for ref in glossary.get("metric_refs", [])
        if (ref["source_id"], ref["schema_name"], ref["table_name"]) in published
    }


def _roles(glossary: dict) -> dict[int, str]:  # REQ-2141
    """Each term's ontology role: class, property or concept. It follows the control plane's
    grounding, not what an export narrows to -- a Class whose tables are all withheld is still a
    Class."""
    grounds_tables = {ref["term_id"] for ref in glossary.get("table_refs", [])}
    owns_columns = {ref["term_id"] for ref in glossary.get("refs", [])}
    return {
        term["id"]: "class"
        if term["id"] in grounds_tables
        else "property"
        if term["id"] in owns_columns
        else "concept"
        for term in glossary.get("terms", [])
    }


def _glossary_assets(
    glossary: dict,
    exported: list[Table],
    published_columns: set[tuple[str, ...]],
    org_id: str | None,
) -> tuple[
    list[GlossaryTermAsset],
    list[GlossaryTermEdge],
    list[GlossaryTermAsset],
    list[GlossaryTermEdge],
]:  # REQ-1387
    """Project the term graph onto the published assets.

    A ref publishes only when its column does (data_product + technical filters), so the
    rootedness this rule is judged on is narrower than the repository's: a term whose refs
    are all withheld is not rooted here even though it holds refs in the control plane.

    On top of that, only approved terms publish (REQ-1387), each with its grounding, computed
    over that narrower rootedness: a person approved the vocabulary a downstream catalog binds
    assets to, so a draft never leaves here. A term an approval was followed by a curator's
    deprecation of still publishes, as deprecated, for each catalog to mark; one whose derivation
    lost its last column does not. ``export_excluded`` withholds a term on top of that. Edges
    publish when both endpoints do.

    Beside them, the retired terms and the edges naming what succeeds each (ENDINGS ARE
    PUBLISHED): ``endings`` sends each catalog those it holds. Retirement moved a term's columns
    and tables to its successor, so it is filed by its domains and holds no asset.
    """
    refs_by_term, tables_by_term = _published_bindings(glossary, exported, published_columns)
    classes = set(tables_by_term)
    valued = _published_value_terms(glossary, exported, published_columns)  # REQ-2385
    measured = _published_metric_terms(glossary, exported)  # REQ-1387 (amended 2026-12-19)
    roles = _roles(glossary)
    domains_by_term: dict[int, list[str]] = {}
    for row in glossary.get("domains", []):
        domains_by_term.setdefault(row["term_id"], []).append(row["domain_id"])
    experts_by_term: dict[int, list[str]] = {}
    for expert in glossary.get("experts", []):
        experts_by_term.setdefault(expert["term_id"], []).append(expert["user_id"])
    grounding = term_grounding(
        glossary.get("terms", []),
        [(e["from_term_id"], e["to_term_id"], e["rel_type"]) for e in glossary.get("edges", [])],
        set(refs_by_term) | classes | valued | measured,
    )
    published_roots = set(refs_by_term) | classes
    succeeded_by = retired_successors(
        [{"id": t["id"], "status": term_status(t)} for t in glossary.get("terms", [])],
        [(e["from_term_id"], e["to_term_id"], e["rel_type"]) for e in glossary.get("edges", [])],
    )
    terms = []
    retired = []
    for term in glossary.get("terms", []):
        ended = term["id"] in succeeded_by
        approved = term["approved"] and not term["retired"] and not term["deprecated"]
        if not (approved or ended) or term["export_excluded"]:
            continue
        # The data_product filter: a term bound to data, none of which publishes, goes with it.
        held = roles[term["id"]] != "concept"
        if held and not ended and term["id"] not in published_roots:
            continue
        refs = refs_by_term.get(term["id"], [])
        (retired if ended else terms).append(
            GlossaryTermAsset(
                term_id=term["id"],
                name=term["name"],
                definition=term.get("definition"),
                is_abstract=bool(term["is_abstract"]),
                deprecated=bool(term["deprecated"]),
                # REQ-2144
                status="retired"
                if ended
                else "deprecated"
                if term["deprecation_asserted"]
                else "approved",
                grounding=grounding[term["id"]],  # REQ-1387
                status_reason=term["status_reason"],
                retire_on=term["retire_on"].isoformat() if term["retire_on"] else None,
                refs=tuple(refs),
                tables=tuple(tables_by_term.get(term["id"], [])),
                role=roles[term["id"]],
                experts=tuple(experts_by_term.get(term["id"], [])),
                semantic_uri=term_uri(org_id, term["name"]),
                domains=tuple(sorted(domains_by_term.get(term["id"], []))),
            )
        )
    published_ids = {t.term_id for t in terms}
    edges = [
        GlossaryTermEdge(
            from_term_id=e["from_term_id"],
            to_term_id=e["to_term_id"],
            rel_type=e["rel_type"],
        )
        for e in glossary.get("edges", [])
        if e["from_term_id"] in published_ids and e["to_term_id"] in published_ids
    ]
    replaces = [
        GlossaryTermEdge(from_term_id=successor, to_term_id=term.term_id, rel_type="REPLACES")
        for term in retired
        for successor in succeeded_by[term.term_id]
    ]
    return terms, edges, retired, replaces


def _grounded_terms(
    glossary: dict,
    exported: list[Table],
    published_columns: set[tuple[str, ...]],
    org_id: str | None,
) -> tuple[list[GroundedTerm], list[GlossaryTermEdge]]:  # REQ-2238
    """The terms an agent may see (``core.glossary.agent_view``, What an agent sees), judged over
    what this export publishes: an approved term, or a defined draft on a path holding an approved
    one, by name; an undefined term on such a path as a hop. ``export_excluded`` withholds a
    term's name too, so it stays only as a hop. Rooted here means holding a published column or
    table, the same narrowing ``_glossary_assets`` judges grounding on."""
    refs_by_term, tables_by_term = _published_bindings(glossary, exported, published_columns)
    # REQ-1387 (amended 2026-12-19): and the terms a metric grounds through a published table.
    roots = set(refs_by_term) | set(tables_by_term) | _published_metric_terms(glossary, exported)
    terms = glossary.get("terms", [])
    view = agent_view(
        terms,
        [(e["from_term_id"], e["to_term_id"], e["rel_type"]) for e in glossary.get("edges", [])],
        roots,
    )
    roles = _roles(glossary)
    by_id = {term["id"]: term for term in terms}
    # REQ-2237: what an imported ontology stated about each term, written back out with it.
    kept = {row["term_id"]: tuple(row["statements"]) for row in glossary.get("statements", [])}
    grounded = []
    for term_id in sorted(view.seen()):
        term = by_id[term_id]
        named = term_id in view.named and not term["export_excluded"]
        grounded.append(
            GroundedTerm(
                term_id=term_id,
                name=term["name"] if named else None,
                definition=term.get("definition") if named else None,
                status=view.named[term_id] if named else "hop",
                semantic_uri=term_uri(org_id, term["name"]) if named else "",
                role=roles[term_id],
                refs=tuple(refs_by_term.get(term_id, [])),
                tables=tuple(tables_by_term.get(term_id, [])),
                paths=tuple(tuple(path) for path in agent_paths(view, roots, term_id)),
                iri=term.get("iri") if named else None,
                statements=kept.get(term_id, ()) if named else (),
                calculation_method=term["calculation_method"] if named else None,  # REQ-2243
            )
        )
    edges = [GlossaryTermEdge(from_term_id=a, to_term_id=b, rel_type=r) for a, b, r in view.edges]
    return grounded, edges


def build_snapshot(
    config: ProvisaConfig,
    *,
    org_id: str,
    uri_org_id: str | None | EllipsisType = ...,
    dialect: str,
    glossary: dict | None = None,
    dq_outcomes: LatestOutcomes | None = None,
    contexts: Mapping,
    data_products_only: bool = True,
    documentation_base_url: str | None = None,
    owner_emails: Mapping[str, tuple[str, ...]] | None = None,
    product_created: Mapping[str, datetime] | None = None,
    product_owners: Mapping[str, tuple[str, ...]] | None = None,
    domain_stewards: Mapping[str, tuple[str, ...]] | None = None,
    relationship_owners: Mapping[str, tuple[str, ...]] | None = None,
    person_emails: Mapping[str, str] | None = None,
    endpoints: ServingEndpoints | None = None,
    offers: Mapping[str, tuple[OfferExport, ...]] | None = None,
) -> MetadataSnapshot:  # REQ-1070
    """Project the governed config into the vendor-neutral snapshot every adapter publishes.

    ``dialect`` is the federation engine's SQLGlot dialect — the one the view SQL was compiled
    for. It is required rather than defaulted: parsing a view with the wrong dialect yields
    plausible, wrong lineage.

    ``glossary`` and ``dq_outcomes`` are the two DB-resident inputs, hydrated by the caller
    (:func:`~provisa.api.metadata_export.publishing.publish_snapshot`) and passed in, because this
    function is a pure projection of the config and never queries data itself. Omitting
    ``dq_outcomes`` publishes every check as never run, which is what a caller with no results to
    read is entitled to say. ``contexts`` is ``state.contexts``, the compiled tables whose pgwire
    names a contract's dataset addresses (REQ-1443).

    ``owner_emails`` (REQ-2118) is each role's holders' email addresses, by role id, read by the
    caller: a data product's team is its team role's holders. ``product_owners`` (REQ-2219) is
    each product's owners, people by user id (``entitlements.owners.product_owners``), and
    ``person_emails`` their addresses, both read by the caller. ``domain_stewards`` is each
    domain's stewards, people by user id (``entitlements.owners.holders`` of DOMAINS), and
    ``relationship_owners`` each relationship's owners (of RELATIONSHIPS).
    ``product_created`` is when each product was created, by product id, read by the caller.
    ``endpoints`` is where a consumer reads the products, which a contract names as its servers.
    ``offers`` (REQ-2180) is each product's offers with the contracts derived from them, by product
    id, read by the caller: a product's contracts are its offers' (none: no product has offers).

    ``data_products_only`` is the export filter, and stays on for every catalog publish: a catalog
    receives what the admin marked for it and nothing else. REQ-1592's model report turns it off,
    because a steward reviewing the model is reviewing everything registered, and the unmarked
    tables are exactly the ones a review is meant to catch.

    ``org_id`` is the real tenant identifier: it always lands on ``MetadataSnapshot.org_id``, and
    several adapters key real lookups off that field (e.g. BigQuery Dataplex's per-tenant runtime
    resolution) — it must never be withheld. ``uri_org_id`` (REQ-697) is the org segment embedded
    in semantic URIs and governance ``rule_id`` strings; it is a display convenience. Left out, it
    is ``org_id`` (multitenant deployments name the org in every URI); ``None`` is a single-tenant
    deployment, whose URIs name no org, since naming it would only expose config plumbing (see
    :func:`~provisa.core.model_uri._org_segment`). The snapshot carries it
    (``MetadataSnapshot.uri_org_id``) for an adapter that builds or matches a URI itself.
    """
    if uri_org_id is ...:
        uri_org_id = org_id
    # Name resolution sees EVERY table: a bare relationship/lineage name that is ambiguous
    # across the full config stays refused, whether or not both candidates publish.
    index = TableIndex(config.tables, config.seeded_table_names)
    # The Data Product checkbox is the export filter: only marked tables publish, and every
    # edge or tag touching an unmarked table is withheld with it — a dangling edge would hand
    # the catalog a reference to an asset it was never sent, and name the table the admin
    # chose not to publish. REQ-1375: the 'technical' system tag prunes COLUMNS from a
    # published table the same way; at table level the flag itself is the control.
    technical_columns = _technical_columns(config, index)
    # REQ-1592: the model report projects the SAME governance over every registered table — it is a
    # steward's view of what is modelled, not a catalog publish — so it turns the export filter off
    # and reads the Data Product flag off each row instead.
    # REQ-1443 PRODUCT ASSIGNMENT: every table, a checker table included, publishes with the
    # products it is a member of (REQ-1634: any number, declared on each product).
    product_ids = product_memberships(config)
    # REQ-1921: a withdrawn table -- itself, or through its source -- is in no catalog publish
    # until it is put back, nor, through it, in a product's members or contracts. The model
    # report lists it: its steward reviews it there.
    withdrawn_sources = {source.id for source in config.sources if source.withdrawn}
    exported = [
        table
        for table in config.tables
        if not data_products_only
        or (
            product_ids.get(table_ref(table).parts)
            and not table.withdrawn
            and table.source_id not in withdrawn_sources
        )
    ]
    keep = {table_ref(table).parts for table in exported}
    published_source_ids = {table.source_id for table in exported}
    tables = _table_assets(
        exported,
        uri_org_id,
        technical_columns,
        product_ids,
        {source.id: source.cache_ttl for source in config.sources},
        table_readers(config),
    )
    relationships = [
        edge
        for edge in _relationship_edges(config, index, uri_org_id, relationship_owners or {})
        if edge.source.parts in keep and (edge.target is None or edge.target.parts in keep)
    ]
    published_columns = {column.ref.parts for table in tables for column in table.columns}
    glossary_terms, glossary_edges, retired_terms, retired_term_edges = (
        _glossary_assets(glossary, exported, published_columns, uri_org_id)
        if glossary is not None
        else ([], [], [], [])
    )
    grounded_terms, grounded_edges = (
        _grounded_terms(glossary, exported, published_columns, uri_org_id)
        if glossary is not None
        else ([], [])
    )
    return MetadataSnapshot(
        org_id=org_id,
        org_in_uris=uri_org_id is not None,
        model_uris=model_uris(config.tables, uri_org_id),  # REQ-2294
        sources=_source_assets(config, uri_org_id, published_source_ids),
        domains=_domain_assets(config, uri_org_id, domain_stewards or {}),
        tables=tables,
        data_products=_data_product_assets(
            config,
            exported,
            uri_org_id,
            product_ids,
            documentation_base_url=documentation_base_url,
            page_org_id=org_id,
            owner_emails=owner_emails or {},
            product_created=product_created or {},
            product_owners=product_owners or {},
            person_emails=person_emails or {},
        ),
        relationships=relationships,
        lineage=[
            edge
            for edge in _lineage_edges(config, index, dialect)
            if edge.upstream.parts[:3] in keep and edge.downstream.parts[:3] in keep
        ],
        # REQ-1071: the restrictions ship with the assets. A snapshot carrying assets without
        # their governance tags is the dangerous half-truth — a consumer would read an
        # unannotated column as unrestricted.
        governance_tags=[
            tag for tag in build_governance_tags(config, uri_org_id) if tag.asset.parts[:3] in keep
        ],
        model_tags=[
            *_model_tags(
                config,
                index,
                keep,
                published_columns,
                {edge.id for edge in relationships},
                published_source_ids,
                glossary,
            ),
            # REQ-1443: computed tags publish alongside assigned ones. They are the only
            # signal telling a consumer that a published table holds check outcomes rather
            # than business records.
            *_derived_model_tags(config, keep),
        ],
        glossary_terms=glossary_terms,
        glossary_edges=glossary_edges,
        retired_terms=retired_terms,
        retired_term_edges=retired_term_edges,
        glossary_axioms=_glossary_axioms(glossary, glossary_terms),
        grounded_terms=grounded_terms,
        grounded_edges=grounded_edges,
        assertions=_dq_assertions(
            config,
            keep,
            published_columns,
            dq_outcomes if dq_outcomes is not None else LatestOutcomes(),
            contexts,
            product_ids,
        ),
        sensitive_tags=frozenset(
            tag.id for tag in (*SYSTEM_TAGS, *config.tags) if tag.sensitive
        ),  # REQ-1943
        endpoints=endpoints,
        offers=dict(offers or {}),
    )
