# Copyright (c) 2026 Kenneth Stott
# Canary: 8c40a7d3-16fe-4b52-9e21-73adc0e5f118
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An environment's schema, projected into the file tree REQ-1526 describes.

:mod:`provisa.core.env_files` says what the tree IS -- where a file lives, what may appear in one,
and how it is rendered. This module is the half that reads a database: it takes one environment's
schema and returns the tree that environment's model projects to, which the write-through
(REQ-1524) then commits.

WHY THE TWO ARE SEPARATE. The layout has to be decided identically by the writer, the loader and
the diff, and only the writer holds a connection. Keeping the layout pure means the loader and the
diff agree with the writer by CALLING the same functions rather than by re-implementing them.

EVERY REFERENCE TO A SURROGATE IS RESOLVED HERE, because this is where the rows to resolve against
are in hand. A relationship's ``target_table_id`` becomes the target's path, a term edge's
``to_term_id`` becomes the term's path, and a tag assignment's ``object_key`` -- which embeds a
serial -- is replaced by the REQ-1385 fragment naming what was tagged. Nothing downstream ever sees
an integer that means something only in the schema it was read from.
"""

# Requirements: REQ-1385, REQ-1489, REQ-1491, REQ-1524, REQ-1526, REQ-2281

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core import schema_org as org
from provisa.core.env_copy import _scoped
from provisa.core.env_files import (
    Child,
    FileLayoutError,
    domain_path,
    entity,
    kind_path,
    table_path,
)

if TYPE_CHECKING:
    from sqlalchemy import Table as SaTable

    from provisa.core.database import Connection

#: Where each root-level registry's files live. Every one of these is a RESERVED_KIND_KEYWORDS
#: entry, because a domain of the same name would put its directory here.
KIND_DIRS: dict[str, str] = {
    "sources": "sources",
    "api_sources": "api-sources",
    "kafka_sources": "kafka-sources",
    "connectors": "connectors",  # REQ-2221
    "metrics": "metrics",
    "roles": "roles",
    "tags": "tags",
    "glossary_terms": "terms",
    "materialized_views": "views",
    "calendars": "calendars",
    "stores": "stores",  # REQ-1922
    "org_regions": "regions",  # REQ-1921
    "data_products": "data-products",  # REQ-1526
    "erd_layouts": "erd-layouts",  # REQ-2189
    "column_rules": "column-rules",  # REQ-2278
    "agents": "agents",  # REQ-2465
    "property_graphs": "property-graphs",  # REQ-2515
    # REQ-1003: a trigger is a definition of the model, so it travels in the tree: a load clears
    # every table of its scope and writes back what the tree holds.
    "scheduled_triggers": "triggers",
}

#: The ``kind`` of a trigger that starts an agent (REQ-2471). It acts for the person who saved it,
#: whoever saves it and however, so the tree holds none: a load brings none and leaves the
#: environment's own as they are (``env_deploy``).
AGENT_TRIGGER = "agent"

#: REQ-2278: what a column rule is keyed on, as the second segment of its path names it.
COLUMN_RULE_KEYS: dict[str, str] = {"tag": "tag_id", "classification": "classification"}


def column_rule_path(row: dict[str, Any]) -> str:  # REQ-2278
    """A column rule's file: ``column-rules/<tag|classification>/<key>/<role>.yaml``. A role holds
    one rule per tag or classification, so the key and the role name it in every environment; it
    has a file of its own because the code-defined tags (pii) and the classification kinds have
    none it could be written in."""
    kind = "tag" if row["tag_id"] is not None else "classification"
    return kind_path(KIND_DIRS["column_rules"], kind, row[COLUMN_RULE_KEYS[kind]], row["role_id"])


#: The two command registries share one directory, because REQ-1385 gives them one address space:
#: ``provisa://<org>/commands/<name>``. A name used by both is a collision in that address space
#: and is refused rather than resolved by preferring one registry.
COMMANDS_DIR = "commands"

#: The naming rules are ORDERED -- a later rule rewrites what an earlier one produced -- so they are
#: one entity, the rule set, and not one file per rule. A directory of files whose order mattered
#: would encode that order in filenames nobody could rename.
NAMING_PATH = "naming/rules.yaml"


def _table_in(conn: "Connection", table: "SaTable", schema: str) -> "SaTable":
    """``table`` addressed in ``schema`` on a schema-capable backend (PostgreSQL), or the
    unqualified table on one without named schemas (SQLite/DuckDB control planes), where a
    ``<schema>.<table>`` reference does not resolve (REQ-1526). The env's tables live in the one
    default schema there, so the unqualified table is the environment."""
    if not conn.capabilities.schemas:
        return table
    return _scoped(table, schema)


async def _rows(conn: "Connection", table: "SaTable", schema: str) -> list[dict[str, Any]]:
    """Every row of ``table`` in ``schema``, as plain dicts with plain string keys.

    ``str(key)`` is not decoration: a result mapping is keyed by SQLAlchemy''s ``quoted_name``, a str
    SUBCLASS, and the YAML dumper refuses a type it was not taught -- so a key that reads as a
    string in every comparison here would fail at serialization time instead.
    """
    result = await conn.execute_core(select(_table_in(conn, table, schema)))
    keys = [str(k) for k in result.keys()]
    return [dict(zip(keys, r, strict=True)) for r in result.fetchall()]


def _by(rows: list[dict[str, Any]], key: str) -> dict[Any, list[dict[str, Any]]]:
    """``rows`` grouped by their ``key`` value, each group in the rows' order: what one entity's
    children are, looked up once per entity -- a filter of every row per entity was quadratic in
    the model."""
    groups: dict[Any, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(row[key], []).append(row)
    return groups


async def model_stamp(conn: "Connection", schema: str) -> int:
    """The environment's model stamp (REQ-1914) as stored in ``schema``."""
    from provisa.core.config_stamp import MODEL

    stamp_t = _table_in(conn, org.config_stamp, schema)
    row = (
        await conn.execute_core(select(stamp_t.c.stamp).where(stamp_t.c.kind == MODEL))
    ).fetchone()
    if row is None:
        raise RuntimeError(f"{schema} holds no model stamp: its config_stamp row was never seeded")
    return int(row[0])


def _business_name(table_row: dict[str, Any]) -> str:
    """REQ-1385's business identity: the alias when the table has one, else its physical name."""
    return table_row["alias"] or table_row["table_name"]


def _table_paths(tables: list[dict[str, Any]]) -> dict[int, str]:
    """Every registered table's path, by the surrogate id the other rows reference it with."""
    paths: dict[int, str] = {}
    for row in tables:
        path = table_path(row["domain_id"], _business_name(row))
        if path in paths.values():
            raise FileLayoutError(
                f"two registered tables address {path!r}; a business name is unique within a domain "
                f"by the naming authority's write-time conflict check, so this schema was written "
                f"around it"
            )
        paths[row["id"]] = path
    return paths


def _fragment(
    assignment: dict[str, Any], rel_names: dict[str, str], rules: dict[int, dict[str, Any]]
) -> str | None:
    """What a tag assignment is ON, as the REQ-1385 fragment rather than the stored object_key.

    ``object_key`` embeds ``table_id`` -- a serial that means nothing in another environment -- so
    it is recomputed on load rather than written down. ``None`` for a tag on the entity the file is
    ABOUT: the file already says which object that is, and ``on: ''`` would only invite a reader to
    wonder what the empty string addressed.
    """
    kind = assignment["object_type"]
    if kind in ("column", "command_column"):  # REQ-1159: a command's output column is its field
        return f"#field:{assignment['column_name']}"
    if kind == "relationship":
        return f"#rel:{rel_names[assignment['relationship_id']]}"
    if kind == "rls_rule":  # REQ-2208: a role holds a right in one rule on a target (REQ-2188)
        rule = rules[assignment["rls_rule_id"]]
        return f"#rule:{rule['role_id']}:{rule['rights']}"
    return None


#: The routing columns :func:`_assignments_for` adds so a caller can group assignments by owner.
#: Named in every nesting Child so they are dropped again on the way into the file: which object an
#: assignment hangs off is what the nesting and the fragment say, and the serials that said it
#: before are not portable.
#: ``at`` joins them: the fragment alone repeats across the tags on one object, and a sort key that
#: repeats leaves the order of those tags to whatever the database returned. (base_tag_id,
#: object_key) is unique, so fragment-plus-tag is unique too.
OWNER_KEYS = (
    "owner_table_id",
    "owner_source_id",
    "owner_command_name",
    "owner_product_id",
    "owner_term_id",
    "owner_role_id",
    "owner_metric_name",
    "owner_agent_name",
    "owner_domain_id",
    "owner_rule_tag_id",
    "at",
)


def _assignments_for(
    assignments: list[dict[str, Any]],
    rel_names: dict[str, str],
    rel_owner: dict[str, int],
    rules: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Tag assignments rewritten to name their object by fragment, ready to nest."""
    out = []
    for row in assignments:
        carried = {
            k: v
            for k, v in row.items()
            if k in ("tag_id", "base_tag_id", "reason", "expires_on") and v is not None
        }
        fragment = _fragment(row, rel_names, rules)
        if fragment is not None:
            carried["on"] = fragment
        carried["at"] = f"{fragment or ''}|{row['tag_id']}"
        # A RELATIONSHIP tag is owned by the table the edge starts at, which is the file the edge
        # itself is written in. Left on its own table_id -- NULL for a relationship assignment --
        # it would belong to no file and vanish from the projection.
        carried["owner_table_id"] = (
            row["table_id"] if row["relationship_id"] is None else rel_owner[row["relationship_id"]]
        )
        carried["owner_source_id"] = row["source_id"]
        # A COMMAND tag hangs off neither a table nor a source, so neither nesting would claim it
        # and it would vanish the way a relationship tag once did. Its file is commands/<name>.
        carried["owner_command_name"] = row["command_name"]
        # A PRODUCT tag likewise: its file is data-products/<id>, and without an owner of its own
        # it would belong to no file and be deleted by the first load that reached the target.
        carried["owner_product_id"] = row["product_id"]
        # REQ-2145: a TERM tag's file is the term's (glossary-terms/<name>).
        carried["owner_term_id"] = row["term_id"]
        # REQ-2208: a ROLE tag's file is the role's, a METRIC tag's the metric's.
        carried["owner_role_id"] = row["role_id"]
        carried["owner_metric_name"] = row["metric_name"]
        carried["owner_agent_name"] = row["agent_name"]  # REQ-2465: an AGENT tag's, the agent's
        # REQ-1375 (amended 2026-12-08): a DOMAIN tag's file is the domain's (domain.yaml).
        carried["owner_domain_id"] = row["domain_id"] if row["object_type"] == "domain" else None
        carried["owner_rule_tag_id"] = None
        if row["rls_rule_id"] is not None:
            # A ROW RULE tag is written where its rule is, beside it: the file of the rule's
            # table, domain, command or tag, on the fragment naming the rule there.
            rule = rules[row["rls_rule_id"]]
            carried["owner_table_id"] = rule["table_id"]
            carried["owner_command_name"] = rule["action_name"]
            carried["owner_rule_tag_id"] = rule["tag_id"]
            if rule["table_id"] is None and rule["action_name"] is None and rule["tag_id"] is None:
                carried["owner_domain_id"] = rule["domain_id"]
        out.append(carried)
    return out


async def project(conn: "Connection", schema: str) -> dict[str, dict[str, Any]]:
    """The whole tree for the environment stored in ``schema``, addressed by path.

    Read in one pass rather than per entity: a projection is a snapshot of the model, and reading
    each table once inside one transaction is what makes it one.
    """
    tables = await _rows(conn, org.registered_tables, schema)
    paths = _table_paths(tables)
    columns = await _rows(conn, org.table_columns, schema)
    relationships = await _rows(conn, org.relationships, schema)
    # REQ-2188: a role holds up to three rules on a target, and children sort by role alone: in
    # the order of their rights, not of the ids they arrived with, which differ across environments.
    rls = sorted(await _rows(conn, org.rls_rules, schema), key=lambda r: r["rights"])
    # REQ-2074: ordered by role then operation, so two environments holding the same grants
    # write them in the same order (the child sort is by role alone, and stable).
    write_grants = sorted(
        await _rows(conn, org.table_write_grants, schema),
        key=lambda g: (g["role_id"], g["operation"]),
    )
    term_refs = await _rows(conn, org.glossary_term_refs, schema)
    # REQ-2385: the column values terms are bound to, written in the table's file beside its refs.
    value_refs = await _rows(conn, org.glossary_term_value_refs, schema)
    meta_links = await _rows(conn, org.table_meta_links, schema)
    assignments = await _rows(conn, org.tag_assignments, schema)
    terms = await _rows(conn, org.glossary_terms, schema)
    # REQ-2281: a column's confirmed role in its term's entity, written in its table's file beside
    # the term it grounds, as its glossary ref is.
    entity_groundings = await _rows(conn, org.entity_groundings, schema)
    # REQ-2281: a column's formatting rules, carried on the column entry.
    entity_col_rules = await _rows(conn, org.entity_column_rules, schema)

    rel_names = {r["id"]: (r["alias"] or r["id"]) for r in relationships}
    rel_owner = {r["id"]: r["source_table_id"] for r in relationships}
    tagged = _assignments_for(assignments, rel_names, rel_owner, {r["id"]: r for r in rls})
    term_paths = {t["id"]: kind_path(KIND_DIRS["glossary_terms"], t["name"]) for t in terms}
    # REQ-2281: lookups for the carried entity tables.
    col_rules_by_key = {(r["table_name"], r["column_name"]): r["rules"] for r in entity_col_rules}

    tree: dict[str, dict[str, Any]] = {}
    rls_by_domain = _by([r for r in rls if r["table_id"] is None], "domain_id")
    tagged_by_domain = _by(tagged, "owner_domain_id")

    for row in await _rows(conn, org.domains, schema):
        tree[domain_path(row["id"])] = entity(
            "domains",
            row,
            row_policies=Child(
                "role_id",
                "domain_id",
                rls_by_domain.get(row["id"], []),
                table="rls_rules",
            ),
            tags=Child(  # the domain's own tags, and (REQ-2208) its row rules'
                "at",
                OWNER_KEYS,
                tagged_by_domain.get(row["id"], []),
                table="tag_assignments",
            ),
        )

    columns_by_table = _by(columns, "table_id")
    rels_by_table = _by(relationships, "source_table_id")
    links_by_table = _by(meta_links, "source_table_id")
    refs_by_table = _by(term_refs, "table_id")
    values_by_table = _by(value_refs, "table_id")
    groundings_by_table = _by(entity_groundings, "table_id")
    rls_by_table = _by(rls, "table_id")
    grants_by_table = _by(write_grants, "table_id")
    tagged_by_table = _by(tagged, "owner_table_id")
    for row in tables:
        table_id = row["id"]
        table_name_val = row["table_name"]
        own_rels = rels_by_table.get(table_id, [])
        for rel in own_rels:
            # A relationship whose target is a FUNCTION has no target table, and gets no "target"
            # key rather than a null one -- the tree writes absence as absence (REQ-1526).
            if rel["target_table_id"] is not None:
                rel["target"] = paths[rel["target_table_id"]]
            # The table a many-to-many edge goes THROUGH, as a path for the same reason the
            # target is one: the serial that named it means nothing in another environment.
            if rel["via_table_id"] is not None:
                rel["via"] = paths[rel["via_table_id"]]
        own_links = [
            {"target": paths[m["target_table_id"]]} for m in links_by_table.get(table_id, [])
        ]
        own_refs = [
            {"column_name": r["column_name"], "term": term_paths[r["term_id"]]}
            for r in refs_by_table.get(table_id, [])
        ]
        # Sorted by value here: the child sort is by column alone, and stable.
        own_values = [
            {"column_name": r["column_name"], "value": r["value"], "term": term_paths[r["term_id"]]}
            for r in sorted(values_by_table.get(table_id, []), key=lambda r: r["value"])
        ]
        own_groundings = [
            {**{k: v for k, v in g.items() if k != "term_id"}, "term": term_paths[g["term_id"]]}
            for g in groundings_by_table.get(table_id, [])
        ]
        # REQ-2281: entity column rules for this table's columns, carried inline on each column
        # entry. Only columns that have rules are modified; a column with no rules is unchanged.
        own_cols = []
        for col in columns_by_table.get(table_id, []):
            rules = col_rules_by_key.get((table_name_val, col["column_name"]))
            if rules:
                col = {**col, "entity_rules": rules}
            own_cols.append(col)
        # REQ-2141: a proposal is marked, so a deploy keeps it a proposal (derived, not declared)
        # REQ-2130: the table's class_term_id, written as the term's path -- the serial means
        # nothing in another environment.
        class_term_id = row.pop("class_term_id")
        derived = row.pop("class_term_derived")
        own_class = (
            []
            if class_term_id is None
            else [{"term": term_paths[class_term_id], **({"derived": True} if derived else {})}]
        )
        tree[paths[table_id]] = entity(
            "registered_tables",
            row,
            columns=Child(
                "column_name",
                "table_id",
                own_cols,
                table="table_columns",
            ),
            # SORTED AND ADDRESSED BY ``id``, not by alias: alias is nullable, and a null sort key
            # is no address at all. The id is a name the caller chose (upsertRelationship takes it),
            # so unlike every other child key it is model rather than storage, and ``keep`` re-admits
            # it. Both endpoints are dropped -- the source is the file it is written in, the target
            # is written above as a path.
            relationships=Child(
                "id",
                ("source_table_id", "target_table_id", "via_table_id"),
                own_rels,
                table="relationships",
                keep=("id",),
            ),
            row_policies=Child(
                "role_id",
                "table_id",
                rls_by_table.get(table_id, []),
                table="rls_rules",
            ),
            write_grants=Child(
                "role_id",
                "table_id",
                grants_by_table.get(table_id, []),
                table="table_write_grants",
            ),
            glossary=Child("column_name", "table_id", own_refs, table="glossary_term_refs"),
            glossary_values=Child(  # REQ-2385
                "column_name", "table_id", own_values, table="glossary_term_value_refs"
            ),
            groundings=Child(  # REQ-2281
                "column_name", "table_id", own_groundings, table="entity_groundings"
            ),
            # REQ-2130: at most one -- a list only because every child is.
            class_term=Child("term", "table_id", own_class),
            meta_links=Child("target", "source_table_id", own_links, table="table_meta_links"),
            tags=Child(
                "at",
                OWNER_KEYS,
                tagged_by_table.get(table_id, []),
                table="tag_assignments",
            ),
        )

    # REQ-2281 rule 2: a proposed term edge is derived from the table relationships' kinds and is
    # proposed again wherever they are, so only a confirmed edge is part of the model projected.
    edges = [
        e for e in await _rows(conn, org.glossary_term_edges, schema) if e["status"] == "confirmed"
    ]
    experts = await _rows(conn, org.glossary_term_experts, schema)
    carried_out_by = await _rows(conn, org.glossary_term_commands, schema)  # REQ-2178
    # REQ-1591: a rooted term's domains are derived from its refs and so travel with the tables,
    # but an abstract term's are DECLARED and exist nowhere else -- projecting them is what keeps
    # a copied environment's terms scoped to the domains their author named.
    term_domains = await _rows(conn, org.glossary_term_domains, schema)
    # REQ-2281 (amended 2026-12-03, AN ENTITY IS A PROPERTY OF ITS TERM): a term's entity block is
    # written in the term's file, naming its canonical sources' tables by their paths, with its
    # aliases nested in it. At most one -- a list only because every child is.
    aliases_by_entity = _by(await _rows(conn, org.entity_aliases, schema), "entity")
    entity_of_term: dict[int, list[dict[str, Any]]] = {}
    for row in await _rows(conn, org.entities, schema):
        block = dict(row)
        block["canonical"] = [
            {"table": paths[int(c["table_id"])], "column_name": c["column_name"]}
            for c in row["canonical"] or []
        ]
        # REQ-2281 (amended 2026-12-08): an alias list names its table by its path, as a canonical
        # source does, never by its serial.
        block["alias_lists"] = [
            {"table": paths[int(a["table_id"])], **{k: v for k, v in a.items() if k != "table_id"}}
            for a in row["alias_lists"]
        ]
        block["aliases"] = [
            {k: v for k, v in entity("entity_aliases", a).items() if k != "entity"}
            for a in sorted(aliases_by_entity.get(row["name"], []), key=lambda a: a["alias"])
        ]
        if not block["aliases"]:
            del block["aliases"]
        entity_of_term[row["term_id"]] = [block]
    for row in terms:
        tree[term_paths[row["id"]]] = entity(
            "glossary_terms",
            row,
            edges=Child(
                "to",
                "from_term_id",
                [
                    {
                        "rel_type": e["rel_type"],
                        "to": term_paths[e["to_term_id"]],
                    }
                    for e in edges
                    if e["from_term_id"] == row["id"]
                ],
                table="glossary_term_edges",
            ),
            experts=Child(
                "user_id",
                "term_id",
                [e for e in experts if e["term_id"] == row["id"]],
                table="glossary_term_experts",
            ),
            commands=Child(  # REQ-2178: by name, as a data product's member commands are
                "command_name",
                "term_id",
                [c for c in carried_out_by if c["term_id"] == row["id"]],
                table="glossary_term_commands",
            ),
            domains=Child(
                "domain_id",
                "term_id",
                [d for d in term_domains if d["term_id"] == row["id"]],
                table="glossary_term_domains",
            ),
            tags=Child(  # REQ-2145
                "at",
                OWNER_KEYS,
                [t for t in tagged if t["owner_term_id"] == row["id"]],
                table="tag_assignments",
            ),
            entity=Child("name", "term_id", entity_of_term.get(row["id"], []), table="entities"),
        )

    tag_values = await _rows(conn, org.tag_param_values, schema)
    for row in await _rows(conn, org.tags, schema):
        tree[kind_path(KIND_DIRS["tags"], row["id"])] = entity(
            "tags",
            row,
            # REQ-1384: a row filter on the tag is written in the tag's file, the way a
            # domain's and a table's are written in theirs.
            row_policies=Child(
                "role_id",
                "tag_id",
                [r for r in rls if r["tag_id"] == row["id"]],
                table="rls_rules",
            ),
            values=Child(
                "value",
                "tag_id",
                [v for v in tag_values if v["tag_id"] == row["id"]],
                table="tag_param_values",
            ),
            tags=Child(  # REQ-2208: tags on the tag's row rules
                "at",
                OWNER_KEYS,
                [t for t in tagged if t["owner_rule_tag_id"] == row["id"]],
                table="tag_assignments",
            ),
        )

    topics = await _rows(conn, org.kafka_topics, schema)
    endpoints = await _rows(conn, org.api_endpoints, schema)
    source_tags = [t for t in tagged if t["owner_source_id"] is not None]
    for row in await _rows(conn, org.sources, schema):
        tree[kind_path(KIND_DIRS["sources"], row["id"])] = entity(
            "sources",
            row,
            tags=Child(
                "at",
                OWNER_KEYS,
                [t for t in source_tags if t["owner_source_id"] == row["id"]],
                table="tag_assignments",
            ),
        )
    # REQ-1634: a product's members, written in its file -- a table as its path, since a table's
    # serial means nothing in another environment, and a command by its name.
    product_tables = await _rows(conn, org.data_product_tables, schema)
    product_commands = await _rows(conn, org.data_product_commands, schema)
    for row in await _rows(conn, org.data_products, schema):
        tree[kind_path(KIND_DIRS["data_products"], row["id"])] = entity(
            "data_products",
            row,
            tables=Child(
                "table",
                "product_id",
                [
                    {"table": paths[m["table_id"]]}
                    for m in product_tables
                    if m["product_id"] == row["id"]
                ],
                table="data_product_tables",
            ),
            commands=Child(
                "command_name",
                "product_id",
                [m for m in product_commands if m["product_id"] == row["id"]],
                table="data_product_commands",
            ),
            tags=Child(
                "at",
                OWNER_KEYS,
                [t for t in tagged if t["owner_product_id"] == row["id"]],
                table="tag_assignments",
            ),
        )
    for row in await _rows(conn, org.kafka_sources, schema):
        tree[kind_path(KIND_DIRS["kafka_sources"], row["id"])] = entity(
            "kafka_sources",
            row,
            topics=Child(
                "topic",
                "source_id",
                [t for t in topics if t["source_id"] == row["id"]],
                table="kafka_topics",
            ),
        )
    for row in await _rows(conn, org.api_sources, schema):
        tree[kind_path(KIND_DIRS["api_sources"], row["id"])] = entity(
            "api_sources",
            row,
            endpoints=Child(
                "table_name",
                "source_id",
                [e for e in endpoints if e["source_id"] == row["id"]],
                table="api_endpoints",
            ),
        )

    for table, key, owner in (  # REQ-2208: a metric's, a role's and an agent's tags in its file
        (org.metrics, "name", "owner_metric_name"),
        (org.agents, "name", "owner_agent_name"),  # REQ-2465
        (org.roles, "id", "owner_role_id"),
    ):
        for row in await _rows(conn, table, schema):
            if table is org.metrics:
                # REQ-2243: the term the metric names, written as the term's path -- the serial
                # means nothing in another environment (as a table's class term).
                named_term = row.pop("term_id")
                if named_term is not None:
                    row["term"] = term_paths[named_term]
            tree[kind_path(KIND_DIRS[table.name], row[key])] = entity(
                table.name,
                row,
                tags=Child(
                    "at",
                    OWNER_KEYS,
                    [t for t in tagged if t[owner] == row[key]],
                    table="tag_assignments",
                ),
            )
    for table, key in (
        (org.materialized_views, "id"),
        (org.property_graphs, "name"),  # REQ-2515: one file per declared graph
        (org.stores, "id"),  # REQ-1922: one file per store (its URL stays behind, a binding)
        (org.org_regions, "id"),  # REQ-1921: one file per region the org selects
        (org.scheduled_triggers, "id"),  # REQ-1003: one file per trigger
    ):
        for row in await _rows(conn, table, schema):
            if table is org.scheduled_triggers and row["kind"] == AGENT_TRIGGER:
                continue  # REQ-2471: its person's own, never carried to another environment
            tree[kind_path(KIND_DIRS[table.name], row[key])] = entity(table.name, row)

    # REQ-2189: a saved ERD layout, its tables written as their paths -- a table's serial means
    # nothing in another environment.
    layout_domains = await _rows(conn, org.erd_layout_domains, schema)
    layout_tables = await _rows(conn, org.erd_layout_tables, schema)
    for row in await _rows(conn, org.erd_layouts, schema):
        placed = [
            {**{k: v for k, v in t.items() if k != "table_id"}, "table": paths[t["table_id"]]}
            for t in layout_tables
            if t["layout_name"] == row["name"]
        ]
        tree[kind_path(KIND_DIRS["erd_layouts"], row["name"])] = entity(
            "erd_layouts",
            row,
            domains=Child(
                "domain_id",
                "layout_name",
                [d for d in layout_domains if d["layout_name"] == row["name"]],
                table="erd_layout_domains",
            ),
            tables=Child("table", "layout_name", placed, table="erd_layout_tables"),
        )

    for row in await _rows(conn, org.calendars, schema):
        tree[kind_path(KIND_DIRS["calendars"], row["name"], row["version"])] = entity(
            "calendars", row
        )

    for row in await _rows(conn, org.connectors, schema):  # REQ-2221
        tree[kind_path(KIND_DIRS["connectors"], row["name"])] = entity("connectors", row)

    for table in (org.tracked_functions, org.tracked_webhooks):
        for row in await _rows(conn, table, schema):
            path = kind_path(COMMANDS_DIR, row["name"])
            if path in tree:
                raise FileLayoutError(
                    f"the command name {row['name']!r} is registered as both a function and a "
                    f"webhook; commands have ONE address space, so the two registries "
                    f"cannot both claim {path!r}"
                )
            tree[path] = entity(
                table.name,
                row,
                # A policy on a COMMAND hangs off neither a table nor a domain, so neither file
                # would claim it and every load would delete it. Its file is the command's.
                row_policies=Child(
                    "role_id",
                    ("action_name", "table_id", "domain_id"),
                    [r for r in rls if r["action_name"] == row["name"]],
                    table="rls_rules",
                ),
                tags=Child(
                    "at",
                    OWNER_KEYS,
                    [a for a in tagged if a["owner_command_name"] == row["name"]],
                    table="tag_assignments",
                ),
                # REQ-1159 (amended 2026-11-25): the term each output column means, as a table's
                # columns' terms are written in its file: by the term's path.
                glossary=Child(
                    "column_name",
                    "command_name",
                    [
                        {"column_name": r["column_name"], "term": term_paths[r["term_id"]]}
                        for r in term_refs
                        if r["command_name"] == row["name"]
                    ],
                    table="glossary_term_refs",
                ),
            )

    for row in await _rows(conn, org.column_rules, schema):  # REQ-2278
        tree[column_rule_path(row)] = entity("column_rules", row)

    rules = await _rows(conn, org.naming_rules, schema)
    if rules:
        tree[NAMING_PATH] = {
            "rules": [
                {"pattern": r["pattern"], "replacement": r["replacement"]}
                for r in sorted(rules, key=lambda r: r["id"])
            ]
        }
    return tree
