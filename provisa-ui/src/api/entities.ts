// Copyright (c) 2026 Kenneth Stott
// Canary: f3339ebe-8fa1-4c43-8d4d-f546127aba41
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281: the Context > Entities page's reads and writes. A feeding table in a domain the caller
// cannot reach comes back as a count, never named.

import { requestFailed, serverMessage } from "../i18n/serverMessage";
import { selectedDomainsQuery } from "./selectedDomains";
import { changesTables } from "./servedTables";
import type { CopiedTag } from "../types/admin";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** The normalization rules an entity may declare (provisa/entities/normalize.py _ORDER). */
export const ENTITY_RULES = [
  "trim",
  "collapse_whitespace",
  "strip_punctuation",
  "digits_only",
  "e164",
  "lowercase",
  "uppercase",
  "fold_name",
] as const;
export type EntityRule = (typeof ENTITY_RULES)[number];

/** REQ-2281 (amended 2026-12-01): the name rules an entity keeps unless it declares its own
 * (normalize.NAME_RULES). */
export const NAME_RULES: readonly EntityRule[] = ["trim", "fold_name"];
/** The identifier kinds whose rules the requirement states (normalize.IDENTIFIER_KIND_RULES); an
 * entity's own rules for the kind replace them, and every other kind's are the entity's to declare. */
export const IDENTIFIER_KIND_RULES: Readonly<Record<string, readonly EntityRule[]>> = {
  lei: ["strip_punctuation", "uppercase"],
  email_address: ["trim", "lowercase"],
};

/** An entity's normalization as stored: name rules, and rules per identifier kind; a part left out
 * keeps the requirement's rules. */
export interface EntityNormalization {
  name?: EntityRule[];
  identifier?: Record<string, EntityRule[]>;
}

export const ENTITY_DISCLOSURES = ["count", "hidden"] as const;
export type EntityDisclosure = (typeof ENTITY_DISCLOSURES)[number];

/** How a hub row's display name and attribute values are chosen (provisa/entities/model.py). */
export const ENTITY_SURVIVORSHIP = ["most_complete", "most_recent"] as const;
export type EntitySurvivorship = (typeof ENTITY_SURVIVORSHIP)[number];

/** REQ-2281 (amended 2026-12-01): the role of each grounding of an entity's term
 * (provisa/entities/model.py ROLES). Amended 2026-12-02: there is no surrogate role; a row is
 * located by its table's key, and integer key columns are never groundings. Amended 2026-12-03: an
 * alias column holds aliases of the name in the same row; ``key``, the authoritative key, is its
 * table's key as a keyed entity's identity (amendment cddda6318b). Amended 2026-12-07 (ATTRIBUTES
 * FROM THE TERM): no grounding is an attribute; an entity's attributes come from its term. */
export const GROUNDING_ROLES = ["name", "identifier", "alias", "key"] as const;
export type GroundingRole = (typeof GROUNDING_ROLES)[number];

/** A source feeding an entity, in a domain the caller reaches: a confirmed grounding, or
 * (REQ-2281 amended 2026-12-07) an attribute derived from its term, role ``attribute``, or a
 * table an identity relationship joins to its sources by a foreign identifier of its Class, role
 * ``locator``. */
export interface EntitySource {
  domain_id: string;
  table_id: number;
  table_name: string;
  column_name: string;
  term_id: number;
  role: GroundingRole | "attribute" | "locator";
  /** An identifier's kind, an attribute's name. */
  key_space: string | null;
  /** An attribute's survivorship rule; null for a grounding. */
  survivorship: EntitySurvivorship | null;
  /** REQ-2281 (amended 2026-12-03): an alias column's separator; null: one alias per value. */
  separator: string | null;
}

/** REQ-2459: what each table the reader has is to an entity: its rows are it (``tables``), or it only
 * refers to it (``references``). Nothing says there is another the reader may not see. */
export interface EntityTableSet {
  name: string;
  definition: string | null;
  /** Its hub's id; null where it has none registered, or the reader may not see it. */
  hub_table_id: number | null;
  tables: number[];
  references: number[];
}

/** The entities the ERD draws, and the ids of the entity views, which it draws as no table. */
export interface EntityTables {
  entities: EntityTableSet[];
  views: number[];
}

/** A role and its key space (an identifier's kind; none for a name, REQ-2281 amended
 * 2026-12-02). */
export interface GroundingRoleChoice {
  role: GroundingRole;
  key_space: string | null;
  /** REQ-2281 (amended 2026-12-03): the literal an alias text column's values are split on; null:
   * one alias per value. */
  separator?: string | null;
}

/** REQ-2281 (amended 2026-12-27, ATTRIBUTE IS A CHOICE): the choice to keep a column's value and
 * match it with nothing, which takes neither a key space nor a separator. */
export interface AttributeChoice {
  role: "attribute";
  key_space: null;
  separator: null;
}

/** What Make an entity sends for one column: a role confirmed, or Attribute. */
export type GroundingDecision = { table_id: number; column_name: string } & (
  GroundingRoleChoice | AttributeChoice
);

/** A grounding of a term (or a narrower term), as Make an entity and the entity panel list it. */
export interface TermGrounding {
  term_id: number;
  term_name: string;
  domain_id: string;
  table_id: number;
  table_name: string;
  column_name: string;
  /** The names SQL serves its table and its column by; null where none is set. */
  alias: string | null;
  column_alias: string | null;
  data_type: string | null;
  /** The column holds integers: no name, and an identifier only of a numeric kind. */
  integer: boolean;
  /** REQ-2281 (amended 2026-12-10): the column holds text, or arrays of text. A column that holds
   * neither and is not an integer (a number, date, time, timestamp or boolean) takes no role but
   * its table's authoritative key. */
  text: boolean;
  /** REQ-2281 (amended 2026-12-05): the column is a value kind (date, time, timestamp, interval,
   * numeric, decimal, float, double, real, money, or named as one): Name and Alias are not offered
   * for it, and Identifier only when the kind is an identifier kind. */
  value_kind: boolean;
  /** The column is its table's key, declared or inferred: it locates the table's rows, and an
   * integer key column is a grounding only as an authoritative key (REQ-2281 amended 2026-12-03). */
  key: boolean;
  /** Its confirmed role; null: none confirmed, so it feeds nothing. */
  role: GroundingRole | null;
  key_space: string | null;
  /** REQ-2281 (amended 2026-12-03): an alias column's separator. */
  separator: string | null;
  /** The column holds arrays of text: an alias column is read one alias per element. */
  text_array: boolean;
  /** The role suggested from the column; null: none (an integer key column). */
  suggested: GroundingRoleChoice | null;
  source: boolean;
  /** Why it is not a source: no role decided yet, a foreign key, or (REQ-2281 amended 2026-12-08)
   * withdrawn -- a person set it Not a source, so it is never an attribute and feeds no build. */
  not_a_source: "role_unconfirmed" | "foreign_key" | "withdrawn" | null;
  /** REQ-2281 (amended 2026-12-27): the entity's Classes hold the column as an attribute: it is one
   * unless a person decided otherwise, and Attribute is offered for it. */
  attribute: boolean;
  /** REQ-2281 (amended 2026-12-02): a foreign key references its entity through its relationship
   * and takes no role; null for every other grounding. */
  references: GroundingReference | null;
}

/** The entity a foreign-key grounding references, the relationship it references it through and
 * the column that relationship references. */
export interface GroundingReference {
  entity: string;
  relationship: string;
  table_id: number;
  table_name: string;
  column_name: string;
  /** The names SQL serves that table and column by; null where none is set. */
  alias: string | null;
  column_alias: string | null;
}

/** REQ-2281 (amended 2026-12-02, REQ-2147): an identifier kind an identifier grounding is chosen
 * from; ``numeric``: a declared numeric code kind, the only kinds an integer column is an
 * identifier of. */
export interface IdentifierKind {
  id: string;
  label: string;
  numeric: boolean;
}

/** A term's groundings with their roles, and whether it is an entity already. */
export interface TermGroundings {
  term_id: number;
  /** The entity the term is, or null. */
  entity: string | null;
  groundings: TermGrounding[];
  hidden_groundings: number;
  /** The identifier kinds a grounding's kind is chosen from. */
  kinds: IdentifierKind[];
  /** The caller may make an entity (table registration in the Entities domain). */
  can_create: boolean;
}

/** A canonical source: a name or identifier grounding, in precedence. */
export interface EntityCanonical {
  table_id: number;
  column_name: string;
}

/** An entity's last refresh (provisa/entities/runner.py ScanStatus). */
export interface EntityScan {
  state: "never" | "running" | "built" | "failed";
  refreshed_at: string | null;
  /** The last refresh that built, which a failed refresh leaves. */
  built_at: string | null;
  /** The domains whose links the refresh rebuilt. */
  domains: string[];
  error: string | null;
}

/** REQ-2281 (amended 2026-12-03): the kind in a term's entity block. */
export type EntityKind = "resolved" | "keyed";

export interface EntitySummary {
  name: string;
  term_id: number;
  /** The id its hub is served under, whether built or not (entities/served.py hub_table_id). */
  hub_table_id: number;
  kind: EntityKind;
  definition: string | null;
  /** REQ-2282: the type of name found in text (person, ...) whose names are records of it. */
  text_type: string | null;
  /** The definition is the one generated for that type, which no steward has edited. */
  definition_generated: boolean;
  normalization: EntityNormalization;
  canonical: EntityCanonical[];
  /** Only the canonical sources mint hub rows. */
  closed: boolean;
  disclosure: EntityDisclosure;
  survivorship: EntitySurvivorship;
  /** REQ-2281 MATCHING: the similarity at which a value is also a scored candidate; null: none. */
  fuzzy_threshold: number | null;
  /** REQ-2372: the share of the entity's name rows above which an equal name is a scored
   * candidate, never a merge; null: every equal name merges, scored by its frequency. */
  name_frequency_threshold: number | null;
  /** REQ-2374: the keys fuzzy matching blocks by; null: the roles' defaults. */
  blocking_keys: string[] | null;
  /** REQ-2374: the most rows a block may hold and still be compared. */
  block_size_limit: number;
  /** REQ-2375: the most rows a hub row may gather and still be merged. */
  hub_size_limit: number;
  owner: string | null;
  created_at: string | null;
  /** REQ-2281 (amended 2026-12-04): its class term's domains, which the navbar Domains filter
   * narrows the Entities page by. */
  domains: string[];
  sources: EntitySource[];
  hidden_sources: number;
  scan: EntityScan;
}

export interface EntityAlias {
  alias: string;
  canonical: string | null;
  negative: boolean;
  reason: string | null;
}

/** REQ-2281 (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS): an alias list as stored:
 * a canonical column and an alias column of one table, and (AN ALIAS LIST MAY CARRY A SCORE) a
 * numeric score column with a cutoff. */
export interface EntityAliasListStored {
  table_id: number;
  canonical_column: string;
  alias_column: string;
  score_column: string | null;
  cutoff: number | null;
}

/** An alias list as read: its columns' domain.table.column addresses where the reader reads its
 * table's domain; one it cannot read is ``hidden`` and unnamed. */
export type EntityAliasList = EntityAliasListStored &
  (
    | { hidden: true }
    | {
        hidden: false;
        domain_id: string;
        table_name: string;
        canonical: string;
        alias: string;
        score: string | null;
        /** Those columns as they are shown, by the names SQL serves them by. */
        shown: { canonical: string; alias: string; score: string | null };
      }
  );

/** An alias list as an edit sends it: a held list unchanged, or a new one by its addresses. */
export type EntityAliasListInput =
  | EntityAliasListStored
  | { canonical: string; alias: string; score: string | null; cutoff: number | null };

/** REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE; Context Health): a row of a table marked
 * as an MDM mapping that is not applied, and why. */
export interface CrosswalkRefusal {
  /** The entity the row names, as written; null where it names none. */
  entity: string | null;
  domain_id: string;
  table_name: string;
  reason:
    | "unknown_entity"
    | "no_master_id"
    | "unknown_table"
    | "unknown_columns"
    | "bad_keys"
    | "unknown_key"
    | "several_rows"
    | "mdms_disagree";
  /** What the row names: its source, table, columns and keys. */
  record: string;
  master_id: string | null;
}

export interface EntityExclusion {
  id: number;
  hub_key: string;
  reason: string;
  excluded_by: string | null;
  reversed: boolean;
  reversal_reason: string | null;
  domain_id: string | null;
  table_name?: string | null;
  column_name?: string | null;
  /** The names SQL serves that table and column by; null where none is set. */
  alias?: string | null;
  column_alias?: string | null;
  raw_value?: string | null;
  /** The exclusion's link is in a domain the caller cannot reach: its place is not named. */
  hidden?: boolean;
}

/** REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): an attribute of an entity, derived
 * from its term -- an attribute column of a Class it spans, named by the Property grounded in it
 * where there is one -- with its survivorship rule and the columns holding it. */
export interface EntityAttribute {
  attribute: string;
  survivorship: EntitySurvivorship;
  columns: {
    domain_id: string;
    table_id: number;
    table_name: string;
    column_name: string;
    /** The names SQL serves its table and the column by; null where none is set. */
    alias: string | null;
    column_alias: string | null;
    term_id: number;
  }[];
  /** Columns holding it in domains the caller cannot read. */
  hidden_columns: number;
}

export interface EntityDetail extends EntitySummary {
  can_edit: boolean;
  /** REQ-2281 (amended 2026-12-07): none for an entity whose term is a Property or a Concept. */
  attributes: EntityAttribute[];
  groundings: TermGrounding[];
  hidden_groundings: number;
  /** The identifier kinds a grounding's kind is chosen from. */
  kinds: IdentifierKind[];
  aliases: EntityAlias[];
  /** REQ-2281 (amended 2026-12-08). */
  alias_lists: EntityAliasList[];
  exclusions: EntityExclusion[];
}

/** REQ-2281 (amended 2026-12-04): the rung that resolved a link's record: a row locator (an
 * identity relationship or a crosswalk), an identifier, an authoritative key, a name match, a
 * probabilistic (scored candidate) match, or none (the record is alone in its hub row). */
export type EntityRung = "locator" | "identifier" | "key" | "name" | "probabilistic" | "unresolved";

/** One link of an entity's references. */
export interface EntityReferenceLink {
  raw_value: string;
  hub_key: string;
  score: number;
  rung: EntityRung;
  /** The key space the rung resolved in: an identifier's kind, a locator's space or an
   * authoritative key's table; null for a name, probabilistic or unresolved rung. */
  rung_key_space: string | null;
}

/** An entity's references the caller may see, by domain, table and column; the rest a count. */
export interface EntityReferences {
  references: Record<string, Record<string, Record<string, EntityReferenceLink[]>>>;
  /** The names SQL serves those tables and columns by, under the same keys; null where none is set.
   * ``table_id``: the table; null once it is out of service. */
  names: Record<
    string,
    Record<
      string,
      Record<string, { table_id: number | null; alias: string | null; column_alias: string | null }>
    >
  >;
  hidden_count: number;
}

async function call<T>(op: string, path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: init?.body ? { "Content-Type": "application/json" } : undefined,
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

const json = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const fetchEntities = () =>
  call<{ can_create: boolean; entities: EntitySummary[] }>("fetchEntities", "/admin/entities");

export const fetchEntity = (name: string) =>
  call<EntityDetail>("fetchEntity", `/admin/entities/${encodeURIComponent(name)}`);

/** REQ-2459: what each table is to the entities, for the ERD's Entities view. */
export const fetchEntityTables = () =>
  call<EntityTables>("fetchEntityTables", "/admin/entities/tables");

/** The entity each tagged column feeds, by table id and column name. */
export const fetchEntityColumns = () =>
  call<Record<string, Record<string, string[]>>>("fetchEntityColumns", "/admin/entities/columns");

/** REQ-2281 (amended 2026-12-24): a glossary term as + Entity picks from, for the people Make an
 * entity is shown to. */
export interface EntityTerm {
  term_id: number;
  name: string;
  definition: string | null;
  domains: string[];
  /** The tables it is grounded in that the caller is served, by the names SQL serves them by. */
  tables: { table_id: number; name: string }[];
  hidden_tables: number;
  /** The entity in service that holds its name; null: none. */
  entity: string | null;
  /** Make an entity's refusal of it, whatever roles are confirmed; null: it can become one. */
  refusal: { code: string; params: Record<string, unknown>; message: string } | null;
}

/** The terms of the domains in view: those that can become an entity first, then the others. */
export const fetchEntityTerms = (domains: ReadonlySet<string> | null) =>
  call<{ terms: EntityTerm[] }>(
    "fetchEntityTerms",
    `/admin/entities/terms${selectedDomainsQuery(domains)}`,
  );

/** REQ-2281 (amended 2026-12-01): a term's groundings and their roles, and whether it is an entity. */
export const fetchTermGroundings = (termId: number) =>
  call<TermGroundings>("fetchTermGroundings", `/admin/entities/terms/${termId}/groundings`);

/** REQ-2281 (amended 2026-12-03): a materialized view a domain adopted an entity's records as: the
 * evidence of that choice. */
export interface GoldenRecordView {
  table_id: number;
  domain_id: string;
  table_name: string;
  /** Who adopted it and when; null on one a configuration declares without them. */
  made_by: string | null;
  made_at: string | null;
  /** Seconds between rebuilds. */
  refresh_interval: number;
  /** REQ-2281 (amended 2026-12-25): the relationships made with it that the caller reads. */
  relationships: GoldenRelationship[];
  /** REQ-2281: the columns the entity no longer has, kept empty for what uses them; `others` counts
   * the users the caller may not read. */
  kept: { column: string; used_by: string[]; others: number }[];
  /** How many more it keeps that the caller is not served (REQ-2152). */
  kept_hidden: number;
}

/** A generated relationship of an adopted view: its Cypher type and the tables it joins. */
export interface GoldenRelationship {
  id: string;
  name: string;
  source: string;
  target: string;
}

/** An entity's golden records: the views the caller reaches, the rest a count, and the domains the
 * caller may adopt them in. */
export interface GoldenRecords {
  views: GoldenRecordView[];
  hidden_count: number;
  domains: string[];
  /** Those of `domains` where adopting them becomes a request (REQ-2516). */
  request_domains: string[];
  /** The entity has records to adopt: its stored ones, whatever this server has refreshed. */
  built: boolean;
}

export const fetchGoldenRecords = (name: string) =>
  call<GoldenRecords>("fetchGoldenRecords", `/admin/entities/${encodeURIComponent(name)}/golden`);

/** REQ-1375: the tags adopting the records in the domain would put on their columns. */
export const fetchGoldenTags = (name: string, domain: string) =>
  call<{ tags: CopiedTag[] }>(
    "fetchGoldenTags",
    `/admin/entities/${encodeURIComponent(name)}/golden/tags?domain_id=${encodeURIComponent(domain)}`,
  );

export const adoptGoldenRecords = (
  name: string,
  body: {
    domain_id: string;
    table_name: string;
    refresh_interval: number;
    /** The tags left off: `fetchGoldenTags` lists them. */
    declined_tags: { column: string; tag_id: string }[];
  },
) =>
  changesTables(
    call<{
      entity: string;
      domain_id: string;
      table_name: string;
      relationships: GoldenRelationship[];
      /** What was asked for in its place, where the caller may not make it: nothing is made. */
      request: { code: string; message: string; params: Record<string, unknown> } | null;
    }>("adoptGoldenRecords", `/admin/entities/${encodeURIComponent(name)}/golden`, json(body)),
  );

export const fetchEntityReferences = (name: string) =>
  call<EntityReferences>(
    "fetchEntityReferences",
    `/admin/entities/${encodeURIComponent(name)}/references`,
  );

/** Make the entity of a term, confirming the roles of the groundings listed as its sources; refused
 * by name when the term then has no name or identifier grounding. A keyed entity (REQ-2281 amended
 * 2026-12-03) needs none: its one authoritative key grounding is its identity. */
export const createEntity = (body: {
  term_id: number;
  kind: EntityKind;
  sources: GroundingDecision[];
  /** REQ-2281 (amended 2026-12-08): the groundings set Not a source, recorded as withdrawn. */
  not_sources?: { table_id: number; column_name: string }[];
  /** REQ-2281: the rules of each identifier kind the requirement states none for. */
  normalization?: EntityNormalization;
}) => changesTables(call<{ name: string }>("createEntity", "/admin/entities", json(body)));

export const updateEntity = (
  name: string,
  body: {
    normalization?: EntityNormalization;
    disclosure?: EntityDisclosure;
    survivorship?: EntitySurvivorship;
    /** null turns fuzzy matching off. */
    fuzzy_threshold?: number | null;
    /** null lets every equal name merge. */
    name_frequency_threshold?: number | null;
    /** null blocks by the roles' defaults. */
    blocking_keys?: string[] | null;
    block_size_limit?: number;
    hub_size_limit?: number;
    canonical?: EntityCanonical[];
    closed?: boolean;
    /** REQ-2281 (amended 2026-12-07): the rule per attribute name, replacing those chosen. */
    attribute_survivorship?: Record<string, EntitySurvivorship>;
    /** REQ-2281 (amended 2026-12-08): the alias lists, replacing the entity's. */
    alias_lists?: EntityAliasListInput[];
  },
) =>
  changesTables(
    call<{ name: string }>("updateEntity", `/admin/entities/${encodeURIComponent(name)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  );

/** Confirm a grounding's role: done at once ({entities}) by a steward of the column's domain, else
 * a request to them ({requested}). */
export const confirmGroundingRole = (
  tableId: number,
  column: string,
  choice: GroundingRoleChoice | AttributeChoice,
) =>
  changesTables(
    call<{ entities?: string[]; requested?: number }>(
      "confirmGroundingRole",
      `/admin/entities/groundings/${tableId}/${encodeURIComponent(column)}`,
      { method: "PUT", body: JSON.stringify(choice) },
    ),
  );

/** Withdraw a grounding's role: the column stays grounded and feeds nothing. */
export const withdrawGroundingRole = (tableId: number, column: string) =>
  changesTables(
    call<{ entities: string[] }>(
      "withdrawGroundingRole",
      `/admin/entities/groundings/${tableId}/${encodeURIComponent(column)}`,
      { method: "DELETE" },
    ),
  );

export const addEntityAlias = (
  name: string,
  body: { alias: string; canonical?: string; negative?: boolean; reason?: string },
) =>
  call<{ name: string }>(
    "addEntityAlias",
    `/admin/entities/${encodeURIComponent(name)}/aliases`,
    json(body),
  );

export const removeEntityAlias = (name: string, alias: string) =>
  call<{ removed: string }>(
    "removeEntityAlias",
    `/admin/entities/${encodeURIComponent(name)}/aliases/${encodeURIComponent(alias)}`,
    { method: "DELETE" },
  );

/** One canonical name a suggested alias may stand for, its score and the signals behind it. */
export interface AliasOption {
  canonical: string;
  score: number;
  /** match, similarity, confidence or agreement, each 0 to 1 (provisa/entities/alias_review.py). */
  signals: Record<string, number>;
}

/** REQ-2281 rule 12: a name that may be another name of an entity's records. */
export interface AliasSuggestion {
  entity: string;
  alias: string;
  score: number;
  /** Best first. */
  options: AliasOption[];
  /** Where the name was seen: fuzzy (a source column), column (an alias column), mention (text). */
  seen: {
    kind: "fuzzy" | "mention" | "column";
    domain_id: string | null;
    table_name: string | null;
    column_name: string | null;
  }[];
}

export interface AliasReview {
  can_decide: boolean;
  suggestions: AliasSuggestion[];
  hidden_count: number;
}

export const fetchAliasReview = () =>
  call<AliasReview>("fetchAliasReview", "/admin/entity-alias-review");

/** Make each name a steward's alias of the canonical name picked for it. */
export const acceptAliases = (items: { entity: string; alias: string; canonical: string }[]) =>
  call<{ accepted: number }>("acceptAliases", "/admin/entity-alias-review/accept", json({ items }));

/** Make each name a negative alias, for ``reason``: it is never suggested again. */
export const declineAliases = (items: { entity: string; alias: string }[], reason: string) =>
  call<{ declined: number }>(
    "declineAliases",
    "/admin/entity-alias-review/decline",
    json({ items, reason }),
  );

/** Refresh the entity's hub and links now. */
export const refreshEntity = (name: string) =>
  changesTables(
    call<{ name: string; schema_rebuilt: boolean; scan: EntityScan }>(
      "refreshEntity",
      `/admin/entities/${encodeURIComponent(name)}/refresh`,
      { method: "POST" },
    ),
  );

export const reverseEntityExclusion = (id: number, reason: string) =>
  call<{ id: number }>(
    "reverseEntityExclusion",
    `/admin/entities/exclusions/${id}/reverse`,
    json({ reason }),
  );

/** REQ-2373: one row of a vetoed pair: its hub row, its table, its identifier column and value,
 * and its name (null when it has none). */
export interface VetoedRow {
  hub_key: string | null;
  source_table: string;
  source_column: string;
  raw_value: string;
  name: string | null;
}

/** REQ-2373: two rows of one domain holding different values of one identifier kind, which no
 * refresh merges; ``joined_by`` is the node that would have joined them. */
export interface VetoedPair {
  entity: string;
  domain_id: string;
  key_space: string;
  joined_by: string;
  score: number;
  rows: [VetoedRow, VetoedRow];
}

/** REQ-2373 (Context Health): every entity's vetoed pairs in the domains the caller reaches; the
 * others are counted in ``hidden_count``. */
/** REQ-2281 (amended 2026-12-02): a table feeding an entity whose rows cannot be located, having
 * no key, declared or inferred; Context Health reports it as unresolvable. */
export interface UnresolvableTable {
  entity: string;
  table_id: number;
  table_name: string;
  domain_id: string;
  columns: string[];
}

export const fetchUnresolvableTables = (domains: ReadonlySet<string> | null) =>
  call<{ tables: UnresolvableTable[]; hidden_count: number }>(
    "fetchUnresolvableTables",
    `/admin/entities/unresolvable${selectedDomainsQuery(domains)}`,
  );

export const fetchEntityVetoes = (domains: ReadonlySet<string> | null) =>
  call<{ vetoes: VetoedPair[]; hidden_count: number }>(
    "fetchEntityVetoes",
    `/admin/entities/vetoes${selectedDomainsQuery(domains)}`,
  );

/** REQ-2281 (amended 2026-12-24; Context Health): every row of an MDM crosswalk table not applied, in
 * the domains the caller reaches; the others are counted in ``hidden_count``. */
export const fetchCrosswalkRefusals = (domains: ReadonlySet<string> | null) =>
  call<{ refusals: CrosswalkRefusal[]; hidden_count: number }>(
    "fetchCrosswalkRefusals",
    `/admin/entities/crosswalk-refusals${selectedDomainsQuery(domains)}`,
  );

/** REQ-2375: what a steward decided of a held hub row: merge it, or keep its rows apart. */
export type HeldDecision = "release" | "apart";

/** REQ-2375: a hub row held for a steward in place of being merged: the rows it would gather, the
 * limit, the domains it gathers from with a name in each (null: none there), and the identifiers of
 * one kind it gathers from one domain. ``decision`` is null while it waits. */
export interface HeldHubRow {
  entity: string;
  hub_key: string;
  size: number;
  size_limit: number;
  domains: { domain_id: string; name: string | null }[];
  identifiers: {
    domain_id: string;
    key_space: string;
    source_table: string;
    source_column: string;
    raw_value: string;
  }[];
  decision: HeldDecision | null;
  decided_by: string | null;
}

/** REQ-2375 (Context Health): every held hub row the caller may be shown, decided or not; the others
 * still waiting are counted in ``hidden_count``. */
export const fetchHeldHubRows = (domains: ReadonlySet<string> | null) =>
  call<{ held: HeldHubRow[]; hidden_count: number }>(
    "fetchHeldHubRows",
    `/admin/entities/held${selectedDomainsQuery(domains)}`,
  );

/** Release a held hub row or keep it apart, from the entity's next refresh on. */
export const decideHeldHubRow = (name: string, hubKey: string, decision: HeldDecision) =>
  call<{ entity: string; hub_key: string; decision: HeldDecision }>(
    "decideHeldHubRow",
    `/admin/entities/${encodeURIComponent(name)}/held/${encodeURIComponent(hubKey)}`,
    { method: "PUT", body: JSON.stringify({ decision }) },
  );

/** REQ-2374: a block of an entity's rows past its block size limit, never compared: its key as
 * declared, its value, how many rows it holds and the limit it passed. */
export interface OversizedBlock {
  entity: string;
  domain_id: string;
  block_key: string;
  block_value: string;
  size: number;
  size_limit: number;
}

/** REQ-2374 (Context Health): every entity's blocks past its limit in the domains the caller
 * reaches; the others are counted in ``hidden_count``. */
export const fetchEntityBlocks = (domains: ReadonlySet<string> | null) =>
  call<{ blocks: OversizedBlock[]; hidden_count: number }>(
    "fetchEntityBlocks",
    `/admin/entities/blocks${selectedDomainsQuery(domains)}`,
  );
