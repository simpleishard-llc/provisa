// Copyright (c) 2026 Kenneth Stott
// Canary: 3f6ff1aa-c2c5-41f0-8215-28042c85bd12
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/** Types matching provisa/api/admin/types.py */

import type { MaskEntry } from "../lib/masks";
import type { LifecycleStatus } from "./lifecycle";
import { domainToSqlName } from "../naming";

// REQ-824: source-level CDC transport (Debezium/Kafka), entered once per source.
export interface SourceCdcConfig {
  bootstrapServers: string;
  topicPrefix: string;
  schemaRegistryUrl?: string | null;
  // REQ-1951: how the schema registry is reached; password and token are vault references.
  schemaRegistryAuth?: string | null;
  schemaRegistryUsername?: string | null;
  schemaRegistryPassword?: string | null;
  schemaRegistryToken?: string | null;
  schemaRegistryClientCert?: string | null;
  schemaRegistryClientKey?: string | null;
  schemaRegistryCa?: string | null;
  consumerGroupId?: string | null; // REQ-931: null/omitted = inherit Provisa-level default
}

/** REQ-2262: what became of each step of a source's setup; null = not decided yet. `decidedAt`
 * (ISO 8601) is when every step was last decided, null while any step is open. */
export interface SourceSetupOutcomes {
  tables: "registered" | "skipped" | null;
  relationships: "found" | "none_found" | "skipped" | null;
  query: "opened" | "done" | "skipped" | null;
  decidedAt: string | null;
}

export interface Source {
  id: string;
  type: string;
  // Null for a caller without source_registration: connection details are that right's.
  host: string | null;
  port: number | null;
  database: string | null;
  username: string | null;
  dialect: string | null;
  isSystem: boolean; // a source Provisa runs for itself: not offered by Register table
  withdrawn: boolean; // REQ-1921: out of production until put back
  indexesUnread: string | null; // REQ-2404: why its tables' indexes could not be read; null = they were
  setupOutcomes: SourceSetupOutcomes; // REQ-2262: the setup stepper's record
  cacheEnabled: boolean;
  cacheTtl: number | null;
  replicate: number | null; // REQ-826: null = Default; -1 never, N hot, 0 always
  region: string | null; // REQ-1921: the region its new tables start in; null = none
  loadProtected: boolean; // REQ-1141: scheduled-refresh-only load protection
  offPeakWindow: string | null; // REQ-1141: "HH:MM-HH:MM" maintenance window
  offPeakTz: string; // REQ-1141: IANA zone for the window
  sentinelPath: string | null; // REQ-1148: freshness sentinel marker URL
  downloadFrom: string | null; // REQ-2113: where its file is downloaded from
  freshnessGate: boolean; // REQ-860: gate reads on a freshness decision
  approvalHook: boolean; // REQ-204: the approval hook is asked for its every table
  maxLiveConcurrency: number | null; // cap on concurrent live reads; null = no cap
  gqlNamingConvention: string | null;
  path: string | null;
  allowedDomains: string[];
  description: string;
  mappingJson?: string | null;
  federationHintsJson?: string | null;
  /** What the password field holds, as it was entered: the value, or a reference someone typed.
   * Null for a caller who may not register sources. */
  passwordRef?: string | null;
  changeSignal: string; // REQ-929: source default change signal, inherited by its tables
  cdc?: SourceCdcConfig | null;
  // REQ-1865: its type fetches rows by key, so a table of it may be replicated row by row.
  rowFetchByKeys: boolean;
}

// REQ-1143: server-derived plain-English summary of a table's effective refresh/serving policy.
export interface RefreshPolicySummary {
  text: string;
  serving: "live" | "scheduled" | "cache" | "frozen";
  warning: string | null;
}

export interface Domain {
  id: string;
  description: string;
  graphqlAlias?: string | null;
  // REQ-609, REQ-2219: its stewards, people (user ids) whose domain_steward rows name it.
  stewards: string[];
  // REQ-2219 (amended 2026-11-24): what its Steward field names, people and roles as entered:
  // what the page shows of its own stewards.
  stewardField: { people: string[]; roles: string[] };
  // REQ-1363: the domain this one sits under; a role that lists the parent reaches this one too.
  parentDomainId?: string | null;
  // REQ-1363: the people it answers to -- a row naming it or a domain above it. Empty: PENDING,
  // unless it is a system domain.
  effectiveStewards: string[];
  isSystem: boolean; // domain_policy.system_like_domain_ids() (meta/ops/ontology/entities/"") -- never end-user-picked
}

// REQ-2153: a listed table in a domain the caller does not reach: its name and its listed
// columns' names, and nothing more.
export interface ListedNames {
  domainId: string;
  tableName: string;
  columnNames: string[];
}

// REQ-1634: a first-class DataProduct entity; a table or command is a member of any number of them, set on the product (REQ-1634).
/** A principal an Owner or Steward field names, as entered: a person or a role (REQ-2219). */
export type NamedPrincipal = { principal: string; kind: "person" | "role" };

// Field set aligned to the ODPS (Open Data Product Standard) metamodel — team/owner resolve to
// individuals via the existing role machinery; tags, terms, inputs and output ports are read
// from the meta domain (REQ-2125, REQ-2126) rather than stored here.
export interface DataProduct {
  id: string;
  domainId: string;
  name: string;
  // REQ-2219 (amended 2026-11-24): its owners, people (user ids) holding a data_product_owner row
  // naming it, a named role's holders among them, read through its owners relationship
  // (data_product_owners_meta). Rights are theirs.
  owners: string[];
  // REQ-2219 (amended 2026-11-24): what its Owner field names, people and roles as entered: what
  // a page shows of its owners.
  namedOwners: NamedPrincipal[];
  teamRole?: string | null;
  purpose: string;
  limitations: string;
  usage: string;
  version?: string | null;
  // REQ-1634 STATUS: changed only by its actions (publish, deprecate, retire, restore).
  status: LifecycleStatus;
  /** Why it was deprecated or retired. */
  statusReason?: string | null;
  /** A deprecated product's planned retirement, an ISO date. */
  retireOn?: string | null;
  /** The product a retired one's members moved to. */
  successorId?: string | null;
  support?: string | null;
  /** The support contact (email or URL) a catalog listing requires. */
  supportContact?: string | null;
  customProperties: Record<string, unknown>;
  /** When the product was created (ISO 8601), its ODPS productCreatedTs; set on insert. */
  createdAt: string;
}

/** One difference of a contract version from the one before it (REQ-2158). */
export interface ContractChange {
  kind: string;
  subject: string;
  before: string | null;
  after: string | null;
  breaking: boolean;
}

/** REQ-2180 CONTRACTS ARE DERIVED FROM THE OFFERS: a saved version of an offer's contract on a
 *  dataset, how it differs from the one before it, and when and by whom it was saved. */
export interface ContractVersion {
  version: string;
  changes: ContractChange[];
  saved_at: string;
  /** Who saved it; null when the system did (a configuration load). */
  saved_by: string | null;
}

// REQ-609/REQ-1634: a team role/visible_to ref resolved to one individual.
export interface UserSummary {
  // userId and email are user_management's; null for every other caller.
  userId?: string | null;
  displayName?: string | null;
  email?: string | null;
}

// REQ-1373: one org-level tag registry; appliesTo scopes which object types a tag may attach to.
// REQ-1634: a data product; REQ-2145: a glossary term; REQ-2208: a row rule, a role, a metric, a
// reference library document, and a section of one. Mirrors provisa.core.models.TAG_OBJECT_TYPES.
export type TagObjectType =
  | "source"
  | "domain" // REQ-1375 (amended 2026-12-08): a domain, technical for all its tables
  | "table"
  | "column"
  | "relationship"
  | "command"
  | "command_column" // REQ-1159: a command's output column
  | "product"
  | "term"
  | "rls_rule"
  | "role"
  | "metric"
  | "agent" // REQ-2465
  | "document"
  | "section";

export type TagFieldPolicy = "hidden" | "optional" | "required";

// REQ-1467: "none" is every tag that existed before; "required" refuses a bare assignment.
// There is deliberately no "optional" — a bare form would need a reading, and for `entity`
// that reading is a guessed entity type.
export type TagParamPolicy = "none" | "required";

// REQ-1375: whether a column derived from one carrying the tag is given it.
export type TagCopyRule = "never" | "same_values" | "any_use";

// REQ-1467: one permitted parameter value. The list is closed and maintainer-owned: an open
// one would accept a misspelt entity type, and the type nothing queries then reads as absence.
export interface TagParamValue {
  value: string;
  description: string;
}

export interface Tag {
  id: string;
  description: string;
  appliesTo: TagObjectType[];
  isSystem: boolean;
  // REQ-1443: the tag names what the object already IS, read off its own registration. It is
  // never assigned or unassigned — the picker does not offer it and the server refuses it.
  derived: boolean;
  // Whether the picker shows reason/expiresOn for this tag, and whether they're demanded.
  reasonPolicy: TagFieldPolicy;
  expiresPolicy: TagFieldPolicy;
  // REQ-1467: a parameterized tag is assigned as "{id}:{value}", e.g. "entity:customer".
  paramPolicy: TagParamPolicy;
  paramValues: TagParamValue[];
  // REQ-1943: a column carrying the tag is a sensitive column.
  sensitive: boolean;
  // Each assignment of the tag must cite a library document or section (a gap when it does not).
  requiresCitation: boolean;
  // Every object of the kinds in appliesTo must carry the tag; one without it is a missing row in
  // the tags report.
  required: boolean;
  // The domains whose objects the tag is offered on, and required on; none means every domain.
  allowedDomains: string[];
  copyToDerived: TagCopyRule;
  // The library sections that define the tag, and whether one of them changed or is gone.
  citations: LibraryCitation[];
  needsReview: boolean;
}

/** A library document, or a section of it (by heading, or by page when it has none), cited. */
export interface LibraryCitation {
  documentId: number | null;
  documentTitle: string;
  documentSource: string;
  sectionHeading: string | null;
  /** The headings the section sits under, outermost first (REQ-2389); null once it is gone, and
   * absent from a place just picked. */
  headingPath?: string | null;
  sectionPage: number | null;
  textSha256: string;
  citedBy: string | null;
  citedAt: string;
  /** "current", "drifted" (the section's text changed) or "broken" (it or the document is gone). */
  state: "current" | "drifted" | "broken";
  needsReview: boolean;
}

// REQ-1467: the registry id an assigned tag id refers to. Mirrors provisa.core.models.
// split_tag_id — leftmost separator wins, so a value may itself contain a colon.
export const TAG_PARAM_SEPARATOR = ":";

export function baseTagId(tagId: string): string {
  const at = tagId.indexOf(TAG_PARAM_SEPARATOR);
  return at === -1 ? tagId : tagId.slice(0, at);
}

export function tagParam(tagId: string): string | null {
  const at = tagId.indexOf(TAG_PARAM_SEPARATOR);
  return at === -1 ? null : tagId.slice(at + 1);
}

// REQ-1377: one tag on one object; exactly the fields implied by objectType are set.
/** An object a tag may be put on, named as an assignment names it, without the tag. */
export type TagTarget = Omit<TagAssignment, "tagId" | "reason" | "expiresOn">;

/** REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): every technical domain, those carrying
 *  technical built in, and the tables of one a person took technical off. */
export interface TechnicalScope {
  domains: string[];
  builtInDomains: string[];
  removedTableIds: number[];
}

/** Whether a table is technical by being in a technical domain, no person having taken it off. */
export const isTechnicalThroughDomain = (
  scope: TechnicalScope,
  domainId: string | null | undefined,
  tableId: number | undefined,
): boolean =>
  domainId != null &&
  scope.domains.includes(domainId) &&
  !scope.removedTableIds.includes(tableId as number);

/** An assignment a save of the tag's allowed domains left outside them; it stays. */
export interface TagOutsideAssignment {
  tagId: string;
  objectType: TagObjectType;
  objectKey: string;
  domains: string[];
}

export interface TagAssignment {
  tagId: string;
  objectType: TagObjectType;
  sourceId?: string | null;
  tableId?: number | null;
  columnName?: string | null;
  relationshipId?: string | null;
  // Tracked function/webhook name (commands are named, not serial-keyed).
  commandName?: string | null;
  // REQ-2145: the glossary term an objectType "term" assignment is on.
  termId?: number | null;
  // REQ-1634: the data product an objectType "product" assignment is on.
  productId?: string | null;
  // REQ-2208: the library document a "document" assignment is on, or a "section" one is in; the
  // section is named by its heading, or by its page when it has none (a PDF's pages).
  documentId?: number | null;
  sectionHeading?: string | null;
  sectionPage?: number | null;
  // REQ-2208: the row rule (its id), role or metric an assignment is on.
  rlsRuleId?: number | null;
  roleId?: string | null;
  metricName?: string | null;
  agentName?: string | null; // REQ-2465: the agent an assignment is on
  // REQ-1375 (amended 2026-12-08): the domain an objectType "domain" assignment is on.
  domainId?: string | null;
  // REQ-2145: on a column, put the tag on the column's term instead.
  alsoTerm?: boolean;
  tableRef?: string | null;
  // Why this tag is on this object; required for 'deprecated'.
  reason?: string | null;
  // ISO date; for 'deprecated' the planned removal date (typed for reporting).
  expiresOn?: string | null;
  // The assignment's own citations of the library, whether one needs review, and whether it
  // lacks the citation its tag requires. Read only: never sent with an assignment.
  objectKey?: string | null;
  citations?: LibraryCitation[];
  needsReview?: boolean;
  citationGap?: boolean;
}

export function domainGqlAlias(domain: Pick<Domain, "id" | "graphqlAlias">): string {
  if (domain.graphqlAlias) return domain.graphqlAlias.toLowerCase();
  if (!domain.id) return "";
  const parts = domain.id.split(/[^a-zA-Z0-9]+/);
  const acronym = parts
    .filter((p) => p && /[a-zA-Z]/.test(p[0]))
    .map((p) => p[0])
    .join("")
    .toLowerCase();
  return acronym || domain.id[0]?.toLowerCase() || "";
}

/** Mirror of provisa.compiler.naming.SYSTEM_SCHEMA_GQL_PREFIX (REQ-2163): the SDL prefix of each
 * system schema's root fields (`on_terms`, `op_queries`), keyed by domain id. */
export const SYSTEM_SCHEMA_GQL_PREFIX: Record<string, string> = { ontology: "on", ops: "op" };

/** Mirror of provisa.compiler.naming.domain_alias_map (REQ-471): each domain's alias, every one its
 * own. A computed alias another domain's alias also is is the domain's own name instead, so no
 * domain's root fields are grouped as another's. A system schema (ontology, ops) is named by its
 * own SDL prefix (REQ-2163), never by an alias: its computed alias is its own name and takes no
 * model domain's (opioids keeps "o" beside ops). */
export function domainAliasMap(
  domains: Pick<Domain, "id" | "graphqlAlias">[],
): Record<string, string> {
  const isSystem = (d: Pick<Domain, "id" | "graphqlAlias">) =>
    d.id in SYSTEM_SCHEMA_GQL_PREFIX && !d.graphqlAlias;
  const aliases = domains.map((d) => [d, domainGqlAlias(d)] as const);
  const taken = aliases.filter(([d, a]) => a && !isSystem(d)).map(([, a]) => a);
  const out: Record<string, string> = {};
  for (const [d, alias] of aliases) {
    // The no-domain row's alias is "": its tables take no prefix.
    const shared = taken.filter((a) => a === alias).length > 1;
    out[d.id] =
      alias && (isSystem(d) || (!d.graphqlAlias && shared)) ? domainToSqlName(d.id) : alias;
  }
  return out;
}

export interface TableColumn {
  id: number;
  columnName: string;
  // REQ-1958/REQ-1134: grant lists and mask settings are null for a caller without
  // view_governance — "not shown to you", which is not the same as an empty list.
  visibleTo: string[] | null;
  // The ordered mask list (null when not shown to the caller): the first entry a reader holds applies.
  masks: MaskEntry[] | null;
  /** REQ-1922: the source columns whose masks a materialized view's column started with. */
  masksCopiedFrom?: string[] | null;
  /** REQ-1922: the source columns whose hidden roles it started with. */
  readersCopiedFrom?: string[] | null;
  alias: string | null;
  computedSqlAlias: string;
  computedGqlAlias: string;
  description: string | null;
  dataType: string | null;
  /** REQ-826: dataType while its size was measured from the data and not declared; else null. */
  measuredType?: string | null;
  /** REQ-826: in a form, the measured size is declared as it stands when it is saved. */
  declareSize?: boolean;
  /** REQ-2171: the subtype the column was registered as; dataType is its base. */
  subtype?: string | null;
  nativeFilterType: string | null;
  /** Whether the source requires a value for this parameter; null where it is not recorded. */
  nativeFilterRequired?: boolean | null;
  /** REQ-1986: a steward made the parameter required for the table. */
  requiredBySteward?: boolean;
  // REQ-1739: dot-notation JSON extraction path for an `ingest` push source's column mapping.
  path?: string | null;
  /** REQ-421, REQ-2000: the column is an embedding of this registered model. */
  embedding?: boolean;
  embeddingModel?: string | null;
  isPrimaryKey: boolean;
  isForeignKey: boolean;
  isAlternateKey: boolean;
  // REQ-2141 (amended 2026-12-07, PROJECTIONS AND DEMO GROUNDING): a view's column projecting a key
  // of the one table it reads unchanged (dim_pet.id from pets.id), a key of the view the server
  // derives from its lineage. Read only: no form sets it.
  isProjectedKey?: boolean;
  scope: string;
  // REQ-1360: metadata-only discoverability flags — set when the owning table has
  // enableAggregates/enableGroupBy AND this column is classification-eligible.
  isImplicitMeasure: boolean;
  isImplicitDimension: boolean;
  // REQ-1494: the column's kind of fake as declared ("categories((a, b))", "email()"), and
  // whether it is stable -- the same on every engine.
  fake?: string | null;
  fakeStable?: boolean;
  // REQ-1494: the portable definition version a stable fake is pinned to, set when it is saved.
  fakeStableVersion?: number | null;
  // REQ-1494, REQ-1939: the synthetic rule laid over the fake, used by synthetic generation only.
  syntheticRule?: string | null;
  // REQ-1494: the column is tagged pii (marked in test-data mode when it declares no fake).
  isPii?: boolean;
  // REQ-2145: the glossary term the column is pii through; null when it is pii by its own mark
  // or not at all.
  piiTerm?: string | null;
  // REQ-1923 (amended 2026-12-12): of a table not yet registered, the tags its source supplies for
  // the column and those of them the person removed; a registered column's are its assignments.
  suppliedTags?: string[];
  declinedTags?: string[];
  // REQ-2282 (amended 2026-12-12): of a table not yet registered, the text tags stated for it.
  tags?: string[];
}

/** REQ-1375: a tag on a column. */
export interface DeclinedTag {
  column: string;
  tagId: string;
}

/** REQ-1375: a tag a derived column is given of the columns it comes from: those the caller reads,
 *  and how many more there are. */
export interface CopiedTag extends DeclinedTag {
  sources: string[];
  hidden: number;
}

// REQ-1360: metadata-only Kimball measure annotation for a table's implicit_measures.
export interface ImplicitMeasure {
  column: string;
  aggFuncs: string[];
}

// REQ-2074: a value a write grant sets on a column itself -- the request's session variable
// `name`, a literal `value`, or the time of the write. The statement may not supply it.
export interface WritePreset {
  column: string;
  source: "session" | "literal" | "now";
  name: string | null;
  value: string | null;
}

export type WriteOperation = "insert" | "update" | "delete";

// REQ-2074: what one role may write to the table by one operation. rows/check null: the role's
// read row filter on the table; "TRUE": every row.
export interface WriteGrant {
  role: string;
  operation: WriteOperation;
  columns: string[];
  rows: string | null;
  check: string | null;
  presets: WritePreset[];
}

// REQ-1093: a declared UNIQUE constraint (single-column or composite).
export interface UniqueConstraint {
  name: string;
  columns: string[];
}

/** REQ-2378: a column whose value is a scalar SQL expression over the row's own columns. */
export interface ComputedColumn {
  name: string;
  expression: string;
  /** The type of its value, as the server derives it from the saved expression; null where the
   * expression does not tell it, and for one not saved yet. */
  dataType: string | null;
  /** REQ-2145: the term it carries pii through; null when it carries none, or is tagged itself. */
  piiTerm: string | null;
}

export interface LiveOutputConfig {
  type: "sse" | "kafka";
  topic: string | null;
  keyColumn: string | null;
  bootstrapServers: string | null;
  role?: string | null; // REQ-286: the role a Kafka output publishes as
}

export interface LiveKafkaConfig {
  topic: string;
  format?: string;
  keyColumn?: string | null;
  // REQ-813: the column Provisa fills with the time it lands each message.
  landingTimeColumn?: string | null;
}

export interface LiveDeliveryConfig {
  queryId?: string | null;
  watermarkColumn?: string | null;
  pollInterval: number;
  strategy: "poll" | "native" | "debezium" | "kafka";
  kafka?: LiveKafkaConfig | null;
  outputs: LiveOutputConfig[];
}

// REQ-874: a table's incremental-reload (delta) declaration. The cursor field is the table's
// watermarkColumn. Defined only for a SQL source (refused by name otherwise). null = whole-copy.
export interface DeltaConfig {
  query?: string | null; // source-native delta query; null = generated for a SQL source
  apply: "upsert" | "append";
  deletes: "none" | "tombstone";
  tombstoneColumn?: string | null;
  rebuildEvery?: number | null; // seconds between whole rebuilds; null = never on a clock
}

// REQ-1907: one role's staleness tolerance on a table, in seconds.
export interface RoleTtl {
  role: string;
  ttl: number;
}

/** REQ-194, REQ-627: the custom root fields a table served in a Hasura preset is read by, each
 * under that exact name; null = the name composed from the table's root field. */
export interface RootFields {
  selectByPk: string | null;
  selectAggregate: string | null;
}

// REQ-318: a table's paging as declared — a paged REST endpoint's type and parameters, or a
// connection table's row bound (provisa/core/paging.py). Unset fields are null.
export type PagingKind = "endpoint" | "connection";
export type PagingType = "link_header" | "cursor" | "offset" | "page_number" | "last_row";
export interface Paging {
  type: PagingType | null;
  cursorField: string | null;
  cursorParam: string | null;
  pageParam: string | null;
  pageSizeParam: string | null;
  pageSize: number | null;
  maxPages: number | null;
  maxRows: number | null;
  // REQ-316: the property of a REST answer its rows sit under; null when the answer is the rows.
  rowsField: string | null;
}

/** A data-quality checker table whose contract scans a table (REQ-1443). */
export interface QualityChecker {
  tableId: number;
  tableName: string;
  sourceId: string;
  /** pass | fail | warn | error | skipped: the last scan's worst check; null before a first scan. */
  outcome: string | null;
  /** When the last scan ran (ISO 8601); null before a first scan. */
  scanTime: string | null;
}

export interface RegisteredTable {
  id: number;
  /** REQ-2307: what it was read at; a save sends it back, and is refused once it is not current. */
  version: number;
  sourceId: string;
  domainId: string;
  schemaName: string;
  tableName: string;
  alias: string | null;
  // REQ-2361: the SQL schema and name a statement names it by, read from the server's names table
  // (never computed here); null when the published build names no such table.
  sqlSchema: string | null;
  sqlName: string | null;
  description: string | null;
  // REQ-413: when it was registered (ISO 8601); null only for a draft not yet registered.
  registeredAt: string | null;
  cacheTtl: number | null;
  roleTtl: RoleTtl[]; // REQ-1907: role → TTL; effective = max(cache_ttl, role_ttl(role))
  rootFields: RootFields; // REQ-194, REQ-627: edited on Identity, kept from a Hasura import
  // REQ-318: what reads the table page by page (null: nothing does), its declared paging, and
  // the operator's graphql_remote.max_rows a connection table's own bound may only lower.
  pagingKind: PagingKind | null;
  pagination: Paging | null;
  pagingCeilingRows: number | null;
  replicate: number | null; // REQ-826: null = inherit source
  region: string | null; // REQ-1921: where its data lives; null = no region
  // REQ-1921: out of production until put back: the table itself, and its source.
  withdrawn: boolean;
  sourceWithdrawn: boolean;
  rowMaterialize: boolean; // REQ-1865: replicated row by row, fetched by key
  loadProtected: boolean | null; // REQ-1141: null = inherit source
  offPeakWindow: string | null; // REQ-1141: "HH:MM-HH:MM" window override
  offPeakTz: string | null; // REQ-1141: window zone override
  refreshPolicySummary: RefreshPolicySummary | null; // REQ-1143: server-derived effective policy
  gqlNamingConvention: string | null;
  // REQ-1634: this table's root query field name in the compiled data-plane GraphQL schema,
  // server-derived (provisa.compiler.naming.generate_name) — null if no role's schema exposes it.
  graphqlFieldName: string | null;
  // REQ-1163: how the relation travels in time -- "bitemporal" (as_of and as_recorded), "snapshot"
  // (an Iceberg or Delta table: as_recorded alone), "history" (an ontology table, REQ-2401: as_of
  // alone) -- or null; server-derived.
  timeTravel: "bitemporal" | "snapshot" | "history" | null;
  // REQ-1443: "provisa/<domain-slug>/<table>" — the pgwire names a contract's dataset uses,
  // server-derived (provisa.dq.contract.meta_dataset) — null if no role's context exposes it.
  dqDataset: string | null;
  // REQ-1443: the checker tables whose contracts scan this table, and each one's last scan.
  qualityCheckers: QualityChecker[];
  watermarkColumn: string | null;
  changeSignal: string | null;
  probeQuery: string | null;
  probeType: string | null;
  freshnessCommand: string | null; // REQ-858: the command its freshness is asked of
  freshnessUnknown: string | null; // REQ-858: why that command last gave no answer; null when it did
  columns: TableColumn[];
  // REQ-2074: null for a caller without view_governance, as a column's grant lists are.
  writeGrants: WriteGrant[] | null;
  uniqueConstraints: UniqueConstraint[]; // REQ-1093
  computedColumns: ComputedColumn[]; // REQ-2378
  // REQ-1375: the tags its derived columns were given of their sources; null: not told.
  copiedTags?: CopiedTag[] | null;
  /** Of a form not saved yet: the tags its save would copy that the person took off. */
  declinedTags?: DeclinedTag[];
  apiEndpoint: string | null;
  /** Why the table names no endpoint: its OpenAPI source's document could not be read. */
  apiEndpointError: string | null;
  viewSql: string | null;
  // REQ-2426: why the view's SQL is not shown (it reads data outside the caller's access); null
  // when it is shown or the table is no view. A save then leaves viewSql out, keeping it as stored.
  viewSqlWithheld?: string | null;
  // REQ-2281: what writes the view's SQL, which is changed there and nowhere else; null or absent
  // for a view of one's own and for a table.
  generatedFrom?: {
    kind: "entity" | "entities" | "library" | "metrics";
    entity: string | null;
  } | null;
  dqContract: string | null; // REQ-1443: the checker contract this results table lands the scans of
  profilerSourceId?: string | null; // REQ-1934: the Data Profiler source this table is a member of
  queryTemplate?: string | null; // REQ-1670: the Cypher a neo4j table runs (neo4j tables only)
  fileGlob?: string | null; // REQ-788: one logical table over a glob of files (files sources only)
  arguments?: Record<string, unknown> | null; // REQ-2061: an API's arguments fixed for every read
  landingFilter?: string | null; // REQ-2062: the predicate its replica's rows pass
  freshnessGate?: boolean | null; // REQ-860: null = inherit source
  readWait?: number | null; // REQ-2224: seconds a read waits with nothing landed; 0 answers no rows
  sourceFileColumn?: string | null; // REQ-788: optional column carrying each row's file path
  importSet?: string | null; // REQ-1954: a ServiceNow table's import set; null: inserts go direct
  /** REQ-252: staged in its form, not stored: its next save reads the columns the live source
   * has and adds those the table lacks, as registration with discovery does. */
  discover?: boolean;
  materialize: boolean;
  mvRefreshInterval: number;
  mvDebounceQuiet: number; // REQ-963: seconds of quiet before firing; 0 = real-time
  mvDebounceMaxDelay: number; // REQ-963: staleness cap under continuous churn
  pushDebounceQuiet: number; // REQ-1733: kafka/websocket CDC landing debounce
  pushDebounceMaxDelay: number; // REQ-1733: staleness cap under continuous message churn
  mvConsistency: string; // REQ-879: "shared" (fleet-coordinated) | "distributed" (per-instance)
  mvPreprocess: string | null; // REQ-1165: inline preflight(rows, ctx) check source; null = no check
  mvHoldOnFailingChecks: boolean; // REQ-2133: built-in preflight on its inputs' failing checks
  /** REQ-2109: the columns identifying the same thing across versions; [] = none declared. */
  businessKey: string[];
  /** REQ-2109: the column holding the date the business gives the record. */
  validTime: string | null;
  /** REQ-2109: the column holding when this version was entered or changed. */
  recordedTime: string | null;
  mvPersist: string; // REQ-965: replace | append | upsert
  mvPrimaryKey: string[]; // REQ-970: row identity (required for upsert / incremental)
  mvIncremental: boolean; // REQ-969: incremental maintenance
  /** REQ-2249: seconds between whole rebuilds of a view kept by a @change function. */
  mvRebuildEvery: number | null;
  /** REQ-2249: whether the incremental setting may be on; when not, the refusal's code. */
  incrementalOption: IncrementalOption;
  mvCalendar: string | null; // REQ-962: snapshot-schedule calendar name (null = not periodic)
  mvGrain: string | null; // REQ-962/1168: nesting grain ("daily".."annual") or nth-weekday ("3WE"/"LFR")
  mvAllowedLateness: number; // REQ-961: seal-deadline slack in seconds
  mvExpectedEvents: string[] | null; // REQ-961: preflight freshness inputs (null = all lineage inputs)
  mvBusinessDayGrain: boolean; // REQ-962: gate snapshot windows to business days
  productIds: string[]; // REQ-1634: the products it is a member of, read-only: set on the product
  enableAggregates: boolean;
  enableGroupBy: boolean;
  approvalHook: boolean; // REQ-204: the approval hook is asked for it
  mdmMapping: boolean; // REQ-2281: entity builds read it as the canonical MDM crosswalk table
  canDeployToDb: boolean;
  writeOps: string[]; // the data writes the table's source can take (insert, update, delete)
  live: LiveDeliveryConfig | null;
  delta?: DeltaConfig | null; // REQ-874: incremental-reload declaration (absent on older fixtures)
  modelingRole?: "fact" | "dimension" | null; // REQ-1322: star-schema role for the Explore browser
  // REQ-1443: what the table already is, computed by the server (fact, dimension, data_quality,
  // entity_links, library, parameterized): never assigned, stored or edited.
  derivedTags: string[];
  modelingHistory?: unknown; // REQ-1322: server-owned modeling audit trail (shape not consumed by UI)
  viewMetrics?: ViewMetricsSpec | null; // REQ-1318: declarative metric-composed view (null = free-hand SQL)
  implicitMeasures: ImplicitMeasure[]; // REQ-1360: metadata-only, populated only when enableAggregates
  implicitDimensions: string[]; // REQ-1360: metadata-only, populated only when enableGroupBy
}

/** The fields of a table every table list reads (fragment ListedTableFields, hooks/admin.graphql). */
export const LISTED_TABLE_FIELDS = [
  "id",
  "version",
  "sourceId",
  "domainId",
  "schemaName",
  "tableName",
  "alias",
  "sqlSchema",
  "sqlName",
  "description",
  "withdrawn",
  "sourceWithdrawn",
  "viewSql",
  "viewSqlWithheld",
  "generatedFrom",
  "materialize",
  "productIds",
  "dqContract",
  "dqDataset",
  "timeTravel",
  "apiEndpoint",
  "modelingRole",
  "derivedTags",
  "registeredAt",
  "viewMetrics",
  // REQ-2141 (amended 2026-12-07): a single-column unique constraint's column is a key its
  // table's Class holds (tableIdentifiers).
  "uniqueConstraints",
] as const;

/** The fields of a column TableListQuery reads. */
export const LISTED_COLUMN_FIELDS = [
  "id",
  "columnName",
  "alias",
  "computedSqlAlias",
  "description",
  "dataType",
  "subtype", // REQ-826: money is stored as a numeric and declares its size
  "nativeFilterType",
  "nativeFilterRequired",
  "requiredBySteward",
  "isPrimaryKey",
  "isForeignKey",
  "isAlternateKey", // REQ-2141 (amended 2026-12-07): an alternate key is a key (tableIdentifiers)
  "isProjectedKey", // REQ-2141 (amended 2026-12-07): a view's projected key is a key (tableIdentifiers)
] as const;

/** A table as TableRowsQuery reads it: without its columns. */
export type TableRow = Pick<RegisteredTable, (typeof LISTED_TABLE_FIELDS)[number]>;

/** A column as TableListQuery reads it. */
export type ListedColumn = Pick<TableColumn, (typeof LISTED_COLUMN_FIELDS)[number]>;

/** A table as TableListQuery reads it: what the pages that pick, name or count tables use. */
export interface ListedTable extends TableRow {
  columns: ListedColumn[];
  computedColumns: ComputedColumn[]; // REQ-2378
}

// REQ-1318: declarative metric-composed view definition. Mutually exclusive with
// viewSql — the server generates (and regenerates on metric change) the view SQL.
export interface ViewMetricsSpec {
  metrics: string[];
  dimensions: string[];
  filters: string[];
}

// REQ-1443: the data-quality contract as the builder panel holds it. The contract TEXT stays the
// source of truth — these rows are a parse of it, returned by the server so the soda / Great
// Expectations dialects have exactly one implementation and the panel has none.
export interface DqCheck {
  columnName: string; // "" for a dataset-level check
  checkType: string;
  definition: string; // the check's own args as authored, not a normalized summary
  // Keys GX writes beside type/kwargs (id, meta, notes), kept verbatim; "" for soda.
  extra: string;
}

export interface DqContract {
  dataset: string | null;
  checker: string;
  checks: DqCheck[];
  error: string | null; // non-null = the text does not parse; the editor keeps what was typed
}

export interface DqContractText {
  text: string;
  error: string | null;
}

// REQ-1443 clause 7: a dry run's per-check outcome. Nothing is landed — this is what proves the
// contract's dataset resolved to the table the operator meant.
export interface DqDryRunCheck {
  columnName: string | null;
  checkType: string;
  outcome: string; // pass | fail | warn | error | skipped
  rowsTested: number | null;
  failedRows: number | null;
  value: number | null;
  diagnostics: string | null; // the per-check-type jsonb block, as JSON text
}

export interface DqDryRun {
  success: boolean;
  message: string;
  checkerVersion: string | null;
  checks: DqDryRunCheck[];
}

// REQ-1443 clause 7: the check catalog the picker renders. The vocabulary is the server's — the
// panel offers what provisa.dq.catalog says a checker can express against a column of that type,
// and knows no check names of its own.
export interface DqCheckParam {
  name: string;
  valueType: string; // string | number | integer | boolean | column | sql
  required: boolean;
  choices: string[]; // empty = free text
}

export interface DqCheckKind {
  checkType: string;
  scope: string; // dataset | column
  params: DqCheckParam[];
  comparators: string[]; // empty = the check takes no threshold
  metrics: string[];
  levels: string[]; // the severities this check can carry, e.g. warn | fail
  thresholdUnits: string[]; // empty = the threshold is a bare number
}

export interface DqCheckColumn {
  name: string;
  dataType: string | null;
  checks: DqCheckKind[]; // already scoped to this column's type
}

export interface DqCheckCatalog {
  datasetChecks: DqCheckKind[];
  columns: DqCheckColumn[];
  error: string | null; // non-null = the dataset resolves nowhere; no columns to scope by
}

export interface DqCheckCatalogVars {
  checker: string;
  dataset: string;
}

// The arguments the picker, threshold and severity editors produce for ONE check. `params` is JSON
// text on purpose: typing it here would put the checker's vocabulary in the browser, which is the
// thing provisa.dq.catalog exists to keep in one place.
export interface DqCheckBuildInput {
  checkType: string;
  columnName: string;
  params: string;
  comparator: string;
  thresholdValue: number | null;
  metric: string;
  unit: string;
  level: string;
}

export interface DqCheckDefinition {
  definition: string;
  error: string | null;
}

export interface DqCheckDefinitionVars {
  checker: string;
  check: DqCheckBuildInput;
}

// REQ-1670/REQ-1683: Register Table on a query-API source (neo4j, sparql) previews the query
// before registering it.
export interface QueryPreviewVars {
  sourceType: "neo4j" | "sparql" | "mongodb" | "cosmosdb" | "qdrant" | "elasticsearch";
  sourceId: string;
  query: string;
  /** REQ-1980: a MongoDB native query's sample arguments. */
  arguments?: { name: string; dataType: string; value: string | null }[];
}

export interface QueryPreview {
  rows: Record<string, unknown>[];
  columns: { name: string; dataType: string; path?: string | null }[];
  error: string | null;
}

export interface DqContractParseVars {
  checker: string;
  contractText: string;
}

export interface DqContractBuildVars {
  checker: string;
  dataset: string;
  checks: DqCheck[];
}

export interface DqDryRunVars {
  sourceId: string;
  contractText: string;
}

// The checker source types REQ-1443 ships. Soda is Elastic-Licence (self-host and desktop only);
// Great Expectations is Apache-2.0. Mirrors provisa.dq.contract.CHECKERS.
export const DQ_CHECKERS = ["soda", "great_expectations"] as const;

// The sentinel source id for DERIVED relations — defined by their declaration (view_sql,
// entity/fact lowering), not scanned from an external system. Mirrors the backend
// provisa.core.models.DERIVED_SOURCE_ID; provenance is the definition's lineage.
export const DERIVED_SOURCE_ID = "__derived__";

// REQ-1317: a registered semantic metric. `fromFact` names the source fact when the
// metric was auto-derived from a fact registration (REQ-1320); null for hand-authored.
/** A run of a metric's expression text: the table it names, and the column when it names one of its
 * columns; both null for any other text, and for a table or column the caller is not answered. */
export interface MetricExpressionPart {
  text: string;
  tableId: number | null;
  column: string | null;
}

/** REQ-1319: a dimension by what it is a column of; `path` the foreign keys naming a role-playing
 * dimension's path, empty for any other. */
export interface MetricDimension {
  name: string;
  tableId: number;
  table: string;
  column: string;
  path: string[];
}

/** REQ-2259: what a metric's panel links to, by the server's ids: each narrowed to what the caller
 * is answered. */
export interface MetricLinks {
  termId: number | null;
  factTableId: number | null;
  /** Those of the metric's domains the caller is listed. */
  listedDomains: string[];
  /** The whole expression, in order. */
  expressionParts: MetricExpressionPart[];
  /** `dimensions`, each by its table and column. */
  dimensionColumns: MetricDimension[];
  /** REQ-1318: the views composed from the metric. */
  dependentViews: { tableId: number; name: string }[];
}

export interface Metric extends MetricLinks {
  name: string;
  expression: string;
  datatype: string | null;
  description: string | null;
  aiContext: string | null;
  // Null for a caller without view_governance (REQ-1958): who a metric is granted to is a grant list.
  visibleTo: string[] | null;
  fromFact: string | null;
  // REQ-2243: the glossary term the metric names, by its name.
  term: string | null;
  // REQ-1319: the dimensions it may be grouped by, as table.column, stated by the server once
  // (compiler/metric_dimensions.py) and narrowed to the columns the caller is answered.
  dimensions: string[];
  // REQ-1319 (amended 2026-12-04): its domains, derived by the server from the tables it reads and
  // through the metrics it references, theirs; never declared.
  domains: string[];
  // REQ-2342: the people its Owner field names (metric_owner rows naming it, REQ-2219).
  owners: string[];
  // REQ-2319: listed in every domain, not only the domains it reads.
  public: boolean;
}

// REQ-2243: a governed metric a dataset uses, as its reader may see it (no expression).
export interface DatasetMetric {
  name: string;
  description: string | null;
  aiContext: string | null;
  term: string | null;
  termDefinition: string | null;
  termCalculationMethod: string | null;
}

/** REQ-1586: direct (a foreign key), through a junction table, or through a shared dimension. */
export type RelationshipShape = "direct" | "junction" | "shared_dimension";

/** REQ-2371 (amended 2026-12-03): what a relationship means. identity: its source column names
 * the same thing its target column names; lookup: many-to-one onto the target's key, the target
 * row a value of the source row; hierarchical: the one side's row is the parent of the many
 * side's; related: two different things. */
export type RelationKind = "identity" | "lookup" | "hierarchical" | "related";

/** The kinds in the order the kind picker lists them. */
export const RELATION_KINDS: readonly RelationKind[] = [
  "identity",
  "lookup",
  "hierarchical",
  "related",
];

export interface Relationship {
  id: number;
  sourceTableId: number;
  targetTableId: number | null;
  sourceTableName: string;
  sourceDomainId: string;
  targetTableName: string;
  sourceColumn: string;
  targetColumn: string | null;
  cardinality: string;
  materialize: boolean;
  refreshInterval: number;
  targetFunctionName: string | null;
  functionArg: string | null;
  alias: string | null;
  graphqlAlias: string | null;
  // REQ-1417: the relationship as the SQL plane spells it — what ?include= takes. Server-derived
  // by the naming authority; the client must never transliterate graphqlAlias itself.
  physicalName: string | null;
  computedCypherAlias: string | null;
  // REQ-351, REQ-1586: the Cypher type the server serves this edge as; never derived here.
  cypherType: string | null;
  autoSuggested: boolean;
  disableCypher: boolean;
  /** REQ-2141: the rows it joins are the same entity (two tables one term grounds, keys 1:1). */
  sameEntity: boolean;
  /** REQ-2371: identity, lookup, hierarchical or related: the suggested kind until a steward
   * confirms it; null on a generated one, which carries none. */
  relationKind: RelationKind | null;
  relationKindConfirmed: boolean;
  /** REQ-1531, REQ-020: it waits for a review: the other domain has not reviewed it, or a column it
   * joins on changed since it was last saved. */
  needsReview: boolean;
  // REQ-1586: junction declaration. Present only on a junction-backed edge; viaLabelSource says
  // where the exposed Cypher type name comes from (column | table | fixed).
  // The ERD keys its nodes by registered-table id, so it needs the id as well as the name
  // (REQ-1588).
  viaTableId: number | null;
  viaTableName: string | null;
  viaSourceColumn: string | null;
  viaTargetColumn: string | null;
  viaTypeColumn: string | null;
  viaTypeValue: string | null;
  viaLabelSource: string | null;
  /** REQ-1586 (amended 2026-11-22): the model type, read from the server, never derived here. */
  shape: RelationshipShape;
  /** REQ-1586: the edge's properties, as Cypher serves them (a junction's other columns). */
  properties: string[];
  // REQ-2099: the target's parameters this edge feeds, each from a source column.
  parameters: RelationshipParameter[];
  /** REQ-2249: the code resolver set this edge is part of; changed and retired only through it. */
  codeResolver?: string | null;
  /** REQ-1921: an end or its junction is withdrawn (listed only with includeWithdrawn). */
  withdrawn: boolean;
  /** REQ-2281: made by the schema build, stored nowhere: read, never edited or deleted. */
  generated?: boolean;
}

/** REQ-2249: a code resolver set as the form saves and shows it. */
/** REQ-2249: whether a view's incremental setting may be on. When not, `code` names why (the
 * serverErrors catalog words it) and `reason` is the server's English text. */
export interface IncrementalOption {
  available: boolean;
  code: string | null;
  reason: string | null;
}

/** What a code resolver set is saved with. */
export interface CodeResolverInput {
  id: string;
  resolver: string;
  sourceTable: string;
  sourceColumn: string;
  sourceMatch: string;
  targetTable: string;
  targetColumn: string;
  targetMatch: string;
  refreshInterval: number;
  /** Its landed matches are kept by the resolver's @change function. */
  incremental: boolean;
  /** Seconds between whole rebuilds; required while `incremental`. */
  rebuildEvery: number | null;
}

export interface CodeResolver extends CodeResolverInput {
  incrementalOption: IncrementalOption;
}

export interface RelationshipParameter {
  parameter: string;
  sourceColumn: string;
}

// REQ-2188: what a row rule narrows: reading a row, updating it or deleting it.
export type RuleRight = "R" | "U" | "D";

export interface RLSRule {
  id: number;
  tableId: number | null;
  domainId: string | null;
  actionName?: string | null; // REQ-1679: a tracked function/webhook target, by name
  tagId?: string | null; // REQ-1384: the rule covers every table carrying this tag
  roleId: string;
  filterExpr: string;
  description: string; // REQ-2081: what the rule is for
  rights: RuleRight[]; // REQ-2188: what the rule narrows; each in at most one rule
}

// REQ-1484: an artifact that references a column the administrator is about to rename or drop.
// breaksOn is "rename" for anything authored against the column's exposed SQL name (views, MVs,
// metric expressions, RLS predicates, DQ contracts) and "remove" for stores of the physical
// column_name (relationships, glossary bindings, tags), which survive a rename.
export interface ColumnDependent {
  kind: string;
  name: string;
  detail: string;
  breaksOn: string;
}

export interface ColumnDependentsResult {
  columnName: string;
  dependents: ColumnDependent[];
}

export interface MutationResult {
  success: boolean;
  message: string;
  // REQ-1350: stable server error/status code + interpolation params for client-side i18n.
  code?: string | null;
  params?: Record<string, unknown> | null;
}
