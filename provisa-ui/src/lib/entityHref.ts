// Copyright (c) 2026 Kenneth Stott
// Canary: 03f3917a-6f6c-48a8-a041-095eb80d9f5c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The page each thing a graph draws is edited on, as a link: one function for every graph, so a
// thing is reached the same way whichever graph it is picked in. A link is a plain URL -- followed
// as any link is, and Back returns to the graph as it was.

import { detailHref } from "../components/list/useDetailParam";
import { NAV_GROUPS, barPage } from "../components/navGroups";
import type { ErdPage, GraphDiagramId } from "../api/favorites";
import { meetsRequirement, type CapabilityRequirement } from "./capabilities";

/** Each thing a graph draws or joins, by the page it lives on. */
export type EntityKind =
  | "term"
  | "product"
  | "command"
  | "table"
  // REQ-1318: a view, on the Views page.
  | "view"
  | "column"
  | "domain"
  | "source"
  | "relationship"
  | "tag"
  | "checker"
  | "profile"
  | "lineage"
  // REQ-2259: the context layer's metrics and classification kinds.
  | "metric"
  | "classification"
  // REQ-2259: a reference library document, on the Context group's Documents page.
  | "document"
  // REQ-2277 rule 6: a role, on Security's Roles page; an environment, on Admin's Environments.
  | "role"
  | "environment"
  // REQ-2208: a section of a library document, on its panel's Sections tab.
  | "section"
  // REQ-2281: an entity, on the Context group's Entities page.
  | "entity";

const q = (v: string | number) => encodeURIComponent(String(v));

/** REQ-2368: the URL parameter holding the ERD's filter. */
export const ERD_FILTER_PARAM = "erdFilter";

/** REQ-2281 (amended 2026-12-24): the Ontology page's parameter naming a term to create. */
export const NEW_TERM_PARAM = "newTerm";

/** The Ontology page with its new-term form open, the name filled in as typed. */
export function newTermHref(name: string): string {
  return `/context/ontology?${new URLSearchParams({ panel: "terms", [NEW_TERM_PARAM]: name })}`;
}

/** The mark naming a section of a library document on its panel: its heading, or its page when it
 * has none; null for the whole document. */
export function sectionMark(heading: string | null, page: number | null): string | null {
  if (heading !== null) return `h:${heading}`;
  if (page !== null) return `p:${page}`;
  return null;
}

/** The section of a term's page listing its Classes, or its Properties and related Classes
 * (REQ-2141), as a term link's ``section`` names it. */
export const TERM_CLASS_SECTION = "class-properties";

/** The link to ``kind`` ``id``: its panel's link, from detailHref (REQ-2240). A column is named by
 * its table and its name (``table`` and ``id``); a profile and a checker by the table they belong
 * to. A command's ``id`` is its ``commands`` id (commandId). A section is named by its document
 * (``id``) and its mark (``section``, sectionMark): its document's Sections tab, at the section;
 * with no mark, the tab's top. A term's ``section`` is a section of its page, opened and scrolled to. */
export function entityHref(
  kind: EntityKind,
  id: string | number,
  table?: number,
  section?: string | null,
): string {
  switch (kind) {
    case "term":
      return section
        ? detailHref("ontology", id, undefined, { section })
        : detailHref("ontology", id);
    case "product":
      return detailHref("products", id);
    case "command":
      return detailHref("commands", id);
    case "table":
      return detailHref("tables", id);
    case "view":
      return detailHref("views", id);
    case "column":
      return detailHref("tables", table ?? "", "columns", { column: String(id) });
    case "checker":
    case "profile":
      // Its table's quality: the checks it runs, the profiles it holds.
      return detailHref("tables", table ?? id, "quality");
    case "domain":
      return detailHref("domains", id);
    case "source":
      return detailHref("sources", id);
    case "relationship":
      return detailHref("relationships", id);
    case "tag":
      return detailHref("tags", id);
    case "lineage":
      // The lineage graph centred on it: a view of the graph, not a panel.
      return `/lineage?focus=${q(id)}`;
    case "metric":
      return detailHref("metrics", id);
    case "classification":
      // REQ-2259, REQ-2277: the kind's panel on the Context group's Classification page.
      return detailHref("classification", id);
    case "document":
      return detailHref("library", id);
    case "role":
      return detailHref("roles", id);
    case "environment":
      return detailHref("environments", id);
    case "entity":
      return detailHref("entities", id);
    case "section":
      return section
        ? detailHref("library", id, "sections", { at: section })
        : detailHref("library", id, "sections");
  }
}

/** REQ-2425: where a metric's favorite opens: the Metrics page for who may edit there, else the
 * Context group's, which shows the same metrics read-only (REQ-2259). */
export function metricFavoriteHref(capabilities: string[], name: string): string {
  return entityLink(capabilities, "metric", name) ?? `/context/metrics?metric=${q(name)}`;
}

/** The parameter naming the draft a link to a scan's review opens at. */
export const REVIEW_DRAFT_PARAM = "findTermsDraft";

/** The link to the review of what a scan found (REQ-2179): the Find terms dialog on that scan, at
 * ``draft`` when it names one. */
export function termReviewHref(scan: number, draft?: number): string {
  const at = draft === undefined ? "" : `&${REVIEW_DRAFT_PARAM}=${draft}`;
  return `/context/ontology?findTerms=${scan}${at}`;
}

/** REQ-2259: the right that opens the page ``href`` leads to -- the gate of its navigation entry,
 * which is the gate of its route (adminNavCapabilities.test). Every page an entity link names has
 * one, so a path with none is a defect, not a page every member opens. */
export function pageRequirement(href: string): CapabilityRequirement {
  const path = href.split("?")[0];
  const link = barPage(path);
  if (link !== undefined) return link;
  for (const group of NAV_GROUPS) {
    const item = group.items.find((i) => i.to === path && !i.comingSoon);
    if (item) return item;
  }
  throw new Error(`no navigation entry gates ${path}`);
}

/** REQ-2259: the link to ``kind`` ``id`` when ``capabilities`` open the page it leads to, else
 * `undefined` -- the caller then shows the name as plain text. */
export function entityLink(
  capabilities: string[],
  kind: EntityKind,
  id: string | number,
  table?: number,
  section?: string | null,
): string | undefined {
  const href = entityHref(kind, id, table, section);
  return meetsRequirement(capabilities, pageRequirement(href)) ? href : undefined;
}

/** REQ-2259: ``href`` -- a page, or a page narrowed by its query -- when ``capabilities`` open the
 * page it leads to, else `undefined`: a count on Context Health links to the page it counts. */
export function pageLink(capabilities: string[], href: string): string | undefined {
  return meetsRequirement(capabilities, pageRequirement(href)) ? href : undefined;
}

/** REQ-2459: the URL parameter naming the view the ERD opens in, Tables or Entities. */
export const ERD_VIEW_PARAM = "erdView";

/** The pages with the ERD as their view, and where each is. */
const ERD_PAGES = {
  tables: "/tables",
  relationships: "/relationships",
  entities: "/context/entities",
} as const;

/** A diagram that is one term's or product's graph: its node id's kind and the id in it. */
const SUBJECT = /^(term|p):(.*)$/s;

/** REQ-2425: a link that opens a diagram favorite: on the ERD of the page it was kept on, or on the
 * page of its graph -- a term's and a product's with their panel open. */
export function diagramHref(page: ErdPage | GraphDiagramId, id: number): string {
  if (page === "ontology") return `/context/ontology?favorite=${id}`;
  if (page === "product-map") return `/data-products?favorite=${id}`;
  const subject = SUBJECT.exec(page);
  if (subject !== null)
    return `${entityHref(subject[1] === "term" ? "term" : "product", subject[2])}&favorite=${id}`;
  // Schema's ERD is its own tab, not the page's `view`.
  if (page === "schema") return `/schema?favorite=${id}`;
  const route = page === "views" ? "/views" : ERD_PAGES[page as keyof typeof ERD_PAGES];
  return `${route}?view=erd&favorite=${id}`;
}

/** A link to the ERD view of a page (REQ-2187): the focus, and the panel to open. */
export function erdViewHref(
  page: keyof typeof ERD_PAGES,
  link: {
    domains?: string[];
    objects?: string[];
    /** REQ-2459: the entities it is narrowed to. */
    entities?: string[];
    table?: string | number;
    relationship?: string | number;
    /** REQ-2459: the entity whose panel is open, on its Records tab. */
    entity?: string;
    /** REQ-2459: Tables or Entities; none for the page's own. */
    view?: "tables" | "entities";
    /** REQ-2189: the saved layout shown; none for Automatic. */
    layout?: string | null;
    /** REQ-2368: the ERD's filter; none when empty. */
    filter?: string;
  },
): string {
  const list = (names: string[]) => names.map(q).join(",");
  const query = ["view=erd"];
  if (link.domains?.length) query.push(`domains=${list(link.domains)}`);
  if (link.objects?.length) query.push(`objects=${list(link.objects)}`);
  if (link.entities?.length) query.push(`entities=${list(link.entities)}`);
  if (link.view !== undefined) query.push(`${ERD_VIEW_PARAM}=${link.view}`);
  if (link.table !== undefined) query.push(`table=${q(link.table)}`);
  if (link.relationship !== undefined) query.push(`relationship=${q(link.relationship)}`);
  if (link.entity !== undefined) query.push(`entity=${q(link.entity)}`);
  if (link.layout) query.push(`layout=${q(link.layout)}`);
  if (link.filter) query.push(`${ERD_FILTER_PARAM}=${q(link.filter)}`);
  return `${ERD_PAGES[page]}?${query.join("&")}`;
}
