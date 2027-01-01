# Copyright (c) 2026 Kenneth Stott
# Canary: 6eb4ac8b-6997-45e5-8adb-e32f4095d3df
#
# This source code is licensed under the Business Source License 1.1
"""REQ-2010: a named demo's own tour names only what the demo has. Every step's target is an
object of the demo's config or one of its example queries, every page it opens is one the step's
capability opens, and every step has its words in every language the UI speaks."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import sqlglot
import yaml

from provisa.core.models import config_table_name

from provisa.core import demo
from tests.integration.polly_bakeoff_questions import QUESTIONS

if TYPE_CHECKING:
    from provisa.core.models import EntityBlockConfig
    from provisa.gql.label_map import CypherLabelMap

_REPO = Path(__file__).resolve().parents[2]
_NAMED = _REPO / "demo" / "named"
_LOCALES = _REPO / "provisa-ui" / "src" / "i18n" / "locales"
_TARGETS = (
    "source",
    "table",
    "relationship",
    "region",
    "purposes",
    "trigger",
    "example",
    "sql",
    "api",
    "jsonapi",
    "grpc",
    "cypher",
    "group_by",
    "lineage",
    "term",
    "product",
    "role",
    "env",
    "as_of",
    "as_recorded",
    "as_recorded_from",
    "polly",
    "image",
    "notebook",
    "mcp",
    "mcp_explain",
    "mcp_connect",
    "find_terms",
    "scan",
    "library",
    "report",
    "entity",
)
# What a step runs that a role may stand beside: the role is picked as the step opens (demoTour.ts).
_RUN_AS_ITS_ROLE = {"example", "sql", "mcp"}
# The query parameters a table's REST endpoint declares (provisa/api/rest/openapi_spec.py).
_REST_PARAMS = {
    "limit",
    "offset",
    "fields",
    "filter",
    "orderBy",
    "params",
    "aggregate",
    "groupBy",
    "includeNodes",
}
# A table's detail sections a step may open (the read view anchors each one's panel), and the
# column tabs of its Columns section.
_UI = _REPO / "provisa-ui" / "src" / "pages" / "tables"
_TABLE_PANELS = set(
    re.findall(
        r'"([a-z]+)"',
        re.search(
            r"TABLE_SECTIONS: TableSection\[\] = \[([^\]]*)\]",
            (_UI / "tableSections.ts").read_text(),
        ).group(1),
    )
)
_COLUMN_TABS = set(
    re.findall(
        r'"([a-z]+)"',
        re.search(
            r"METADATA_TABS: ColumnTab\[\] = \[([^\]]*)\]", (_UI / "columnTopics.ts").read_text()
        ).group(1),
    )
) | {"testing"}
# The fields of a table's Identity section a step may open on (the read view anchors each one).
_IDENTITY_FIELDS = set(
    re.findall(r'testId: "table-identity-([a-z]+)"', (_UI / "TableSectionsRead.tsx").read_text())
)
# REQ-1922: the pages that list a platform region (its row, or Federation's tab for it), and those
# that show the legend of region purposes under that list (demoTour.ts).
_REGION_PAGES = {
    "/admin/platform",
    "/admin/regions",
    "/admin/federation-engine",
    "/admin/org-engine",
}
_PURPOSES_PAGES = {"/admin/platform", "/admin/regions"}
# The graphs of View Profile Runs a step may show (ProfileRunsModal's 3D views).
_PROFILE_GRAPHS = set(
    re.findall(
        r'"([A-Za-z]+)"',
        re.search(
            r"const VIEWS_3D = \[([^\]]*)\]", (_UI / "ProfileRunsModal.tsx").read_text()
        ).group(1),
    )
)
# REQ-2201: the page the glossary's Find terms opens on, and the Reference library page.
_GLOSSARY_PAGE = "/context/ontology"
_LIBRARY_PAGE = "/context/documents"
# REQ-2281: the Entities page, and the tabs of an entity's panel a step may open it on.
_ENTITIES_PAGE = "/context/entities"
_ENTITY_TABS = set(
    re.findall(
        r'<Tabs\.Tab value="([a-z]+)" data-testid="entity-tab-',
        (_REPO / "provisa-ui" / "src" / "pages" / "context" / "EntityPanel.tsx").read_text(),
    )
)
# The page each surface's step runs on.
_SURFACE_PAGES = {"api": "/openapi", "jsonapi": "/jsonapi", "grpc": "/grpc", "cypher": "/graph"}

TOURS = sorted(_NAMED.glob("*/tour.yaml"))


def _route_capabilities() -> dict[str, str]:
    """path -> the capability its <Route> gate in App.tsx names (as tourRouteCapabilities.test.ts
    reads it for the product tour)."""
    source = (_REPO / "provisa-ui" / "src" / "App.tsx").read_text()
    out: dict[str, str] = {}
    for block in source.split("path=")[1:]:
        path = re.match(r'"([^"]+)"', block)
        cap = re.search(r'capability=\{?"([a-z_]+)"', block)
        if path and cap:
            out[path.group(1)] = cap.group(1)
    # Routes made from a list of paths, one gate for all (the Python and Notebook tabs).
    for m in re.finditer(
        r'\{\[([^\]]+)\]\.map\(\(path\) => \([\s\S]*?capability=\{?"([a-z_]+)"', source
    ):
        for path in re.findall(r'"([^"]+)"', m.group(1)):
            out[path] = m.group(2)
    # The Admin surfaces are a `[path, capability]` table rather than JSX routes.
    for m in re.finditer(r'\["(/admin/[^"]+)",\s*"([a-z_]+)"\]', source):
        out[m.group(1)] = m.group(2)
    return out


def _relations(config: dict) -> set[str]:
    """The ``"domain"."name"`` each table and view of the demo is read by in SQL, and the ops
    record and meta tables every organisation has (its audit log and reports, its model's own
    tables, sensitive coverage among them), which a tour may show."""
    from provisa.api._meta_views import _OPS_LOG_TABLE_VIEWS, _OPS_REPORT_VIEWS
    from provisa.api.app_loaders import _META_TABLES
    from provisa.core.config_loader import views_as_tables

    tables = views_as_tables(json.loads(json.dumps(config)))["tables"]
    from provisa.observability.ops_schema import OPS_SIGNAL_VIEWS

    # REQ-2281: each entity's hub and values tables and each grounded domain's link table.
    served = {
        f"{t['domain_id']}.{t.get('alias') or t['table_name']}" for t in entity_tables(config)
    }

    # REQ-862: and the ops signal views, each MV refresh's lineage among them.
    signals = [v[0] for v in OPS_SIGNAL_VIEWS]
    ops = {f"ops.{name}" for name in (*_OPS_LOG_TABLE_VIEWS, *_OPS_REPORT_VIEWS, *signals)}
    meta = {f"meta.{name}" for name in _META_TABLES}
    return (
        {f"{t['domain_id']}.{t.get('alias') or config_table_name(t)}" for t in tables}
        | ops
        | meta
        | served
    )


def declared_entities(config: dict) -> dict[str, "EntityBlockConfig"]:
    """REQ-2281 (amended 2026-12-03): each entity the demo declares, the entity block of its term,
    by the term's name as stored (lower case)."""
    from provisa.core.models import EntityBlockConfig

    return {
        t["name"].strip().lower(): EntityBlockConfig.model_validate(t["entity"])
        for t in config.get("glossary_terms") or []
        if t.get("entity") is not None
    }


#: The first id the demo's entity views are registered under in this test's build.
_ENTITY_VIEW_IDS = 900_000


def entity_schema_rows(
    config: dict,
    rows: list[dict],
    column_types: dict[int, list],
    relationships: list[dict],
    role_ids: list[str],
) -> tuple[list[dict], list[dict], dict[int, list]]:
    """REQ-2281 HUB AND LINKS: what the schema build adds for the demo's declared entities once
    each is registered (``provisa.entities.views.sync``): each entity's hub and values tables in
    the Entities domain, each grounded domain's link table, and the relationships the groundings
    generate (each grounded table to its hub through its domain's link table, each values table to
    its hub). ``rows`` are the build's table rows, by id, a grounding naming one by its alias or
    table name as a relationship does; ``column_types`` their columns' types; ``relationships``
    the build's registered relationships, by table id. Returns the added table rows, relationship
    rows and their columns' types."""
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.entities import served

    declared = declared_entities(config)
    if not declared:
        return [], [], {}
    by_name: dict[str, dict] = {}
    for row in rows:
        by_name[row["table_name"]] = row
        if row.get("alias"):
            by_name[row["alias"]] = row
    types = {
        (table_id, c.column_name): c.data_type
        for table_id, columns in column_types.items()
        for c in columns
    }
    # REQ-2378: a computed column is grounded as a stored one is; the demos' are all text.
    for t in config["tables"]:
        for c in t.get("computed_columns") or []:
            types[(by_name[config_table_name(t)]["id"], c["name"])] = "varchar"
    kinds_of = _kinds_of(config)
    sources = []
    for name, block in declared.items():
        for g in block.groundings:
            if g.role == "withdrawn":  # REQ-2281 (amended 2026-12-08): Not a source
                continue
            row = by_name.get(g.table)
            assert row is not None, f"entity {name!r}: no table {g.table!r}"
            data_type = types.get((row["id"], g.column))
            assert data_type is not None, f"entity {name!r}: no column {g.table}.{g.column}"
            sources.append(
                {
                    "entity": name,
                    "table_id": row["id"],
                    "domain_id": row["domain_id"],
                    "table_name": row["table_name"],
                    "column_name": g.column,
                    "role": g.role,
                    "key_space": g.key_space,
                    "data_type": data_type,
                    # REQ-2281 (amended 2026-12-04): a Property the entity owns, its term no kind
                    # of the entity's (``groundings.entity_sources``).
                    "owned": g.term is not None and g.term.strip().lower() not in kinds_of[name],
                }
            )
        sources += _identity_sources(config, name, sources, by_name, types, kinds_of[name])
    term_ids = _term_ids(config)
    entities = [{"name": name, "term_id": term_ids[name]} for name in declared]
    naming_rules = config.get("naming", {}).get("rules", [])
    declarations = entity_edge_declarations(config, rows, relationships, sources, term_ids)
    # REQ-2281 (amended 2026-12-01): each entity's hub and values table, each grounded domain's
    # link table and each stating domain's edge table is a registered view of the build's
    # tables (``entities.views.sync``); any distinct ids serve.
    from tests.unit._entity_view_rows import view_row

    views = [
        v for e in entities for v in (served.hub_table(e["name"]), served.values_table(e["name"]))
    ]
    views += [served.link_table(d) for d in sorted({c["domain_id"] for c in sources})]
    views += [served.edge_table(d) for d in sorted({d["domain_id"] for d in declarations})]
    tables = [view_row(v, _ENTITY_VIEW_IDS + i, role_ids) for i, v in enumerate(views)]
    ids = served.served_ids(tables)
    rels = served.relationships(
        entities,
        sources,
        registered=relationships,
        naming_rules=naming_rules,
        ids=ids,
        # The build's tables: the demo's, which name the hub's reverse relationships (REQ-2281,
        # amended 2026-12-20), and the entity views.
        tables={t["id"]: t for t in [*rows, *tables]},
    )
    # REQ-2281 rule 3: the relationship between hubs each type a domain's edge table states
    # yields (``_entity_tables.entity_relationships``: ``served.edge_relationships`` over
    # ``mention_edges.stating``).
    rels += served.edge_relationships(entities, declarations, naming_rules=naming_rules, ids=ids)
    # Written by the entity refresh alone: none takes a write (the build gives the derived
    # source's tables none), as every table here is read.
    tables = [
        {**t, "write_ops": [], "write_returns_rows": False, "write_refused_forms": []}
        for t in tables
    ]
    added_types = {
        t["id"]: [
            ColumnMetadata(column_name=c["column_name"], data_type=c["data_type"], is_nullable=True)
            for c in t["columns"]
        ]
        for t in tables
    }
    return tables, rels, added_types


def _identity_sources(
    config: dict,
    name: str,
    sources: list[dict],
    by_name: dict[str, dict],
    types: dict[tuple[int, str], str],
    closure: set[str],
) -> list[dict]:
    """REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM), as
    ``groundings._identity_sources`` derives them: each table outside entity ``name``'s source
    tables whose column an identity relationship joins to a column of one of them, where that
    column holds a term of the entity's kind-of ``closure``, as a source row of role ``locator``.
    A column's term is the Class of the table it identifies (REQ-2141): a relationship's source
    column is a foreign identifier of its target table's Class, its target column an identifier of
    its own table's."""
    from provisa.core.config_loader import views_as_tables
    from provisa.entities.model import LOCATOR_ROLE

    # A relationship names a table by its virtual name (its alias when set, else its table name).
    classes = {
        name: (t.get("class_term") or "").strip().lower()
        for t in views_as_tables(json.loads(json.dumps(config)))["tables"]
        for name in {config_table_name(t), t.get("alias") or config_table_name(t)}
    }
    rels = [r for r in config.get("relationships") or [] if r.get("relation_kind") == "identity"]
    held = {s["table_id"] for s in sources if s["entity"] == name}
    out: list[dict] = []
    grew = True
    while grew:
        grew = False
        for r in rels:
            target_class = classes[r["target_table_id"]]
            for table, column, other in (
                (r["source_table_id"], r["source_column"], r["target_table_id"]),
                (r["target_table_id"], r["target_column"], r["source_table_id"]),
            ):
                row = by_name[table]
                if by_name[other]["id"] not in held or row["id"] in held:
                    continue
                if target_class not in closure:
                    continue
                out.append(
                    {
                        "entity": name,
                        "table_id": row["id"],
                        "domain_id": row["domain_id"],
                        "table_name": row["table_name"],
                        "column_name": column,
                        "role": LOCATOR_ROLE,
                        "key_space": None,
                        "data_type": types[(row["id"], column)],
                        "owned": False,
                    }
                )
                held.add(row["id"])
                grew = True
    return out


def _kinds_of(config: dict) -> dict[str, set[str]]:
    """Each glossary term of the demo with the terms its KIND_OF edges reach it from (its kind-of
    closure), by their names as stored (lower case)."""
    narrower: dict[str, set[str]] = {}
    for t in config.get("glossary_terms") or []:
        for e in t.get("edges") or []:
            if e["rel_type"] == "KIND_OF":
                narrower.setdefault(e["to"].strip().lower(), set()).add(t["name"].strip().lower())
    out: dict[str, set[str]] = {}
    for t in config.get("glossary_terms") or []:
        name = t["name"].strip().lower()
        seen, todo = {name}, [name]
        while todo:
            for n in narrower.get(todo.pop(), set()) - seen:
                seen.add(n)
                todo.append(n)
        out[name] = seen
    return out


def _term_ids(config: dict) -> dict[str, int]:
    """Each glossary term of the demo, by its name as stored (lower case), with a distinct id: the
    terms it declares, then those its tables name as their class terms and its term edges reach,
    which a load holds by the time it states the edges (provisa.core.config_loader)."""
    terms = config.get("glossary_terms") or []
    names = [t["name"] for t in terms]
    names += [t["class_term"] for t in config.get("tables") or [] if t.get("class_term")]
    names += [e["to"] for t in terms for e in t.get("edges") or []]
    ids: dict[str, int] = {}
    for name in names:
        ids.setdefault(name.strip().lower(), len(ids) + 1)
    return ids


def entity_edge_declarations(
    config: dict,
    rows: list[dict],
    relationships: list[dict],
    sources: list[dict],
    term_ids: dict[str, int],
) -> list[dict]:
    """REQ-2281 (amended 2026-12-23): each declaration stating entity edges, as
    ``edge_derivation.stating_relationships`` reads it from the model store, derived from the
    demo's config: its hierarchical and related relationships from one column to one column,
    directly or through a junction table, as ``edge_derivation.association_relationships`` lists
    them (a junction keyed by its declared key, else by its two referring columns), its entities' groundings (``sources``, as ``entity_schema_rows`` gives them: a grounding of a table
    with no key, or a foreign key to another source, is no source, ``groundings.entity_sources``),
    and its confirmed PART_OF and RELATED_TO term edges (a config states every edge confirmed),
    each term's KIND_OF closure the narrower terms its KIND_OF edges reach."""
    from provisa.core.config_loader import views_as_tables
    from provisa.core.models import EDGE_KINDS
    from provisa.entities import edge_derivation
    from provisa.entities.groundings import _junction_references

    by_id = {row["id"]: row for row in rows}
    tables = views_as_tables(json.loads(json.dumps(config)))["tables"]
    # ``_schema_rows`` numbers the config's tables and views from 1, as here.
    keys = {
        i: tuple(sorted(c["name"] for c in t["columns"] if c.get("is_primary_key")))
        for i, t in enumerate(tables, start=1)
    }
    kinds = {k.value for k in EDGE_KINDS}

    def through(r: dict) -> dict:
        via_id = r.get("via_table_id")
        via = {} if via_id is None else by_id[via_id]
        near, far = r.get("via_source_column"), r.get("via_target_column")
        return {
            "via_table_id": via_id,
            "via_source_column": near,
            "via_target_column": far,
            "via_type_column": r.get("via_type_column"),
            "via_type_value": r.get("via_type_value"),
            "via_label_source": r.get("via_label_source"),
            "via_table_name": via.get("table_name"),
            "via_source_id": via.get("source_id"),
            "via_schema_name": via.get("schema_name"),
            "via_domain_id": via.get("domain_id"),
            "via_key_columns": () if via_id is None else keys[via_id] or (near, far),
        }

    joining = ("source_column", "target_column", "via_source_column", "via_target_column")
    rels = [
        {
            "id": r["id"],
            "table_id": r["source_table_id"],
            "source_column": r["source_column"],
            "target_table_id": r["target_table_id"],
            "target_column": r["target_column"],
            "cardinality": r["cardinality"],
            "alias": r.get("alias"),
            "relation_kind": r["relation_kind"],
            "table_name": by_id[r["source_table_id"]]["table_name"],
            "source_id": by_id[r["source_table_id"]]["source_id"],
            "schema_name": by_id[r["source_table_id"]]["schema_name"],
            "domain_id": by_id[r["source_table_id"]]["domain_id"],
            **{
                f"target_{c}": by_id[r["target_table_id"]][c]
                for c in ("table_name", "source_id", "schema_name", "domain_id")
            },
            **through(r),
        }
        for r in relationships
        if r.get("relation_kind") in kinds
        and r.get("target_column") is not None
        and not any("," in (r.get(c) or "") for c in joining)
    ]
    grounded = {(s["table_id"], s["column_name"]) for s in sources}
    # ``groundings.foreign_keys``: a direct relationship's column refers to its target's, and a
    # junction's two columns to the column on their side.
    references = [
        ((r["table_id"], r["source_column"]), (r["target_table_id"], r["target_column"]))
        for r in rels
        if not edge_derivation.is_junction(r)
    ]
    for r in relationships:
        if r.get("via_table_id") is not None:
            references += _junction_references(r)
    foreign = {
        column
        for column, referenced in references
        if column != referenced and (referenced in grounded or referenced[1] in keys[referenced[0]])
    }
    held = [
        {
            **s,
            "term_id": term_ids[s["entity"]],
            "key_columns": keys[s["table_id"]],
        }
        for s in sources
        if keys[s["table_id"]] and (s["table_id"], s["column_name"]) not in foreign
    ]
    term_edges: list = []
    narrower: dict[int, set[int]] = {}
    for t in config.get("glossary_terms") or []:
        from_id = term_ids[t["name"].strip().lower()]
        for e in t.get("edges") or []:
            to_id = term_ids[e["to"].strip().lower()]
            if e["rel_type"] == "KIND_OF":
                narrower.setdefault(to_id, set()).add(from_id)
            elif e["rel_type"] in ("PART_OF", "RELATED_TO"):
                term_edges.append(edge_derivation.TermEdge(from_id, to_id, e["rel_type"]))

    def closure(term_id: int) -> frozenset[int]:
        out, todo = {term_id}, [term_id]
        while todo:
            for n in narrower.get(todo.pop(), ()):
                if n not in out:
                    out.add(n)
                    todo.append(n)
        return frozenset(out)

    entity_terms = {s["entity"]: term_ids[s["entity"]] for s in sources}
    closures = {t: closure(t) for t in term_ids.values()}
    return edge_derivation.stating_rows(
        edge_derivation.derive(rels, held, term_edges, closures, entity_terms)
    )


def entity_tables(config: dict) -> list[dict]:
    """The table rows the demo's declared entities are served as once built (hub, values and link
    tables), over the demo's own tables."""
    rows, column_types, rels = _schema_rows(config)
    return entity_schema_rows(config, rows, column_types, rels, ["all"])[0]


def entity_domains(config: dict) -> list[dict]:
    """The demo's domains, and the Entities domain (in every org, REQ-2281) where it declares an
    entity, as the schema build is given them."""
    from provisa.entities.model import ENTITIES_DOMAIN_ID

    domains = list(config["domains"])
    if declared_entities(config) and ENTITIES_DOMAIN_ID not in {d["id"] for d in domains}:
        domains.append({"id": ENTITIES_DOMAIN_ID, "description": "Entities"})
    return domains


def _schema_rows(config: dict) -> tuple[list[dict], dict[int, list], list[dict]]:
    """The demo's tables and views as the schema build reads them, for a role reaching every
    domain: their rows (by id), their columns' types, and the config's relationships by id."""
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.core.config_loader import views_as_tables

    tables = views_as_tables(json.loads(json.dumps(config)))["tables"]
    rows = [
        {
            "id": i,
            "source_id": t["source_id"],
            "domain_id": t["domain_id"],
            "schema_name": t.get("schema", "default"),
            "table_name": config_table_name(t),
            "alias": t.get("alias"),
            "enable_aggregates": t.get("enable_aggregates", False),
            "enable_group_by": t.get("enable_group_by", False),
            "columns": [{"column_name": c["name"], "visible_to": ["all"]} for c in t["columns"]],
            "write_ops": [],
            "write_returns_rows": True,
            "write_refused_forms": [],
        }
        for i, t in enumerate(tables, start=1)
    ]
    column_types = {
        row["id"]: [
            ColumnMetadata(column_name=c["name"], data_type=c["data_type"], is_nullable=True)
            for c in t["columns"]
        ]
        for row, t in zip(rows, tables)
    }
    return rows, column_types, _schema_relationships(config, tables)


def _surface(config: dict) -> tuple[set[tuple[str, str]], set[str], "CypherLabelMap"]:
    """What the demo's API surfaces name, as the schema build makes them for a role reaching every
    domain: the (domain, table) of each REST and JSON:API path, each gRPC method, and the Cypher
    label map a statement is compiled against (its served labels, Domain:Table, and its
    relationships). Built from the config's tables, columns and relationships, and (REQ-2281) the
    hub, values and link tables of its declared entities, each built, with no server."""
    from provisa.compiler.context import build_context
    from provisa.compiler.schema_gen import SchemaInput, build_table_path_map
    from provisa.gql.label_map import CypherLabelMap
    from provisa.grpc.proto_gen import generate_proto

    rows, column_types, rels = _schema_rows(config)
    added, added_rels, added_types = entity_schema_rows(config, rows, column_types, rels, ["all"])
    si = SchemaInput(
        tables=[*rows, *added],
        relationships=[*rels, *added_rels],
        column_types={**column_types, **added_types},
        naming_rules=config.get("naming", {}).get("rules", []),
        role={"id": "all", "capabilities": [], "domain_access": ["*"]},
        domains=entity_domains(config),
        domain_prefix=config.get("naming", {}).get("domain_prefix", False),
    )
    paths = {(m["domain_id"], m["table_name"]) for m in build_table_path_map(si).values()}
    methods = set(re.findall(r"^\s*rpc (\w+)\(", generate_proto(si), re.MULTILINE))
    label_map = CypherLabelMap.from_schema(build_context(si), domain_access=["*"])
    return paths, methods, label_map


def _schema_relationships(config: dict, tables: list[dict]) -> list[dict]:
    """The config's relationships as the schema build reads them: each table it names (by its name
    or its alias) as the id ``_surface`` gave that table, a junction's ``via_table`` as its id."""
    ids: dict[str, int] = {}
    for i, t in enumerate(tables, start=1):
        ids[config_table_name(t)] = i
        if t.get("alias"):
            ids[t["alias"]] = i
    rels = []
    for r in config.get("relationships") or []:
        rel = {k: v for k, v in r.items() if k != "via_table"}
        rel["source_table_id"] = ids[r["source_table_id"]]
        rel["target_table_id"] = ids[r["target_table_id"]]
        if r.get("via_table"):
            rel["via_table_id"] = ids[r["via_table"]]
        rels.append(rel)
    return rels


#: A label as the GraphQL schema prefixes a table's type (``S__Products``): no label Cypher
#: serves. A domain's table is labelled ``Domain:Table`` (label_map.NodeMapping.label).
_PREFIXED_LABEL = re.compile(r"[:|]\s*`?([A-Za-z0-9]+__\w+)")


def _node_labels(cypher: str) -> set[str]:
    """Each node pattern's labels as written, joined by ``:`` (``(t:Store:Products)`` gives
    ``Store:Products``)."""
    return {
        ":".join(part.strip() for part in m.group(1).split(":") if part.strip())
        for m in re.finditer(r"\(\s*\w*\s*((?::\s*\w+\s*)+)", cypher)
    }


def _compile_cypher(cypher: str, label_map: "CypherLabelMap") -> None:
    """The statement parsed and translated to SQL against the demo's label map, as the Graph page's
    run does before any engine is asked: a label or relationship the demo does not serve fails."""
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql

    cypher_to_sql(parse_cypher(cypher, label_map), label_map, {})


def _path_names(path: str, prefix: str) -> tuple[str, str]:
    """The (domain, table) a ``<prefix>/<domain>/<table>[?...]`` path names."""
    assert path.startswith(prefix + "/"), f"{path} is not on {prefix}"
    domain, table = path[len(prefix) + 1 :].split("?", 1)[0].split("/")
    return domain, table


def test_there_is_a_demo_tour_to_check():
    """The tours are found, not listed: every published demo has one, so none is left unchecked.
    A demo whose demo.yaml says ``tour: core`` is toured by the product's core tour and has no
    tour.yaml of its own."""
    specs = {
        spec.parent.name: yaml.safe_load(spec.read_text()) for spec in _NAMED.glob("*/demo.yaml")
    }
    core = {name for name, spec in specs.items() if spec.get("tour") == "core"}
    assert all(spec.get("tour") in (None, "core") for spec in specs.values()), "tour is only core"
    published = {name for name, spec in specs.items() if spec.get("published") is True}
    tours = {p.parent.name for p in TOURS}
    assert published, "no published demo"
    assert published - core <= tours, "a published demo with no tour.yaml"
    assert not core & tours, "a demo toured by the core tour has a tour.yaml"


@pytest.mark.parametrize("path", TOURS, ids=[p.parent.name for p in TOURS])
def test_every_step_names_what_the_demo_has(path):
    _check_steps(path.parent, yaml.safe_load(path.read_text())["steps"])


def _demo_cypher() -> list[tuple[str, str]]:
    """Every Cypher statement a demo ships, with where it is: each tour step's ``cypher`` and each
    ``queries/*.cypher`` file."""
    found = []
    for tour in TOURS:
        for step in yaml.safe_load(tour.read_text())["steps"]:
            if "cypher" in step:
                found.append((f"{tour.parent.name}/tour.yaml:{step['key']}", step["cypher"]))
    for query in sorted(_NAMED.glob("*/queries/*.cypher")):
        found.append((str(query.relative_to(_NAMED)), query.read_text()))
    return found


def test_no_demo_cypher_names_a_prefixed_label():
    """Cypher labels a domain's table ``Domain:Table`` (``Store:BoughtTogether``); the GraphQL
    type's prefixed name (``S__BoughtTogether``) is no label, and a tour step that runs one errors
    and leaves the tour waiting (maintainer 2026-11-29)."""
    statements = _demo_cypher()
    assert statements, "no demo Cypher found"
    prefixed = {where: _PREFIXED_LABEL.findall(q) for where, q in statements}
    assert not {k: v for k, v in prefixed.items() if v}


def _check_steps(home: Path, steps: list[dict]) -> None:
    """Every step of a tour of the demo at ``home`` names what the demo has, on the right page."""
    config = yaml.safe_load((home / "config.yaml").read_text())
    sources = {s["id"] for s in config["sources"]}
    aliases = {r["alias"] for r in config["relationships"] if r.get("alias")}
    examples = {q.stem for q in (home / "queries").glob("*.graphql")}
    # The demo's own roles, and the standard roles its tour acts as, which a visitor is granted too
    # (REQ-2155: demo_templates.tour_standard_roles refuses one the sandbox withholds).
    from provisa.api.demo_templates import tour_standard_roles

    roles = {r["id"] for r in config["roles"]} | {"all"} | set(tour_standard_roles(home))
    # prod, and each environment the demo's setup makes (REQ-2053).
    setup = home / "setup.yaml"
    made = (yaml.safe_load(setup.read_text()) or {}).get("steps") or [] if setup.exists() else []
    envs = {"prod"} | {s["environment"]["name"] for s in made if "environment" in s}
    # REQ-2201: the documents the demo's setup scans for terms when its bundle is built.
    from provisa.api.demo_templates import demo_scans

    scanned = set(demo_scans(home))
    terms = {t["name"].strip().lower() for t in config.get("glossary_terms", [])}  # as stored
    products = {p["id"] for p in config.get("data_products", [])}
    tables = {f"{t['source_id']}.{config_table_name(t)}" for t in config["tables"]}
    profiled = {
        f"{t['source_id']}.{config_table_name(t)}"
        for t in config["tables"]
        if t.get("profiler_source_id")
    }
    relations = _relations(config)
    gates = _route_capabilities()
    paths, methods, label_map = _surface(config)
    labels = {nm.label for nm in label_map.nodes.values()}
    # REQ-2281: the relationship types the demo's entities' groundings generate (a grounded table
    # to its hub), which a Cypher step walks as it walks the config's.
    rows, column_types, registered = _schema_rows(config)
    generated = entity_schema_rows(config, rows, column_types, registered, ["all"])[1]
    aliases |= {r["cypher_type"] for r in generated if r.get("cypher_type")}
    entities = set(declared_entities(config))
    keys = [s["key"] for s in steps]
    assert len(keys) == len(set(keys)), keys
    assert "route" in steps[0], "the first step names the page the tour opens on"
    page = None
    before = None
    # REQ-2083: each sql step's statement, by key, for a later step that takes a value of its answer.
    sql_steps: dict[str, str] = {}
    mcp_asked = False
    for step in steps:
        page = step.get("route", page)
        previous, before = before, step
        named = [k for k in _TARGETS if k in step]
        if "role" in step and len(named) == 2 and set(named) - {"role"} <= _RUN_AS_ITS_ROLE:
            assert "," not in step["role"], f"{step['key']}: a set of roles is its own step"
            named = [k for k in named if k != "role"]
        assert len(named) == 1, f"{step['key']}: names {named}, not one target"
        assert set(step) <= {"key", "route", "capability", "open", "graph", "demo", *_TARGETS}, step
        if "route" in step:
            assert gates.get(step["route"]) == step["capability"], step
        else:
            assert "capability" not in step, step
        # A table's section is opened at a route the tour builds from the step (demoTour.ts), and
        # a built route takes the step's capability: without both the tour does not start.
        if "open" in step:
            assert "route" in step, f"{step['key']}: opens a section, so names its route"
        if "source" in step:
            assert step["source"] in sources, step
        surface = next((k for k in _SURFACE_PAGES if k in step), None)
        if surface is not None:
            assert page == _SURFACE_PAGES[surface], f"{step['key']}: {surface} runs on its page"
        if "api" in step:
            method, path = step["api"].split(" ", 1)
            assert method == "GET", f"{step['key']}: a table's REST endpoint is GET"
            assert _path_names(path, "/data/rest") in paths, step
            asked = {kv.split("=", 1)[0] for kv in path.partition("?")[2].split("&") if kv}
            assert asked <= _REST_PARAMS, f"{step['key']}: no REST parameter {asked - _REST_PARAMS}"
        if "jsonapi" in step:
            assert _path_names(step["jsonapi"], "/data/jsonapi") in paths, step
        if "grpc" in step:
            assert step["grpc"].split("(", 1)[0] in methods, step
        if "cypher" in step:
            prefixed = _PREFIXED_LABEL.findall(step["cypher"])
            assert not prefixed, f"{step['key']}: {prefixed} is no served label (Domain:Table)"
            named = _node_labels(step["cypher"])
            assert named and named <= labels, f"{step['key']}: labels {named - labels}"
            types = set(re.findall(r"\[\s*\w*\s*:\s*(\w+)", step["cypher"]))
            assert types <= aliases, f"{step['key']}: relationships {types - aliases}"
            _compile_cypher(step["cypher"], label_map)
        if "table" in step:
            assert step["table"] in tables, step
        if "entity" in step:
            # REQ-2281: an entity the demo declares (its term's entity block), its panel opened on
            # the Entities page from its deep link (?entity=<name>), on a tab the panel has.
            assert step["entity"] in entities, f"{step['key']}: no entity {step['entity']!r}"
            assert page == _ENTITIES_PAGE, f"{step['key']}: an entity opens on {_ENTITIES_PAGE}"
            assert "route" in step, f"{step['key']}: an entity's panel opens from its route"
            if "open" in step:
                assert step["open"] in _ENTITY_TABS, f"{step['key']}: no panel tab {step['open']!r}"
        elif "open" in step:
            # The table's detail panel, on a section whose panel a step can anchor on and, in
            # Columns, a column tab the read view has.
            assert "table" in step and page == "/tables", f"{step['key']}: open is a table's panel"
            section, _, tab = step["open"].partition(".")
            assert section in _TABLE_PANELS, f"{step['key']}: no anchored section {section!r}"
            if section == "identity":
                assert not tab or tab in _IDENTITY_FIELDS, f"{step['key']}: no field {tab!r}"
            else:
                assert not tab or tab in _COLUMN_TABS, f"{step['key']}: no column tab {tab!r}"
        if "region" in step:
            # A region the demo's platform declares, on a page that lists regions.
            declared = {r["id"] for r in (config.get("platform") or {}).get("regions") or []}
            assert step["region"] in declared, f"{step['key']}: no platform region"
            assert page in _REGION_PAGES, f"{step['key']}: a region shows on a regions page"
        if "purposes" in step:
            assert step["purposes"] is True, step
            assert page in _PURPOSES_PAGES, f"{step['key']}: the legend is on a regions page"
        if "graph" in step:
            # One graph of a profiler member's latest run, in View Profile Runs, which the read
            # view offers in the table's quality section; the step's caption says what the tour
            # does before it explains.
            assert step.get("open") == "quality", f"{step['key']}: a graph opens from quality"
            assert step["graph"] in _PROFILE_GRAPHS, f"{step['key']}: no graph {step['graph']!r}"
            assert step["table"] in profiled, f"{step['key']}: {step['table']} has no profiler"
        if "report" in step:
            # A seeded report, opened on the Reports page from its deep link (demoTour.ts).
            from provisa.api._meta_views import _OPS_REPORT_VIEWS

            assert page == "/admin/reports", f"{step['key']}: a report opens on the Reports page"
            assert step["report"] in _OPS_REPORT_VIEWS, (
                f"{step['key']}: no report {step['report']!r}"
            )
        if "polly" in step:
            # Its answer is stored at the template build and graded by the bake-off.
            assert "route" not in step, f"{step['key']}: Polly opens over the page it is on"
            # A demo with no bake-off questions of its own has none a step may ask.
            asked = {q.text for q in QUESTIONS.get(home.name, ())}
            assert step["polly"] in asked, f"{step['key']}: not one of the demo's own questions"
        if "demo" in step:
            # Another named demo, opened from the step's popover: one that is published, its words
            # in the tour menu.
            linked = _NAMED / step["demo"]
            assert step["demo"] != home.name, f"{step['key']}: a demo links another demo"
            assert (linked / "tour.yaml").is_file(), (
                f"{step['key']}: no named demo {step['demo']!r}"
            )
            published = yaml.safe_load((linked / "demo.yaml").read_text()).get("published")
            assert published is True, f"{step['key']}: {step['demo']} is not published"
        if "image" in step:
            # A picture beside tour.yaml, shown over the page of the step before it.
            assert previous is not None, f"{step['key']}: an image shows beside a step before it"
            assert "route" not in step, f"{step['key']}: an image shows on the page it is on"
            picture = home / step["image"]
            assert picture.parent == home and picture.suffix == ".png", step
            assert picture.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", f"{picture} is not a PNG"
        if "relationship" in step:
            assert step["relationship"] in aliases, step
        if "trigger" in step:
            # A scheduled trigger's row is on the Triggers page, under its id.
            assert step["trigger"] in {t["id"] for t in config.get("scheduled_triggers", [])}, step
            assert page == "/admin/scheduled-tasks", step
        if "example" in step:
            assert step["example"] in examples, step
            # An example query opens in a new tab of the GraphQL page: a step on any other page
            # waits for an editor that is not there, and the tour stalls on it.
            assert page == "/query", f"{step['key']}: an example runs on /query, not {page}"
        if "term" in step:
            assert step["term"] in terms, step
        if "product" in step:
            assert step["product"] in products, step
            # The Data Products page opens the product its deep link names.
            assert page == "/data-products", f"{step['key']}: a product opens on /data-products"
        if "role" in step:
            # One role, "all", or a set of the demo's roles and its declared derived roles
            # (reviewer,region__eu, REQ-2057), which the tour hands to the explorer.
            claim_types = {d["attribute"] for d in config.get("derived_roles") or []}
            for part in step["role"].split(","):
                claim, sep, value = part.partition("__")
                assert (
                    part in roles or part in claim_types or (sep and value and claim in claim_types)
                ), step
            # Picked in the SQL explorer's run-as picker on /sql; anywhere else, in the header's role
            # picker, which every other page's requests run as. A set of roles is the explorer's.
            if "," in step["role"]:
                assert page == "/sql", (
                    f"{step['key']}: a set of roles is picked on /sql, not {page}"
                )
        if "group_by" in step:
            # The Graph page's frame on screen grouped: the one the Cypher step before it ran.
            assert page == "/graph", f"{step['key']}: a frame is grouped on /graph, not {page}"
            assert previous is not None and "cypher" in previous, (
                f"{step['key']}: groups the frame a Cypher step just before it ran"
            )
            assert re.fullmatch(r"[A-Za-z_]\w*", step["group_by"]), step
        for travel in ("as_of", "as_recorded"):
            if travel in step:
                # REQ-1163: set in the SQL explorer's picker, on that page, as one ISO 8601 time.
                assert page == "/sql", f"{step['key']}: {travel} is set on /sql, not {page}"
                datetime.fromisoformat(step[travel])
        if "as_recorded_from" in step:
            # REQ-2083: set in the SQL explorer's picker from a value of an EARLIER sql step's
            # answer: its row (0-based) and a column its statement returns.
            assert page == "/sql", f"{step['key']}: as_recorded_from is set on /sql, not {page}"
            taken = step["as_recorded_from"]
            assert set(taken) == {"step", "row", "column"}, f"{step['key']}: {taken}"
            assert taken["step"] in sql_steps, (
                f"{step['key']}: no sql step {taken['step']!r} before it"
            )
            assert isinstance(taken["row"], int) and taken["row"] >= 0, (
                f"{step['key']}: row {taken}"
            )
            returned = [
                e.alias_or_name
                for e in sqlglot.parse_one(sql_steps[taken["step"]], read="postgres").expressions
            ]
            assert taken["column"] in returned, (
                f"{step['key']}: {taken['column']!r} not in {returned}"
            )
        if "env" in step:
            # Picked in the header's environment switcher, on any page.
            assert step["env"] in envs, f"{step['key']}: no environment {step['env']!r}"
        if "lineage" in step:
            # Built from the Lineage page's deep link, on that page.
            assert page == "/lineage", f"{step['key']}: a lineage is built on /lineage, not {page}"
            read = {
                f"{t.db}.{t.name}"
                for t in sqlglot.parse_one(step["lineage"], read="postgres").find_all(
                    sqlglot.exp.Table
                )
            }
            assert read and read <= relations, f"{step['key']}: reads {read - relations}"
        if "notebook" in step:
            # REQ-2084: the demo's notebook, its cells added to the Notebook tab's and run there.
            assert step["notebook"] is True, step
            assert page == "/notebook", f"{step['key']}: the notebook runs on /notebook, not {page}"
            _check_notebook(home, relations)
        if "mcp" in step:
            # REQ-2172: a question handed to the MCP explorer, which its agent answers live.
            assert page == "/explore", f"{step['key']}: mcp asks on /explore, not {page}"
            assert isinstance(step["mcp"], str) and step["mcp"].strip(), step
            mcp_asked = True
        if "mcp_explain" in step:
            # The explain of the last run_sql call of the question asked before it.
            assert step["mcp_explain"] is True, step
            assert page == "/explore", f"{step['key']}: mcp_explain is on /explore, not {page}"
            assert mcp_asked, f"{step['key']}: no mcp step before it made a call to explain"
        if "mcp_connect" in step:
            assert step["mcp_connect"] is True, step
            assert page == "/explore", f"{step['key']}: mcp_connect is on /explore, not {page}"
        for kind in ("find_terms", "scan"):
            if kind in step:
                # REQ-2201: Find terms opens from the glossary, on a document the demo's setup
                # scanned ahead, so the scan done is there to open and a cancelled one shows it.
                # A find_terms step may name the demo's domains its scan is curated in.
                url = step[kind]
                if kind == "find_terms" and isinstance(url, dict):
                    assert set(url) == {"url", "domains"}, f"{step['key']}: {url}"
                    domain_ids = {d["id"] for d in config["domains"]}
                    assert url["domains"] and set(url["domains"]) <= domain_ids, step
                    url = url["url"]
                assert page == _GLOSSARY_PAGE, f"{step['key']}: {kind} is on {_GLOSSARY_PAGE}"
                assert url in scanned, f"{step['key']}: setup.yaml scans no {url}"
        if "library" in step:
            # REQ-2201: a library document's row, the document the demo's setup scanned.
            assert page == _LIBRARY_PAGE, f"{step['key']}: library is on {_LIBRARY_PAGE}"
            assert step["library"] in scanned, (
                f"{step['key']}: setup.yaml scans no {step['library']}"
            )
        if "sql" in step:
            sql_steps[step["key"]] = step["sql"]
            # A relation read at a time is named with its arguments (REQ-1163): its name is the call's.
            read = {
                f"{t.db}.{t.name or t.this.name}"
                for t in sqlglot.parse_one(step["sql"], read="postgres").find_all(sqlglot.exp.Table)
            }
            assert read and read <= relations, f"{step['key']}: reads {read - relations}"


def _notebook_code(cells: list[str]) -> list[str]:
    """Each cell as Python: a line IPython runs as a magic or a shell command (``%pip``) is left
    out, as the kernel takes it before Python does."""
    return [
        "\n".join(line for line in cell.splitlines() if not line.lstrip().startswith(("%", "!")))
        for cell in cells
    ]


def _check_notebook(home: Path, relations: set[str]) -> None:
    """The demo's notebook: Python cells, the first signing in as the page's user, and every
    statement it reads (``provisa_client.query("...")``) over the demo's tables and views."""
    import ast

    cells = demo.demo_notebook(home)
    assert cells, f"{home.name}: a notebook step needs {demo.DEMO_NOTEBOOK} beside tour.yaml"
    code = _notebook_code(cells)
    assert "import provisa_client" in code[0] and "provisa_client.sign_in()" in code[0], code[0]
    for cell in code:
        for call in ast.walk(ast.parse(cell)):
            if (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr == "query"
                and call.args
                and isinstance(call.args[0], ast.Constant)
            ):
                read = {
                    f"{t.db}.{t.name}"
                    for t in sqlglot.parse_one(call.args[0].value, read="postgres").find_all(
                        sqlglot.exp.Table
                    )
                }
                assert read and read <= relations, f"{home.name}: reads {read - relations}"


def test_a_demo_s_notebook_is_its_code_cells_in_order(tmp_path):
    import json

    (tmp_path / "notebook.ipynb").write_text(
        json.dumps(
            {
                "cells": [
                    {"cell_type": "code", "source": ["import provisa_client\n", "x = 1"]},
                    {"cell_type": "markdown", "source": "Words"},
                    {"cell_type": "code", "source": "x + 1"},
                ]
            }
        )
    )
    assert demo.demo_notebook(tmp_path) == ["import provisa_client\nx = 1", "x + 1"]
    assert demo.demo_notebook(tmp_path / "none") == []
    assert demo.demo_notebook(None) == []


def test_a_notebook_step_needs_the_demo_to_ship_one():
    with pytest.raises(AssertionError, match="needs notebook.ipynb"):
        _check_steps(
            _WEBLOGS,
            [
                {
                    "key": "n",
                    "route": "/notebook",
                    "capability": "query_development",
                    "notebook": True,
                }
            ],
        )


@pytest.mark.parametrize("path", TOURS, ids=[p.parent.name for p in TOURS])
def test_no_step_announces_a_role_over_a_page_that_has_run_nothing(path):
    """The hasuramigration tour's role steps showed an empty editor: a step that picks a role on
    Next, on a page the tour has run nothing on yet, the query it was for on the step after. Such
    a step names the query too, so that the role changes and the query runs on the step that
    explains them. churn and retail keep theirs: the role is the header's, and it holds across
    several pages, where the next step's own picker would hold it for one."""
    steps = yaml.safe_load(path.read_text())["steps"]
    page = None
    pages = []
    for step in steps:
        page = step.get("route", page)
        pages.append(page)
    runs = _RUN_AS_ITS_ROLE | {"api", "jsonapi", "grpc", "cypher"}
    for i, step in enumerate(steps[:-1]):
        after = steps[i + 1]
        if "role" not in step or runs & set(step) or not runs & set(after):
            continue
        if "route" in after and after["route"] != pages[i]:
            continue
        ran_here = any(
            runs & set(steps[j]) for j in range(i) if all(p == pages[i] for p in pages[j : i + 1])
        )
        routed = "route" in step  # a page opened afresh shows none of what ran there before
        assert ran_here and not routed, f"{step['key']}: announces a role over an empty page"


def test_a_step_runs_what_it_names_as_the_role_beside_it():
    _check_steps(
        _WEBLOGS,
        [{**_VERSIONS, "role": "all"}, {**_MCP_ASK, "role": "all"}],
    )


@pytest.mark.parametrize(
    "extra", [{"api": "GET /data/rest/shop/view_slowest_pages"}, {"role": "a,b"}]
)
def test_a_role_stands_beside_only_a_statement_and_alone(extra):
    with pytest.raises(AssertionError):
        _check_steps(_WEBLOGS, [{**_VERSIONS, "role": "all", **extra}])


def test_the_agentdata_question_can_be_finished_by_both_roles():
    """ "...and how do I reach them?" got "I can't" from the agent: the role's emails are masked and
    it read that as no way to reach anyone. The question asks for what each role is served, and
    it is asked as both, so the two answers can be compared."""
    steps = yaml.safe_load((_NAMED / "agentdata" / "tour.yaml").read_text())["steps"]
    asked = {s["key"]: s["mcp"] for s in steps if "mcp" in s}
    question = asked["agentdataSupportAsks"]
    assert asked["agentdataAnalystAsks"] == question
    assert "reach" not in question
    assert "more than once" in question and "email" in question
    roles = [s["role"] for s in steps if "role" in s]
    assert roles == ["support_west", "shop_analyst"]


def _published_agent_demos() -> list[Path]:
    """Each published demo whose tour has an agent in it: a Polly or an MCP explorer step."""
    out = []
    for path in TOURS:
        spec = yaml.safe_load((path.parent / "demo.yaml").read_text())
        steps = yaml.safe_load(path.read_text())["steps"]
        if spec.get("published") is True and any("polly" in s or "mcp" in s for s in steps):
            out.append(path.parent)
    return out


def test_the_agents_demos_are_found():
    assert {"agentdata", "cloudpolicy", "insider"} <= {d.name for d in _published_agent_demos()}


@pytest.mark.parametrize("home", _published_agent_demos(), ids=lambda d: d.name)
def test_an_agent_in_a_demo_can_search_its_catalog(home):
    """With no enabled embedding model search_catalog refuses, and the agent told the visitor
    catalog search was unavailable. A local model is loaded at the tier's boot (demo_templates
    .embedding_models) and needs the vector extra."""
    config = yaml.safe_load((home / "config.yaml").read_text())
    assert config["vector_models"] == [
        {
            "id": "sentence-transformers/all-MiniLM-L6-v2",
            "provider": "huggingface",
            "dimensions": 384,
            "enabled": True,
        }
    ]
    assert "vector" in yaml.safe_load((home / "demo.yaml").read_text())["extras"]


@pytest.mark.parametrize("path", TOURS, ids=[p.parent.name for p in TOURS])
def test_every_step_has_its_words_in_every_language(path):
    steps = yaml.safe_load(path.read_text())["steps"]
    keys = [s["key"] for s in steps]
    # A step that acts first (a graph it opens, a scan it starts) shows its caption while it does.
    acting = {s["key"] for s in steps if "graph" in s or "find_terms" in s}
    for locale in sorted(p for p in _LOCALES.iterdir() if p.is_dir()):
        words = json.loads((locale / "tour.json").read_text())["tour"]
        for key in keys:
            step = words["steps"].get(key)
            assert step and step["title"] and step["description"], f"{locale.name}: {key}"
            assert key not in acting or step.get("acting"), f"{locale.name}: {key} caption"
        menu = words["demos"][path.parent.name]
        assert menu["title"] and menu["summary"], locale.name


def test_the_banksecrecy_tour_shows_the_regulation_it_read_and_adds_no_document():
    """REQ-2201 (maintainer 2026-12-20): the tour adds no document. Its Documents step shows the
    regulation its Find terms step read, which the demo's setup keeps, and says what a document is
    for in this story: the source the law's terms were found in, cited when Polly answers, read
    again when the regulation changes."""
    home = _NAMED / "banksecrecy"
    steps = yaml.safe_load((home / "tour.yaml").read_text())["steps"]
    found = next(s["find_terms"]["url"] for s in steps if "find_terms" in s)
    shown = [s for s in steps if "library" in s]
    assert [s["key"] for s in shown] == ["banksecrecyLibrary"]
    assert shown[0]["library"] == found
    kept = {
        s["scan"]["url"]
        for s in yaml.safe_load((home / "setup.yaml").read_text())["steps"]
        if "scan" in s and s["scan"].get("keep")
    }
    assert found in kept
    words = json.loads((_LOCALES / "en" / "tour.json").read_text())["tour"]["steps"]
    library = words["banksecrecyLibrary"]["description"]
    for said in ("Documents", "source", "found in its passages", "cites", "read again"):
        assert said in library, f"banksecrecyLibrary does not say {said!r}: {library}"
    for step in steps:
        text = " ".join(words[step["key"]].values()).lower()
        assert not re.search(r"\b(add|upload)(s|ed|ing)? (a|the|your) document", text), step["key"]


def test_the_setup_status_carries_the_started_demo_s_tour(monkeypatch):
    monkeypatch.setenv(demo.NAMED_DEMO_DIR_ENV, str(_NAMED / "weblogs"))
    steps = demo.demo_tour(demo.started_demo_directory())
    assert steps[0] == {
        "key": "weblogsSources",
        "route": "/sources",
        "capability": "source_registration",
        "source": "shop_access",
    }


def test_no_named_demo_has_no_tour(tmp_path, monkeypatch):
    monkeypatch.delenv(demo.NAMED_DEMO_DIR_ENV, raising=False)
    assert demo.demo_tour(demo.started_demo_directory()) == []
    monkeypatch.setenv(demo.NAMED_DEMO_DIR_ENV, str(tmp_path))
    assert demo.demo_tour(demo.started_demo_directory()) == []


def _named_demo(tmp_path, steps, answers=None):
    (tmp_path / "tour.yaml").write_text(yaml.safe_dump({"steps": steps}))
    if answers is not None:
        demo.tour_answers_path(str(tmp_path)).write_text(json.dumps(answers))
    return str(tmp_path)


_ASK = {"key": "ask", "polly": "Which pages are slowest?"}
_SOURCES = {"key": "s", "route": "/sources", "capability": "source_registration", "source": "x"}


def test_a_polly_step_carries_the_answer_stored_for_its_question(tmp_path, monkeypatch):
    answers = {"ask": {"question": _ASK["polly"], "answer": "The **/checkout** page."}}
    monkeypatch.setenv(demo.NAMED_DEMO_DIR_ENV, _named_demo(tmp_path, [_SOURCES, _ASK], answers))
    assert demo.demo_tour(demo.started_demo_directory()) == [
        _SOURCES,
        {**_ASK, "answer": "The **/checkout** page."},
    ]


def test_an_answer_stored_for_another_question_is_not_served(tmp_path, monkeypatch):
    answers = {"ask": {"question": "An older question?", "answer": "Old."}}
    monkeypatch.setenv(demo.NAMED_DEMO_DIR_ENV, _named_demo(tmp_path, [_SOURCES, _ASK], answers))
    assert demo.demo_tour(demo.started_demo_directory()) == [_SOURCES, _ASK]


_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
_SHOT = {"key": "shot", "image": "app.png"}


def test_an_image_step_carries_its_picture_as_a_data_url(tmp_path, monkeypatch):
    """The tour is all the visitor's browser needs: on the sandbox tier a separate request for the
    picture would not name the demo it is of."""
    import base64

    (tmp_path / "app.png").write_bytes(_PNG)
    monkeypatch.setenv(demo.NAMED_DEMO_DIR_ENV, _named_demo(tmp_path, [_SOURCES, _SHOT]))
    src = "data:image/png;base64," + base64.b64encode(_PNG).decode()
    assert demo.demo_tour(demo.started_demo_directory()) == [_SOURCES, {**_SHOT, "image_src": src}]


@pytest.mark.parametrize("name", ["missing.png", "../app.png", "app.jpg"])
def test_an_image_not_a_png_beside_the_tour_is_refused_by_name(tmp_path, monkeypatch, name):
    (tmp_path / "app.jpg").write_bytes(_PNG)
    monkeypatch.setenv(
        demo.NAMED_DEMO_DIR_ENV, _named_demo(tmp_path, [_SOURCES, {**_SHOT, "image": name}])
    )
    with pytest.raises(ValueError, match=re.escape(repr(name))):
        demo.demo_tour(demo.started_demo_directory())


def test_a_demo_not_built_from_a_template_serves_no_answer(tmp_path, monkeypatch):
    monkeypatch.setenv(demo.NAMED_DEMO_DIR_ENV, _named_demo(tmp_path, [_SOURCES, _ASK]))
    assert demo.demo_tour(demo.started_demo_directory()) == [_SOURCES, _ASK]


_WEBLOGS = _NAMED / "weblogs"
_ON = {"route": "/openapi", "capability": "query_development"}


@pytest.mark.parametrize(
    "step",
    [
        {"key": "x", **_ON, "api": "GET /data/rest/shop/no_such_table"},
        {"key": "x", **_ON, "api": "POST /data/rest/shop/view_slowest_pages"},
        {"key": "x", **_ON, "api": "GET /data/rest/shop/view_slowest_pages?sortBy=path"},
        {
            "key": "x",
            "route": "/jsonapi",
            "capability": "query_development",
            "jsonapi": "/data/jsonapi/elsewhere/view_slowest_pages",
        },
        {
            "key": "x",
            "route": "/grpc",
            "capability": "query_development",
            "grpc": "QuerySNoSuchTable(by=[path])",
        },
        {
            "key": "x",
            "route": "/graph",
            "capability": "query_development",
            "cypher": "MATCH (p:Pages) RETURN p",
        },
        {
            "key": "x",
            "route": "/graph",
            "capability": "query_development",
            "cypher": "MATCH (p:Shop:ViewSlowestPages)-[:NO_SUCH]->(r) RETURN p",
        },
        # The GraphQL type's prefixed name, which Cypher does not serve as a label.
        {
            "key": "x",
            "route": "/graph",
            "capability": "query_development",
            "cypher": "MATCH (p:S__ViewSlowestPages)-[:RAN]->(r:S__ViewRequestSql) RETURN p, r",
        },
        # A surface's call on another surface's page.
        {
            "key": "x",
            "route": "/sql",
            "capability": "query_development",
            "api": "GET /data/rest/shop/view_slowest_pages",
        },
    ],
    ids=[
        "path",
        "method",
        "parameter",
        "jsonapi",
        "grpc",
        "label",
        "relationship",
        "prefixed-label",
        "page",
    ],
)
def test_a_call_the_demo_does_not_serve_is_refused(step):
    with pytest.raises(AssertionError):
        _check_steps(_WEBLOGS, [step])


_GRAPHED = {
    "key": "c",
    "route": "/graph",
    "capability": "query_development",
    "cypher": "MATCH (p:Shop:ViewSlowestPages)-[:RAN]->(r:Shop:ViewRequestSql) RETURN p, r",
}


def test_a_frame_is_grouped_on_the_graph_page_just_after_the_cypher_step_that_ran_it():
    _check_steps(_WEBLOGS, [_GRAPHED, {"key": "g", "group_by": "degTotal"}])


@pytest.mark.parametrize(
    "steps",
    [
        # No Cypher step just before it: there is no frame of the tour's to group.
        [
            {**_ON, "key": "a", "api": "GET /data/rest/shop/view_slowest_pages"},
            {"key": "g", "group_by": "degTotal"},
        ],
        # On another page than the Graph page.
        [
            _GRAPHED,
            {
                "key": "g",
                "route": "/sql",
                "capability": "query_development",
                "group_by": "degTotal",
            },
        ],
        # Not a property's name.
        [_GRAPHED, {"key": "g", "group_by": "deg Total"}],
    ],
    ids=["no-frame", "page", "property"],
)
def test_a_grouping_with_no_frame_to_group_is_refused(steps):
    with pytest.raises(AssertionError):
        _check_steps(_WEBLOGS, steps)


def test_each_surface_s_call_on_the_demo_is_accepted():
    _check_steps(
        _WEBLOGS,
        [
            {**_ON, "key": "a", "api": "GET /data/rest/shop/view_slowest_pages?groupBy=path"},
            {
                "key": "b",
                "route": "/jsonapi",
                "capability": "query_development",
                "jsonapi": "/data/jsonapi/shop/view_slowest_pages?groupBy=path&aggregate=count",
            },
            {
                "key": "c",
                "route": "/grpc",
                "capability": "query_development",
                "grpc": "QuerySViewSlowestPagesGroupBy(by=[path], funcs=[count])",
            },
            {
                "key": "d",
                "route": "/graph",
                "capability": "query_development",
                "cypher": "MATCH (p:Shop:ViewSlowestPages)-[:RAN]->(r:Shop:ViewRequestSql) RETURN p, r",
            },
        ],
    )


@pytest.mark.parametrize("path", TOURS, ids=[p.parent.name for p in TOURS])
def test_a_demo_writes_its_term_names_in_lower_case_and_the_tour_names_one_it_has(path):
    """REQ-1844: every term name in the catalog is lower case. The tour opens a term by that exact
    string (/context/ontology?open=<stored name>) and anchors on the detail showing it, so a step
    that spells its term other than as stored never opens it and the page waits forever. The
    demo's config and tour write the names as stored, so none is upper case, and each term step
    names a term the config declares."""
    config = yaml.safe_load((path.parent / "config.yaml").read_text())
    declared = config.get("glossary_terms") or []
    written = [t["name"] for t in declared]
    written += [e["to"] for t in declared for e in t.get("edges") or []]
    steps = yaml.safe_load(path.read_text())["steps"]
    written += [s["term"] for s in steps if "term" in s]
    upper = [n for n in written if n != n.strip().lower()]
    assert not upper, f"{path.parent.name}: term names not in lower case: {upper}"
    names = {t["name"] for t in declared}
    for step in steps:
        if "term" in step:
            assert step["term"] in names, (
                f"{path.parent.name}: step {step['key']}: {step['term']!r}"
            )


@pytest.mark.parametrize("path", TOURS, ids=[p.parent.name for p in TOURS])
def test_every_tour_ends_on_a_landing_page_the_ui_has(path):
    """The last step's "Look around on my own" leaves the visitor on the page the demo names:
    one the app routes, with the right its gate needs."""
    landing = yaml.safe_load(path.read_text())["landing"]
    assert set(landing) == {"route", "capability"}, landing
    gates = _route_capabilities()
    assert landing["route"] in gates, f"{path.parent.name}: no page at {landing['route']}"
    assert gates[landing["route"]] == landing["capability"], landing


def test_the_setup_status_carries_the_demo_s_landing_page():
    assert demo.demo_landing(_NAMED / "weblogs") == {
        "route": "/sql",
        "capability": "query_development",
    }
    assert demo.demo_landing(None) is None


@pytest.mark.parametrize("path", TOURS, ids=[p.parent.name for p in TOURS])
def test_a_demo_names_its_fields_as_its_sandbox_does(path):
    """A sandbox's schema prefixes each domain as the sandbox tier's naming does
    (config/provisa-install-base). A demo that turned it off had examples and Cypher its sandbox
    refused, so a demo states the tier's value."""
    base = yaml.safe_load((_REPO / "config" / "provisa-install-base.yaml").read_text())
    config = yaml.safe_load((path.parent / "config.yaml").read_text())
    assert config["naming"]["domain_prefix"] == base["naming"]["domain_prefix"], path.parent.name


# REQ-2083: a step takes its "as recorded at" time from a value of an earlier sql step's answer.
_VERSIONS = {
    "key": "v",
    "route": "/sql",
    "capability": "query_development",
    "sql": 'SELECT p.path, p.page_ms AS recorded_at FROM "shop"."view_slowest_pages" AS p',
}


def test_a_recording_time_is_taken_from_an_earlier_statements_answer():
    taken = {"step": "v", "row": 0, "column": "recorded_at"}
    _check_steps(_WEBLOGS, [_VERSIONS, {"key": "r", "as_recorded_from": taken}])


@pytest.mark.parametrize(
    "steps",
    [
        # No sql step of that key before it.
        [
            {**_VERSIONS, "key": "w"},
            {"key": "r", "as_recorded_from": {"step": "v", "row": 0, "column": "recorded_at"}},
        ],
        # A column the statement does not return.
        [_VERSIONS, {"key": "r", "as_recorded_from": {"step": "v", "row": 0, "column": "nope"}}],
        # Not a row index.
        [
            _VERSIONS,
            {"key": "r", "as_recorded_from": {"step": "v", "row": -1, "column": "recorded_at"}},
        ],
        # On another page than the SQL explorer.
        [
            _VERSIONS,
            {
                "key": "r",
                "route": "/graph",
                "capability": "query_development",
                "as_recorded_from": {"step": "v", "row": 0, "column": "recorded_at"},
            },
        ],
    ],
    ids=["no-step", "column", "row", "page"],
)
def test_a_recording_time_from_nothing_the_tour_ran_is_refused(steps):
    with pytest.raises(AssertionError):
        _check_steps(_WEBLOGS, steps)


# REQ-2172: the MCP explorer's steps -- a question for its agent, the explain of the agent's last
# run_sql call, and the Connect Claude Desktop panel -- each on /explore.
_MCP_ASK = {
    "key": "q",
    "route": "/explore",
    "capability": "chat",
    "mcp": "Who ordered?",
}


def test_the_mcp_explorer_s_steps_are_on_the_explorer():
    _check_steps(
        _WEBLOGS, [_MCP_ASK, {"key": "e", "mcp_explain": True}, {"key": "c", "mcp_connect": True}]
    )


@pytest.mark.parametrize(
    "steps",
    [
        # An explain with no question asked before it: no call to explain.
        [
            {
                "key": "c",
                "route": "/explore",
                "capability": "chat",
                "mcp_connect": True,
            },
            {"key": "e", "mcp_explain": True},
        ],
        # A question asked on another page than the explorer.
        [{**_MCP_ASK, "route": "/sql"}],
        # An empty question.
        [{**_MCP_ASK, "mcp": " "}],
        # The panel opened on another page.
        [_VERSIONS, {"key": "c", "mcp_connect": True}],
    ],
    ids=["explain-first", "page", "empty", "connect-page"],
)
def test_an_mcp_step_off_the_explorer_or_with_nothing_to_explain_is_refused(steps):
    with pytest.raises(AssertionError):
        _check_steps(_WEBLOGS, steps)


# -- REQ-2201: Find terms and the reference library ------------------------------------------------

_RULE = (
    "https://www.ecfr.gov/api/versioner/v1/full/2026-10-15/title-31.xml?part=1010&section=1010.311"
)
_GLOSSARY = {"route": _GLOSSARY_PAGE, "capability": "glossary_read"}
_LIBRARY = {"route": _LIBRARY_PAGE, "capability": "glossary_read"}


@pytest.fixture
def scanning(tmp_path):
    """The weblogs demo, its setup scanning the rule for terms."""
    import shutil

    home = tmp_path / "weblogs"
    shutil.copytree(_WEBLOGS, home, ignore=shutil.ignore_patterns("logs", "seeded", "dump"))
    (home / "setup.yaml").write_text(yaml.safe_dump({"steps": [{"scan": _RULE}]}))
    return home


def test_a_tour_scans_on_the_glossary_and_points_at_the_library(scanning):
    _check_steps(
        scanning,
        [
            {"key": "f", **_GLOSSARY, "find_terms": _RULE},
            {"key": "d", "find_terms": {"url": _RULE, "domains": ["shop"]}},
            {"key": "s", "scan": _RULE},
            {"key": "l", **_LIBRARY, "library": _RULE},
        ],
    )


@pytest.mark.parametrize(
    "steps",
    [
        # Find terms is the glossary's.
        [{"key": "f", **_LIBRARY, "find_terms": _RULE}],
        [{"key": "s", **_LIBRARY, "scan": _RULE}],
        # The library's row is on its own page.
        [{"key": "l", **_GLOSSARY, "library": _RULE}],
        # A document the demo's setup does not scan: no scan done ahead to open.
        [{"key": "f", **_GLOSSARY, "find_terms": _RULE.replace("1010.311", "1010.100")}],
        [{"key": "s", **_GLOSSARY, "scan": _RULE.replace("1010.311", "1010.100")}],
        [{"key": "l", **_LIBRARY, "library": _RULE.replace("1010.311", "1010.100")}],
        # A domain the demo does not have, or none.
        [{"key": "f", **_GLOSSARY, "find_terms": {"url": _RULE, "domains": ["elsewhere"]}}],
        [{"key": "f", **_GLOSSARY, "find_terms": {"url": _RULE, "domains": []}}],
    ],
    ids=[
        "find-page",
        "scan-page",
        "library-page",
        "find-unscanned",
        "scan-unscanned",
        "library-unscanned",
        "find-other-domain",
        "find-no-domain",
    ],
)
def test_a_scan_or_library_step_off_its_page_or_on_a_document_never_scanned_is_refused(
    scanning, steps
):
    with pytest.raises(AssertionError):
        _check_steps(scanning, steps)


# -- REQ-2281: a demo's entities ------------------------------------------------------------------

_REALCUSTOMERS = _NAMED / "realcustomers"
_ENTITIES = {"route": _ENTITIES_PAGE, "capability": "glossary_read"}


def test_a_demo_s_entities_are_its_terms_entity_blocks():
    config = yaml.safe_load((_REALCUSTOMERS / "config.yaml").read_text())
    assert set(declared_entities(config)) == {"customer", "document"}
    # reproduce is a one-table kit, exempt from the context check (scripts/check_demo.py): it
    # declares no entity.
    reproduce = yaml.safe_load((_NAMED / "reproduce" / "config.yaml").read_text())
    assert declared_entities(reproduce) == {}


def test_a_demo_s_entities_are_served_as_their_hub_values_and_link_tables():
    """Each entity's hub and values tables in the Entities domain, and each grounded domain's link
    table, are read in SQL, served over REST and gRPC, and labelled for Cypher as any table is."""
    config = yaml.safe_load((_REALCUSTOMERS / "config.yaml").read_text())
    assert {
        "entities.customer",
        "entities.customer__values",
        "entities.document",
        "entities.document__values",
        "crm.crm_entity_links",
        "billing.billing_entity_links",
        "support.support_entity_links",
    } <= _relations(config)
    paths, methods, label_map = _surface(config)
    from provisa.entities import served

    # REQ-2281 (amended 2026-12-01): each a registered view, under its stored name.
    assert {
        ("entities", served.hub_table("customer").table_name),
        ("entities", served.values_table("customer").table_name),
        ("crm", served.link_table("crm").table_name),
    } <= (paths)
    assert {"QueryECustomer", "QueryECustomerValues", "QueryCCrmEntityLinks"} <= methods
    labels = {nm.label for nm in label_map.nodes.values()}
    assert {"Entities:Customer", "Entities:CustomerValues", "Entities:Document"} <= labels


def test_a_grounded_table_walks_to_its_entity_in_cypher():
    _check_steps(
        _REALCUSTOMERS,
        [
            {
                "key": "c",
                "route": "/graph",
                "capability": "query_development",
                "cypher": "MATCH (d:Support:Documents)-[r:IS_DOCUMENT]->(h:Entities:Document) "
                "RETURN d, r, h",
            }
        ],
    )


def test_a_demo_s_entities_are_its_graphql_types():
    """REQ-2281: each built entity's hub and values tables are fields of the schema, beside the
    demo's tables, and a grounded table's field reaches its hub."""
    from graphql import parse, validate

    from tests.unit.test_named_demo_example_queries import _views_schema

    admin = {"id": "org_admin", "capabilities": [], "domain_access": ["*"]}
    schema = _views_schema(_REALCUSTOMERS, admin, include_tables=True)
    query = "{ e__customer { hubKey displayName } e__documentValues { hubKey role value } }"
    assert validate(schema, parse(query)) == []
    walk = "{ c__customers { customerName isCustomer { hubKey displayName } } }"
    assert validate(schema, parse(walk)) == []
    # REQ-2281 (amended 2026-12-20, THE HUB REACHES ITS SOURCES): the hub follows a field to each
    # grounded source table's rows.
    back = (
        "{ e__customer { hubKey customers { customerName } } e__document { documents { title } } }"
    )
    assert validate(schema, parse(back)) == []


def test_an_entity_opens_on_the_entities_page_on_a_tab_its_panel_has():
    _check_steps(
        _REALCUSTOMERS,
        [
            {"key": "e", **_ENTITIES, "entity": "customer"},
            {"key": "s", **_ENTITIES, "entity": "document", "open": "references"},
        ],
    )


@pytest.mark.parametrize(
    "steps",
    [
        # An entity the demo does not declare (a term with no entity block).
        [{"key": "e", **_ENTITIES, "entity": "invoice"}],
        # Off the Entities page.
        [
            {
                "key": "e",
                "route": "/context/ontology",
                "capability": "glossary_read",
                "entity": "customer",
            }
        ],
        # A tab the panel does not have.
        [{"key": "e", **_ENTITIES, "entity": "customer", "open": "columns"}],
        # Continuing on the page with no route: the panel opens from its deep link.
        [
            {"key": "e", **_ENTITIES, "entity": "customer"},
            {"key": "f", "entity": "document"},
        ],
    ],
    ids=["undeclared", "page", "tab", "no-route"],
)
def test_an_entity_step_off_its_page_or_naming_no_entity_is_refused(steps):
    with pytest.raises(AssertionError):
        _check_steps(_REALCUSTOMERS, steps)


@pytest.fixture
def parented(tmp_path):
    """The realcustomers demo with a customer hierarchy: each CRM record may name its parent
    record (``parent_customer_id``, a hierarchical relationship to the record's key, REPORTS_TO), so
    the CRM domain states entity edges (REQ-2281, ``provisa.entities.edge_derivation``)."""
    import shutil

    home = tmp_path / "realcustomers"
    shutil.copytree(_REALCUSTOMERS, home)
    config = yaml.safe_load((home / "config.yaml").read_text())
    [customers] = [t for t in config["tables"] if t["table"] == "customers"]
    customers["columns"].append(
        {"name": "parent_customer_id", "data_type": "integer", "visible_to": ["data_steward"]}
    )
    config["relationships"].append(
        {
            "id": "customer-parent",
            "relation_kind": "hierarchical",
            "relation_kind_confirmed": True,
            "alias": "REPORTS_TO",
            "cardinality": "many-to-one",
            "source_table_id": "customers",
            "source_column": "parent_customer_id",
            "target_table_id": "customers",
            "target_column": "customer_id",
        }
    )
    (home / "config.yaml").write_text(yaml.safe_dump(config, sort_keys=False))
    return home


def test_a_step_walks_or_reads_the_entity_graph_s_edges(parented):
    """REQ-2281: the edges a domain's relationships state are served as the server serves them
    (``served.edge_relationships``): the domain's edge table is read in SQL and the relationship's
    name is walked between hubs in Cypher."""
    _check_steps(
        parented,
        [
            {
                "key": "c",
                "route": "/graph",
                "capability": "query_development",
                "cypher": "MATCH (c:Entities:Customer)-[r:REPORTS_TO]->(p:Entities:Customer) "
                "RETURN c, r, p",
            },
            {
                "key": "s",
                "route": "/sql",
                "capability": "query_development",
                "sql": "SELECT from_key, to_key, type FROM crm.crm_entity_edges",
            },
        ],
    )


@pytest.mark.parametrize(
    "step",
    [
        {
            "key": "c",
            "route": "/graph",
            "capability": "query_development",
            "cypher": "MATCH (c:Entities:Customer)-[r:PARENT_OF]->(p:Entities:Customer) "
            "RETURN c, r, p",
        },
        {
            "key": "s",
            "route": "/sql",
            "capability": "query_development",
            "sql": "SELECT from_key FROM billing.billing_entity_edges",
        },
    ],
    ids=["cypher", "sql"],
)
def test_a_step_naming_an_entity_edge_no_domain_states_is_refused(parented, step):
    """A name no relationship between entities has, and the edge table of a domain that states no
    edge, are refused as any unserved relationship or relation is."""
    refused = "relationships {'PARENT_OF'}" if "cypher" in step else "billing.billing_entity_edges"
    with pytest.raises(AssertionError, match=re.escape(refused)):
        _check_steps(parented, [step])
