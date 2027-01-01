# Copyright (c) 2026 Kenneth Stott
# Canary: 5696debf-9fb6-42d8-b272-88faae48e8c1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ontology system schema's definition views (REQ-2163).

The ontology schema holds the model's meaning as meta holds its structure: the glossary's terms,
their bindings to columns, the edges between terms, and their domains and experts. Each is a
definition table named with a leading underscore, so it never meets a generated Class table, and
served from a ``<table>_ontology`` view over the control plane's glossary tables, as meta's tables
are from ``*_meta`` views. Dialect-neutral, as meta's are (provisa.api._meta_views).
"""

from __future__ import annotations

from provisa.compiler.ontology_classes import DEFINITION_TABLES
from provisa.core.glossary import OWN_EDGE, REF_EDGE
from provisa.core.ontology_exclusion import BUILT_IN_TECHNICAL_DOMAINS, EXCLUDING_TAG
from provisa.sparql_query.vocabulary import DCTERMS, OWL, RDF, RDFS, SKOS, xsd_of_sql


#: The definition tables, in the order their views are created (provisa.compiler.ontology_classes).
ONTOLOGY_TABLES: list[str] = list(DEFINITION_TABLES)

#: Each definition table's view.
ONTOLOGY_TABLE_ALIAS: dict[str, str] = {t: f"{t}_ontology" for t in ONTOLOGY_TABLES}

#: The glossary base table each definition table restates (its primary key is that table's); _axioms
#: and _closure restate none, and each is keyed by its own id.
ONTOLOGY_BASE_TABLE: dict[str, str | None] = {
    "_axioms": None,
    "_closure": None,
    "_terms": "glossary_terms",
    "_term_refs": "glossary_term_refs",
    "_term_edges": "glossary_term_edges",
    "_domains": "glossary_term_domains",
    "_experts": "glossary_term_experts",
}

#: REQ-1387: the edges grounding follows, as common table expressions every view that walks the
#: term graph starts from, so grounding has one definition in SQL: ``in_service`` (the terms a
#: chain passes through), ``rooted`` (in-service terms holding a column, a column value or a whole
#: table) and
#: ``conducting_edges`` (a, b, hop). Read after ``WITH RECURSIVE``; it ends with a comma.
#: REQ-2281 rule 2: only confirmed edges conduct.
#: REQ-2385: a value ref (glossary_term_value_refs) roots its term, as a column ref does.
GROUNDING_EDGES_CTES = """in_service AS (
            SELECT id FROM glossary_terms
            WHERE retired = FALSE AND deprecated = FALSE AND deprecation_asserted = FALSE
        ),
        rooted AS (
            SELECT r.term_id AS id
            FROM (SELECT term_id FROM glossary_term_refs
                  UNION
                  SELECT class_term_id FROM registered_tables WHERE class_term_id IS NOT NULL
                  -- a value ref is data for its term, as a column ref is.
                  UNION
                  SELECT term_id FROM glossary_term_value_refs) r
            JOIN in_service s ON s.id = r.term_id
        ),
        -- Each conducting edge as (a, b): b is directly above a on a path down to data. A kind,
        -- part or valid value (from_term_id) sits below the term it narrows (to_term_id); a
        -- synonym conducts both ways; every other edge type conducts nothing (the same rule as
        -- provisa.core.glossary.NARROWING_EDGE_TYPES and
        -- EQUIVALENCE_EDGE_TYPES). hop is the step's move toward narrower meaning: 1 for a kind,
        -- part or valid value, 0 for a synonym (the same meaning).
        conducting_edges AS (
            SELECT e.from_term_id AS a, e.to_term_id AS b,
                   CASE WHEN e.rel_type = 'SYNONYM_OF' THEN 0 ELSE 1 END AS hop
            FROM glossary_term_edges e
            JOIN in_service sa ON sa.id = e.from_term_id
            JOIN in_service sb ON sb.id = e.to_term_id
            WHERE e.rel_type IN ('KIND_OF', 'PART_OF', 'VALID_VALUE_OF', 'SYNONYM_OF')
              AND e.from_term_id <> e.to_term_id
              -- A proposed edge conducts nothing until a steward confirms it.
              AND e.status = 'confirmed'
            UNION ALL
            SELECT e.to_term_id, e.from_term_id, 0
            FROM glossary_term_edges e
            JOIN in_service sa ON sa.id = e.from_term_id
            JOIN in_service sb ON sb.id = e.to_term_id
            WHERE e.rel_type = 'SYNONYM_OF'
              AND e.from_term_id <> e.to_term_id
        ),
"""

_BUILT_IN_TECHNICAL_SQL = ", ".join(f"'{d}'" for d in sorted(BUILT_IN_TECHNICAL_DOMAINS))


def _technical_domain_sql(domain_id: str) -> str:
    """REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): the domain ``domain_id`` is technical --
    provisa.core.ontology_exclusion.technical_domains in SQL: built in, or tagged technical."""
    return f"""({domain_id} IN ({_BUILT_IN_TECHNICAL_SQL})
                OR EXISTS (SELECT 1 FROM tag_assignments xt
                           WHERE xt.object_type = 'domain'
                             AND xt.base_tag_id = '{EXCLUDING_TAG}'
                             AND xt.domain_id = {domain_id}))"""


def _in_ontology_sql(term_id: str) -> str:
    """REQ-1375, REQ-2141 (amended 2026-12-08): the term ``term_id`` is not one the ontology leaves
    out -- provisa.core.glossary.term_excluded_from_ontology in SQL: it has no domain, or one that
    is not technical (_domains_ontology, the one rule for a term's domains)."""
    return f"""(NOT EXISTS (SELECT 1 FROM _domains_ontology xd WHERE xd.term_id = {term_id})
                 OR EXISTS (SELECT 1 FROM _domains_ontology xd WHERE xd.term_id = {term_id}
                            AND NOT {_technical_domain_sql("xd.domain_id")}))"""


def _in_key_sql(column: str, key: str) -> str:
    """Whether ``column`` is one of the columns of ``key``, a stored key declaration: a
    comma-separated list (provisa.compiler.sql_types.key_list). Written with REPLACE, since a LIKE
    reads a column name's underscore as any character."""
    key_sql = f"',' || REPLACE(REPLACE({key}, ', ', ','), ' ,', ',') || ','"
    return f"REPLACE({key_sql}, ',' || {column} || ',', '') <> {key_sql}"


#: REQ-2141 (amended 2026-12-05, NAMED GROUNDING EDGES): the name of the column grounding ``r``, of
#: the table ``rt`` and the column ``tc`` -- provisa.core.glossary.grounding_edge_kind in SQL.
GROUNDING_EDGE_KIND_SQL = f"""CASE
                 WHEN rt.class_term_id = r.term_id THEN CASE
                   WHEN tc.is_primary_key THEN '{OWN_EDGE}'
                   WHEN EXISTS (
                     SELECT 1 FROM relationships rel
                     WHERE rel.source_table_id = r.table_id AND rel.target_table_id = r.table_id
                       AND rel.via_table_id IS NULL AND NOT rel.retired
                       AND rel.relation_kind <> 'identity'
                       AND ((rel.cardinality = 'one-to-many'
                             AND {_in_key_sql("r.column_name", "rel.target_column")})
                         OR (rel.cardinality <> 'one-to-many'
                             AND {_in_key_sql("r.column_name", "rel.source_column")})))
                   THEN '{REF_EDGE}' ELSE '{OWN_EDGE}' END
                 WHEN EXISTS (
                   SELECT 1 FROM relationships rel
                   JOIN registered_tables ot ON ot.class_term_id = r.term_id
                   WHERE rel.via_table_id IS NULL AND NOT rel.retired
                     AND rel.cardinality = 'one-to-one' AND rel.relation_kind = 'identity'
                     AND ((rel.source_table_id = r.table_id AND rel.target_table_id = ot.id
                           AND {_in_key_sql("r.column_name", "rel.source_column")})
                       OR (rel.target_table_id = r.table_id AND rel.source_table_id = ot.id
                           AND {_in_key_sql("r.column_name", "rel.target_column")})))
                 THEN '{OWN_EDGE}' ELSE '{REF_EDGE}' END"""


ONTOLOGY_TABLE_VIEWS: dict[str, str] = {
    # REQ-1591: each term's domains by the one rule (provisa.core.repositories.glossary.
    # term_domains): the domains of the tables its refs point at while it holds refs, its declared
    # rows otherwise. "*" is the enterprise scope (REQ-1592). term_domains is the term's whole set
    # as |a|b|, the column every glossary view's readable-term row scope tests (REQ-1593); it is
    # first because the other glossary views read it.
    "_domains": """
        CREATE OR REPLACE VIEW _domains_ontology AS
        WITH d AS (
            SELECT DISTINCT r.term_id, rt.domain_id, r.tenant_id
            FROM (SELECT term_id, table_id, tenant_id FROM glossary_term_refs
                  UNION
                  SELECT class_term_id, id, tenant_id FROM registered_tables
                  WHERE class_term_id IS NOT NULL) r
            JOIN registered_tables rt ON rt.id = r.table_id
            UNION ALL
            SELECT g.term_id, g.domain_id, g.tenant_id
            FROM glossary_term_domains g
            WHERE NOT EXISTS (SELECT 1 FROM glossary_term_refs r WHERE r.term_id = g.term_id)
              AND NOT EXISTS (SELECT 1 FROM registered_tables r WHERE r.class_term_id = g.term_id)
        ),
        s AS (
            SELECT term_id, '|' || STRING_AGG(domain_id, '|') || '|' AS term_domains
            FROM d
            GROUP BY term_id
        )
        SELECT CAST(d.term_id AS TEXT) || ':' || d.domain_id AS id, d.term_id, d.domain_id,
               d.tenant_id, s.term_domains
        FROM d
        JOIN s ON s.term_id = d.term_id
    """,
    # REQ-1584: the business glossary as queryable metadata. `grounding` restates
    # provisa.core.glossary.term_grounding in SQL rather than approximating it (REQ-1387): a term is
    # grounded when some path down (in each edge type's direction: conducting_edges) to a term
    # holding a physical ref -- a column, or a whole table (REQ-1387, GROUNDED TO A TABLE) -- has no
    # draft term strictly between, grounded_pending when every path has one, and not_grounded when
    # no path over in-service terms reaches data.
    # `status` is the human-set one: draft, approved, deprecated or retired.
    # Grounding is transitive, so it needs the recursive CTE — every control-plane dialect the
    # ontology schema is served from (PostgreSQL, SQLite, MySQL) supports WITH RECURSIVE in a view.
    # `rooted` here counts EVERY ref, which is the repository's reading of it; the exporter's
    # narrower count (refs whose column actually publishes) is a property of the export, not of
    # the glossary, and belongs in the export.
    # retired and export_excluded are COLUMNS, never predicates — ontology is an internal surface and
    # withholding is the export's job; a view that filtered them would disagree with the admin
    # surface it mirrors.
    # entity_kind: REQ-2281 (amended 2026-12-03, AN ENTITY IS A PROPERTY OF ITS TERM).
    "_terms": f"""
        CREATE OR REPLACE VIEW _terms_ontology AS
        WITH RECURSIVE {GROUNDING_EDGES_CTES}        grounded AS (
            SELECT id FROM rooted
            UNION
            SELECT ce.b
            FROM grounded g
            JOIN conducting_edges ce ON ce.a = g.id
        ),
        -- Only a binding (the data end) or an approved term may stand between a term and data.
        clean AS (
            SELECT id FROM rooted
            UNION
            SELECT ce.b
            FROM clean c
            JOIN conducting_edges ce ON ce.a = c.id
            JOIN glossary_terms via ON via.id = c.id
            WHERE via.approved OR c.id IN (SELECT id FROM rooted)
        ),
        -- A class term grounded in several tables is a curation gap until same-entity
        -- relationships join them all -- every one reached from one of them (identity.py's
        -- identity_gap_ids is the same rule). A parameterized table (one with a parameter
        -- column) is never joined one row to one row, so it is no part of the gap.
        identity_tables AS (
            SELECT id, class_term_id FROM registered_tables
            WHERE class_term_id IS NOT NULL
              AND id NOT IN (SELECT table_id FROM table_columns
                             WHERE native_filter_type IS NOT NULL)
        ),
        same_entity_edges AS (
            SELECT r.source_table_id AS a, r.target_table_id AS b
            FROM relationships r WHERE r.same_entity
            UNION ALL
            SELECT r.target_table_id, r.source_table_id
            FROM relationships r WHERE r.same_entity
        ),
        identity_reach (term_id, table_id) AS (
            SELECT class_term_id, MIN(id) FROM identity_tables GROUP BY class_term_id
            UNION
            SELECT ir.term_id, se.b
            FROM identity_reach ir
            JOIN same_entity_edges se ON se.a = ir.table_id
            JOIN identity_tables gt ON gt.class_term_id = ir.term_id AND gt.id = se.b
        )
        SELECT t.id, t.name, t.definition, t.calculation_method,
               CASE WHEN EXISTS (SELECT 1 FROM glossary_term_refs r WHERE r.term_id = t.id)
                      OR EXISTS (SELECT 1 FROM registered_tables r WHERE r.class_term_id = t.id)
                    THEN FALSE ELSE TRUE END AS is_abstract,
               t.deprecated, t.retired,
               t.export_excluded,
               (SELECT COUNT(*) FROM glossary_term_refs r WHERE r.term_id = t.id) AS ref_count,
               CASE WHEN EXISTS (SELECT 1 FROM glossary_term_refs r WHERE r.term_id = t.id)
                      OR EXISTS (SELECT 1 FROM registered_tables r WHERE r.class_term_id = t.id)
                    THEN TRUE ELSE FALSE END AS is_rooted,
               t.tenant_id,
               CASE WHEN t.id IN (SELECT id FROM clean) THEN 'grounded'
                    WHEN t.id IN (SELECT id FROM grounded) THEN 'grounded_pending'
                    ELSE 'not_grounded' END AS grounding,
               CASE WHEN t.retired THEN 'retired'
                    WHEN t.deprecated OR t.deprecation_asserted THEN 'deprecated'
                    WHEN t.approved THEN 'approved'
                    ELSE 'draft' END AS status,
               t.status_reason, t.retire_on,
               CASE WHEN (SELECT COUNT(*) FROM identity_tables r WHERE r.class_term_id = t.id)
                         > (SELECT COUNT(*) FROM identity_reach ir WHERE ir.term_id = t.id)
                    THEN TRUE ELSE FALSE END AS identity_gap,
               (SELECT MAX(x.term_domains) FROM _domains_ontology x WHERE x.term_id = t.id) AS term_domains,
               -- A Class term is one a table is grounded in; a Property term one bound
               -- to a column. A term may be both, or neither (abstract).
               CASE WHEN EXISTS (SELECT 1 FROM registered_tables r WHERE r.class_term_id = t.id)
                    THEN TRUE ELSE FALSE END AS is_class,
               CASE WHEN EXISTS (SELECT 1 FROM glossary_term_refs r WHERE r.term_id = t.id)
                    THEN TRUE ELSE FALSE END AS is_property,
               -- The kind in the term's entity block (resolved or keyed); NULL for a term
               -- that is no entity.
               (SELECT e.kind FROM entities e
                WHERE e.term_id = t.id AND NOT e.retired) AS entity_kind
        FROM glossary_terms t
    """,
    "_term_refs": f"""
        CREATE OR REPLACE VIEW _term_refs_ontology AS
        SELECT r.id, r.term_id, r.table_id, r.column_name,
               CAST(r.table_id AS TEXT) || ':' || r.column_name AS column_key,
               rt.source_id, rt.schema_name, rt.table_name, rt.domain_id,
               r.tenant_id,
               (SELECT MAX(x.term_domains) FROM _domains_ontology x WHERE x.term_id = r.term_id) AS term_domains,
               -- The names SQL serves the table and the column by, NULL where none is set: read as
               -- table_name and column_name are, by whoever reads the ref. Last, so
               -- CREATE OR REPLACE VIEW only appends columns.
               rt.alias AS table_alias, tc.alias AS column_alias,
               -- own or ref, derived (a table grounding, class, is registered_tables.class_term_id).
               {GROUNDING_EDGE_KIND_SQL} AS edge_kind
        FROM glossary_term_refs r
        JOIN registered_tables rt ON rt.id = r.table_id
        LEFT JOIN table_columns tc ON tc.table_id = r.table_id AND tc.column_name = r.column_name
    """,
    # REQ-2281 rule 2: confirmed edges only.
    "_term_edges": """
        CREATE OR REPLACE VIEW _term_edges_ontology AS
        SELECT e.id, e.from_term_id, e.to_term_id, e.rel_type,
               f.name AS from_term, t.name AS to_term,
               e.tenant_id,
               (SELECT MAX(x.term_domains) FROM _domains_ontology x WHERE x.term_id = e.from_term_id) AS from_term_domains,
               (SELECT MAX(x.term_domains) FROM _domains_ontology x WHERE x.term_id = e.to_term_id) AS to_term_domains
        FROM glossary_term_edges e
        JOIN glossary_terms f ON f.id = e.from_term_id
        JOIN glossary_terms t ON t.id = e.to_term_id
        -- A proposed edge is in the model only once a steward confirms it.
        WHERE e.status = 'confirmed'
    """,
    # user_id is the only identity data in the glossary set. It is exposed and governed by the
    # ordinary column visibility rule rather than omitted — a governance query that cannot name
    # the expert cannot route a question to them.
    "_experts": """
        CREATE OR REPLACE VIEW _experts_ontology AS
        SELECT x.id, x.term_id, x.user_id, x.kind, t.name AS term_name, x.tenant_id
        FROM glossary_term_experts x
        JOIN glossary_terms t ON t.id = x.term_id
    """,
    # REQ-2163: the ontology stated as RDFS/OWL/SKOS, one triple a row, for SPARQL to lower its
    # RDFS/OWL/SKOS patterns to (SQL's alone: no GraphQL field, no Cypher label). A subject is a
    # term, named by its name (the answer writes its IRI); an object is a term, an IRI or a literal.
    # A term the ontology leaves out states nothing (REQ-2141, amended 2026-12-08). REQ-1387
    # (ENDINGS ARE PUBLISHED): a retired term stays, marked owl:deprecated true, with its label, its
    # definition and its imported IRI, and dcterms:isReplacedBy the successor a person named (the
    # confirmed REPLACES edge its retirement wrote); it is no class or property, and no live term
    # states it as its class, domain or range. Class terms are owl:Class and Property terms owl:*Property; a
    # kind-of edge from a Class is rdfs:subClassOf, from a Property rdfs:subPropertyOf. A
    # Property's rdfs:domain is the Class term of each table it binds a column of, and also (as
    # object_table_id, which SPARQL answers as the table's class IRI for the tables its role reads)
    # each such table's own class. It is an
    # owl:ObjectProperty when every column it binds is a many-to-one key to a table with a Class,
    # whose Class is then its rdfs:range; otherwise an owl:DatatypeProperty ranging over its
    # columns' xsd types. A row of rdfs:domain or rdfs:range is one member of the property's one
    # domain or range, so ?p rdfs:range ?r lists them; the RDF export states them as one union
    # (an owl:unionOf class, or an rdfs:Datatype owl:unionOf for datatypes), never as several
    # rdfs:range statements (provisa.sparql_query.rdf_export.range_triples). Every term has its name as skos:prefLabel and its definition, when it
    # has one, as skos:definition. REQ-1385: a term's IRI is built from its name; one an import
    # gave it (glossary_terms.iri) is stated equivalent to it.
    "_axioms": f"""
        CREATE OR REPLACE VIEW _axioms_ontology AS
        WITH stated AS (
            -- iri: the IRI an ontology import gave the term, stated equivalent below.
            SELECT o.id, o.name, o.definition, o.is_class, o.is_property, o.term_domains,
                   o.tenant_id, g.iri, o.retired
            FROM _terms_ontology o JOIN glossary_terms g ON g.id = o.id
            WHERE {_in_ontology_sql("o.id")}
        ),
        t AS (SELECT * FROM stated WHERE NOT retired),
        bound AS (
            SELECT r.term_id, rt.class_term_id AS domain_term_id, tc.data_type,
                   r.table_id AS bound_table_id, r.column_name AS bound_column,
                   (SELECT MIN(tt.class_term_id)
                    FROM relationships rel
                    JOIN registered_tables tt ON tt.id = rel.target_table_id
                    WHERE rel.source_table_id = r.table_id AND rel.source_column = r.column_name
                      AND rel.cardinality = 'many-to-one' AND rel.via_table_id IS NULL
                      AND tt.class_term_id IS NOT NULL) AS range_term_id
            FROM glossary_term_refs r
            JOIN t bt ON bt.id = r.term_id
            JOIN registered_tables rt ON rt.id = r.table_id
            LEFT JOIN table_columns tc
              ON tc.table_id = r.table_id AND tc.column_name = r.column_name
        ),
        object_properties AS (
            SELECT term_id FROM bound GROUP BY term_id HAVING COUNT(*) = COUNT(range_term_id)
        ),
        x (subject_id, predicate, object_id, object_iri, object_literal, object_table_id) AS (
            -- The first branch types the columns: an object term's id, a literal's text, and a
            -- table's id (the table class of an rdfs:domain, which SPARQL names by its IRI).
            SELECT id, '{RDF}type', CAST(NULL AS INTEGER), '{OWL}Class', CAST(NULL AS TEXT),
                   CAST(NULL AS INTEGER)
            FROM t WHERE is_class
            UNION
            SELECT id, '{RDF}type', NULL,
                   CASE WHEN id IN (SELECT term_id FROM object_properties)
                        THEN '{OWL}ObjectProperty' ELSE '{OWL}DatatypeProperty' END,
                   NULL, NULL
            FROM t WHERE is_property
            UNION
            SELECT e.from_term_id,
                   CASE WHEN f.is_class THEN '{RDFS}subClassOf' ELSE '{RDFS}subPropertyOf' END,
                   e.to_term_id, NULL, NULL, NULL
            FROM glossary_term_edges e
            JOIN t f ON f.id = e.from_term_id
            WHERE e.rel_type = 'KIND_OF' AND (f.is_class OR f.is_property)
            UNION
            SELECT term_id, '{RDFS}domain', domain_term_id, NULL, NULL, NULL
            FROM bound WHERE domain_term_id IS NOT NULL
            UNION
            SELECT term_id, '{RDFS}domain', NULL, NULL, NULL, bound_table_id
            FROM bound WHERE bound_column IS NOT NULL
            UNION
            SELECT term_id, '{RDFS}range', range_term_id, NULL, NULL, NULL
            FROM bound WHERE term_id IN (SELECT term_id FROM object_properties)
            UNION
            SELECT term_id, '{RDFS}range', NULL, {xsd_of_sql("data_type")}, NULL, NULL
            FROM bound
            WHERE term_id NOT IN (SELECT term_id FROM object_properties) AND data_type IS NOT NULL
            UNION
            -- A term's IRI is built from its name; one an import gave it is stated
            -- equivalent: owl:equivalentClass for a Class, owl:equivalentProperty for a Property,
            -- skos:exactMatch for a Concept.
            SELECT id,
                   CASE WHEN is_class THEN '{OWL}equivalentClass'
                        WHEN is_property THEN '{OWL}equivalentProperty'
                        ELSE '{SKOS}exactMatch' END,
                   NULL, iri, NULL, NULL
            FROM stated WHERE iri IS NOT NULL
            UNION
            SELECT id, '{SKOS}prefLabel', NULL, NULL, name, NULL FROM stated
            UNION
            SELECT id, '{SKOS}definition', NULL, NULL, definition, NULL
            FROM stated WHERE TRIM(COALESCE(definition, '')) <> ''
            UNION
            SELECT id, '{OWL}deprecated', NULL, NULL, 'true', NULL FROM stated WHERE retired
            UNION
            SELECT r.id, '{DCTERMS}isReplacedBy', e.from_term_id, NULL, NULL, NULL
            FROM glossary_term_edges e
            JOIN stated r ON r.id = e.to_term_id
            WHERE e.rel_type = 'REPLACES' AND e.status = 'confirmed' AND r.retired
        )
        SELECT CAST(x.subject_id AS TEXT) || ' ' || x.predicate || ' '
                   || COALESCE(CAST(x.object_id AS TEXT), x.object_iri, 'table ' || CAST(x.object_table_id AS TEXT),
                              '"' || x.object_literal)
                   AS id,
               x.subject_id AS subject_term_id, s.name AS subject, x.predicate,
               x.object_id AS object_term_id, o.name AS object, x.object_iri, x.object_literal,
               x.object_table_id, s.term_domains AS subject_domains, o.term_domains AS object_domains, s.tenant_id
        FROM x
        JOIN stated s ON s.id = x.subject_id
        LEFT JOIN stated o ON o.id = x.object_id
        -- Only a retired term's successor may itself be retired.
        WHERE x.object_id IS NULL OR (o.id IS NOT NULL AND (s.retired OR NOT o.retired))
    """,
    # REQ-2163: rdfs:subClassOf and rdfs:subPropertyOf closed over, for SPARQL's * and + paths and
    # the instances of a class's sub-classes (SQL's alone, as _axioms is). One row per (predicate,
    # sub-term, super-term), with hops 0 for a term itself (the zero-length path) and 1 for one or
    # more kind-of steps. A kind-of edge is a sub-class edge from a Class and a sub-property edge
    # from a Property, as in _axioms. The rows are a finite set and UNION drops repeats, so the
    # recursion ends on a cycle too.
    "_closure": f"""
        CREATE OR REPLACE VIEW _closure_ontology AS
        WITH RECURSIVE t AS (
            SELECT id, name, is_class, is_property, term_domains, tenant_id
            FROM _terms_ontology o WHERE NOT retired AND {_in_ontology_sql("o.id")}
        ),
        kinds (predicate, sub_id, sup_id) AS (
            SELECT CASE WHEN f.is_class THEN '{RDFS}subClassOf' ELSE '{RDFS}subPropertyOf' END,
                   e.from_term_id, e.to_term_id
            FROM glossary_term_edges e
            JOIN t f ON f.id = e.from_term_id
            JOIN t g ON g.id = e.to_term_id
            WHERE e.rel_type = 'KIND_OF' AND (f.is_class OR f.is_property)
        ),
        reach (predicate, sub_id, sup_id) AS (
            SELECT predicate, sub_id, sup_id FROM kinds
            UNION
            SELECT r.predicate, r.sub_id, k.sup_id
            FROM reach r JOIN kinds k ON k.predicate = r.predicate AND k.sub_id = r.sup_id
        ),
        pairs (predicate, sub_id, sup_id, hops) AS (
            SELECT predicate, sub_id, sup_id, 1 FROM reach
            UNION
            SELECT '{RDFS}subClassOf', id, id, 0 FROM t WHERE is_class
            UNION
            SELECT '{RDFS}subPropertyOf', id, id, 0 FROM t WHERE is_property
            UNION
            SELECT predicate, sup_id, sup_id, 0 FROM kinds
        )
        SELECT x.predicate || ' ' || CAST(x.sub_id AS TEXT) || ' ' || CAST(x.sup_id AS TEXT)
                   || ' ' || CAST(x.hops AS TEXT) AS id,
               x.predicate, x.sub_id AS subject_term_id, s.name AS subject,
               x.sup_id AS object_term_id, o.name AS object, x.hops,
               s.term_domains AS subject_domains, o.term_domains AS object_domains, s.tenant_id
        FROM pairs x
        JOIN t s ON s.id = x.sub_id
        JOIN t o ON o.id = x.sup_id
    """,
}
