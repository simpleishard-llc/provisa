// Copyright (c) 2026 Kenneth Stott
// Canary: 1b9a4102-8560-44b2-989d-abad05c5affa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1387: business-glossary curation client. Terms are lifecycle-managed by
// the semantic layer; this surface carries the human curation — rename,
// definitions, ref moves, experts, abstract terms and their typed edges.

import { serverMessage, requestFailed } from "../i18n/serverMessage";
import { changesTables } from "./servedTables";

const API_BASE = import.meta.env.VITE_API_BASE || "";

// Closed enums — the server rejects anything else.
export const GLOSSARY_REL_TYPES = [
  "KIND_OF",
  "RELATED_TO",
  "PART_OF",
  "SYNONYM_OF",
  "VALID_VALUE_OF",
  "DERIVED_FROM",
  "REPLACES",
  "PREFERRED_TERM_FOR",
  "TRANSLATION_OF",
  "ANTONYM_OF",
] as const;
export type GlossaryRelType = (typeof GLOSSARY_REL_TYPES)[number];

// REQ-1592: a term's scope as the whole org rather than a named set of domains. Exclusive — it
// never appears alongside a domain — and declaring or lifting it takes `org_glossary_rw`.
export const ENTERPRISE_DOMAIN = "*";

export const GLOSSARY_EXPERT_KINDS = ["expert", "author"] as const;
export type GlossaryExpertKind = (typeof GLOSSARY_EXPERT_KINDS)[number];

/** A term's status (REQ-1387, REQ-2144), set by people: draft (the default), approved (a
 * steward's choice, which needs a definition), deprecated or retired. */
export type TermStatus = "draft" | "approved" | "deprecated" | "retired";

/** A term's grounding (REQ-1387), computed and never set: it looks down the term's paths to data.
 * grounded_pending: every path down has a term not yet approved between it and the data. */
export type TermGrounding = "grounded" | "grounded_pending" | "not_grounded";

export interface GlossaryTermSummary {
  id: number;
  name: string;
  definition: string | null;
  // REQ-2243: how the measure the term names is computed, in business language.
  calculation_method: string | null;
  is_abstract: boolean;
  deprecated: boolean;
  ref_count: number;
  // REQ-1387 (RELATED_TO HOLDS THE PLACE): the RELATED_TO edges the term is on, either end.
  related_to: number;
  // REQ-2130: the tables the term grounds (as a class term).
  table_count: number;
  // REQ-2130/2141: grounded in several tables that same-entity relationships do not all join.
  identity_gap: boolean;
  export_excluded: boolean;
  // Curator soft delete: the term keeps its refs but no consuming surface binds it —
  // agent term search skips it and metadata export withholds it.
  retired: boolean;
  // REQ-1387: server-computed from the term graph, never derivable here.
  grounding: TermGrounding;
  // REQ-1387: an agent sees the term by name (approved on a path to data, or a defined draft on
  // a path holding an approved term).
  agent_visible: boolean;
  // REQ-1591: a rooted term's domains are DERIVED from its refs' tables, an abstract term's are
  // DECLARED. Empty means unscoped — reachable by any glossary-right holder.
  domains: string[];
  // REQ-2146: how many findings the term has (GET /admin/glossary/findings lists them).
  findings: number;
  status: TermStatus;
  // REQ-2144: why it was deprecated or retired, who said so, and a deprecation's planned
  // retirement; none on a draft or an approved term.
  status_reason: string | null;
  status_by: string | null;
  retire_on: string | null;
}

/** REQ-2141 (NAMED GROUNDING EDGES): what a grounding is to its term, derived by the server: class (a
 * table grounding), own (a column of a table the term classes) or ref (a column of any other). */
export type GroundingEdge = "class" | "own" | "ref";

/** A table or a column of it (``column_name`` null for the table itself) a term is grounded to. */
export interface GroundedTo {
  table_id: number;
  table_name: string;
  alias: string | null;
  domain_id: string;
  column_name: string | null;
  column_alias: string | null;
  edge_kind: GroundingEdge;
}

/** REQ-2277 (amended 2026-12-23): a term as the term list reads it, every column in one request. */
export interface ListedGlossaryTerm extends GlossaryTermSummary {
  /** The first table or column the term is grounded to that the caller is served; null where it has
   * none of its own (it may still be grounded through other terms, REQ-1387). */
  grounded_to: GroundedTo | null;
  /** The relationships it is on, either end, as its detail lists them (rejected ones left out). */
  relationships: number;
}

export interface GlossaryRef {
  table_id: number;
  column_name: string;
  /** The names SQL serves the column and its table by; null where none is set. */
  column_alias: string | null;
  source_id: string;
  schema_name: string;
  table_name: string;
  alias: string | null;
  domain_id: string;
  /** REQ-2145 (amended 2026-12-21): the column's type is text, the only kind natural_language on
   * the term reaches. */
  text: boolean;
  edge_kind: GroundingEdge;
}

export interface GlossaryEdge {
  term_id: number;
  rel_type: GlossaryRelType;
  /** REQ-2281 rule 2 (amended 2026-12-03): proposed by a table relationship's kind until a
   * steward confirms it; every edge a person states is confirmed. */
  status?: GlossaryEdgeStatus;
  name: string;
  // REQ-1591: the related term's domains, which tell related terms of one name apart
  domains: string[];
}

export type GlossaryEdgeStatus = "proposed" | "confirmed" | "rejected";

/** REQ-2281 rule 2: a proposal a steward rejected, read only on the term's rejected list.
 * ``direction`` is the side this term is on: "out" when it is the edge's from term. */
export interface GlossaryRejectedEdge extends GlossaryEdge {
  direction: "out" | "in";
}

export interface GlossaryExpert {
  user_id: string;
  kind: GlossaryExpertKind;
}

/** A table a term's page names, and the name SQL serves it by. */
export interface TableNamed {
  table_id: number;
  table_name: string;
  alias: string | null;
  domain_id: string;
}

/** One end of a table relationship: its table, and the term the table grounds where the caller may
 * read one. */
export interface TableRelationshipEnd extends TableNamed {
  term: { id: number; name: string } | null;
}

/** REQ-2281 (amended 2026-12-23, THE TABLES SAY HOW THEY CONNECT): a relationship a table of the
 * term takes part in, by its own name. ``from`` is the table whose rows state it: the junction, or
 * the table that holds the reference. */
export interface TableRelationship {
  id: string;
  name: string;
  source: TableRelationshipEnd;
  target: TableRelationshipEnd;
  from: TableNamed;
}

/** One row of a term's uncovered counts (REQ-2281 rule 8). */
export interface UncoveredWith {
  term_id: number;
  name: string;
  count: number;
  relationships: string[];
}

export interface GlossaryTermDetail extends GlossaryTermSummary {
  refs: GlossaryRef[];
  /** REQ-1159 (amended 2026-11-25): the commands' output columns the term is the meaning of. */
  command_refs: CommandColumnRef[];
  edges_out: GlossaryEdge[];
  edges_in: GlossaryEdge[];
  /** REQ-2281 rule 8: per other term, the live count of table relationships between the two that
   * no term edge covers, rolled up from narrower terms; ``relationships`` lists those whose tables
   * the caller reads. */
  uncovered: UncoveredWith[];
  /** REQ-2281 (amended 2026-12-23): what the data says beside the term edges, nothing to approve:
   * the relationships its tables take part in, those whose every table the caller reads. */
  table_relationships: TableRelationship[];
  /** REQ-2281 rule 2: the rejected proposals either side of the term, to restore. */
  edges_rejected: GlossaryRejectedEdge[];
  experts: GlossaryExpert[];
  // REQ-2145: the tags on the term (pii), which every column it holds carries.
  tags: { tag_id: string; reason: string | null }[];
  // REQ-1387: for a grounded_pending term, the drafts whose approval alone grounds it.
  pending_on: { term_id: number; name: string }[];
  // REQ-1387 (amended 2026-12-19): the metrics naming the term that ground it, by name.
  grounding_metrics: string[];
  // REQ-2237: the IRI of an imported concept the term is, set when an ontology import is applied.
  iri: string | null;
  // REQ-2281 (amended 2026-12-01): the entity the term is (Open entity), and whether the caller may
  // make it one (Make an entity).
  entity: string | null;
  can_make_entity: boolean;
  /** REQ-2282: the definition is the one generated for the names found in text it was made for. */
  definition_generated: boolean;
  // REQ-2243 (amended 2026-12-19, MEASURED BY): the metrics that name the term, those the caller
  // may read. The link is the metric's own; the term holds no metric field.
  measured_by: { name: string; description: string | null }[];
  // REQ-1327: whether the server would accept this caller's edit, status change or delete of
  // the term (glossary_rw and the per-term curation rule: authorship, enterprise scope, domain).
  curatable: boolean;
}

// REQ-1634: a data product's Related Terms panel — terms directly tied to any member-table
// column, plus the full transitive closure of abstract terms reachable from those via edges.
export interface RelatedGlossaryTerm {
  id: number;
  name: string;
  definition: string | null;
  is_abstract: boolean;
  status: TermStatus;
  grounding: TermGrounding;
  domains: string[];
}

async function mutationError(res: Response, op: string): Promise<Error> {
  const data = await res.json().catch(() => ({ detail: res.statusText }));
  return new Error(serverMessage(data, requestFailed(op, res.status)));
}

// REQ-1591: ``domains`` is the navbar VIEW filter — null means "no narrowing asked for", which is
// a different request from an empty selection. It only ever intersects with the caller's role
// authority on the server; it can never widen it. Repeated ``domains=`` parameters rather than one
// comma-joined string, because the no-domain bucket's id is the empty string and a join loses it.
export async function listGlossaryTerms(
  q: string,
  includeDeprecated: boolean,
  domains: string[] | null = null,
): Promise<ListedGlossaryTerm[]> {
  const params = new URLSearchParams({ include_deprecated: String(includeDeprecated) });
  if (q) params.set("q", q);
  if (domains) for (const d of domains) params.append("domains", d);
  const res = await fetch(`${API_BASE}/admin/glossary/terms?${params.toString()}`);
  if (!res.ok) throw new Error(requestFailed("listGlossaryTerms", res.status));
  return res.json();
}

export async function fetchRelatedGlossaryTerms(
  tableIds: (number | string)[],
): Promise<RelatedGlossaryTerm[]> {
  if (tableIds.length === 0) return [];
  const params = new URLSearchParams();
  for (const id of tableIds) params.append("table_id", String(id));
  const res = await fetch(`${API_BASE}/admin/glossary/related-to-tables?${params.toString()}`);
  if (!res.ok) throw new Error(requestFailed("fetchRelatedGlossaryTerms", res.status));
  return res.json();
}

/** The term asked for does not exist (or not for this viewer): a remembered one is dropped. */
export class GlossaryTermGone extends Error {
  constructor(termId: number) {
    super(`Glossary term ${termId} not found`);
  }
}

export async function fetchGlossaryTerm(termId: number): Promise<GlossaryTermDetail> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}`);
  if (res.status === 404) throw new GlossaryTermGone(termId);
  if (!res.ok) throw new Error(requestFailed("fetchGlossaryTerm", res.status));
  return res.json();
}

// REQ-1387: column-name hover card lookup. A 404 ({code:"glossary.ref_not_found"})
// is the server's designed "this column has no glossary term" signal — the null
// mapping is that contract, not a fallback. Any other failure is a real error.
export async function fetchGlossaryTermByRef(
  tableId: number,
  columnName: string,
): Promise<GlossaryTermDetail | null> {
  return fetchTermByRef({ table_id: String(tableId), column_name: columnName });
}

// REQ-2158 (amended 2026-11-25): a data product's consumer view names a column by the name it is
// queried by (its SQL alias where one is set); the server resolves that name to its column.
export async function fetchGlossaryTermByQueryName(
  tableId: number,
  queryName: string,
): Promise<GlossaryTermDetail | null> {
  return fetchTermByRef({ table_id: String(tableId), query_name: queryName });
}

async function fetchTermByRef(query: Record<string, string>): Promise<GlossaryTermDetail | null> {
  const params = new URLSearchParams(query);
  const res = await fetch(`${API_BASE}/admin/glossary/ref?${params.toString()}`);
  if (res.status === 404) return null;
  if (!res.ok) throw await mutationError(res, "fetchGlossaryTermByRef");
  return res.json();
}

// REQ-1591: an abstract term holds no refs, so its domains are DECLARED here — the server requires
// at least one in multi-domain mode, and each must be within the caller's own authority.
export async function createGlossaryTerm(body: {
  name: string;
  definition?: string;
  domains?: string[];
}): Promise<{ id: number }> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await mutationError(res, "createGlossaryTerm");
  return res.json();
}

export async function updateGlossaryTerm(
  termId: number,
  body: {
    name?: string;
    definition?: string | null;
    calculation_method?: string | null;
    export_excluded?: boolean;
    // REQ-1591: an abstract term's declared domains; a rooted term's come from its refs.
    domains?: string[];
  },
): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await mutationError(res, "updateGlossaryTerm");
}

// REQ-2253: an AI assistant's request carries the navbar filter's selection the same way
// (repeated ``domains=``; null asks for no narrowing), so the server limits what it reads, sends to
// the model and writes to the selected domains.
function selectedDomainsQuery(domains: ReadonlySet<string> | null): string {
  if (!domains) return "";
  const params = new URLSearchParams();
  for (const d of domains) params.append("domains", d);
  return `?${params.toString()}`;
}

// REQ-1387: a draft says which bound tables gave no samples, so the curator knows the AI read no
// values from them.
export interface GeneratedDefinition {
  definition: string;
  tables_without_samples: string[];
}

export async function generateAllGlossaryDefinitions(
  domains: ReadonlySet<string> | null,
): Promise<{ generated: number; tables_without_samples: string[] }> {
  const res = await fetch(
    `${API_BASE}/admin/glossary/definitions/generate${selectedDomainsQuery(domains)}`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
    },
  );
  if (!res.ok) throw await mutationError(res, "generateAllGlossaryDefinitions");
  return res.json();
}

// REQ-1387 (THE SHAPES THAT RESOLVE A RELATED PAIR): the one-term shapes, tightest first, that would
// turn a RELATED_TO pair into grounding edges; the assistant names candidates, the curator chooses.
export const RESOLVE_SHAPES = [
  "component_type",
  "specialisation",
  "common_whole",
  "common_genus",
  "common_enumeration",
] as const;
export type ResolveShape = (typeof RESOLVE_SHAPES)[number];

/** A RELATED_TO the assistant added, with the shapes that may resolve it. */
export interface RelatedToReview {
  from_term_id: number;
  from: string;
  to_term_id: number;
  to: string;
  resolve: { shape: ResolveShape; candidates: string[] }[];
}

/** A shape's two edges between the pair (x, y) and the new term ``n``, as stored: from, to, type. */
export function shapeEdges<T>(
  shape: ResolveShape,
  x: T,
  y: T,
  n: T,
): { from: T; to: T; rel_type: GlossaryRelType }[] {
  switch (shape) {
    case "component_type":
      return [
        { from: x, to: n, rel_type: "KIND_OF" },
        { from: n, to: y, rel_type: "PART_OF" },
      ];
    case "specialisation":
      return [
        { from: x, to: n, rel_type: "PART_OF" },
        { from: n, to: y, rel_type: "KIND_OF" },
      ];
    case "common_whole":
      return [
        { from: x, to: n, rel_type: "PART_OF" },
        { from: y, to: n, rel_type: "PART_OF" },
      ];
    case "common_genus":
      return [
        { from: x, to: n, rel_type: "KIND_OF" },
        { from: y, to: n, rel_type: "KIND_OF" },
      ];
    case "common_enumeration":
      return [
        { from: x, to: n, rel_type: "VALID_VALUE_OF" },
        { from: y, to: n, rel_type: "VALID_VALUE_OF" },
      ];
  }
}

/** Candidate names for the term that would resolve one RELATED_TO pair (REQ-1387): the model
 * names them, shape by shape; nothing is written. */
export async function suggestResolvingTerms(
  fromTermId: number,
  toTermId: number,
): Promise<{ resolve: { shape: ResolveShape; candidates: string[] }[] }> {
  const res = await fetch(`${API_BASE}/admin/glossary/relationships/resolve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ from_term_id: fromTermId, to_term_id: toTermId }),
  });
  if (!res.ok) throw await mutationError(res, "suggestResolvingTerms");
  return res.json();
}

// Where the guidance on building a glossary that grounds lives: the type tests, RELATED_TO as the
// placeholder, and the shapes that resolve a pair. Served by the app's own docs site, so an
// air-gapped install reaches it too.
export const GROUNDING_GUIDE_URL = "/docs-site/ontology/#building-a-glossary-that-grounds";

/** The grounding types' order in the picker: these connect a term to data, so they come first. */
export const GROUNDING_REL_TYPES: readonly GlossaryRelType[] = [
  "KIND_OF",
  "PART_OF",
  "VALID_VALUE_OF",
];

/** Picker order: the grounding types first, RELATED_TO last, the rest between as declared. */
export function orderRelTypes(types: readonly GlossaryRelType[]): GlossaryRelType[] {
  const rank = (rt: GlossaryRelType) =>
    GROUNDING_REL_TYPES.includes(rt) ? 0 : rt === "RELATED_TO" ? 2 : 1;
  return [...types].sort((a, b) => rank(a) - rank(b));
}

/** Only RELATED_TO links, and not grounded: the term may want an intermediate term (REQ-1387). */
export function onlyRelatedTo(t: GlossaryTermDetail): boolean {
  const edges = [...t.edges_out, ...t.edges_in];
  return (
    t.grounding === "not_grounded" &&
    edges.length > 0 &&
    edges.every((e) => e.rel_type === "RELATED_TO")
  );
}

export async function generateGlossaryRelationships(domains: ReadonlySet<string> | null): Promise<{
  added: number;
  review: RelatedToReview[];
}> {
  const res = await fetch(
    `${API_BASE}/admin/glossary/relationships/generate${selectedDomainsQuery(domains)}`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
    },
  );
  if (!res.ok) throw await mutationError(res, "generateGlossaryRelationships");
  return res.json();
}

export async function generateGlossaryDefinition(
  termId: number,
  domains: ReadonlySet<string> | null,
): Promise<GeneratedDefinition> {
  const res = await fetch(
    `${API_BASE}/admin/glossary/terms/${termId}/definition/generate${selectedDomainsQuery(domains)}`,
    { method: "POST" },
  );
  if (!res.ok) throw await mutationError(res, "generateGlossaryDefinition");
  return res.json();
}

export async function deleteGlossaryTerm(termId: number): Promise<void> {
  const res = await changesTables(
    fetch(`${API_BASE}/admin/glossary/terms/${termId}`, { method: "DELETE" }),
  );
  if (!res.ok) throw await mutationError(res, "deleteGlossaryTerm");
}

/** How a move that takes tags off columns goes ahead (REQ-2145): each lost tag confirmed, or the
 * tags carried to the term the columns move to. */
export interface TagLossResolution {
  confirm_tag_loss?: string[];
  carry_tags?: boolean;
}

export async function moveGlossaryRef(
  body: {
    table_id: number;
    column_name: string;
    to_term_id: number;
  } & TagLossResolution,
): Promise<{ source_term_removed: boolean }> {
  const res = await changesTables(
    fetch(`${API_BASE}/admin/glossary/refs/move`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  );
  if (!res.ok) throw await moveRefusal(res, "moveGlossaryRef");
  return (await res.json()) as { source_term_removed: boolean };
}

/** REQ-1387 (amended 2026-12-07, COVERAGE STATES): ground a described, uncovered column in a new
 * draft Property term whose definition is the column's description, for a steward to confirm. */
export async function draftTermFromDescription(body: {
  table_id: number;
  column_name: string;
}): Promise<{ id: number; name: string }> {
  const res = await changesTables(
    fetch(`${API_BASE}/admin/glossary/refs/draft-from-description`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  );
  if (!res.ok) throw await mutationError(res, "draftTermFromDescription");
  return (await res.json()) as { id: number; name: string };
}

export async function addGlossaryEdge(
  termId: number,
  toTermId: number,
  relType: GlossaryRelType,
): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/edges`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ to_term_id: toTermId, rel_type: relType }),
  });
  if (!res.ok) throw await mutationError(res, "addGlossaryEdge");
}

// REQ-2281 rule 2: one steward act on a term edge's status.
async function moveGlossaryEdge(
  act: "confirm" | "reject" | "restore",
  op: string,
  termId: number,
  toTermId: number,
  relType: GlossaryRelType,
): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/edges/${act}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ to_term_id: toTermId, rel_type: relType }),
  });
  if (!res.ok) throw await mutationError(res, op);
}

/** REQ-2281 rule 2 (amended 2026-12-03): confirm a term edge a table relationship's kind
 * proposed; its type stays as proposed. */
export const confirmGlossaryEdge = (termId: number, toTermId: number, relType: GlossaryRelType) =>
  moveGlossaryEdge("confirm", "confirmGlossaryEdge", termId, toTermId, relType);

/** REQ-2281 rule 2: reject a proposed term edge; it stays rejected and is never proposed again. */
export const rejectGlossaryEdge = (termId: number, toTermId: number, relType: GlossaryRelType) =>
  moveGlossaryEdge("reject", "rejectGlossaryEdge", termId, toTermId, relType);

/** REQ-2281 rule 2: restore a rejected term edge to a proposal. */
export const restoreGlossaryEdge = (termId: number, toTermId: number, relType: GlossaryRelType) =>
  moveGlossaryEdge("restore", "restoreGlossaryEdge", termId, toTermId, relType);

// The relationship type is part of an edge's identity, so retyping is its own endpoint —
// the server does the delete and the insert together rather than the UI doing both.
export async function retypeGlossaryEdge(
  termId: number,
  toTermId: number,
  relType: GlossaryRelType,
  newRelType: GlossaryRelType,
): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/edges`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ to_term_id: toTermId, rel_type: relType, new_rel_type: newRelType }),
  });
  if (!res.ok) throw await mutationError(res, "retypeGlossaryEdge");
}

export async function removeGlossaryEdge(
  termId: number,
  toTermId: number,
  relType: GlossaryRelType,
): Promise<void> {
  const params = new URLSearchParams({ to_term_id: String(toTermId), rel_type: relType });
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/edges?${params.toString()}`, {
    method: "DELETE",
  });
  if (!res.ok) throw await mutationError(res, "removeGlossaryEdge");
}

// REQ-1592: the people a term can be attributed to, the author/expert picker's roster. The
// glossary's own, under glossary_rw: the team page's /admin/orgs/{id}/members is user management,
// which a curator need not hold.
export interface AttributablePerson {
  user_id: string;
  email: string | null;
  display_name: string | null;
}

export async function listAttributablePeople(): Promise<AttributablePerson[]> {
  const res = await fetch(`${API_BASE}/admin/glossary/people`);
  if (!res.ok) throw new Error(requestFailed("listAttributablePeople", res.status));
  return res.json();
}

export async function addGlossaryExpert(
  termId: number,
  userId: string,
  kind: GlossaryExpertKind,
): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/experts`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: userId, kind }),
  });
  if (!res.ok) throw await mutationError(res, "addGlossaryExpert");
}

export async function removeGlossaryExpert(termId: number, userId: string): Promise<void> {
  const res = await fetch(
    `${API_BASE}/admin/glossary/terms/${termId}/experts/${encodeURIComponent(userId)}`,
    { method: "DELETE" },
  );
  if (!res.ok) throw await mutationError(res, "removeGlossaryExpert");
}

// REQ-2130 (class grounding): the tables and views a term names the rows of. A table has at most
// one class term, and only a table with a primary key can have one; the server says so by code.
export interface GlossaryTermTable {
  table_id: number;
  source_id: string;
  schema_name: string;
  table_name: string;
  alias: string | null;
  domain_id: string;
  edge_kind: GroundingEdge;
}

/** A finding on a term (REQ-2146): its kind, the catalog code its message is worded by
 * (serverErrors), the server's own words, and the values the message names. */
export type FindingKind =
  | "unlinked_tables"
  | "class_and_attribute"
  | "tag_wrong_kind"
  | "retirement_blocked"
  | "no_data"
  | "approved_not_grounded"
  | "path_pending"
  // REQ-2385: the ungrounded side of a binary antonym pair, suggested at the column's other value.
  | "antonym_value"
  // REQ-2385: a value ref whose column ref was dropped or moved.
  | "orphaned_value_ref";

/** REQ-2141: two of a class's tables to declare the same entity, each end by its key. */
export interface SameEntityPair {
  source: string;
  source_table_id: number;
  source_column: string;
  target: string;
  target_table_id: number;
  target_column: string;
}

/** An unlinked_tables finding's params: its tables, and what joins them all -- the relationships
 * joining two of them that are not the same entity, to mark so, and a pair for each group of
 * tables those leave apart, to declare. */
export type UnlinkedTablesParams = {
  tables: string;
  table_ids: string;
  relationships: string[];
  pairs: SameEntityPair[];
};

interface FindingOf<K extends FindingKind, P> {
  kind: K;
  code: string;
  message: string;
  params: P;
}

/** A finding whose params are the words its message names. */
export type PlainFinding = FindingOf<
  Exclude<FindingKind, "unlinked_tables">,
  Record<string, string>
>;

export type GlossaryFinding = PlainFinding | FindingOf<"unlinked_tables", UnlinkedTablesParams>;

export interface TermFindings {
  term_id: number;
  term: string;
  findings: GlossaryFinding[];
}

/** REQ-2385: bind the term to one value of a table's column (a value ref). */
export async function bindGlossaryTermValue(
  termId: number,
  body: { table_id: number; column_name: string; value: string },
): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/values`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await mutationError(res, "bindGlossaryTermValue");
}

/** REQ-2385: take the term off one value of a table's column. */
export async function unbindGlossaryTermValue(
  termId: number,
  ref: { table_id: number; column_name: string; value: string },
): Promise<void> {
  const q = new URLSearchParams({
    table_id: String(ref.table_id),
    column_name: ref.column_name,
    value: ref.value,
  });
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/values?${q}`, {
    method: "DELETE",
  });
  if (!res.ok) throw await mutationError(res, "unbindGlossaryTermValue");
}

export async function fetchGlossaryFindings(): Promise<TermFindings[]> {
  const res = await fetch(`${API_BASE}/admin/glossary/findings`);
  if (!res.ok) throw await mutationError(res, "fetchGlossaryFindings");
  return res.json();
}

/** What a move does to one column's tags (REQ-2145): those it would lose, those it would gain. */
export interface ColumnTagChange {
  column: string;
  table: string;
  loses: string[];
  gains: string[];
}

/** A move refused because columns would lose tags unconfirmed (409 tag.move_loses): its message,
 * and each moved column's change, for the reader to confirm or carry. */
export class TagLossRefused extends Error {
  readonly columns: ColumnTagChange[];
  constructor(message: string, columns: ColumnTagChange[]) {
    super(message);
    this.columns = columns;
  }
}

/** A move's refusal: TagLossRefused for the tags it would take off columns, else its error. */
async function moveRefusal(res: Response, op: string): Promise<Error> {
  if (res.status !== 409) return mutationError(res, op);
  const data = await res.json();
  const message = serverMessage(data, requestFailed(op, res.status));
  return data.code === "tag.move_loses"
    ? new TagLossRefused(message, data.params.columns)
    : new Error(message);
}

/** Retire a term (REQ-2144): its columns and tables move to ``successor``, which a term holding
 * any must name. A move that takes tags off columns is refused (TagLossRefused) until each lost
 * tag is confirmed or the tags are carried to the successor. */
export async function retireGlossaryTerm(
  termId: number,
  body: { reason: string; successor: number | null } & TagLossResolution,
): Promise<{ status: string; tag_changes: ColumnTagChange[] }> {
  const res = await changesTables(
    fetch(`${API_BASE}/admin/glossary/terms/${termId}/retire`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  );
  if (!res.ok) throw await moveRefusal(res, "retireGlossaryTerm");
  return res.json();
}

/** Deprecate an approved term (REQ-2144): it is retired on ``retire_on``, if given. */
export async function deprecateGlossaryTerm(
  termId: number,
  body: { reason: string; retire_on: string | null },
): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/deprecate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await mutationError(res, "deprecateGlossaryTerm");
}

/** What a retired term applied to (REQ-2144): its columns (table path and column) and tables at
 * the model commit before its retirement. When the model's history holds no retirement of it, the
 * same shape comes back emptied: ``retired_in`` and ``as_of`` null, no columns, no tables. */
export interface AppliedHistory {
  retired_in: string | null;
  as_of: string | null;
  columns: { table: string; column: string }[];
  tables: string[];
}

export async function fetchAppliedHistory(termId: number): Promise<AppliedHistory> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/applied-history`);
  if (!res.ok) throw await mutationError(res, "fetchAppliedHistory");
  return res.json();
}

/** A term's grounding (REQ-1387), as the model graded it. */
export type TermGrade = "grounded" | "grounded_pending" | "not_grounded";

/** One term whose grounding moved since the previous period (REQ-1386). A grade is null where the
 * model did not hold the term; ``term_id`` is null once no term has the name. */
export interface OntologyDriftTerm {
  name: string;
  before: TermGrade | null;
  after: TermGrade | null;
  change: "lost" | "gained" | "new";
  term_id: number | null;
}

/** The Ontology quality report's drift (REQ-1386). ``has_history`` false means the branch holds no
 * commit by the cutoff: ``base``, ``terms`` and ``counts`` are null, which is not zero drift. */
export interface OntologyDrift {
  has_history: boolean;
  cutoff: string;
  base: { sha: string; committed_at: string } | null;
  terms: OntologyDriftTerm[] | null;
  counts: { lost: number; gained: number; new: number } | null;
}

// REQ-2259 (amended 2026-12-04): Context Health narrows the drift by the navbar's selection
// (useViewDomains); null asks for no narrowing, as the Ontology quality report reads it.
export async function fetchOntologyDrift(
  domains: ReadonlySet<string> | null = null,
): Promise<OntologyDrift> {
  const res = await fetch(`${API_BASE}/admin/glossary/drift${selectedDomainsQuery(domains)}`);
  if (!res.ok) throw await mutationError(res, "fetchOntologyDrift");
  return res.json();
}

/** Clear a term's retirement or a curator's deprecation. */
export async function restoreGlossaryTerm(termId: number): Promise<void> {
  const res = await changesTables(
    fetch(`${API_BASE}/admin/glossary/terms/${termId}/restore`, {
      method: "POST",
    }),
  );
  if (!res.ok) throw await mutationError(res, "restoreGlossaryTerm");
}

export async function listTermTables(termId: number): Promise<GlossaryTermTable[]> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/tables`);
  if (!res.ok) throw await mutationError(res, "listTermTables");
  return res.json();
}

/** One Property of a Class: the Property term naming it, or (``term_id`` null) its column. */
export interface ClassProperty {
  term_id: number | null;
  name: string | null;
  table_id: number;
  table_name: string;
  alias: string | null;
  domain_id: string;
  column_name: string;
  column_alias: string | null;
}

/** REQ-2141 (amended 2026-12-07, CLASSES AND PROPERTIES SHOWN): what a term's card and its page
 * list, whole: a Property's Classes; a Class's Properties and its related Classes. */
export interface ClassProperties {
  classes: { term_id: number; name: string }[];
  properties: ClassProperty[];
  refers_to: { term_id: number; name: string }[];
  referred_to_by: { term_id: number; name: string }[];
}

export async function fetchClassProperties(termId: number): Promise<ClassProperties> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/class-properties`);
  if (!res.ok) throw await mutationError(res, "fetchClassProperties");
  return res.json();
}

/** REQ-2141 (amended 2026-12-05): whether a term can be a table's Class -- the table is keyed
 * (declared or inferred) and every column the term holds is its key or a reference to it -- and
 * the columns that block it: those the caller reads, and how many it does not. */
export interface ClassTable {
  table_id: number;
  keyed: boolean;
  groundable: boolean;
  blocking: { table_id: number; column_name: string }[];
  unread: number;
}

export async function listClassTables(termId: number): Promise<ClassTable[]> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/class-tables`);
  if (!res.ok) throw await mutationError(res, "listClassTables");
  return res.json();
}

/** Ground a term in a table. ``release``: the term's columns that leave it with the grounding,
 * held by no term (REQ-2141 amended 2026-12-07); a release that takes tags off columns is refused
 * (TagLossRefused) until each lost tag is confirmed. */
export async function groundTermTable(
  termId: number,
  tableId: number,
  release: { table_id: number; column_name: string }[] = [],
  resolve: TagLossResolution = {},
): Promise<void> {
  const res = await changesTables(
    fetch(`${API_BASE}/admin/glossary/terms/${termId}/tables`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ table_id: tableId, release, ...resolve }),
    }),
  );
  if (!res.ok) throw await moveRefusal(res, "groundTermTable");
}

/** REQ-1159 (amended 2026-11-25): a command's output column, which a term is the meaning of. */
export interface CommandColumnRef {
  command_name: string;
  column_name: string;
}

const commandColumnUrl = (command: string, column: string) =>
  `${API_BASE}/admin/glossary/commands/${encodeURIComponent(command)}/columns/${encodeURIComponent(column)}/term`;

/** The term each of a command's output columns means, by column. */
export async function fetchCommandColumnTerms(
  command: string,
): Promise<Record<string, { id: number; name: string }>> {
  const res = await fetch(
    `${API_BASE}/admin/glossary/commands/${encodeURIComponent(command)}/terms`,
  );
  if (!res.ok) throw await mutationError(res, "fetchCommandColumnTerms");
  return (await res.json()).terms;
}

export async function groundCommandColumn(termId: number, ref: CommandColumnRef): Promise<void> {
  const res = await changesTables(
    fetch(commandColumnUrl(ref.command_name, ref.column_name), {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ term_id: termId }),
    }),
  );
  if (!res.ok) throw await mutationError(res, "groundCommandColumn");
}

export async function ungroundCommandColumn(ref: CommandColumnRef): Promise<void> {
  const res = await changesTables(
    fetch(commandColumnUrl(ref.command_name, ref.column_name), {
      method: "DELETE",
    }),
  );
  if (!res.ok) throw await mutationError(res, "ungroundCommandColumn");
}

export async function ungroundTermTable(termId: number, tableId: number): Promise<void> {
  const res = await changesTables(
    fetch(`${API_BASE}/admin/glossary/terms/${termId}/tables/${tableId}`, {
      method: "DELETE",
    }),
  );
  if (!res.ok) throw await mutationError(res, "ungroundTermTable");
}

/** What a term is in the ontology, by what it is grounded in: a Class names a table's rows, a
 * Property a column's values, a Concept neither. A term grounded in both is a Class. */
export type TermRole = "class" | "property" | "concept";

export function termRole(t: { table_count: number; ref_count: number }): TermRole {
  if (t.table_count > 0) return "class";
  return t.ref_count > 0 ? "property" : "concept";
}

/** Approve a draft term (REQ-1387): it needs a definition. */
export async function approveGlossaryTerm(termId: number): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/approve`, {
    method: "POST",
  });
  if (!res.ok) throw await mutationError(res, "approveGlossaryTerm");
}

export interface TermRef {
  term_id: number;
  name: string;
}

/** The defined, grounded drafts the caller may approve together (REQ-2144). */
export async function listApprovableTerms(): Promise<TermRef[]> {
  const res = await fetch(`${API_BASE}/admin/glossary/approvable`);
  if (!res.ok) throw await mutationError(res, "listApprovableTerms");
  return res.json();
}

export async function bulkApproveTerms(termIds: number[]): Promise<{ approved: number[] }> {
  const res = await fetch(`${API_BASE}/admin/glossary/approve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ term_ids: termIds }),
  });
  if (!res.ok) throw await mutationError(res, "bulkApproveTerms");
  return res.json();
}

/** The steward actions whose impact is previewed (REQ-2144). */
export type ImpactAction = "approve" | "retire" | "bind";

/** What an action would change, changing nothing (REQ-2144). */
export interface TermImpact {
  action: ImpactAction;
  term_id: number;
  term: string;
  becomes_grounded: TermRef[];
  becomes_pending: TermRef[];
  becomes_not_grounded: TermRef[];
  tables_gained: number;
  tables_lost: number;
}

export async function previewTermImpact(
  termId: number,
  action: ImpactAction,
  extra: { successor?: number | null; table_id?: number; column_name?: string } = {},
): Promise<TermImpact> {
  const params = new URLSearchParams({ action });
  if (extra.successor != null) params.set("successor", String(extra.successor));
  if (extra.table_id != null) params.set("table_id", String(extra.table_id));
  if (extra.column_name != null) params.set("column_name", extra.column_name);
  const res = await fetch(`${API_BASE}/admin/glossary/terms/${termId}/impact?${params}`);
  if (!res.ok) throw await mutationError(res, "previewTermImpact");
  return res.json();
}

/** The stewardship summary (REQ-2144). */
export interface StewardshipSummary {
  agent_visible: (TermRef & { status: TermStatus })[];
  waiting_on_one_approval: (TermRef & { approve: TermRef[] })[];
  approved_not_grounded: TermRef[];
}

export async function fetchStewardshipSummary(): Promise<StewardshipSummary> {
  const res = await fetch(`${API_BASE}/admin/glossary/stewardship`);
  if (!res.ok) throw await mutationError(res, "fetchStewardshipSummary");
  return res.json();
}

/** REQ-2259: one approved term as the Glossary page shows it. */
export interface GlossaryEntryTerm {
  id: number;
  name: string;
  definition: string | null;
  domains: string[];
  changed_at: string;
}

/** REQ-2259: an edge the Glossary page draws: a kind of / kinds, see also, also called. */
export interface GlossaryEntryEdge {
  from_term_id: number;
  to_term_id: number;
  rel_type: "KIND_OF" | "RELATED_TO" | "SYNONYM_OF";
}

/** REQ-2259: the approved terms the caller reads and the edges between them. */
export interface GlossaryEntries {
  terms: GlossaryEntryTerm[];
  edges: GlossaryEntryEdge[];
}

export async function fetchGlossaryEntries(): Promise<GlossaryEntries> {
  const res = await fetch(`${API_BASE}/admin/glossary/entries`);
  if (!res.ok) throw await mutationError(res, "fetchGlossaryEntries");
  return res.json();
}
