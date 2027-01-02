# Copyright (c) 2026 Kenneth Stott
# Canary: b994d8ff-89f4-4e9a-a4e3-3747a04445ac
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Meta-domain SQL view definitions (extracted from api/app.py).

These views expose the admin tables to the engine surface. They are dialect-neutral:
the control plane's list-valued columns are ``JSON`` everywhere (portable SQLAlchemy
type — never PG ``TEXT[]``), so no ``array_to_json``/``::text`` normalizers are needed,
and ``DROP VIEW`` takes no ``CASCADE``. Runs verbatim on PostgreSQL, SQLite, MySQL, …
"""

from __future__ import annotations

# REQ-1375/REQ-1443: system and derived tags are code-defined intrinsics with no rows in the tags
# table, so the meta view unions them in from the constants — the registry a query surface sees is
# complete. Built at import time; never hand-edit the literals.
import json as _json

# REQ-1132/REQ-1134: meta (catalog) CORE vs GOVERNANCE column split + the meta domain id. The single
# source of truth lives in provisa.security.rights so every query surface shares it; re-exported here
# for callers near the view definitions.
import sqlglot.expressions as exp

from provisa.api._ontology_quality_views import ONTOLOGY_QUALITY_VIEWS
from provisa.api._pg_catalog_views import (
    COLUMNS_OF_TABLES as _COLUMNS_OF_TABLES,
    CATALOG_BASE_VIEWS,
    CATALOG_COLUMN_VIEWS,
    CATALOG_KEY_VIEWS,
    CATALOG_VIEWS,
    LISTED_TABLE,
    SERVED_COLUMN_NAMES,
    registered_column_sql_name,
)
from provisa.compiler.sql_literals import sql_literal
from provisa.compiler.sql_types import TEXT_TYPES
from provisa.core.derived_tags import PARAMETERIZED, TAGGED_KINDS
from provisa.core.domain_policy import INTERNAL_DOMAIN_IDS
from provisa.core.models import DERIVED_SOURCE_ID, DERIVED_TAGS, SYSTEM_TAGS
from provisa.dq.contract import CHECKERS
from provisa.security.rights import GOVERNANCE_META_COLUMNS, META_DOMAIN_ID  # noqa: E402,F401
from provisa.transpiler.metadata_oids import FOREIGN_KEY_SLOT, KEY_SLOTS, UNIQUE_QUERY_NAME_SLOT
from provisa.transpiler.metadata_settings import asked_sql


def _system_tag_rows_sql() -> str:
    rows = []
    for tag in SYSTEM_TAGS + DERIVED_TAGS:
        desc = sql_literal(tag.description, "postgres")[1:-1]
        applies = _json.dumps(tag.applies_to).replace(" ", "")
        rows.append(
            f"SELECT '{tag.id}' AS id, '{desc}' AS description, "
            f"'{applies}' AS applies_to, TRUE AS is_system, "
            f"{'TRUE' if tag.derived else 'FALSE'} AS derived, "
            f"'{tag.reason_policy}' AS reason_policy, "
            f"'{tag.expires_policy}' AS expires_policy, "
            f"'{tag.param_policy}' AS param_policy, NULL AS tenant_id, "  # REQ-1467
            f"'{tag.id}' AS name"  # REQ-2268
        )
    return "\n        UNION ALL\n        ".join(rows)


# REQ-1443: the checker source types, as a SQL IN-list. Built from the constant so the view and
# provisa.core.derived_tags cannot disagree about what a data-quality source is.
_CHECKER_TYPES_SQL = ", ".join(f"'{name}'" for name in sorted(CHECKERS))

# REQ-1443 (amended 2026-12-23): the tag of a generated view by its recorded kind, and the kinds
# that carry one, from the same constant provisa.core.derived_tags reads.
_GENERATED_TAG_SQL = (
    "CASE rt.generated_kind "
    + " ".join(f"WHEN '{kind}' THEN '{tag}'" for kind, tag in sorted(TAGGED_KINDS.items()))
    + " END"
)
_TAGGED_KINDS_SQL = ", ".join(f"'{kind}'" for kind in sorted(TAGGED_KINDS))


def _sensitive_assignments_sql() -> str:
    """REQ-2091: the sensitive (table, column, tag) assignments, as the one statement
    provisa.security.sensitive.sensitive_assignments defines -- the same reading of sensitivity
    the environment's Test (fake) choice applies (provisa.core.env_data)."""
    from sqlalchemy.dialects import postgresql

    from provisa.core.schema_org import (
        glossary_term_refs,
        glossary_terms,
        registered_tables,
        tag_assignments,
        tags,
    )
    from provisa.security.sensitive import sensitive_assignments

    statement = sensitive_assignments(
        tag_assignments, registered_tables, tags, glossary_term_refs, glossary_terms
    )
    return str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )


def _citation_states_sql() -> str:
    """REQ-2208: every library citation with its state, by the one statement that reads a
    citation's state (provisa.reference_library.citations.citation_states)."""
    from sqlalchemy.dialects import postgresql

    from provisa.reference_library.citations import citation_states

    return str(
        citation_states().compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )


def _tag_definitions_sql() -> str:
    """REQ-2208 (THE TAGS REPORT): every tag, the code-defined ones from their constants and the
    registry's from the tags table, with what the report reads of its definition."""
    rows = []
    for tag in SYSTEM_TAGS + DERIVED_TAGS:
        desc = sql_literal(tag.description, "postgres")
        applies = sql_literal(_json.dumps(tag.applies_to), "postgres")
        allowed = sql_literal(_json.dumps(tag.allowed_domains), "postgres")
        rows.append(
            f"SELECT '{tag.id}' AS id, {desc} AS description, CAST({applies} AS JSONB) AS "
            f"applies_to, TRUE AS is_system, {'TRUE' if tag.requires_citation else 'FALSE'} "
            f"AS requires_citation, {'TRUE' if tag.required else 'FALSE'} AS required, "
            f"CAST({allowed} AS JSONB) AS allowed_domains"
        )
    rows.append(
        "SELECT id, description, CAST(applies_to AS JSONB), is_system, requires_citation, "
        "required, CAST(allowed_domains AS JSONB) FROM tags WHERE NOT retired"  # REQ-2248
    )
    return "\n            UNION ALL\n            ".join(rows)


def _term_domains_sql() -> str:
    """REQ-1591: each term's domains by the one rule, as the ontology schema's _domains view
    states it, read here as its query: the meta views are made before the ontology's."""
    from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS

    head, _, body = ONTOLOGY_TABLE_VIEWS["_domains"].partition(
        "CREATE OR REPLACE VIEW _domains_ontology AS"
    )
    if head.strip() or not body:
        raise ValueError("the ontology's _domains view is no longer one CREATE VIEW statement")
    return body


def _domains_of(rows: str) -> str:
    """``rows`` (object_key, domain) as one |a|b| string per object, its empty domains left out
    (an object with no domain is not restricted by one)."""
    return f"""
            SELECT object_key, '|' || STRING_AGG(DISTINCT domain_id, '|') || '|' AS domains
            FROM ({rows}) x
            WHERE COALESCE(domain_id, '') <> ''
            GROUP BY object_key"""


#: REQ-2208: each library document's domains as one |a|b| string, read as a glossary term's are
#: (compiler.stage2._readable_term_predicate): the rows about a document are read where it is.
_DOCUMENT_DOMAINS_SQL = """
            SELECT document_id,
                   '|' || STRING_AGG(DISTINCT domain_id, '|') || '|' AS domains
            FROM reference_document_domains GROUP BY document_id"""


def _output_columns(ddl: str) -> list[str]:
    """The output columns of a CREATE VIEW statement, in select order."""
    import sqlglot

    select = sqlglot.parse_one(ddl, read="postgres").expression
    return [e.output_name for e in select.expressions]


# Provisa's own domains, and the empty id single-domain mode keeps tables under.
_OWN_DOMAINS_SQL = ", ".join(sql_literal(d, "postgres") for d in ("", *INTERNAL_DOMAIN_IDS))


def _tagged_objects_sql() -> str:
    """The queries naming every object a tag may be on: ``objects``, each with its domain and what
    states who may read a row about it, and ``all_domains``, the domains of which a reader must
    reach every one."""
    all_domains = _domains_of(
        """
                SELECT 'table:' || CAST(id AS TEXT) AS object_key, domain_id
                FROM registered_tables
                UNION ALL
                SELECT 'domain:' || id, id FROM domains
                UNION ALL
                SELECT 'relationship:' || r.id, rt.domain_id
                FROM relationships r
                JOIN registered_tables rt ON rt.id IN (r.source_table_id, r.target_table_id)
                UNION ALL
                SELECT 'command:' || name, domain_id FROM tracked_functions
                UNION ALL
                SELECT 'command:' || name, domain_id FROM tracked_webhooks
                UNION ALL
                SELECT 'product:' || id, domain_id FROM data_products
                UNION ALL
                SELECT 'rls_rule:' || CAST(rr.id AS TEXT), rt.domain_id
                FROM rls_rules rr JOIN registered_tables rt ON rt.id = rr.table_id
                UNION ALL
                SELECT 'rls_rule:' || CAST(id AS TEXT), domain_id
                FROM rls_rules WHERE table_id IS NULL AND domain_id IS NOT NULL
                UNION ALL
                SELECT 'rls_rule:' || CAST(rr.id AS TEXT), c.domain_id
                FROM rls_rules rr
                JOIN (SELECT name, domain_id FROM tracked_functions
                      UNION ALL SELECT name, domain_id FROM tracked_webhooks) c
                  ON c.name = rr.action_name
                WHERE rr.table_id IS NULL AND rr.domain_id IS NULL
                UNION ALL
                SELECT 'rls_rule:' || CAST(rr.id AS TEXT), rt.domain_id
                FROM rls_rules rr
                JOIN tag_assignments ta
                  ON ta.object_type = 'table' AND ta.base_tag_id = rr.tag_id
                JOIN registered_tables rt ON rt.id = ta.table_id
                WHERE rr.table_id IS NULL AND rr.domain_id IS NULL AND rr.action_name IS NULL"""
    )
    return f"""all_domains AS ({all_domains}
        ),
        term_domains AS ({_term_domains_sql()}
        ),
        document_domains AS ({_DOCUMENT_DOMAINS_SQL}
        ),
        objects AS (
            SELECT 'source' AS object_kind, s.withdrawn AS withdrawn, 'source:' || s.id AS object_key, s.id AS object_id,
                   CAST(NULL AS INTEGER) AS table_id, CAST(NULL AS TEXT) AS domain_id,
                   CAST(NULL AS TEXT) AS owner,
                   COALESCE((SELECT '|' || STRING_AGG(x, '|') || '|'
                             FROM jsonb_array_elements_text(CAST(s.allowed_domains AS JSONB)) x),
                            '|') AS read_any_domains,
                   CAST(NULL AS TEXT) AS read_term_domains, CAST(NULL AS TEXT) AS read_roles
            FROM sources s
            WHERE NOT s.retired
            UNION ALL
            SELECT 'domain', FALSE, 'domain:' || dm.id, dm.id, CAST(NULL AS INTEGER), dm.id,
                   CAST(NULL AS TEXT), '|', CAST(NULL AS TEXT), CAST(NULL AS TEXT)
            FROM domains dm
            WHERE NOT dm.retired
            UNION ALL
            SELECT 'table', rt.withdrawn, 'table:' || CAST(rt.id AS TEXT), CAST(rt.id AS TEXT), rt.id, rt.domain_id,
                   CAST(NULL AS TEXT), '|', CAST(NULL AS TEXT), CAST(NULL AS TEXT)
            FROM registered_tables rt
            WHERE NOT rt.retired
            UNION ALL
            SELECT 'column', rt.withdrawn, 'column:' || CAST(tc.table_id AS TEXT) || ':' || tc.column_name,
                   CAST(tc.table_id AS TEXT) || ':' || tc.column_name, tc.table_id,
                   rt.domain_id, CAST(NULL AS TEXT), '|', CAST(NULL AS TEXT), CAST(NULL AS TEXT)
            FROM table_columns tc JOIN registered_tables rt ON rt.id = tc.table_id
            WHERE NOT rt.retired AND NOT tc.retired
            UNION ALL
            SELECT 'relationship', FALSE, 'relationship:' || r.id, r.id, CAST(NULL AS INTEGER), rt.domain_id,
                   (SELECT STRING_AGG(oo.principal, ', ' ORDER BY oo.principal) FROM object_owners oo WHERE oo.object_kind = 'relationship' AND oo.holds AND oo.object_id = r.id),
                   '|', CAST(NULL AS TEXT), CAST(NULL AS TEXT)
            FROM relationships r JOIN registered_tables rt ON rt.id = r.source_table_id
            WHERE NOT r.retired AND NOT rt.retired
            UNION ALL
            SELECT 'command', FALSE, 'command:' || f.name, f.name, CAST(NULL AS INTEGER), f.domain_id,
                   CAST(NULL AS TEXT), '|', CAST(NULL AS TEXT), CAST(NULL AS TEXT)
            FROM tracked_functions f
            UNION ALL
            SELECT 'command', FALSE, 'command:' || w.name, w.name, CAST(NULL AS INTEGER), w.domain_id,
                   CAST(NULL AS TEXT), '|', CAST(NULL AS TEXT), CAST(NULL AS TEXT)
            FROM tracked_webhooks w
            UNION ALL
            SELECT 'product', FALSE, 'product:' || dp.id, dp.id, CAST(NULL AS INTEGER), dp.domain_id,
                   (SELECT STRING_AGG(oo.principal, ', ' ORDER BY oo.principal) FROM object_owners oo WHERE oo.object_kind = 'data_product' AND oo.holds AND oo.object_id = dp.id),
                   '|', CAST(NULL AS TEXT), CAST(NULL AS TEXT)
            FROM data_products dp
            UNION ALL
            SELECT 'term', FALSE, 'term:' || CAST(gt.id AS TEXT), CAST(gt.id AS TEXT), CAST(NULL AS INTEGER),
                   CAST(NULL AS TEXT), CAST(NULL AS TEXT), '|',
                   (SELECT MAX(x.term_domains) FROM term_domains x WHERE x.term_id = gt.id),
                   CAST(NULL AS TEXT)
            FROM glossary_terms gt
            UNION ALL
            SELECT 'rls_rule', FALSE, 'rls_rule:' || CAST(rr.id AS TEXT), CAST(rr.id AS TEXT),
                   CAST(NULL AS INTEGER), COALESCE(rr.domain_id, rrt.domain_id),
                   CAST(NULL AS TEXT), '|', CAST(NULL AS TEXT), CAST(NULL AS TEXT)
            FROM rls_rules rr LEFT JOIN registered_tables rrt ON rrt.id = rr.table_id
            UNION ALL
            SELECT 'role', FALSE, 'role:' || ro.id, ro.id, CAST(NULL AS INTEGER), CAST(NULL AS TEXT),
                   CAST(NULL AS TEXT), '|', CAST(NULL AS TEXT), CAST(NULL AS TEXT)
            FROM roles ro
            UNION ALL
            SELECT 'metric', FALSE, 'metric:' || m.name, m.name, CAST(NULL AS INTEGER), CAST(NULL AS TEXT),
                   CAST(NULL AS TEXT), '|', CAST(NULL AS TEXT),
                   (SELECT '|' || STRING_AGG(x, '|') || '|'
                    FROM jsonb_array_elements_text(CAST(m.visible_to AS JSONB)) x)
            FROM metrics m
            WHERE NOT m.retired
            UNION ALL
            SELECT 'agent', FALSE, 'agent:' || a.name, a.name, CAST(NULL AS INTEGER), a.domain_id,
                   CAST(NULL AS TEXT), '|', CAST(NULL AS TEXT),
                   (SELECT '|' || STRING_AGG(x, '|') || '|'
                    FROM jsonb_array_elements_text(CAST(a.roles AS JSONB)) x)
            FROM agents a
            UNION ALL
            SELECT 'document', FALSE, 'document:' || CAST(d.id AS TEXT), CAST(d.id AS TEXT), CAST(NULL AS INTEGER),
                   CAST(NULL AS TEXT), CAST(NULL AS TEXT), '|', dd.domains, CAST(NULL AS TEXT)
            FROM reference_documents d
            LEFT JOIN document_domains dd ON dd.document_id = d.id
            UNION ALL
            SELECT DISTINCT 'section', FALSE, dt.object_key,
                   SUBSTR(dt.object_key, LENGTH('section:') + 1), CAST(NULL AS INTEGER),
                   CAST(NULL AS TEXT), CAST(NULL AS TEXT), '|', dd.domains, CAST(NULL AS TEXT)
            FROM reference_document_tags dt
            LEFT JOIN document_domains dd ON dd.document_id = dt.document_id
            WHERE dt.object_type = 'section'
        )"""


#: Each object's ``read_all_domains`` (:func:`_tag_instances_sql`); a column's are its table's.
_ALL_DOMAINS_JOIN = """LEFT JOIN all_domains ad
              ON ad.object_key = CASE WHEN {kind} = 'column'
                                      THEN 'table:' || CAST(o.table_id AS TEXT)
                                      ELSE {key} END"""


def _tag_objects_sql() -> str:
    """REQ-2208: one row per object a tag may be on: its identity, its domain, and the columns a
    row about it is read by (:func:`_tag_instances_sql`). Internal, read by the views of tag
    assignments. Registered in no catalog."""
    all_domains_of = _ALL_DOMAINS_JOIN.format(kind="o.object_kind", key="o.object_key")
    return f"""
        CREATE OR REPLACE VIEW tag_objects AS
        WITH {_tagged_objects_sql()}
        SELECT o.object_key, o.object_id, o.domain_id,
               COALESCE(ad.domains, '|') AS read_all_domains, o.read_any_domains,
               o.read_term_domains, o.read_roles
        FROM objects o
        {all_domains_of}
    """


#: REQ-2208: what a view of tag assignments reads of each one's object, and the row is read by
#: (rights.TAG_ROW_VIEWS): NULL when the object is not there. Last in each view, so an existing
#: one is replaced in place.
_TAGGED_OBJECT_COLUMNS = """o.object_id, o.domain_id AS object_domain_id,
               o.read_all_domains, o.read_any_domains, o.read_term_domains, o.read_roles"""


def _tag_instances_sql() -> str:
    """REQ-2208 (THE TAGS REPORT): one row per tag on an object -- assigned, inherited from a
    glossary term, or derived from the object's registered state -- and one per required tag an
    object of a kind it applies to does not carry. Each row's citation measures
    and status are computed here, when it is read: nothing of them is stored.

    Its read columns state who may read the row as the tag admin's read of an assignment does
    (provisa.api.admin.schema_query._readable_assignments), for the compiler to apply
    (provisa.compiler.stage2, TAG_ROW_VIEWS): ``read_all_domains``, every domain of which the
    reader must reach (NULL: the object is not there); ``read_any_domains``, one of which it must
    reach when any is named (a source's allowed domains); ``read_term_domains``, read as a glossary
    term is (a term's, or a library document's, domains); ``read_roles``, the roles a metric
    or an agent (REQ-2465) is granted to."""
    return f"""
        CREATE OR REPLACE VIEW tag_instances AS
        WITH defs AS (
            {_tag_definitions_sql()}
        ),
        cited AS ({_citation_states_sql()}),
        {_tagged_objects_sql()},
        instances AS (
            SELECT 'assigned' AS via, ta.object_type AS object_kind, ta.object_key,
                   ta.tag_id, ta.base_tag_id, ta.reason, ta.expires_on, ta.purpose,
                   ta.review_on, CAST(ta.evidence AS TEXT) AS evidence, ta.decided_by,
                   ta.decided_at, ta.object_key AS assignment_key,
                   CAST(NULL AS TEXT) AS term_key
            FROM tag_assignments ta
            UNION ALL
            SELECT 'assigned', dt.object_type, dt.object_key, dt.tag_id, dt.base_tag_id,
                   dt.reason, dt.expires_on, dt.purpose, dt.review_on,
                   CAST(dt.evidence AS TEXT), dt.decided_by, dt.decided_at, dt.object_key,
                   CAST(NULL AS TEXT)
            FROM reference_document_tags dt
            UNION ALL
            SELECT 'inherited', 'column', 'column:' || CAST(e.table_id AS TEXT) || ':'
                   || e.column_name, ta.tag_id, ta.base_tag_id, ta.reason, ta.expires_on,
                   ta.purpose, ta.review_on, CAST(ta.evidence AS TEXT), ta.decided_by,
                   ta.decided_at, ta.object_key, ta.object_key
            FROM effective_column_tags e
            JOIN tag_assignments ta
              ON ta.object_type = 'term' AND ta.term_id = e.term_id
             AND ta.base_tag_id = e.base_tag_id
            WHERE e.via = 'term'
            UNION ALL
            SELECT 'derived', dg.object_type, dg.object_key, dg.tag_id, dg.tag_id,
                   CAST(NULL AS TEXT), CAST(NULL AS TEXT), CAST(NULL AS TEXT),
                   CAST(NULL AS TEXT), CAST(NULL AS TEXT), CAST(NULL AS TEXT),
                   CAST(NULL AS TIMESTAMPTZ), CAST(NULL AS TEXT), CAST(NULL AS TEXT)
            FROM derived_tags dg
        ),
        missing AS (
            SELECT 'missing' AS via, o.object_kind, o.object_key, d.id AS tag_id,
                   d.id AS base_tag_id, CAST(NULL AS TEXT) AS reason,
                   CAST(NULL AS TEXT) AS expires_on, CAST(NULL AS TEXT) AS purpose,
                   CAST(NULL AS TEXT) AS review_on, CAST(NULL AS TEXT) AS evidence,
                   CAST(NULL AS TEXT) AS decided_by, CAST(NULL AS TIMESTAMPTZ) AS decided_at,
                   CAST(NULL AS TEXT) AS assignment_key, CAST(NULL AS TEXT) AS term_key
            FROM defs d
            JOIN objects o ON d.applies_to @> jsonb_build_array(o.object_kind)
            WHERE d.required AND NOT o.withdrawn
              -- Provisa's own domains are not the organization's to tag
              AND NOT (o.object_kind = 'domain' AND o.object_id IN ({_OWN_DOMAINS_SQL}))
              -- A TAG IS OFFERED BY DOMAIN: required only on objects of the tag's allowed
              -- domains (none: every domain), as assignTag places an object
              -- (domain_guard.tag_target_domains): a source open to every domain is in all of
              -- them; an object in no domain (a role) is in none.
              AND (jsonb_array_length(d.allowed_domains) = 0
                   OR EXISTS (
                       SELECT 1 FROM jsonb_array_elements_text(d.allowed_domains) a(domain_id)
                       WHERE a.domain_id = '*'
                          OR a.domain_id = o.domain_id
                          OR (o.object_kind = 'source'
                              AND (o.read_any_domains = '|'
                                   OR POSITION('|*|' IN o.read_any_domains) > 0
                                   OR POSITION('|' || a.domain_id || '|' IN o.read_any_domains) > 0))
                          OR POSITION('|*|' IN COALESCE(o.read_term_domains, '')) > 0
                          OR POSITION('|' || a.domain_id || '|' IN COALESCE(o.read_term_domains, '')) > 0
                          OR (o.object_kind = 'rls_rule'
                              AND EXISTS (
                                  SELECT 1 FROM all_domains rd
                                  WHERE rd.object_key = o.object_key
                                    AND POSITION('|' || a.domain_id || '|' IN rd.domains) > 0))))
              AND NOT EXISTS (
                  SELECT 1 FROM instances i
                  WHERE i.base_tag_id = d.id AND i.object_key = o.object_key
              )
        ),
        tag_rows AS (
            SELECT * FROM instances
            UNION ALL
            SELECT * FROM missing
        ),
        assignment_cites AS (
            SELECT tag_id, object_key, COUNT(*) AS cited,
                   SUM(CASE WHEN state = 'broken' THEN 1 ELSE 0 END) AS broken,
                   SUM(CASE WHEN state = 'drifted' THEN 1 ELSE 0 END) AS drifted
            FROM cited WHERE citer_kind = 'tag_assignment'
            GROUP BY tag_id, object_key
        ),
        definition_cites AS (
            SELECT tag_id, COUNT(*) AS cited,
                   SUM(CASE WHEN state <> 'current' THEN 1 ELSE 0 END) AS needs_review
            FROM cited WHERE citer_kind = 'tag'
            GROUP BY tag_id
        ),
        measured AS (
            SELECT i.*, o.object_id, o.table_id, o.domain_id, o.owner,
                   d.description AS tag_description, d.is_system AS tag_is_system,
                   d.required AS tag_required, d.requires_citation AS tag_requires_citation,
                   COALESCE(dc.cited, 0) AS definition_citations,
                   COALESCE(dc.needs_review, 0) AS definition_citations_needing_review,
                   COALESCE(ac.cited, 0) AS citations,
                   COALESCE(ac.broken, 0) AS citations_broken,
                   COALESCE(ac.drifted, 0) AS citations_drifted,
                   (i.via IN ('assigned', 'inherited') AND COALESCE(d.requires_citation, FALSE)
                    AND COALESCE(ac.cited, 0) = 0) AS citation_missing,
                   COALESCE(i.expires_on < CAST(CURRENT_DATE AS TEXT), FALSE) AS expired,
                   CASE WHEN o.object_key IS NULL THEN NULL
                        ELSE COALESCE(ad.domains, '|') END AS read_all_domains,
                   o.read_any_domains,
                   CASE WHEN i.via = 'inherited' THEN t.read_term_domains
                        ELSE o.read_term_domains END AS read_term_domains,
                   o.read_roles
            FROM tag_rows i
            LEFT JOIN objects o ON o.object_key = i.object_key
            {_ALL_DOMAINS_JOIN.format(kind="i.object_kind", key="i.object_key")}
            LEFT JOIN objects t ON t.object_key = i.term_key
            LEFT JOIN defs d ON d.id = i.base_tag_id
            LEFT JOIN definition_cites dc ON dc.tag_id = i.base_tag_id
            LEFT JOIN assignment_cites ac
              ON ac.tag_id = i.base_tag_id AND ac.object_key = i.assignment_key
        )
        SELECT m.via || '|' || m.base_tag_id || '|' || m.object_key || '|'
                   || COALESCE(m.assignment_key, '') AS id,
               m.object_kind, m.object_key, m.object_id,
               (SELECT MIN(mn.label) FROM model_names mn
                WHERE mn.object_id = m.object_id
                  AND (mn.object_kind = m.object_kind
                       OR (m.object_kind = 'table' AND mn.object_kind = 'view'))) AS object_name,
               m.domain_id, m.owner, m.table_id,
               m.tag_id, m.base_tag_id,
               CASE WHEN POSITION(':' IN m.tag_id) > 0
                    THEN SUBSTR(m.tag_id, POSITION(':' IN m.tag_id) + 1) END AS parameter,
               m.tag_description, m.tag_is_system, m.tag_required, m.tag_requires_citation,
               m.definition_citations,
               m.via, m.reason, m.expires_on, m.expired, m.purpose, m.review_on, m.evidence,
               m.decided_by, m.decided_at,
               m.citations, m.citations_broken, m.citations_drifted, m.citation_missing,
               CASE WHEN m.via = 'missing' OR m.expired OR m.citations_broken > 0
                         OR m.citations_drifted > 0 OR m.citation_missing
                         OR m.definition_citations_needing_review > 0
                    THEN 'needs attention' ELSE 'clean' END AS status,
               NULLIF(CONCAT_WS('; ',
                   CASE WHEN m.via = 'missing' THEN 'required tag missing' END,
                   CASE WHEN m.expired THEN 'the assignment expired' END,
                   CASE WHEN m.citation_missing THEN 'required citation missing' END,
                   CASE WHEN m.citations_broken > 0
                        THEN 'a cited section no longer resolves' END,
                   CASE WHEN m.citations_drifted > 0
                        THEN 'a cited section changed since it was cited' END,
                   CASE WHEN m.definition_citations_needing_review > 0
                        THEN 'the definition''s cited section needs review' END), '')
                   AS status_reason,
               m.read_all_domains, m.read_any_domains, m.read_term_domains, m.read_roles
        FROM measured m
    """


#: REQ-2208 (decision 2026-11-13): what the library views read of a tag on an object, from
#: tag_instances: the object as the tags report names it, and the columns its row is read by.
_INSTANCE_COLUMNS = """i.id AS tag_instance_id, i.object_kind, i.object_key, i.object_id,
               i.object_name, i.domain_id, i.table_id,
               CASE WHEN i.object_kind = 'column' THEN i.object_id END AS column_key"""
_INSTANCE_READ_COLUMNS = "i.read_all_domains, i.read_any_domains, i.read_term_domains, i.read_roles"


def _library_documents_sql() -> str:
    """REQ-2208 (decision 2026-11-13): one row per library document, with its domains; read where
    the document is (``read_document_domains``), as the rows about it are."""
    return f"""
        CREATE OR REPLACE VIEW library_documents AS
        WITH document_domains AS ({_DOCUMENT_DOMAINS_SQL}
        )
        SELECT d.id, d.title, d.source, d.source_kind, d.status, d.added_by, d.added_at,
               d.refreshed_at,
               (SELECT STRING_AGG(x.domain_id, ', ' ORDER BY x.domain_id)
                FROM reference_document_domains x WHERE x.document_id = d.id) AS domains,
               dd.domains AS read_document_domains
        FROM reference_documents d
        LEFT JOIN document_domains dd ON dd.document_id = d.id
    """


def _library_sections_sql() -> str:
    """REQ-2282: one row per section of a library document -- its passages under one heading, or
    on one page when it has none, as a citation names a section (reference_library.citations) --
    in the order its first passage comes, with the section's text; read where the document is
    (``read_document_domains``), as a library document is. REQ-2389: a section keeps the headings
    it sits under (``heading_path``), so one heading under two chapters is two sections, and names
    the section above it and the ones before and after it; a passage that continues the one before
    it is joined to it as the one paragraph they are."""
    return f"""
        CREATE OR REPLACE VIEW library_sections AS
        WITH document_domains AS ({_DOCUMENT_DOMAINS_SQL}
        ),
        grouped AS (
            SELECT p.document_id, p.section AS heading, p.page, MIN(p.ordinal) AS first_passage,
                   -- a document read before paths were kept has its section's heading alone
                   COALESCE(p.heading_path, p.section) AS heading_path,
                   MIN(p.parent_ordinal) AS parent_passage,
                   -- each passage after its separator; the first one's is cut off
                   SUBSTR(STRING_AGG(CASE WHEN p.continues THEN ' ' ELSE CHR(10) || CHR(10) END
                                     || p.text, '' ORDER BY p.ordinal), 3) AS body,
                   -- the section's content fingerprint, as a citation hashes a
                   -- section's text (reference_library.citations.text_hash): work on a section
                   -- is keyed by it and done once, whichever domains hold a copy.
                   ENCODE(SHA256(CONVERT_TO(BTRIM(REGEXP_REPLACE(
                       STRING_AGG(p.text, ' ' ORDER BY p.ordinal), '\\s+', ' ', 'g')), 'UTF8')),
                       'hex') AS content_sha256
            FROM reference_passages p
            GROUP BY p.document_id, p.section, p.page, p.heading_path
        ),
        numbered AS (
            SELECT g.*, CAST(ROW_NUMBER() OVER (PARTITION BY g.document_id
                                                ORDER BY g.first_passage) - 1 AS INTEGER)
                       AS ordinal
            FROM grouped g
        ),
        ordered AS (
            SELECT n.*, CAST(n.document_id AS TEXT) || ':' || CAST(n.ordinal AS TEXT) AS id
            FROM numbered n
        )
        SELECT o.id,
               o.document_id, o.ordinal, o.heading, o.page, o.body, o.content_sha256,
               dd.domains AS read_document_domains,
               -- Last, so the view is replaced in place.
               o.heading_path, above.id AS parent_id,
               LAG(o.id) OVER (PARTITION BY o.document_id ORDER BY o.ordinal) AS previous_id,
               LEAD(o.id) OVER (PARTITION BY o.document_id ORDER BY o.ordinal) AS next_id
        FROM ordered o
        LEFT JOIN ordered above
          ON above.document_id = o.document_id AND above.first_passage = o.parent_passage
        LEFT JOIN document_domains dd ON dd.document_id = o.document_id
    """


def _tag_citations_sql() -> str:
    """REQ-2208 (decision 2026-11-13): one row per citation of the library, a tag's definition's or
    an assignment's, with its state as the one statement reads it (citation_states). An
    assignment's row names its object as tag_instances does and carries that row's read columns;
    ``read_document_domains`` is the cited document's, read as the document is
    (compiler.stage2.library_row_predicate)."""
    return f"""
        CREATE OR REPLACE VIEW tag_citations AS
        WITH cited AS ({_citation_states_sql()}),
        document_domains AS ({_DOCUMENT_DOMAINS_SQL}
        )
        SELECT CAST(c.id AS TEXT) AS id,
               CASE WHEN c.citer_kind = 'tag' THEN 'definition' ELSE 'assignment' END AS citer,
               COALESCE(i.tag_id, c.tag_id) AS tag_id, c.tag_id AS base_tag_id,
               i.id AS tag_instance_id, i.object_kind,
               NULLIF(c.object_key, '') AS object_key, i.object_id, i.object_name, i.domain_id,
               i.table_id, CASE WHEN i.object_kind = 'column' THEN i.object_id END AS column_key,
               c.document_id, c.document_title, c.document_source, c.cite_key AS place_key,
               c.section_heading, c.section_page,
               c.state, c.state <> 'current' AS needs_review, c.cited_by, c.cited_at,
               {_INSTANCE_READ_COLUMNS},
               dd.domains AS read_document_domains,
               -- The cited section's headings. Last, so the view is replaced in place.
               c.heading_path
        FROM cited c
        LEFT JOIN tag_instances i
          ON c.citer_kind = 'tag_assignment' AND i.via = 'assigned'
         AND i.base_tag_id = c.tag_id AND i.object_key = c.object_key
        LEFT JOIN document_domains dd ON dd.document_id = c.document_id
        WHERE c.citer_kind IN ('tag', 'tag_assignment')
    """


def _section_tags_sql() -> str:
    """REQ-2208 (decision 2026-11-13): one row per tag on a library document or on a section of
    one, with the assignment's why; read where the document is (``read_document_domains``)."""
    return f"""
        CREATE OR REPLACE VIEW section_tags AS
        WITH document_domains AS ({_DOCUMENT_DOMAINS_SQL}
        )
        SELECT dt.base_tag_id || '|' || dt.object_key AS id,
               'assigned|' || dt.base_tag_id || '|' || dt.object_key || '|' || dt.object_key
                   AS tag_instance_id,
               dt.tag_id, dt.base_tag_id, dt.object_type AS place_kind, dt.object_key AS place_key,
               dt.document_id, d.title AS document_title, dt.section_heading, dt.section_page,
               dt.reason, dt.expires_on,
               COALESCE(dt.expires_on < CAST(CURRENT_DATE AS TEXT), FALSE) AS expired,
               dt.purpose, dt.review_on, dt.decided_by, dt.decided_at,
               dd.domains AS read_document_domains
        FROM reference_document_tags dt
        JOIN reference_documents d ON d.id = dt.document_id
        LEFT JOIN document_domains dd ON dd.document_id = dt.document_id
    """


def _policy_coverage_sql() -> str:
    """REQ-2208 (decision 2026-11-13): one row per path from a library section, or a whole
    document, to an object, saying which: ``shared tag`` (the section carries the tag the object
    carries), ``tag cites it`` (the definition of a tag the object carries cites the section) or
    ``assignment cites it`` (the object's assignment of the tag cites the section). The object is
    named as tag_instances names it, its row read as that one is and where the document is."""
    return f"""
        CREATE OR REPLACE VIEW policy_coverage AS
        WITH cited AS ({_citation_states_sql()}),
        document_domains AS ({_DOCUMENT_DOMAINS_SQL}
        ),
        carried AS (
            SELECT * FROM tag_instances
            WHERE via <> 'missing' AND object_kind NOT IN ('document', 'section')
        ),
        paths AS (
            SELECT 'shared tag' AS link, dt.document_id, d.title AS document_title,
                   dt.object_key AS place_key, dt.section_heading, dt.section_page,
                   CAST(NULL AS TEXT) AS citation_state, i.id AS instance_id
            FROM reference_document_tags dt
            JOIN reference_documents d ON d.id = dt.document_id
            JOIN carried i ON i.tag_id = dt.tag_id
            UNION ALL
            SELECT 'tag cites it', c.document_id, c.document_title, c.cite_key,
                   c.section_heading, c.section_page, c.state, i.id
            FROM cited c
            JOIN carried i ON i.base_tag_id = c.tag_id
            WHERE c.citer_kind = 'tag'
            UNION ALL
            SELECT 'assignment cites it', c.document_id, c.document_title, c.cite_key,
                   c.section_heading, c.section_page, c.state, i.id
            FROM cited c
            JOIN carried i
              ON i.via = 'assigned' AND i.base_tag_id = c.tag_id AND i.object_key = c.object_key
            WHERE c.citer_kind = 'tag_assignment'
        )
        SELECT p.link || '|' || p.place_key || '|' || p.instance_id AS id,
               p.document_id, p.document_title, p.place_key, p.section_heading, p.section_page,
               i.tag_id, i.base_tag_id, p.link, p.citation_state,
               {_INSTANCE_COLUMNS},
               i.via,
               {_INSTANCE_READ_COLUMNS},
               dd.domains AS read_document_domains
        FROM paths p
        JOIN carried i ON i.id = p.instance_id
        LEFT JOIN document_domains dd ON dd.document_id = p.document_id
    """


def _sql_names(names: tuple[str, ...]) -> str:
    return ", ".join(f"'{n}'" for n in names)


def _sensitive_coverage_sql() -> str:
    """REQ-2091: one row per sensitive column -- its tags, its fake and synthetic rule as declared,
    and whether it is covered, has no fake, or has a fake or rule an adequacy check failed (the
    latest run of each check, provisa.fakes.adequacy)."""
    from provisa.fakes.adequacy import COPIES_REAL, DERIVES_FROM_REAL, KIND_MISMATCH, LEAK_RATE

    kind = (
        "CASE WHEN POSITION('(' IN tc.fake) > 0 "
        "THEN SUBSTR(tc.fake, 1, POSITION('(' IN tc.fake) - 1) ELSE tc.fake END"
    )

    def latest(check: str, alias: str) -> str:
        return (
            f"LEFT JOIN latest {alias} ON {alias}.table_id = c.table_id "
            f"AND {alias}.column_name = c.column_name AND {alias}.check_name = '{check}'"
        )

    return f"""
        CREATE OR REPLACE VIEW sensitive_coverage AS
        WITH sens AS ({_sensitive_assignments_sql()}),
        cols AS (
            SELECT table_id, table_name, column_name,
                   STRING_AGG(DISTINCT base_tag_id, ', ' ORDER BY base_tag_id) AS tags
            FROM sens
            GROUP BY table_id, table_name, column_name
        ),
        latest AS (
            SELECT k.table_id, k.column_name, k.check_name, k.status, k.measure, k.detail,
                   k.checked_at
            FROM fake_adequacy_checks k
            WHERE k.checked_at = (
                SELECT MAX(x.checked_at) FROM fake_adequacy_checks x
                WHERE x.table_id = k.table_id AND x.column_name = k.column_name
                  AND x.check_name = k.check_name
            )
        ),
        failed AS (
            SELECT table_id, column_name,
                   STRING_AGG(check_name || ': ' || detail, '; ' ORDER BY check_name) AS reason
            FROM latest
            WHERE status = 'failed'
            GROUP BY table_id, column_name
        )
        SELECT CAST(c.table_id AS TEXT) || ':' || c.column_name AS column_key,
               c.table_id, c.table_name, rt.domain_id, c.column_name, c.tags,
               CASE WHEN tc.fake IS NOT NULL THEN TRUE ELSE FALSE END AS has_fake,
               CASE WHEN tc.synthetic_rule IS NOT NULL THEN TRUE ELSE FALSE END
                   AS has_synthetic_rule,
               tc.fake,
               CASE WHEN tc.fake IS NULL THEN NULL ELSE {kind} END AS fake_kind,
               CASE WHEN tc.fake IS NULL THEN NULL ELSE TRUE END AS fake_deterministic,
               CASE WHEN tc.fake IS NULL THEN NULL ELSE tc.fake_stable END AS fake_stable,
               CASE WHEN tc.fake IS NULL THEN NULL
                    WHEN {kind} IN ({_sql_names(DERIVES_FROM_REAL)}) THEN TRUE
                    ELSE FALSE END AS fake_derives_from_real,
               tc.synthetic_rule,
               CASE WHEN tc.fake IS NULL THEN 'no_fake'
                    WHEN f.reason IS NOT NULL THEN 'inadequate'
                    ELSE 'covered' END AS status,
               CASE WHEN tc.fake IS NULL THEN 'no fake declared' ELSE f.reason END AS reason,
               lr.measure AS leak_rate, lr.status AS leak_rate_status,
               km.status AS kind_mismatch_status, cr.status AS copies_real_status,
               (SELECT MAX(l.checked_at) FROM latest l
                WHERE l.table_id = c.table_id AND l.column_name = c.column_name) AS checked_at,
               CAST(rt.tenant_id AS TEXT) AS tenant_id
        FROM cols c
        JOIN registered_tables rt ON rt.id = c.table_id
        JOIN table_columns tc ON tc.table_id = c.table_id AND tc.column_name = c.column_name
        LEFT JOIN failed f ON f.table_id = c.table_id AND f.column_name = c.column_name
        {latest(LEAK_RATE, "lr")}
        {latest(KIND_MISMATCH, "km")}
        {latest(COPIES_REAL, "cr")}
    """


def _data_product_edges_sql() -> str:
    """REQ-2126: a data product's links to the rest of the model.

    A relationship edge follows the registered relationships, either way along each, from the
    product's member tables through tables that belong to no product. It stops at another
    product's member, and the row targets that product; a table that belongs to no product is a
    target only where nothing reachable through it is another product's member (otherwise it
    supports that product's row). A related edge is a table one declared relationship from a
    member, not one of the product's own: one row for each other product it is a member of
    (REQ-1634: a table may be a member of several), its id naming that product, or one row when
    it is a member of none. A product's lineage is no row here: it is cut to its
    caller's read rights, so it is served by the product lineage endpoint (REQ-2156).

    Everything is computed from reachability, never by enumerating routes: the path count is the
    number of distinct relationships leaving the members that lead on to the target, the hops are
    the shortest distance, and the aliases and supporting tables are those on any walk from a
    member to the target. Each recursion's rows are bounded by the model's tables, so the cost
    grows with the model, not with the routes through it.

    Every supporting table a row names is named as the model names it: its domain and its alias,
    or its name when it has none."""
    return """
        CREATE OR REPLACE VIEW data_product_edges AS
        WITH RECURSIVE
        -- Each registered table by the name the model gives it: its domain and its alias, or its
        -- name when it has none -- every reference this view returns is a model name.
        model_names AS (
            SELECT id AS table_id, domain_id || '.' || COALESCE(alias, table_name) AS model_name
            FROM registered_tables
        ),
        -- One row per product and member; a table may be a member of several.
        members AS (
            SELECT m.table_id, m.product_id, rt.dq_contract
            FROM data_product_tables m
            JOIN registered_tables rt ON rt.id = m.table_id
            WHERE NOT rt.retired AND NOT rt.withdrawn AND rt.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
        ),
        free AS (
            SELECT id AS table_id FROM registered_tables rt
            WHERE NOT rt.retired AND NOT rt.withdrawn AND rt.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
              AND NOT EXISTS (SELECT 1 FROM data_product_tables m WHERE m.table_id = rt.id)
        ),
        links AS (
            SELECT r.id AS rel_id, r.alias, r.source_table_id AS a, r.target_table_id AS b
            FROM relationships r
            JOIN registered_tables s ON s.id = r.source_table_id AND NOT s.retired AND NOT s.withdrawn AND s.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
            JOIN registered_tables t ON t.id = r.target_table_id AND NOT t.retired AND NOT t.withdrawn AND t.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
            WHERE r.source_table_id <> r.target_table_id AND NOT r.retired
            UNION ALL
            SELECT r.id, r.alias, r.target_table_id, r.source_table_id
            FROM relationships r
            JOIN registered_tables s ON s.id = r.source_table_id AND NOT s.retired AND NOT s.withdrawn AND s.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
            JOIN registered_tables t ON t.id = r.target_table_id AND NOT t.retired AND NOT t.withdrawn AND t.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
            WHERE r.source_table_id <> r.target_table_id AND NOT r.retired
        ),
        -- (product, the relationship leaving its member, a table reached): walking on only
        -- through tables in no product, never into the product's own members.
        reach (product_id, first_rel, node) AS (
            SELECT m.product_id, l.rel_id, l.b
            FROM members m
            JOIN links l ON l.a = m.table_id
            WHERE NOT EXISTS (
                SELECT 1 FROM members own
                WHERE own.table_id = l.b AND own.product_id = m.product_id)
            UNION
            SELECT r.product_id, r.first_rel, l.b
            FROM reach r
            JOIN free f ON f.table_id = r.node
            JOIN links l ON l.a = r.node
            WHERE NOT EXISTS (
                SELECT 1 FROM members own
                WHERE own.table_id = l.b AND own.product_id = r.product_id)
        ),
        -- (product, table reached, hops): every distance the walk reaches a table at, up to the
        -- number of tables; the least is the shortest.
        dist (product_id, node, hops) AS (
            SELECT m.product_id, l.b, 1
            FROM members m
            JOIN links l ON l.a = m.table_id
            WHERE NOT EXISTS (
                SELECT 1 FROM members own
                WHERE own.table_id = l.b AND own.product_id = m.product_id)
            UNION
            SELECT d.product_id, l.b, d.hops + 1
            FROM dist d
            JOIN free f ON f.table_id = d.node
            JOIN links l ON l.a = d.node
            WHERE d.hops < (SELECT COUNT(*) FROM registered_tables)
              AND NOT EXISTS (
                  SELECT 1 FROM members own
                  WHERE own.table_id = l.b AND own.product_id = d.product_id)
        ),
        -- (end table, a table in no product it can be reached from through tables in no product).
        back (end_table, node) AS (
            SELECT l.b, l.a
            FROM links l
            JOIN free f ON f.table_id = l.a
            UNION
            SELECT k.end_table, l.a
            FROM back k
            JOIN links l ON l.b = k.node
            JOIN free f ON f.table_id = l.a
            WHERE l.a <> k.end_table
        ),
        -- Each target and the tables it ends at: another product (its members reached), or a
        -- table in no product from which no other product's member can be reached.
        targets AS (
            SELECT DISTINCT r.product_id, m.product_id AS target_product_id,
                   CAST(NULL AS INTEGER) AS target_table_id, r.node AS end_table
            FROM reach r
            JOIN members m ON m.table_id = r.node
            UNION
            SELECT DISTINCT r.product_id, CAST(NULL AS TEXT), r.node, r.node
            FROM reach r
            JOIN free f ON f.table_id = r.node
            WHERE NOT EXISTS (
                SELECT 1 FROM back k
                JOIN members other ON other.table_id = k.end_table
                WHERE k.node = r.node AND other.product_id <> r.product_id)
        ),
        rel_rows AS (
            SELECT t.product_id, t.target_product_id, t.target_table_id,
                   COUNT(DISTINCT r.first_rel) AS path_count,
                   (SELECT MIN(d.hops) FROM dist d
                    JOIN targets e ON e.product_id = d.product_id AND e.end_table = d.node
                    WHERE e.product_id = t.product_id
                      AND e.target_product_id IS NOT DISTINCT FROM t.target_product_id
                      AND e.target_table_id IS NOT DISTINCT FROM t.target_table_id) AS hops
            FROM targets t
            JOIN reach r ON r.product_id = t.product_id AND r.node = t.end_table
            GROUP BY t.product_id, t.target_product_id, t.target_table_id
        ),
        -- The tables in no product on a walk from a product's member to a target.
        supporting AS (
            SELECT DISTINCT t.product_id, t.target_product_id, t.target_table_id, k.node
            FROM targets t
            JOIN back k ON k.end_table = t.end_table
            JOIN reach r ON r.product_id = t.product_id AND r.node = k.node
            WHERE t.target_table_id IS NULL OR k.node <> t.target_table_id
        ),
        -- The relationships on such a walk: from a member or a supporting table, to a supporting
        -- table or the target's end.
        on_walk AS (
            SELECT t.product_id, t.target_product_id, t.target_table_id, l.rel_id
            FROM targets t
            JOIN links l ON l.b = t.end_table
            JOIN members m ON m.table_id = l.a AND m.product_id = t.product_id
            UNION
            SELECT s.product_id, s.target_product_id, s.target_table_id, l.rel_id
            FROM supporting s
            JOIN links l ON l.b = s.node
            JOIN members m ON m.table_id = l.a AND m.product_id = s.product_id
            UNION
            SELECT s.product_id, s.target_product_id, s.target_table_id, l.rel_id
            FROM supporting s
            JOIN links l ON l.a = s.node
            JOIN supporting s2
              ON s2.product_id = s.product_id
             AND s2.target_product_id IS NOT DISTINCT FROM s.target_product_id
             AND s2.target_table_id IS NOT DISTINCT FROM s.target_table_id
             AND s2.node = l.b
            UNION
            SELECT s.product_id, s.target_product_id, s.target_table_id, l.rel_id
            FROM supporting s
            JOIN links l ON l.a = s.node
            JOIN targets t
              ON t.product_id = s.product_id
             AND t.target_product_id IS NOT DISTINCT FROM s.target_product_id
             AND t.target_table_id IS NOT DISTINCT FROM s.target_table_id
             AND t.end_table = l.b
        ),
        rel_detail AS (
            SELECT w.product_id, w.target_product_id, w.target_table_id,
                   STRING_AGG(DISTINCT r.alias, ', ' ORDER BY r.alias) AS aliases,
                   STRING_AGG(DISTINCT r.id, ', ' ORDER BY r.id) AS relationship_ids
            FROM on_walk w
            JOIN relationships r ON r.id = w.rel_id
            GROUP BY w.product_id, w.target_product_id, w.target_table_id
        ),
        rel_support AS (
            SELECT s.product_id, s.target_product_id, s.target_table_id,
                   STRING_AGG(DISTINCT t.model_name, ', ' ORDER BY t.model_name)
                       AS supporting_tables
            FROM supporting s
            JOIN model_names t ON t.table_id = s.node
            GROUP BY s.product_id, s.target_product_id, s.target_table_id
        ),
        -- Every table one declared relationship from a member that is not one of the product's
        -- own: the panel's Related.
        related AS (
            SELECT m.product_id, l.b AS table_id,
                   COUNT(DISTINCT l.rel_id) AS path_count,
                   STRING_AGG(DISTINCT r.alias, ', ' ORDER BY r.alias) AS aliases,
                   STRING_AGG(DISTINCT r.id, ', ' ORDER BY r.id) AS relationship_ids
            FROM members m
            JOIN links l ON l.a = m.table_id
            JOIN relationships r ON r.id = l.rel_id
            WHERE NOT EXISTS (
                SELECT 1 FROM members own
                WHERE own.table_id = l.b AND own.product_id = m.product_id)
            GROUP BY m.product_id, l.b
        )
        SELECT r.product_id || ':relationship:'
                   || CASE WHEN r.target_product_id IS NOT NULL
                           THEN 'product:' || r.target_product_id
                           ELSE 'table:' || CAST(r.target_table_id AS TEXT) END AS id,
               r.product_id, 'relationship' AS kind,
               r.target_product_id, r.target_table_id,
               CASE WHEN r.hops = 1 THEN TRUE ELSE FALSE END AS direct,
               r.hops, r.path_count, d.aliases, d.relationship_ids, s.supporting_tables
        FROM rel_rows r
        JOIN rel_detail d
          ON d.product_id = r.product_id
         AND d.target_product_id IS NOT DISTINCT FROM r.target_product_id
         AND d.target_table_id IS NOT DISTINCT FROM r.target_table_id
        LEFT JOIN rel_support s
          ON s.product_id = r.product_id
         AND s.target_product_id IS NOT DISTINCT FROM r.target_product_id
         AND s.target_table_id IS NOT DISTINCT FROM r.target_table_id
        UNION ALL
        SELECT rl.product_id || ':related:' || CAST(rl.table_id AS TEXT)
                   || CASE WHEN o.product_id IS NOT NULL
                           THEN ':product:' || o.product_id ELSE '' END,
               rl.product_id, 'related', o.product_id, rl.table_id,
               TRUE, 1, rl.path_count, rl.aliases, rl.relationship_ids, NULL
        FROM related rl
        LEFT JOIN members o ON o.table_id = rl.table_id
    """


def _table_inputs_sql() -> str:
    """REQ-2126: each registered table's nearest physical inputs -- an internal control-plane
    view, read by provisa.lineage.inputs, so the walk is
    written once.

    From a table, its lineage (the lineage edge table, REQ-2129) is walked upstream through plain
    views, which are expanded at query time and so are no input, and stops at the first physical
    dataset on each path: a source table or a materialized view. A materialized view's inputs are
    what its refresh reads, found the same way. A relation that is not registered ends a path."""
    return """
        CREATE OR REPLACE VIEW table_inputs AS
        WITH RECURSIVE ledges AS (
            SELECT DISTINCT source_relation AS src, source_table_id AS src_id,
                   target_relation AS tgt, target_table_id AS tgt_id
            FROM lineage_edges
            WHERE source_relation <> target_relation
        ),
        kinds AS (
            SELECT t.id, t.source_id, t.schema_name, t.table_name,
                   CASE WHEN t.source_id <> '{derived}' THEN 'source_table'
                        WHEN t.materialize THEN 'materialized_view'
                        ELSE 'view' END AS kind
            FROM registered_tables t
            WHERE NOT t.retired AND NOT t.withdrawn AND t.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
        ),
        walk (table_id, relation, relation_id) AS (
            SELECT e.tgt_id, e.src, e.src_id
            FROM ledges e
            WHERE e.tgt_id IS NOT NULL
            UNION
            SELECT w.table_id, e.src, e.src_id
            FROM walk w
            JOIN kinds k ON k.id = w.relation_id AND k.kind = 'view'
            JOIN ledges e ON e.tgt = w.relation
        )
        SELECT DISTINCT w.table_id, w.relation_id AS input_table_id,
               w.relation AS input_relation, k.kind AS input_kind,
               k.source_id || '/' || k.schema_name || '/' || k.table_name AS input_address
        FROM walk w
        JOIN kinds k ON k.id = w.relation_id AND k.kind IN ('source_table', 'materialized_view')
    """.replace("{derived}", DERIVED_SOURCE_ID)


def _is_required_parameter_sql(alias: str) -> str:
    """REQ-1986: whether the table_columns row ``alias`` is a parameter a read must give
    (provisa.core.parameters.is_parameter and is_required)."""
    return (
        f"({alias}.native_filter_type IS NOT NULL AND NOT {alias}.retired "
        f"AND (COALESCE({alias}.native_filter_required, FALSE) OR {alias}.required_by_steward))"
    )


def _requires_parameters_sql(alias: str) -> str:
    """REQ-1986, REQ-1443: whether a read of the registered_tables row ``alias`` must give a
    parameter (provisa.core.parameters.required_parameters)."""
    return (
        "EXISTS (SELECT 1 FROM table_columns p"
        f" WHERE p.table_id = {alias}.id AND {_is_required_parameter_sql('p')})"
    )


def _passes_through_sql(alias: str) -> str:
    """REQ-2174 (amended 2026-12-17, VIEWS IN GRAPHS): whether the table_columns row ``alias`` is
    a base column passed through unchanged, by the model's column lineage: the one edge the model
    build wrote into it is a pass-through (provisa.lineage.edges.fold)."""
    return (
        "EXISTS (SELECT 1 FROM lineage_edges le"
        f" WHERE le.target_table_id = {alias}.table_id"
        f" AND le.target_column_name = {alias}.column_name AND le.passthrough)"
    )


def _real_column_kinds_sql() -> str:
    from provisa.core.parameters import REAL_COLUMN_KINDS

    return ", ".join(f"'{kind}'" for kind in sorted(REAL_COLUMN_KINDS))


def _table_limits_sql() -> str:
    """REQ-1986: the sentence a table that requires parameters states its limits in, one row per
    such table -- provisa.core.parameters.limits_statement, written in SQL from the same words.
    A remote field that is also an argument is held both as its column and as its ``_nf_``
    column and is one parameter, stated by the column a caller names."""
    from provisa.core.parameters import (
        LIMITS_CLOSING,
        LIMITS_OPENING,
        NF_PREFIX,
        OPAQUE_WORD,
        REAL_COLUMN_WORD,
    )

    n = len(NF_PREFIX)
    return f"""
            SELECT p.table_id,
                   '{LIMITS_OPENING}' || STRING_AGG(
                       CASE WHEN SUBSTR(p.column_name, 1, {n}) = '{NF_PREFIX}'
                            THEN SUBSTR(p.column_name, {n + 1}) ELSE p.column_name END
                       || ' (' || CONCAT_WS(', ', p.data_type,
                              CASE WHEN p.native_filter_type IN ({_real_column_kinds_sql()})
                                   THEN '{REAL_COLUMN_WORD}' ELSE '{OPAQUE_WORD}' END) || ')',
                       ', ' ORDER BY p.id) || '{LIMITS_CLOSING}' AS statement
            -- registered_tables first: schema.sql locks it before table_columns (lock order).
            FROM registered_tables r
            JOIN table_columns p ON p.table_id = r.id
            WHERE {_is_required_parameter_sql("p")}
              AND NOT (SUBSTR(p.column_name, 1, {n}) = '{NF_PREFIX}' AND EXISTS (
                  SELECT 1 FROM table_columns b
                  WHERE b.table_id = p.table_id AND NOT b.retired
                    AND b.native_filter_type IS NOT NULL
                    AND b.column_name = SUBSTR(p.column_name, {n + 1})))
            GROUP BY p.table_id
    """


def _table_details_sql() -> str:
    """REQ-2190: what a registered table's catalog entry holds that registered_tables_meta does
    not list: its modeling role and history, and its comment -- its description with the suffix
    provisa.core.modeling_tags.append_modeling_tag writes, the role, the history and the tag ids,
    a generated view's own and that of a table requiring parameters (REQ-1443) among them, in
    code-point order. REQ-1986: a table that
    requires parameters states it in that comment, after its description: which, of what type,
    opaque or a real column, and that it gives no row count, profile or sample without them."""
    return (
        """
        CREATE OR REPLACE VIEW table_details AS
        WITH limits AS ({limits}),
        table_tags AS (
            SELECT table_id, STRING_AGG(tag_id, ', ' ORDER BY tag_id COLLATE "C") AS tags
            FROM (
                SELECT table_id, tag_id FROM tag_assignments
                WHERE object_type = 'table' AND table_id IS NOT NULL
                UNION ALL
                SELECT rt.id, {generated_tag} FROM registered_tables rt
                WHERE rt.generated_kind IN ({tagged_kinds})
                UNION ALL
                SELECT rt.id, '{parameterized}' FROM registered_tables rt
                WHERE {requires_parameters}
            ) AS carried
            GROUP BY table_id
        ),
        suffixes AS (
            SELECT rt.id,
                   CONCAT_WS(' ', NULLIF(rt.description, ''), l.statement) AS description,
                   rt.modeling_role, rt.modeling_history,
                   NULLIF(CONCAT_WS(', ', NULLIF(rt.modeling_role, ''),
                                    CASE WHEN rt.modeling_role <> ''
                                         THEN NULLIF(rt.modeling_history, '') END,
                                    t.tags), '') AS suffix
            FROM registered_tables rt
            LEFT JOIN table_tags t ON t.table_id = rt.id
            LEFT JOIN limits l ON l.table_id = rt.id
            WHERE NOT rt.retired AND NOT rt.withdrawn AND rt.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
        )
        SELECT id, modeling_role, modeling_history,
               CASE WHEN suffix IS NULL THEN NULLIF(description, '')
                    ELSE COALESCE(NULLIF(description, '') || ' ', '') || '[' || suffix || ']'
               END AS comment
        FROM suffixes
    """.replace("{limits}", _table_limits_sql())
        .replace("{generated_tag}", _GENERATED_TAG_SQL)
        .replace("{tagged_kinds}", _TAGGED_KINDS_SQL)
        .replace("{parameterized}", PARAMETERIZED)
        .replace("{requires_parameters}", _requires_parameters_sql("rt"))
    )


def _column_details_sql() -> str:
    """REQ-2190: what a registered column's catalog entry holds that table_columns_meta does not
    list: its place in the table (the order every SQL surface expands ``*`` in), the subtype and
    native type its catalog type is read from, and its comment -- its description, with the
    suffix provisa.core.modeling_tags.column_comment writes where the column carries a tag."""
    return """
        CREATE OR REPLACE VIEW column_details AS
        WITH column_tags AS (
            SELECT table_id, column_name,
                   STRING_AGG(tag_id, ', ' ORDER BY tag_id COLLATE "C") AS tags
            FROM tag_assignments
            WHERE object_type = 'column' AND table_id IS NOT NULL AND column_name IS NOT NULL
            GROUP BY table_id, column_name
        )
        SELECT tc.id, tc.table_id, tc.column_name,
               CAST(ROW_NUMBER() OVER (PARTITION BY tc.table_id ORDER BY tc.id) AS INTEGER)
                   AS ordinal_position,
               tc.subtype, tc.native_type,
               CASE WHEN t.tags IS NULL THEN NULLIF(tc.description, '')
                    ELSE COALESCE(NULLIF(tc.description, '') || ' ', '') || '['
                         || COALESCE(NULLIF(rt.modeling_role, '') || ', ', '') || t.tags || ']'
               END AS comment
        FROM registered_tables rt
        JOIN table_columns tc
          ON tc.table_id = rt.id AND NOT rt.retired AND NOT rt.withdrawn AND rt.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn) AND NOT tc.retired
        LEFT JOIN column_tags t ON t.table_id = tc.table_id AND t.column_name = tc.column_name
    """


def _table_keys_sql() -> str:
    """REQ-2190: a registered table's keys, one row per column of each, which is what a catalog
    lists as constraints and their indexes. A key is numbered by ``key_id``, table id * 4096 plus
    its slot: 0 the primary key, 1 and up a declared unique key in the order declared, 1025 and up
    a foreign key in the order of its relationship's id. The same model numbers its keys the same
    on every build.

    A foreign key is a registered many-to-one or one-to-one relationship whose target columns are
    a key of its target, as PostgreSQL requires of one. A relationship over several columns (each
    end a comma-separated list of as many columns, every source column registered) whose target
    columns are the target's composite primary key or one of its composite unique keys is one
    foreign key, its columns in the relationship's order. Relationships of one column each
    between two tables that cover the target's composite primary key once are one foreign key too,
    its columns in the primary key's order, unless a relationship over several columns joins the
    same pairs; any other is one foreign key where its target column is a one-column key. A relationship to any other column is a semantic join,
    and no key. Each row names its columns' aliases, so a reader needs no join to table_columns,
    which a relationship would have to approve (REQ-603). A table's link to its registration is
    the foreign key slot 1024 holds, as catalog_constraints publishes it.

    A statement about some tables reads their keys alone, after the numbering, so a key has one
    number whatever a statement asks; each index goes by its own name as well as its table's."""
    table_name = exp.column("table_name", table="t")
    primary = exp.DPipe(this=exp.Literal.string("pk_"), expression=table_name, safe=True)
    asked = asked_sql(table_name, primary, exp.column("key_name", table="k"))
    table_asked = asked_sql(table_name, primary)
    unique_asked = asked_sql(exp.column("key_name", table="u"))
    registration_asked = asked_sql(exp.Literal.string("uq_registered_tables_table_query_name"))
    return f"""
        CREATE OR REPLACE VIEW table_keys AS
        WITH tables AS (
            SELECT table_id, domain_id, schema_name, table_name
            FROM catalog_tables WHERE table_id IS NOT NULL
        ),
        served AS (
            SELECT id, domain_id FROM registered_tables rt WHERE {LISTED_TABLE}
        ),
        registrations AS (
            SELECT rt.id AS table_id
            FROM registered_tables rt
            JOIN served s ON s.id = rt.id
            WHERE rt.domain_id = 'meta' AND rt.table_name = 'registered_tables'
        ),
        unique_keys AS (
            SELECT t.id AS table_id, CAST(u.slot AS INTEGER) AS slot,
                   u.definition ->> 'name' AS key_name, k.column_name,
                   CAST(k.position AS INTEGER) AS position
            FROM registered_tables t
            JOIN served d ON d.id = t.id
            CROSS JOIN LATERAL jsonb_array_elements(CAST(t.unique_constraints AS JSONB))
                WITH ORDINALITY AS u(definition, slot)
            CROSS JOIN LATERAL jsonb_array_elements_text(u.definition -> 'columns')
                WITH ORDINALITY AS k(column_name, position)
        ),
        wanted AS (
            SELECT t.table_id FROM tables t WHERE {table_asked}
            UNION SELECT u.table_id FROM unique_keys u WHERE {unique_asked}
            UNION SELECT r.table_id FROM registrations r WHERE {registration_asked}
        ),
        links AS (
            SELECT MIN(r.id) AS relationship_id, r.source_table_id, r.source_column,
                   r.target_table_id, r.target_column
            FROM relationships r
            JOIN served s ON s.id = r.source_table_id
            JOIN served t ON t.id = r.target_table_id
            JOIN table_columns sc
              ON sc.table_id = r.source_table_id AND sc.column_name = r.source_column
              AND NOT sc.retired
            WHERE r.target_column IS NOT NULL AND NOT r.retired
              AND r.source_table_id IN (SELECT table_id FROM wanted)
              AND r.cardinality IN ('many-to-one', 'one-to-one')
            GROUP BY r.source_table_id, r.source_column, r.target_table_id, r.target_column
        ),
        pairs AS (
            SELECT r.id AS relationship_id, r.source_table_id, r.target_table_id,
                   TRIM(p.source_column) AS source_column, TRIM(p.target_column) AS target_column,
                   CAST(p.position AS INTEGER) AS position,
                   CARDINALITY(STRING_TO_ARRAY(r.source_column, ',')) AS size
            FROM relationships r
            JOIN served s ON s.id = r.source_table_id
            JOIN served t ON t.id = r.target_table_id
            CROSS JOIN LATERAL UNNEST(STRING_TO_ARRAY(r.source_column, ','),
                                      STRING_TO_ARRAY(r.target_column, ','))
                WITH ORDINALITY AS p(source_column, target_column, position)
            JOIN table_columns sc
              ON sc.table_id = r.source_table_id AND sc.column_name = TRIM(p.source_column)
              AND NOT sc.retired
            WHERE r.target_column IS NOT NULL AND NOT r.retired
              AND r.source_table_id IN (SELECT table_id FROM wanted)
              AND r.cardinality IN ('many-to-one', 'one-to-one')
              AND CARDINALITY(STRING_TO_ARRAY(r.source_column, ',')) > 1
              AND CARDINALITY(STRING_TO_ARRAY(r.source_column, ','))
                  = CARDINALITY(STRING_TO_ARRAY(r.target_column, ','))
              AND NOT EXISTS (
                  SELECT 1 FROM table_columns w
                  WHERE w.table_id = r.source_table_id AND w.column_name = r.source_column
                    AND NOT w.retired)
        ),
        primary_keys AS (
            SELECT c.table_id, c.column_name,
                   CAST(ROW_NUMBER() OVER (PARTITION BY c.table_id ORDER BY c.id) AS INTEGER)
                       AS position
            FROM table_columns c
            JOIN served s ON s.id = c.table_id
            WHERE c.is_primary_key AND NOT c.retired
              AND c.table_id IN (SELECT table_id FROM wanted
                                 UNION SELECT target_table_id FROM links
                                 UNION SELECT target_table_id FROM pairs)
        ),
        primary_sizes AS (
            SELECT table_id, COUNT(*) AS size FROM primary_keys GROUP BY table_id
        ),
        single_column_keys AS (
            SELECT table_id, column_name FROM primary_keys
            WHERE table_id IN (SELECT table_id FROM primary_sizes WHERE size = 1)
            UNION
            SELECT u.table_id, u.column_name FROM unique_keys u
            WHERE NOT EXISTS (
                SELECT 1 FROM unique_keys o
                WHERE o.table_id = u.table_id AND o.slot = u.slot AND o.position > 1)
        ),
        target_keys AS (
            SELECT table_id, 0 AS slot, column_name FROM primary_keys
            UNION ALL
            SELECT table_id, slot, column_name FROM unique_keys
        ),
        target_key_sizes AS (
            SELECT table_id, slot, COUNT(*) AS size FROM target_keys GROUP BY table_id, slot
        ),
        stored_composites AS (
            SELECT DISTINCT p.relationship_id
            FROM pairs p
            JOIN target_keys k
              ON k.table_id = p.target_table_id AND k.column_name = p.target_column
            JOIN target_key_sizes z
              ON z.table_id = k.table_id AND z.slot = k.slot AND z.size = p.size
            GROUP BY p.relationship_id, k.slot, p.size
            HAVING COUNT(DISTINCT p.source_column) = p.size
               AND COUNT(DISTINCT p.target_column) = p.size
        ),
        stored_pairs AS (
            SELECT p.* FROM pairs p
            JOIN stored_composites c ON c.relationship_id = p.relationship_id
        ),
        links_apart AS (
            SELECT l.* FROM links l
            WHERE NOT EXISTS (
                SELECT 1 FROM stored_pairs p
                WHERE p.source_table_id = l.source_table_id
                  AND p.target_table_id = l.target_table_id
                  AND p.source_column = l.source_column AND p.target_column = l.target_column)
        ),
        composites AS (
            SELECT l.source_table_id, l.target_table_id, MIN(l.relationship_id) AS relationship_id
            FROM links_apart l
            JOIN primary_sizes z ON z.table_id = l.target_table_id AND z.size >= 2
            LEFT JOIN primary_keys p
              ON p.table_id = l.target_table_id AND p.column_name = l.target_column
            GROUP BY l.source_table_id, l.target_table_id, z.size
            HAVING COUNT(p.column_name) = z.size AND COUNT(DISTINCT p.column_name) = z.size
        ),
        foreign_keys AS (
            SELECT source_table_id AS table_id, target_table_id, relationship_id,
                   source_column, target_column, position
            FROM stored_pairs
            UNION ALL
            SELECT l.source_table_id, l.target_table_id, c.relationship_id,
                   l.source_column, l.target_column, p.position
            FROM links_apart l
            JOIN composites c
              ON c.source_table_id = l.source_table_id AND c.target_table_id = l.target_table_id
            JOIN primary_keys p
              ON p.table_id = l.target_table_id AND p.column_name = l.target_column
            UNION ALL
            SELECT l.source_table_id, l.target_table_id, l.relationship_id,
                   l.source_column, l.target_column, 1
            FROM links_apart l
            JOIN single_column_keys k
              ON k.table_id = l.target_table_id AND k.column_name = l.target_column
            WHERE NOT EXISTS (
                SELECT 1 FROM composites c
                JOIN primary_keys p ON p.table_id = c.target_table_id
                WHERE c.source_table_id = l.source_table_id
                  AND c.target_table_id = l.target_table_id
                  AND p.column_name = l.target_column)
        ),
        all_keys AS (
            SELECT table_id, 0 AS slot, 'p' AS kind, CAST(NULL AS TEXT) AS key_name,
                   table_id AS referenced_table_id, position, column_name,
                   CAST(NULL AS TEXT) AS referenced_column
            FROM primary_keys
            UNION ALL
            SELECT table_id, slot, 'u', key_name, table_id, position, column_name, NULL
            FROM unique_keys
            UNION ALL
            SELECT table_id,
                   {FOREIGN_KEY_SLOT} + CAST(DENSE_RANK() OVER (
                       PARTITION BY table_id ORDER BY relationship_id) AS INTEGER),
                   'f', NULL, target_table_id, position, source_column, target_column
            FROM foreign_keys
            UNION ALL
            -- Each registration's key, the pair every table's _meta link matches, and that link.
            SELECT table_id, {UNIQUE_QUERY_NAME_SLOT}, 'u',
                   'uq_registered_tables_table_query_name', table_id, q.position, q.column_name,
                   NULL
            FROM registrations
            CROSS JOIN (VALUES (1, 'domain_id'), (2, 'table_query_name'))
                AS q(position, column_name)
            UNION ALL
            SELECT t.id, {FOREIGN_KEY_SLOT}, 'f', NULL, r.table_id, q.position,
                   q.column_name, q.referenced_column
            FROM served t
            JOIN wanted w ON w.table_id = t.id
            CROSS JOIN registrations r
            CROSS JOIN (VALUES (1, '_domain_', 'domain_id'), (2, '_name_', 'table_query_name'))
                AS q(position, column_name, referenced_column)
            WHERE t.domain_id <> 'meta'
        )
        SELECT CAST(k.table_id * {KEY_SLOTS} + k.slot AS TEXT) || ':' || CAST(k.position AS TEXT)
                   AS id,
               k.table_id * {KEY_SLOTS} + k.slot AS key_id, k.kind, k.key_name, k.table_id,
               t.schema_name, t.table_name, k.referenced_table_id,
               r.schema_name AS referenced_schema_name, r.table_name AS referenced_table_name,
               k.position, k.column_name,
               COALESCE({registered_column_sql_name("c")}, k.column_name) AS column_sql_name,
               k.referenced_column,
               COALESCE({registered_column_sql_name("rc")}, k.referenced_column)
                   AS referenced_column_sql_name
        FROM all_keys k
        JOIN tables t ON t.table_id = k.table_id
        JOIN tables r ON r.table_id = k.referenced_table_id
        LEFT JOIN {_COLUMNS_OF_TABLES} c
          ON c.table_id = k.table_id AND c.column_name = k.column_name
        LEFT JOIN {_COLUMNS_OF_TABLES} rc
          ON rc.table_id = k.referenced_table_id AND rc.column_name = k.referenced_column
        WHERE (c.id IS NOT NULL OR k.column_name IN {SERVED_COLUMN_NAMES})
          AND {asked}
    """


def _system_domains_sql() -> str:
    """The system domains as a SQL list: exempt from the REQ-609 steward gate (REQ-2219, amended
    2026-11-23)."""
    from provisa.core.db import SEEDED_DOMAIN_IDS
    from provisa.core.domain_policy import INTERNAL_DOMAIN_IDS

    ids = sorted(SEEDED_DOMAIN_IDS | {""} | frozenset(INTERNAL_DOMAIN_IDS))
    return ", ".join("'" + i.replace("'", "''") + "'" for i in ids)


_META_TABLE_VIEWS: dict[str, str] = {
    # REQ-1373/1377: the tag registry and its assignments as queryable metadata, so
    # governance reporting (e.g. expiring deprecations) runs through the governed pipeline.
    # applies_to and tenant_id are CAST to TEXT: the system-tag branches supply applies_to
    # as a string literal and tenant_id as a bare NULL, and PG's pairwise UNION resolution
    # types those as text — refusing to match the table's JSONB/UUID columns. The casts
    # make every branch text, the same shape SQLite (JSON/UUID-as-TEXT) already returns.
    # REQ-2268: a tag is named by its id. name is the last column, so CREATE OR REPLACE takes it.
    "tags": f"""
        CREATE OR REPLACE VIEW tags_meta AS
        {_system_tag_rows_sql()}
        UNION ALL
        SELECT id, description, CAST(applies_to AS TEXT) AS applies_to, is_system,
               FALSE AS derived, reason_policy, expires_policy, param_policy,
               CAST(tenant_id AS TEXT) AS tenant_id,
               id AS name
        FROM tags
        WHERE NOT retired
    """,
    # REQ-1443: derived tags are computed, never assigned, so they have no rows in
    # tag_assignments and cannot be unioned into it — a governance query that treats a
    # derivation as an assignment would offer the operator an unassign that does nothing.
    # They get their own view, whose WHERE clauses restate provisa.core.derived_tags.
    "derived_tags": f"""
        CREATE OR REPLACE VIEW derived_tags AS
        SELECT rt.modeling_role AS tag_id, 'table' AS object_type, rt.source_id,
               rt.id AS table_id, rt.table_name, rt.domain_id,
               'table:' || CAST(rt.id AS TEXT) AS object_key,
               CAST(rt.tenant_id AS TEXT) AS tenant_id
        FROM registered_tables rt
        WHERE rt.modeling_role IN ('fact', 'dimension') AND NOT rt.retired AND NOT rt.withdrawn AND rt.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
        UNION ALL
        SELECT 'data_quality', 'table', rt.source_id, rt.id, rt.table_name, rt.domain_id,
               'table:' || CAST(rt.id AS TEXT), CAST(rt.tenant_id AS TEXT)
        FROM registered_tables rt
        JOIN sources s ON s.id = rt.source_id
        WHERE s.type IN ({_CHECKER_TYPES_SQL}) AND rt.dq_contract IS NOT NULL
              AND NOT rt.retired AND NOT rt.withdrawn AND rt.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
        UNION ALL
        SELECT {_GENERATED_TAG_SQL}, 'table', rt.source_id, rt.id, rt.table_name, rt.domain_id,
               'table:' || CAST(rt.id AS TEXT), CAST(rt.tenant_id AS TEXT)
        FROM registered_tables rt
        WHERE rt.generated_kind IN ({_TAGGED_KINDS_SQL})
              AND NOT rt.retired AND NOT rt.withdrawn AND rt.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
        UNION ALL
        SELECT '{PARAMETERIZED}', 'table', rt.source_id, rt.id, rt.table_name, rt.domain_id,
               'table:' || CAST(rt.id AS TEXT), CAST(rt.tenant_id AS TEXT)
        FROM registered_tables rt
        WHERE {_requires_parameters_sql("rt")}
              AND NOT rt.retired AND NOT rt.withdrawn AND rt.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
    """,
    # REQ-1443 clause 10: a checker table's rules, one row per check of its contract in the order
    # authored -- parsed once at registration (provisa.dq.registration) and stored on the table.
    "dq_rules": """
        CREATE OR REPLACE VIEW dq_rules AS
        SELECT CAST(rt.id AS TEXT) || ':' || CAST(r.position AS TEXT) AS id,
               rt.id AS table_id, rt.domain_id, s.type AS checker, r.position,
               r.rule ->> 'column_name' AS column_name,
               r.rule ->> 'check_type' AS check_type,
               r.rule ->> 'definition' AS definition,
               rt.tenant_id
        FROM registered_tables rt
        JOIN sources s ON s.id = rt.source_id
        CROSS JOIN LATERAL jsonb_array_elements(rt.dq_rules) WITH ORDINALITY AS r(rule, position)
        WHERE rt.dq_rules IS NOT NULL AND NOT rt.retired AND NOT rt.withdrawn AND rt.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)
    """,
    # REQ-2091: every sensitive column's coverage by a fake, with the latest adequacy checks.
    "sensitive_coverage": _sensitive_coverage_sql(),
    # REQ-2126: a data product's links to the rest of the model, one row per product, target and
    # kind.
    # REQ-2126: each table's nearest physical inputs; internal, read by the views below and by
    # provisa.lineage.inputs. Registered in no catalog.
    "table_inputs": _table_inputs_sql(),
    "data_product_edges": _data_product_edges_sql(),
    # REQ-2188: the governed metrics, named metric_definitions because ops already has a "metrics"
    # table (OTel points) and the catalog's descriptions are keyed by table name. The role list
    # (visible_to) is a governance column, so a reader without view_governance does not see it.
    "metric_definitions": """
        CREATE OR REPLACE VIEW metric_definitions AS
        SELECT name, expression, datatype, description, ai_context, visible_to, from_fact
        FROM metrics
        WHERE NOT retired
    """,
    # REQ-2125: product_id is the tagged data product, when the object is one. REQ-1375: domain_id is
    # the tagged domain, when the object is one.
    # REQ-2208: each object a tag may be on, with what a row about it is read by; read by
    # tag_assignments and tag_expiry.
    "tag_objects": _tag_objects_sql(),
    "tag_assignments": f"""
        CREATE OR REPLACE VIEW tag_assignments_meta AS
        SELECT ta.id, ta.tag_id, ta.base_tag_id, ta.object_type, ta.source_id, ta.table_id,
               ta.column_name, ta.relationship_id, ta.command_name, ta.object_key, ta.reason,
               ta.expires_on,
               -- the column identity the tag graph joins on, shared with
               -- table_columns and glossary_term_refs. NULL for a non-column assignment,
               -- which is what makes the join select only the column-level tags.
               CAST(ta.table_id AS TEXT) || ':' || ta.column_name AS column_key,
               ta.tenant_id,
               ta.product_id,
               ta.term_id,  -- the glossary term, when the object is one
               ta.domain_id,  -- the domain, when the object is one
               {_TAGGED_OBJECT_COLUMNS}
        FROM tag_assignments ta
        LEFT JOIN tag_objects o ON o.object_key = ta.object_key
    """,
    # REQ-2145: every tag each column carries, its own and its glossary term's, each saying where
    # it comes from -- computed here, never copied into tag_assignments. natural_language reaches
    # only a text column (REQ-2145, amended 2026-12-21).
    "effective_column_tags": """
        CREATE OR REPLACE VIEW effective_column_tags AS
        SELECT 'column:' || CAST(ta.id AS TEXT) AS id,
               CAST(ta.table_id AS TEXT) || ':' || ta.column_name AS column_key,
               ta.table_id, ta.column_name, ta.tag_id, ta.base_tag_id,
               'column' AS via, CAST(NULL AS INTEGER) AS term_id, CAST(NULL AS TEXT) AS term,
               ta.reason, CAST(ta.tenant_id AS TEXT) AS tenant_id
        FROM tag_assignments ta
        WHERE ta.object_type = 'column'
        UNION ALL
        SELECT 'term:' || CAST(ta.id AS TEXT) || ':' || CAST(r.id AS TEXT),
               CAST(r.table_id AS TEXT) || ':' || r.column_name,
               r.table_id, r.column_name, ta.tag_id, ta.base_tag_id,
               'term', ta.term_id, gt.name, ta.reason, CAST(ta.tenant_id AS TEXT)
        FROM tag_assignments ta
        JOIN glossary_term_refs r ON r.term_id = ta.term_id
        JOIN glossary_terms gt ON gt.id = ta.term_id
        LEFT JOIN table_columns tc ON tc.table_id = r.table_id AND tc.column_name = r.column_name
        WHERE ta.object_type = 'term'
          -- only the tags that reach columns pass to them (provisa.core.term_tags.FLOWING_TAGS)
          AND ta.base_tag_id IN ('pii', 'natural_language')
          -- natural_language only to a text column (provisa.core.term_tags.TEXT_ONLY_TAGS,
          -- provisa.compiler.sql_types.TEXT_TYPES)
          AND (ta.base_tag_id <> 'natural_language'
               OR LOWER(TRIM(SPLIT_PART(tc.data_type, '(', 1))) IN ({text_types}))
          -- only a defined, in-service term governs its columns (provisa.core.term_tags.governs)
          AND COALESCE(TRIM(gt.definition), '') <> '' AND NOT gt.retired
    """.format(text_types=", ".join(sql_literal(t, "postgres") for t in sorted(TEXT_TYPES))),
    # REQ-2268: the junction of the graph's TAGGED edge: one row per table or column and tag on it,
    # with who applied the tag, when and its origin, and the glossary term a column has it through.
    # A column with the tag of its own and through its term has one edge, its own assignment's.
    # A row is read where the tag's assignment is (TAG_ROW_VIEWS): in the object's domains, and one
    # through a term, which says who tagged the term, where the term is read too, as tag_instances.
    # After tag_objects and effective_column_tags, which it reads.
    "tagged": f"""
        CREATE OR REPLACE VIEW tagged AS
        SELECT ta.object_type || ':' || CAST(ta.id AS TEXT) AS id, ta.object_type, ta.table_id,
               CAST(ta.table_id AS TEXT) || ':' || ta.column_name AS column_key,
               ta.tag_id, ta.base_tag_id, ta.decided_by AS applied_by, ta.decided_at AS applied_at,
               ta.tag_origin AS origin, CAST(NULL AS INTEGER) AS term_id,
               CAST(NULL AS TEXT) AS term, ta.object_key,
               {_TAGGED_OBJECT_COLUMNS}
        FROM tag_assignments ta
        LEFT JOIN tag_objects o ON o.object_key = ta.object_key
        WHERE ta.object_type IN ('table', 'column')
        UNION ALL
        SELECT e.id, 'column', e.table_id, e.column_key, e.tag_id, e.base_tag_id,
               ta.decided_by, ta.decided_at, ta.tag_origin, e.term_id, e.term,
               'column:' || e.column_key, o.object_id, o.domain_id,
               o.read_all_domains, o.read_any_domains, t.read_term_domains, o.read_roles
        FROM effective_column_tags e
        JOIN tag_assignments ta
          ON ta.object_type = 'term' AND ta.term_id = e.term_id
         AND ta.base_tag_id = e.base_tag_id
        JOIN tag_objects t ON t.object_key = ta.object_key
        LEFT JOIN tag_objects o ON o.object_key = 'column:' || e.column_key
        WHERE e.via = 'term'
          AND NOT EXISTS (
              SELECT 1 FROM tag_assignments own
              WHERE own.object_type = 'column' AND own.table_id = e.table_id
                AND own.column_name = e.column_name AND own.base_tag_id = e.base_tag_id
          )
    """,
    # REQ-2208 (THE TAGS REPORT): every tag on every object, and every required tag missing from
    # one, with its citation measures and status. A row is read where the table it is about is
    # (META_ROW_SCOPED_VIEWS). After effective_column_tags and derived_tags, which it reads.
    "tag_instances": _tag_instances_sql(),
    # REQ-2208 (decision 2026-11-13): tags, library documents and sections, and objects, connected:
    # each citation with its state, each tag on a document or section, and each path from a section
    # to an object. Read as the tags report is and where the document is (LIBRARY_ROW_VIEWS).
    # After tag_instances, which they read.
    "library_documents": _library_documents_sql(),
    # REQ-2282: each library document's sections, the rows its domains' section tables hold.
    "library_sections": _library_sections_sql(),
    "tag_citations": _tag_citations_sql(),
    "section_tags": _section_tags_sql(),
    "policy_coverage": _policy_coverage_sql(),
    # REQ-1375: the management report — every assignment with a planned end date, with its
    # state derived at query time. expires_on is an ISO date string, so lexicographic
    # comparison with CURRENT_DATE (cast to text) is correct on every dialect.
    "tag_expiry": f"""
        CREATE OR REPLACE VIEW tag_expiry AS
        SELECT ta.id, ta.tag_id, ta.object_type, ta.source_id, ta.table_id, ta.column_name,
               ta.relationship_id, ta.command_name, ta.object_key, ta.reason, ta.expires_on,
               CASE WHEN ta.expires_on < CAST(CURRENT_DATE AS TEXT)
                    THEN 'expired' ELSE 'expiring' END AS status,
               CAST(ta.table_id AS TEXT) || ':' || ta.column_name AS column_key,
               ta.tenant_id,
               {_TAGGED_OBJECT_COLUMNS}
        FROM tag_assignments ta
        LEFT JOIN tag_objects o ON o.object_key = ta.object_key
        WHERE ta.expires_on IS NOT NULL
    """,
    # REQ-2125: dq_contract tells a product's checker members from its output tables, and
    # checked_table_id names the table a checker's contract scans, as the model build resolved
    # it (checker_targets). profiled_table_id names, for a profile result table, the member table
    # it profiles: the
    # profiler names each result <member>_<member id>_profile_<kind> on the member's profiler
    # source (provisa.profiler.schema.result_table_name). Both are last, so an existing view is
    # replaced in place. REQ-2132: latest_outcome and latest_run_at are a checker's latest scan.
    # REQ-1986: requires_parameters states that a read of the table must give a parameter.
    # REQ-2174 (amended 2026-12-17, VIEWS IN GRAPHS): passes_through, for a view; (amended
    # 2026-12-05, PARAMETERIZED TABLES IN GRAPHS): parameterized. Both are conditions of the query a
    # graph opens as (REQ-2136).
    "registered_tables": """
        CREATE OR REPLACE VIEW registered_tables_meta AS
        SELECT rt.id, rt.source_id, rt.domain_id, rt.schema_name, rt.table_name,
               rt.alias, rt.description, rt.cache_ttl, rt.gql_naming_convention,
               rt.watermark_column,
               rt.view_sql, rt.materialize, rt.mv_refresh_interval,
               rt.l1_cluster, rt.l2_cluster, rt.l3_cluster, rt.clusters_computed_at,
               rt.tenant_id,
               rt.dq_contract,
               (SELECT m.id FROM registered_tables m
                WHERE m.profiler_source_id = rt.source_id
                  AND SUBSTR(rt.table_name, 1,
                             LENGTH(m.table_name || '_' || CAST(m.id AS TEXT) || '_profile_'))
                      = m.table_name || '_' || CAST(m.id AS TEXT) || '_profile_')
                   AS profiled_table_id,
               (SELECT c.checked_table_id FROM checker_targets c WHERE c.table_id = rt.id)
                   AS checked_table_id,
               -- The table's class term, NULL when none grounds it.
               rt.class_term_id,
               -- A checker table's latest scan. Last, like the columns above, so an
               -- existing view is replaced in place.
               (SELECT r.outcome FROM checker_latest_runs r WHERE r.table_id = rt.id)
                   AS latest_outcome,
               (SELECT r.scan_time FROM checker_latest_runs r WHERE r.table_id = rt.id)
                   AS latest_run_at,
               -- Whether a read of the table must give a parameter; with one, the
               -- table gives no row count, profile or sample. Which parameters, of what type and
               -- kind, is in table_columns_meta. Last, so the view is replaced in place.
               {requires_parameters} AS requires_parameters,
               -- withdrawn, itself or through its source; who reads its row is the
               -- statement's governance (compiler/stage2: a role holding table registration in
               -- its domain, and no other). Last, so the view is replaced in place.
               (rt.withdrawn OR rt.source_id IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn)) AS withdrawn,
               -- For a view (a __derived__ table), whether every column of it passes a base column through unchanged, by
               -- the model's column lineage (lineage_edges.passthrough), so the view is where none
               -- of its values originates; FALSE for any other table, never NULL, so a condition
               -- on it keeps every base table. Last, so the view is replaced in place.
               CASE WHEN rt.source_id = '{derived}'
                    THEN EXISTS (SELECT 1 FROM table_columns c
                                 WHERE c.table_id = rt.id AND NOT c.retired)
                         AND NOT EXISTS (
                             SELECT 1 FROM table_columns c
                             WHERE c.table_id = rt.id AND NOT c.retired
                               AND NOT {passes_through_c}) ELSE FALSE END AS passes_through,
               -- Whether the table has a parameter, required or not (a column with a native
               -- filter). Last, so the view is replaced in place.
               EXISTS (SELECT 1 FROM table_columns p
                       WHERE p.table_id = rt.id AND p.native_filter_type IS NOT NULL
                         AND NOT p.retired) AS parameterized
        FROM registered_tables rt
        -- A retired table is not listed.
        WHERE NOT rt.retired
    """.replace("{requires_parameters}", _requires_parameters_sql("rt"))
    .replace("{passes_through_c}", _passes_through_sql("c"))
    .replace("{derived}", DERIVED_SOURCE_ID),
    # REQ-2248: the relationships of the model, as registered_tables_meta lists its tables: a
    # retired relationship is not listed, so no retirement column is either.
    # REQ-2248: a retired domain is not listed; its retirement columns are not exposed.
    "domains": """
        CREATE OR REPLACE VIEW domains_meta AS
        SELECT d.id, d.description, d.graphql_alias, d.parent_domain_id, d.org_id,
               d.tenant_id
        FROM domains d
        WHERE NOT d.retired
    """,
    "relationships": """
        CREATE OR REPLACE VIEW relationships_meta AS
        SELECT r.id, r.source_table_id, r.target_table_id, r.source_column, r.target_column,
               r.cardinality, r.materialize, r.refresh_interval, r.target_function_name,
               r.function_arg, r.alias, r.graphql_alias, r.disable_cypher, r.hide_target_meta,
               r.same_entity,
               r.via_table_id, r.via_source_column, r.via_target_column, r.via_type_column,
               r.via_type_value, r.via_label_source,
               r.source_json_key, r.parameters, r.version, r.needs_review,
               r.cypher_type, r.graphql_field,
               r.tenant_id
        FROM relationships r
        WHERE NOT r.retired
    """,
    # REQ-194 (THE NAMES TABLE IS A META TABLE WITH A REPORT): the names table of the last model
    # version built -- one row per model object and surface, the name it has there and the
    # naming problems found in it. A row is read where the table it is about is
    # (META_ROW_SCOPED_VIEWS).
    "model_names": """
        CREATE OR REPLACE VIEW model_names_meta AS
        SELECT object_kind || ':' || object_id || ':' || surface AS id,
               object_kind, object_id, surface, name, physical_name, label, domain_id,
               table_id, is_alias, warnings, prime_term, prime_term_ontology_name
        FROM model_names
    """,
    # REQ-1443 clause 10: a source's identity and type only -- the checker dialect a data-quality
    # table's rules are parsed with. Its connection settings stay out of the catalog.
    "sources": """
        CREATE OR REPLACE VIEW sources_meta AS
        SELECT id, type FROM sources WHERE NOT retired
    """,
    # REQ-2125: one row per data product, its own fields only. Everything one-to-many about a
    # product -- members, commands, tags, terms, profiles -- is reached through meta-domain
    # relationships (provisa.api._meta_seed), never flattened or counted here.
    "data_products": """
        CREATE OR REPLACE VIEW data_products_meta AS
        SELECT id, domain_id, name, team_role, purpose, limitations, usage,
               version, status, status_reason, retire_on, successor_id, support,
               support_contact, custom_properties,
               -- when the product was created; last, so the view is replaced in place.
               created_at
        FROM data_products
    """,
    # REQ-2219 (amended 2026-11-24, per REQ-2125): who owns or stewards an object is no column of
    # its view. Each kind has its own view, one row per object and principal, computed from
    # object_owners, and its object reaches it by a meta relationship (provisa.api._meta_seed).
    # Amended 2026-11-24: the principals its field names, people and roles as entered (named),
    # beside the people a named role expands to; rights come from holds alone.
    "data_product_owners": """
        CREATE OR REPLACE VIEW data_product_owners_meta AS
        SELECT object_id || ':' || principal_kind || ':' || principal AS id, object_id AS product_id,
               principal, principal_kind, named, holds
        FROM object_owners WHERE object_kind = 'data_product'
    """,
    "domain_stewards": """
        CREATE OR REPLACE VIEW domain_stewards_meta AS
        SELECT object_id || ':' || principal_kind || ':' || principal AS id, object_id AS domain_id,
               principal, principal_kind, named, holds
        FROM object_owners WHERE object_kind = 'domain'
    """,
    "relationship_owners": """
        CREATE OR REPLACE VIEW relationship_owners_meta AS
        SELECT object_id || ':' || principal_kind || ':' || principal AS id, object_id AS relationship_id,
               principal, principal_kind, named, holds
        FROM object_owners WHERE object_kind = 'relationship'
    """,
    # REQ-1986: the parameter_* columns state a parameter's limits.
    # REQ-2174 (amended 2026-12-17, VIEWS IN GRAPHS): passes_through, for a view's column.
    "table_columns": """
        CREATE OR REPLACE VIEW table_columns_meta AS
        SELECT tc.id, tc.table_id, tc.domain_id, tc.column_name,
               -- the stable column identity the glossary binds to, and the join key of
               -- the registered glossary_term_refs -> table_columns edge (relationships is
               -- single-column, and table_columns.id is replaced wholesale by the table upsert).
               CAST(tc.table_id AS TEXT) || ':' || tc.column_name AS column_key,
               tc.data_type, tc.is_primary_key,
               tc.alias, tc.description, tc.path, tc.scope,
               tc.masks,
               tc.native_filter_type, tc.is_foreign_key, tc.is_alternate_key,
               tc.object_fields,
               tc.visible_to,
               tc.tenant_id,
               -- A parameter's limits, NULL for a column that is not one: whether
               -- the source requires it, whether a steward made it required, either of which
               -- makes it required, and whether it is opaque (an input to the source's call) or
               -- a real column of the table. Last, so the view is replaced in place.
               tc.native_filter_required AS parameter_required_by_source,
               CASE WHEN tc.native_filter_type IS NOT NULL THEN tc.required_by_steward END
                   AS parameter_required_by_steward,
               CASE WHEN tc.native_filter_type IS NOT NULL
                    THEN COALESCE(tc.native_filter_required, FALSE) OR tc.required_by_steward END
                   AS parameter_required,
               CASE WHEN tc.native_filter_type IS NOT NULL
                    THEN tc.native_filter_type NOT IN ({real_column_kinds}) END
                   AS parameter_opaque,
               -- For a view's (a __derived__ table's) column, whether it passes a base column through unchanged, by the
               -- model's column lineage (lineage_edges.passthrough); FALSE for a column of any
               -- other table, never NULL, so a condition on it keeps every base column. Last, so
               -- the view is replaced in place.
               CASE WHEN rt.source_id = '{derived}' THEN {passes_through_tc} ELSE FALSE END
                   AS passes_through
        -- registered_tables first: schema.sql locks it before table_columns (lock order).
        -- A withdrawn or retired table's columns are not listed, nor a retired column.
        FROM registered_tables rt
        JOIN table_columns tc ON tc.table_id = rt.id
        WHERE NOT rt.retired AND NOT rt.withdrawn AND rt.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn) AND NOT tc.retired
    """.replace("{real_column_kinds}", _real_column_kinds_sql())
    .replace("{passes_through_tc}", _passes_through_sql("tc"))
    .replace("{derived}", DERIVED_SOURCE_ID),
    # REQ-2080: description is the last column, so an existing view is replaced in place.
    "roles": """
        CREATE OR REPLACE VIEW roles_meta AS
        SELECT id, org_id,
               capabilities,
               tenant_id,
               'meta' AS domain_id,
               description
        FROM roles
    """,
    # REQ-2153: the names of every listed column, for the catalog of a reader outside its domain --
    # names only, by construction; what a reader reaches is in registered_tables/table_columns.
    "listed_names": """
        CREATE OR REPLACE VIEW listed_names AS
        SELECT CAST(tc.table_id AS TEXT) || ':' || tc.column_name AS id,
               rt.domain_id AS listed_domain, rt.table_name, tc.column_name,
               'meta' AS domain_id
        FROM registered_tables rt
        JOIN table_columns tc ON tc.table_id = rt.id
        WHERE tc.scope = 'listed' AND NOT rt.retired AND NOT rt.withdrawn AND rt.source_id NOT IN (SELECT ws.id FROM sources ws WHERE ws.withdrawn) AND NOT tc.retired
    """,
    # REQ-2155: a role's parents, one row per (role, parent), in declared order.
    "roles_parents": """
        CREATE OR REPLACE VIEW roles_parents AS
        SELECT r.id || ':' || p.parent_role_id AS id,
               r.id AS role_id, p.parent_role_id, p.position::int AS position,
               'meta' AS domain_id
        FROM roles r
        CROSS JOIN LATERAL jsonb_array_elements_text(r.parents)
            WITH ORDINALITY AS p(parent_role_id, position)
    """,
    "roles_domain_access": """
        CREATE OR REPLACE VIEW roles_domain_access AS
        SELECT r.id || ':' || d.id AS id,
               r.id AS role_id, 'meta' AS domain_id, d.id AS accessed_domain_id
        FROM roles r
        CROSS JOIN domains d
        WHERE d.id <> '' AND NOT d.retired
    """,
    "tracked_webhooks": """
        CREATE OR REPLACE VIEW tracked_webhooks_meta AS
        SELECT id, name, url, method, timeout_ms, returns, kind,
               inline_return_type,
               arguments,
               visible_to,
               domain_id, description, created_at, updated_at,
               (hints->>'deterministic')::boolean AS deterministic,
               (hints->>'idempotent')::boolean AS idempotent,
               (hints->>'reversible')::boolean AS reversible,
               (hints->>'reaches_outside')::boolean AS reaches_outside
        FROM tracked_webhooks
    """,
    "tracked_functions": """
        CREATE OR REPLACE VIEW tracked_functions_meta AS
        SELECT id, name, source_id, schema_name, function_name, returns, kind,
               arguments,
               return_schema,
               visible_to,
               domain_id, description, created_at, updated_at,
               (hints->>'deterministic')::boolean AS deterministic,
               (hints->>'idempotent')::boolean AS idempotent,
               (hints->>'reversible')::boolean AS reversible,
               (hints->>'reaches_outside')::boolean AS reaches_outside
        FROM tracked_functions
    """,
    # REQ-1634: data-product membership, many-to-many: one row per product and member table, and
    # one per product and member command.
    "data_product_tables": """
        CREATE OR REPLACE VIEW data_product_tables_meta AS
        SELECT product_id, table_id FROM data_product_tables
    """,
    "data_product_commands": """
        CREATE OR REPLACE VIEW data_product_commands_meta AS
        SELECT product_id, command_name FROM data_product_commands
    """,
    # REQ-2190: what pgwire's catalog presents that the views above do not list. SQL alone serves
    # these (security.rights.SQL_ONLY_TABLES), and a role reads their rows as it reads
    # table_columns_meta's (security.rights.META_ROW_SCOPED_VIEWS).
    "table_details": _table_details_sql(),
    "column_details": _column_details_sql(),
    **CATALOG_BASE_VIEWS,
    **CATALOG_COLUMN_VIEWS,
    "table_keys": _table_keys_sql(),
    **CATALOG_KEY_VIEWS,
    # REQ-2190: meta is a superset of pg_catalog and information_schema, each relation a view.
    **CATALOG_VIEWS,
}

# REQ-884: Internal operational/observability logs exposed as first-class tables in
# the built-in ``ops`` domain, so telemetry is queryable through the governed pipeline
# (pgwire/SQL/GraphQL/Cypher) under role + domain access control — not only via the
# Python export path or raw control-plane JDBC, which bypass governance.
#
# Registry: to expose another internal log, add one ``source_table -> exposed_view``
# entry here plus its view DDL in ``_OPS_LOG_TABLE_VIEWS``. The seed
# (``startup_seed._seed_ops_domain``) and catalog population handle the rest — no new
# subsystem. The encrypted ``query_text_enc`` column is deliberately NOT exposed; its
# plaintext is only reachable via the authorised admin decrypt path (REQ-689).
_OPS_LOG_TABLE_ALIAS: dict[str, str] = {
    "query_audit_log": "query_audit_log_ops",
    "query_audit_gap": "query_audit_gap_ops",
    "replica_build_log": "replica_build_log_ops",
    "sla_breach_log": "sla_breach_log_ops",
    # REQ-2216: ops.requests -- one row per request, over the creation-request queue.
    "requests": "requests_ops",
    # REQ-2219: the entitlement store's source rows and its expiry rules, beside ops.requests.
    "entitlements": "entitlements_ops",
    "entitlement_expiries": "entitlement_expiries_ops",
}

# An ops log kept in each org schema, by the base table it shows one row per row of: its primary
# key is that table's, and that table's notify trigger (schema.sql) reports its changes on the
# schema's own channel (subscriptions.pg_provider.schema_channel). REQ-2216: ops.requests over
# creation_requests. REQ-2219: ops.entitlements and ops.entitlement_expiries over their tables.
_OPS_LOG_BASE_TABLE: dict[str, str] = {
    "requests": "creation_requests",
    "entitlements": "entitlements",
    "entitlement_expiries": "entitlement_expiries",
}

# REQ-2410: what a report on the statements run reads as the query audit log: every row, and every
# statement whose start is recorded with no outcome (Guaranteed: running, or its process ended
# before the outcome was saved), shown at the time it started with no status or duration.
_STATEMENTS_RUN = """(
            SELECT r.id, r.user_id, r.role_id, r.query_hash, r.table_ids, r.table_names, r.source,
                   r.status_code, r.duration_ms, r.logged_at, r.trace_id, r.route, r.row_count,
                   r.route_reason, r.sources, r.data_age, r.region, r.model_stamp, r.model_commit,
                   r.enforced, r.as_of, r.as_recorded, r.stage, 'recorded' AS outcome,
                   r.bytes_sent
            FROM query_audit_log r
            UNION ALL
            SELECT s.id, s.user_id, s.role_id, s.query_hash, s.table_ids, s.table_names, s.source,
                   NULL, NULL, s.started_at, s.trace_id, NULL, NULL,
                   NULL, NULL, NULL, s.region, s.model_stamp, NULL,
                   NULL, NULL, NULL, NULL, 'unknown',
                   NULL
            FROM query_audit_start s
            WHERE NOT EXISTS (SELECT 1 FROM query_audit_log o WHERE o.id = s.id)
        )"""

_OPS_LOG_TABLE_VIEWS: dict[str, str] = {
    "query_audit_log": f"""
        CREATE OR REPLACE VIEW query_audit_log_ops AS
        SELECT q.id, q.user_id, ud.display_name AS user_name, q.role_id, q.query_hash,
               q.table_ids, q.table_names, q.source, q.status_code, q.duration_ms, q.logged_at,
               q.route, q.row_count, q.route_reason, q.sources, q.data_age, q.region,
               q.model_stamp, q.model_commit, q.enforced,
               -- The statement's time travel: last, so an existing view is replaced in place.
               q.as_of, q.as_recorded,
               -- The environment's stage when the statement ran; appended last for the
               -- same reason.
               q.stage,
               -- Recorded, or unknown; last for the same reason.
               q.outcome,
               -- The bytes of the answer sent to the caller; last for the same reason.
               q.bytes_sent
        FROM {_STATEMENTS_RUN} q
        LEFT JOIN user_directory ud ON ud.user_id = q.user_id
    """,
    # REQ-2410: every period the log lacks records for, and how many (Best effort).
    "query_audit_gap": """
        CREATE OR REPLACE VIEW query_audit_gap_ops AS
        SELECT g.id, g.region, g.started_at, g.ended_at, g.missing, g.recorded_at
        FROM query_audit_gap g
    """,
    # Every replica build that ended, completed or failed: its last builds a replica
    # (federation/replica_state.REPLICA_BUILD_LOG_KEEP).
    "replica_build_log": """
        CREATE OR REPLACE VIEW replica_build_log_ops AS
        SELECT l.id, l.source_id, l.schema_name, l.table_name, l.started_at, l.finished_at,
               l.outcome, l.method, l.rows_copied, l.error_code, l.error_message
        FROM replica_build_log l
    """,
    # REQ-506: every service-level breach, open (resolved_at empty) or closed, opened by the
    # scheduled evaluation (audit/sla_monitor.py).
    "sla_breach_log": """
        CREATE OR REPLACE VIEW sla_breach_log_ops AS
        SELECT b.id, b.kind, b.observed, b.last_observed, b.limit_value, b.window_start,
               b.window_end, b.started_at, b.last_seen_at, b.resolved_at
        FROM sla_breach_log b
    """,
    # REQ-2216, REQ-2215, REQ-2217: one row per request -- what was asked, by whom, the
    # environment it is for, the roles it is addressed to and their members as resolved when it
    # was raised (and the roles none could be resolved for), its state, the decision, who decided
    # and when. A workflow tool subscribes to it: a request raised is an insert, decided an update.
    "requests": """
        CREATE OR REPLACE VIEW requests_ops AS
        SELECT r.id, r.request_type, r.capability, r.payload, r.requested_by,
               rq.display_name AS requested_by_name, r.environment, r.addressed_roles,
               r.addressed_members, r.unresolved_roles, r.status AS state, r.approvals,
               r.required_approvals,
               CASE r.status WHEN 'executed' THEN 'approved' WHEN 'rejected' THEN 'rejected'
               END AS decision,
               r.rejection_reason AS decision_reason, r.resolved_by AS decided_by,
               rd.display_name AS decided_by_name, r.resolved_at AS decided_at, r.created_at
        FROM creation_requests r
        LEFT JOIN user_directory rq ON rq.user_id = r.requested_by
        LEFT JOIN user_directory rd ON rd.user_id = r.resolved_by
    """,
    # REQ-2219: every source row of the entitlement store, as recorded now, with its valid period.
    # Rows are append-only and carry no valid-to: a row's valid_to is the next row's valid_from for
    # the same source, person, role, kind and capability, in the order entitlements.history reads
    # them (valid_from, recorded_at, id); empty while no row follows it. A removed row ends its key.
    "entitlements": """
        CREATE OR REPLACE VIEW entitlements_ops AS
        SELECT e.id, e.source, e.principal, pd.display_name AS principal_name, e.role_id, e.kind,
               e.capability, e.identifiers, e.removed, e.reason, e.set_by,
               sd.display_name AS set_by_name, e.valid_from,
               LEAD(e.valid_from) OVER (
                   PARTITION BY e.source, e.principal, e.role_id, e.kind, e.capability
                   ORDER BY e.valid_from, e.recorded_at, e.id
               ) AS valid_to,
               e.recorded_at
        FROM entitlements e
        LEFT JOIN user_directory pd ON pd.user_id = e.principal
        LEFT JOIN user_directory sd ON sd.user_id = e.set_by
        WHERE e.recorded_at <= now()
    """,
    # REQ-2219: every version of every expiry rule on a person's grant, as recorded now: a rule
    # created, changed or removed is a new row, so a subscriber sees each. valid_to as above, per
    # person, role and rule key.
    "entitlement_expiries": """
        CREATE OR REPLACE VIEW entitlement_expiries_ops AS
        SELECT x.id, x.rule_key, x.principal, pd.display_name AS principal_name, x.role_id,
               x.list_kind, x.ends_at, x.ends, x.removed, x.reason, x.set_by,
               sd.display_name AS set_by_name, x.valid_from,
               LEAD(x.valid_from) OVER (
                   PARTITION BY x.principal, x.role_id, x.rule_key
                   ORDER BY x.valid_from, x.recorded_at, x.id
               ) AS valid_to,
               x.recorded_at
        FROM entitlement_expiries x
        LEFT JOIN user_directory pd ON pd.user_id = x.principal
        LEFT JOIN user_directory sd ON sd.user_id = x.set_by
        WHERE x.recorded_at <= now()
    """,
}


# REQ-1386: helper view unnesting query_audit_log.table_ids (JSONB, AUDIT_SCHEMA_SQL) to one row
# per (audit row, table id) -- the join spine for the report views below. Not registered in the
# catalog -- internal only.
def _ops_table_usage_ddl() -> str:
    return f"""CREATE OR REPLACE VIEW ops_table_usage AS
        SELECT q.id, q.user_id, q.role_id, q.source,
               q.status_code, q.duration_ms, q.logged_at,
               CAST(j.elem AS BIGINT) AS table_id
        FROM {_STATEMENTS_RUN} q,
             jsonb_array_elements_text(q.table_ids) AS j(elem)
        """


# REQ-1386: management/operations report views in the built-in ``ops`` domain.
# Each is registered as a first-class ops-domain table (source ``provisa-admin``)
# by ``startup_seed._seed_ops_domain`` — always seeded on install, not demo data.
# Every view exposes an ``id`` column (its primary key at registration time).
# Table-level granularity throughout: the audit log records table_ids and the
# query text is encrypted (REQ-689), so element-level usage, masking outcome,
# and denying-rule id await the REQ-1386 log-write prerequisites.
def _judgment_review_sql() -> str:
    """REQ-2094: every finding of the review queue, joined to its judgment's why -- what was
    relied on, what for, the bases cited, the review-by date, who decided it and when -- and to
    the domain of the table it is on, so audit evidence is queried under role and domain access."""

    def why(field: str) -> str:
        return (
            "CASE f.object_type"
            f" WHEN 'column' THEN tc.fake_why ->> '{field}'"
            f" WHEN 'mask_entry' THEN tc.masks -> CAST(SPLIT_PART(f.object_key, '#', 2) AS INTEGER)"
            f" -> 'why' ->> '{field}'"
            f" WHEN 'row_rule' THEN rr.why ->> '{field}'"
            f" WHEN 'write_grant' THEN wg.why ->> '{field}' END"
        )

    return f"""
        CREATE OR REPLACE VIEW judgment_review AS
        SELECT f.id, f.object_type, f.object_key, f.judgment, f.category, f.finding,
               CAST(f.observed AS TEXT) AS observed, f.first_seen, f.last_seen,
               f.resolved_at, f.resolved_by, f.resolution,
               CASE WHEN f.object_type = 'tag_assignment' THEN ta.reason
                    ELSE {why("reason")} END AS reason,
               CASE WHEN f.object_type = 'tag_assignment' THEN ta.purpose
                    WHEN f.object_type = 'row_rule' THEN rr.description
                    ELSE {why("purpose")} END AS purpose,
               CASE WHEN f.object_type = 'tag_assignment' THEN CAST(ta.bases AS TEXT)
                    ELSE {why("bases")} END AS bases,
               CASE WHEN f.object_type = 'tag_assignment' THEN ta.review_on
                    ELSE {why("review_on")} END AS review_on,
               CASE WHEN f.object_type = 'tag_assignment' THEN ta.decided_by
                    ELSE {why("decided_by")} END AS decided_by,
               CASE WHEN f.object_type = 'tag_assignment' THEN CAST(ta.decided_at AS TEXT)
                    ELSE {why("decided_at")} END AS decided_at,
               rt.domain_id
        FROM judgment_findings f
        LEFT JOIN tag_assignments ta
          ON f.object_type = 'tag_assignment' AND ta.base_tag_id || '@' || ta.object_key = f.object_key
        LEFT JOIN {_COLUMNS_OF_TABLES} tc
          ON f.object_type IN ('column', 'mask_entry')
         AND CAST(tc.table_id AS TEXT) || ':' || tc.column_name = SPLIT_PART(f.object_key, '#', 1)
        LEFT JOIN rls_rules rr
          ON f.object_type = 'row_rule' AND CAST(rr.id AS TEXT) = f.object_key
        LEFT JOIN table_write_grants wg
          ON f.object_type = 'write_grant' AND CAST(wg.id AS TEXT) = f.object_key
        LEFT JOIN registered_tables rt
          ON rt.id = COALESCE(ta.table_id, tc.table_id, rr.table_id, wg.table_id)
    """


def _usage_by_principal_ddl() -> str:
    """REQ-1174 (USAGE BY PRINCIPAL): what each principal was answered, by data product, surface and
    day -- statements, rows and bytes -- summed from the query audit log, the one record of a
    statement, which every server of the region writes to.

    A statement counts once for each product it reads: two tables of one product are one statement
    of it, and one reading two products counts whole under each. One reading no product has a row
    with no product. A product is read through its tables and its commands, as its members are now.
    Only an answer served counts (``bytes_sent`` is NULL on a row that has none of its own). The
    day is UTC's, so every server and engine says the same one.

    ``id`` is a digest of the row's group under the model's own secret (``usage_row_key``): the same
    on every server, and nothing of the group can be read from it or tested against it, for a role
    may read ``id`` and not the principal or the product. MD5: every engine has it, and under a
    secret none of its collisions can be made."""
    day = "SUBSTR(CAST(q.logged_at AT TIME ZONE 'UTC' AS TEXT), 1, 10)"
    return f"""
        CREATE OR REPLACE VIEW usage_by_principal AS
        SELECT MD5((SELECT k.key FROM usage_row_key k) || ':'
                   || s.day || ':' || s.source || ':' || COALESCE(s.stage, '') || ':'
                   -- its length keeps an id holding ':' apart from the user's
                   || COALESCE(CAST(LENGTH(s.product_id) AS TEXT) || ':' || s.product_id, '')
                   || ':' || s.user_id) AS id,
               s.day, s.user_id, MAX(ud.display_name) AS user_name, s.product_id, s.source, s.stage,
               COUNT(*) AS query_count,
               CAST(SUM(COALESCE(s.row_count, 0)) AS BIGINT) AS row_count,
               CAST(SUM(s.bytes_sent) AS BIGINT) AS bytes_sent
        FROM (
            SELECT {day} AS day, q.user_id, p.product_id, q.source, q.stage, q.row_count,
                   q.bytes_sent
            FROM query_audit_log q
            LEFT JOIN (
                SELECT u.id AS audit_id, t.product_id
                FROM ops_table_usage u
                JOIN data_product_tables t ON t.table_id = u.table_id
                UNION
                SELECT c.id, d.product_id
                FROM query_audit_log c
                JOIN data_product_commands d
                  ON d.command_name = c.enforced -> 'command' ->> 'name'
            ) p ON p.audit_id = q.id
            WHERE q.bytes_sent IS NOT NULL
        ) s
        LEFT JOIN user_directory ud ON ud.user_id = s.user_id
        GROUP BY s.day, s.user_id, s.product_id, s.source, s.stage
    """


_OPS_REPORT_VIEWS: dict[str, str] = {
    # Query count and distinct consumers per registered table; never-queried
    # tables surface with query_count = 0 (deprecation candidates).
    "usage_ranking": """
        CREATE OR REPLACE VIEW usage_ranking AS
        SELECT rt.id AS id, rt.source_id, rt.domain_id,
               rt.schema_name, rt.table_name,
               COUNT(u.id) AS query_count,
               COUNT(DISTINCT u.user_id) AS distinct_users,
               MAX(u.logged_at) AS last_queried_at
        FROM registered_tables rt
        LEFT JOIN ops_table_usage u ON u.table_id = rt.id
        GROUP BY rt.id, rt.source_id, rt.domain_id,
                 rt.schema_name, rt.table_name
    """,
    # One row per access to a table carrying (or containing a column carrying)
    # the 'deprecated' system tag — the consumers blocking safe removal.
    "deprecated_usage": """
        CREATE OR REPLACE VIEW deprecated_usage AS
        SELECT CAST(u.id AS TEXT) || ':' || CAST(ta.id AS TEXT) AS id,
               u.table_id, rt.table_name, rt.domain_id,
               ta.object_type, ta.column_name, ta.reason, ta.expires_on,
               u.user_id, ud.display_name AS user_name, u.role_id, u.source, u.logged_at
        FROM ops_table_usage u
        JOIN tag_assignments ta
          ON ta.table_id = u.table_id AND ta.tag_id = 'deprecated'
        JOIN registered_tables rt ON rt.id = u.table_id
        LEFT JOIN user_directory ud ON ud.user_id = u.user_id
    """,
    # One row per access to a table carrying (or containing a column carrying)
    # the 'pii' system tag: who, under which role, over which surface.
    # REQ-2094: the review queue joined to each judgment's why, as audit evidence.
    "judgment_review": _judgment_review_sql(),
    "pii_access": """
        CREATE OR REPLACE VIEW pii_access AS
        SELECT CAST(u.id AS TEXT) || ':' || ta.id AS id,
               u.table_id, rt.table_name, rt.domain_id,
               ta.object_type, ta.column_name AS pii_column,
               u.user_id, ud.display_name AS user_name, u.role_id, u.source, u.status_code,
               u.logged_at
        FROM ops_table_usage u
        JOIN (
            SELECT CAST(id AS TEXT) AS id, table_id, object_type, column_name
            FROM tag_assignments
            WHERE tag_id = 'pii' AND table_id IS NOT NULL
            -- a column carries pii through its glossary term too
            UNION ALL
            SELECT CAST(t.id AS TEXT) || ':' || r.column_name, r.table_id, t.object_type,
                   r.column_name
            FROM tag_assignments t
            JOIN glossary_term_refs r ON r.term_id = t.term_id
            JOIN glossary_terms gt ON gt.id = t.term_id
            WHERE t.object_type = 'term' AND t.base_tag_id = 'pii'
              AND COALESCE(TRIM(gt.definition), '') <> '' AND NOT gt.retired
        ) ta ON ta.table_id = u.table_id
        JOIN registered_tables rt ON rt.id = u.table_id
        LEFT JOIN user_directory ud ON ud.user_id = u.user_id
    """,
    # Access attempts rejected by governance (401 unauthenticated / 403 denied).
    "policy_denials": """
        CREATE OR REPLACE VIEW policy_denials AS
        SELECT q.id, q.user_id, ud.display_name AS user_name, q.role_id, q.query_hash, q.table_ids,
               q.source, q.status_code, q.duration_ms, q.logged_at,
               -- Filter and group denials by the environment's stage. Last, so an
               -- existing view is replaced in place.
               q.stage
        FROM query_audit_log q
        LEFT JOIN user_directory ud ON ud.user_id = q.user_id
        WHERE q.status_code IN (401, 403)
    """,
    # Daily traffic per protocol surface (the audit log's ``source`` column), per stage (REQ-2261).
    # The id names the stage too, so a day split across a stage change keeps one row per stage;
    # a row from a deployment without a control plane records no stage (NULL), and the id must
    # still be a non-NULL key, hence the COALESCE in the id alone -- the column stays NULL.
    # REQ-1910: one row per statement Provisa executed — the audit row, which is the one home of
    # a statement's user, role, transport (``source``), route, rows, outcome and duration. A statement over
    # several tables names its first registered table (lowest id) and counts them; the full set is
    # ops_table_usage. ``trace_id`` joins to ops ``traces`` (the request's record: stage timings,
    # route, engine, cache result, rows). The statement text is encrypted (REQ-689) and is not a
    # column: it is read per statement through GET /admin/audit/queries/{id}/text.
    "queries": f"""
        CREATE OR REPLACE VIEW queries AS
        SELECT q.id AS id, q.trace_id, q.logged_at, q.duration_ms, q.status_code,
               q.user_id, q.role_id, q.source, q.route, q.row_count, q.query_hash,
               q.region,
               t.table_id, rt.table_name, rt.domain_id, t.table_count,
               q.stage,  -- last, so an existing view is replaced in place
               q.outcome  -- recorded, or unknown; last for the same reason
        FROM {_STATEMENTS_RUN} q
        LEFT JOIN (SELECT u.id AS audit_id, MIN(u.table_id) AS table_id,
                          COUNT(*) AS table_count
                   FROM ops_table_usage u
                   GROUP BY u.id) t ON t.audit_id = q.id
        LEFT JOIN registered_tables rt ON rt.id = t.table_id
    """,
    "surface_mix": f"""
        CREATE OR REPLACE VIEW surface_mix AS
        SELECT source || ':' || SUBSTR(CAST(logged_at AS TEXT), 1, 10)
                   || ':' || COALESCE(stage, '') AS id,
               source, SUBSTR(CAST(logged_at AS TEXT), 1, 10) AS day,
               COUNT(*) AS query_count,
               COUNT(DISTINCT user_id) AS distinct_users,
               stage
        FROM {_STATEMENTS_RUN} q
        GROUP BY source, SUBSTR(CAST(logged_at AS TEXT), 1, 10), stage
    """,
    "usage_by_principal": _usage_by_principal_ddl(),
    # Daily latency/error profile per protocol surface. Portable aggregates only
    # (percentile_cont is PG-only); p95 arrives with the REQ-1386 rollup tables.
    "query_health": f"""
        CREATE OR REPLACE VIEW query_health AS
        SELECT source || ':' || SUBSTR(CAST(logged_at AS TEXT), 1, 10)
                   || ':' || COALESCE(stage, '') AS id,
               source, SUBSTR(CAST(logged_at AS TEXT), 1, 10) AS day,
               COUNT(*) AS query_count,
               SUM(CASE WHEN status_code >= 400 THEN 1 ELSE 0 END) AS error_count,
               AVG(duration_ms) AS avg_duration_ms,
               MAX(duration_ms) AS max_duration_ms,
               stage,
               -- Statements whose outcome is not recorded; last for the same reason.
               SUM(CASE WHEN outcome = 'unknown' THEN 1 ELSE 0 END) AS unknown_count
        FROM {_STATEMENTS_RUN} q
        GROUP BY source, SUBSTR(CAST(logged_at AS TEXT), 1, 10), stage
    """,
    # Governance-completeness gaps: tables/columns missing a description,
    # domains missing a steward (REQ-609 PENDING state).
    "stale_metadata": """
        CREATE OR REPLACE VIEW stale_metadata AS
        SELECT 'table:' || CAST(rt.id AS TEXT) AS id, 'table' AS object_type,
               rt.table_name AS object_name, rt.domain_id,
               'missing_description' AS issue
        FROM registered_tables rt
        WHERE rt.description IS NULL OR rt.description = ''
        UNION ALL
        SELECT 'column:' || CAST(tc.id AS TEXT), 'column',
               rt.table_name || '.' || tc.column_name, rt.domain_id,
               'missing_description'
        FROM registered_tables rt
        JOIN table_columns tc ON tc.table_id = rt.id
        WHERE tc.description IS NULL OR tc.description = ''
        UNION ALL
        SELECT 'domain:' || d.id, 'domain', d.id, d.id,
               'missing_steward'
        FROM domains d
        -- a system domain needs no steward; a domain is stewarded when a person's
        -- domain_steward row names it or a domain above it (object_owners).
        WHERE d.id NOT IN ({system_domains}) AND NOT d.retired AND d.id NOT IN (
            SELECT object_id FROM object_owners WHERE object_kind = 'domain' AND holds
        )
    """.replace("{system_domains}", _system_domains_sql()),
    # Table pairs most often read in the same query — materialization/caching
    # candidates. Pairs ordered table_id_a < table_id_b to count each pair once.
    "join_hotspots": """
        CREATE OR REPLACE VIEW join_hotspots AS
        SELECT CAST(a.table_id AS TEXT) || ':' || CAST(b.table_id AS TEXT) AS id,
               a.table_id AS table_id_a, ra.table_name AS table_name_a,
               b.table_id AS table_id_b, rb.table_name AS table_name_b,
               COUNT(*) AS co_occurrence_count,
               MAX(a.logged_at) AS last_seen_at
        FROM ops_table_usage a
        JOIN ops_table_usage b
          ON b.id = a.id AND b.table_id > a.table_id
        JOIN registered_tables ra ON ra.id = a.table_id
        JOIN registered_tables rb ON rb.id = b.table_id
        GROUP BY a.table_id, ra.table_name, b.table_id, rb.table_name
    """,
    # One row per tag in the registry — how widely it is applied and how much traffic
    # reaches what it marks. Driven from tags_meta, not the tags table, so the code-defined
    # system tags (models.SYSTEM_TAGS, which have no rows) are present; a tag nobody has
    # applied still surfaces, with zeroes. The two aggregates are separate derived tables on
    # purpose: joining assignments to usage in one pass multiplies each assignment by the
    # statements that read it, and the counts stop meaning what their names say. Usage counts
    # DISTINCT statements over DISTINCT tagged tables, so a table carrying the same tag at
    # table level and on three columns still counts one statement once.
    "tag_usage": """
        CREATE OR REPLACE VIEW tag_usage AS
        SELECT t.id AS id, t.id AS tag_id, t.is_system,
               COALESCE(a.assignment_count, 0) AS assignment_count,
               COALESCE(a.sources_tagged, 0) AS sources_tagged,
               COALESCE(a.tables_tagged, 0) AS tables_tagged,
               COALESCE(a.columns_tagged, 0) AS columns_tagged,
               COALESCE(a.relationships_tagged, 0) AS relationships_tagged,
               COALESCE(a.commands_tagged, 0) AS commands_tagged,
               COALESCE(a.expiring_count, 0) AS expiring_count,
               COALESCE(a.expired_count, 0) AS expired_count,
               COALESCE(q.query_count, 0) AS query_count,
               COALESCE(q.distinct_users, 0) AS distinct_users,
               q.last_queried_at AS last_queried_at
        FROM tags_meta t
        LEFT JOIN (
            SELECT tag_id,
                   COUNT(*) AS assignment_count,
                   COUNT(DISTINCT source_id) AS sources_tagged,
                   COUNT(DISTINCT table_id) AS tables_tagged,
                   COUNT(DISTINCT CASE WHEN object_type = 'column'
                                       THEN object_key END) AS columns_tagged,
                   COUNT(DISTINCT relationship_id) AS relationships_tagged,
                   COUNT(DISTINCT command_name) AS commands_tagged,
                   SUM(CASE WHEN expires_on IS NOT NULL THEN 1 ELSE 0 END) AS expiring_count,
                   SUM(CASE WHEN expires_on < CAST(CURRENT_DATE AS TEXT)
                            THEN 1 ELSE 0 END) AS expired_count
            FROM tag_assignments
            GROUP BY tag_id
        ) a ON a.tag_id = t.id
        LEFT JOIN (
            SELECT tt.tag_id,
                   COUNT(DISTINCT u.id) AS query_count,
                   COUNT(DISTINCT u.user_id) AS distinct_users,
                   MAX(u.logged_at) AS last_queried_at
            FROM (SELECT DISTINCT tag_id, table_id FROM tag_assignments
                  WHERE table_id IS NOT NULL) tt
            JOIN ops_table_usage u ON u.table_id = tt.table_id
            GROUP BY tt.tag_id
        ) q ON q.tag_id = t.id
    """,
    # REQ-1915: every replica and its build as it stands -- the record the build runner keeps,
    # one row a replica: requested, building, idle (built), failed, or retired. ``failed_attempts``
    # counts the failures in a row since the last build that completed. The indexes built after
    # it landed (REQ-2015) are counted from its index state.
    "replica_builds": """
        CREATE OR REPLACE VIEW replica_builds AS
        SELECT r.source_id || '.' || r.schema_name || '.' || r.table_name AS id,
               r.source_id, r.schema_name, r.table_name,
               CASE WHEN r.retired_at IS NOT NULL THEN 'retired' ELSE r.build_state END
                   AS status,
               r.requested_reason, r.build_method AS method, r.load_kind,
               r.build_started_at AS started_at, r.completed_at AS finished_at,
               r.rows_copied, r.completed_rows, r.next_refresh_at,
               r.failed_at, r.failed_attempts,
               r.last_error_code AS error_code, r.last_error AS error_message,
               jsonb_array_length(CAST(r.index_state AS JSONB) -> 'wanted') AS indexes_wanted,
               jsonb_array_length(CAST(r.index_state AS JSONB) -> 'built') AS indexes_built,
               CASE WHEN r.index_state IS NULL THEN NULL
                    ELSE (SELECT COUNT(*)
                          FROM jsonb_object_keys(CAST(r.index_state AS JSONB) -> 'failed'))
               END AS indexes_failed
        FROM replica_state r
    """,
    # Replica builds and their failures per source and day, from the build log.
    "replica_build_health": """
        CREATE OR REPLACE VIEW replica_build_health AS
        SELECT l.source_id || ':' || SUBSTR(CAST(l.finished_at AS TEXT), 1, 10) AS id,
               l.source_id, SUBSTR(CAST(l.finished_at AS TEXT), 1, 10) AS day,
               COUNT(*) AS build_count,
               SUM(CASE WHEN l.outcome = 'failed' THEN 1 ELSE 0 END) AS failure_count,
               COUNT(DISTINCT CASE WHEN l.outcome = 'failed'
                                   THEN l.schema_name || '.' || l.table_name END)
                   AS failed_replicas,
               MAX(CASE WHEN l.outcome = 'failed' THEN l.finished_at END) AS last_failed_at
        FROM replica_build_log l
        GROUP BY l.source_id, SUBSTR(CAST(l.finished_at AS TEXT), 1, 10)
    """,
    # REQ-506: the service level of the last hour, from the audit log -- what the scheduled
    # evaluation compares with the limits (audit/sla_monitor.get_sla_summary). A request is
    # available when its status is below the 5xx band. No queries in the hour: no row.
    "service_level": """
        CREATE OR REPLACE VIEW service_level AS
        SELECT 'last_hour' AS id,
               now() - INTERVAL '1 hour' AS window_start, now() AS window_end,
               COUNT(*) AS query_count,
               AVG(q.duration_ms) AS avg_ms,
               percentile_cont(0.50) WITHIN GROUP (ORDER BY q.duration_ms) AS p50_ms,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY q.duration_ms) AS p95_ms,
               percentile_cont(0.99) WITHIN GROUP (ORDER BY q.duration_ms) AS p99_ms,
               100.0 * SUM(CASE WHEN q.status_code < 500 THEN 1 ELSE 0 END) / COUNT(*)
                   AS availability_pct
        FROM query_audit_log q
        WHERE q.logged_at >= now() - INTERVAL '1 hour'
        HAVING COUNT(*) > 0
    """,
    # REQ-1386 (ONTOLOGY QUALITY IS A STANDARD REPORT): the glossary measured from the model, by
    # domain and by steward. They read the ontology schema's views, which the seed creates first.
    **ONTOLOGY_QUALITY_VIEWS,
    # REQ-1386 (SENSITIVE COVERAGE IS A STANDARD REPORT): every sensitive column, its tags, whether
    # a fake covers it, and why not -- read from the meta view sensitive_coverage, which the seed
    # creates first. Named apart from it: both are relations of the one schema under provisa-admin.
    # REQ-2147 (CONTAINED VALUES ARE HINTS): with them, every column a scan found a sensitive kind
    # inside and that nothing restricts -- no sensitive tag and no mask (what a profile treats as
    # restricted) -- status hinted, its hints the reason. A hint is never a classification: the
    # column is listed for a person to decide on, and nothing is applied to it.
    # REQ-194 (THE NAMES TABLE IS A META TABLE WITH A REPORT): every model object with its name on
    # each surface and the naming problems found in it, and every clash the last build refused,
    # each naming both objects. Filtered by object kind, surface and domain in the report grid.
    "names_report": """
        CREATE OR REPLACE VIEW names_report AS
        SELECT mn.object_kind || ':' || mn.object_id || ':' || mn.surface AS id,
               mn.object_kind, mn.object_id, mn.surface, mn.name, mn.physical_name, mn.label,
               mn.domain_id, mn.table_id,
               CASE WHEN jsonb_array_length(mn.warnings) > 0 THEN 'warning' ELSE 'ok' END
                   AS status,
               (SELECT STRING_AGG(w ->> 'message', '; ')
                FROM jsonb_array_elements(mn.warnings) w) AS problems
        FROM model_names mn
        UNION ALL
        SELECT 'clash:' || c.surface || ':' || c.name || ':' || c.newcomer AS id,
               'clash' AS object_kind, c.newcomer AS object_id, c.surface, c.name,
               c.holder AS physical_name, c.newcomer AS label, '' AS domain_id,
               CAST(NULL AS INTEGER) AS table_id, 'refused' AS status, c.message AS problems
        FROM model_name_clashes c
    """,
    # REQ-2208 (THE TAGS REPORT): the meta table tag_instances as a standard report, its rows read
    # where the table each is about is (OPS_ROW_SCOPED_VIEWS). Grouped by tag it is the tag quality
    # report; by object or domain, what needs attention there.
    "tags_report": f"""
        CREATE OR REPLACE VIEW tags_report AS
        SELECT {", ".join(_output_columns(_tag_instances_sql()))}
        FROM tag_instances
    """,
    "sensitive_column_coverage": """
        CREATE OR REPLACE VIEW sensitive_column_coverage AS
        SELECT sc.column_key AS id, sc.table_id, sc.table_name, sc.domain_id, sc.column_name,
               sc.tags, sc.status, sc.reason
        FROM sensitive_coverage sc
        UNION ALL
        SELECT CAST(h.table_id AS TEXT) || ':' || h.physical_column AS id, h.table_id,
               rt.table_name, rt.domain_id, h.physical_column AS column_name,
               CAST(NULL AS TEXT) AS tags, 'hinted' AS status,
               STRING_AGG(h.evidence, '; ' ORDER BY h.kind) AS reason
        FROM profiler_sensitive_hints h
        JOIN registered_tables rt ON rt.id = h.table_id
        JOIN table_columns tc ON tc.table_id = h.table_id AND tc.column_name = h.physical_column
        WHERE jsonb_array_length(tc.masks) = 0
          AND NOT EXISTS (
              SELECT 1 FROM sensitive_coverage s
              WHERE s.table_id = h.table_id AND s.column_name = h.physical_column
          )
        GROUP BY h.table_id, rt.table_name, rt.domain_id, h.physical_column
    """,
}
