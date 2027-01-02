// Copyright (c) 2026 SimpleIsHard LLC
// Canary: d185da6f-11f7-4ed2-82cb-b6c55bfc8c7d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2259: Context Health's reads answered with every kind of counted row, under long unbroken
// names, and the measure of whether each count is drawn whole.

import type { Page } from "@playwright/test";

export const LONG_NAME = "gql_remote__graphql-demo__assignmentsByBreed__breed";

const EDGE = {
  from_term_id: 5,
  from_name: "Invoice",
  to_term_id: 4,
  to_name: "Order",
  rel_type: "PART_OF",
};

const ANSWERS: Record<string, unknown> = {
  "/admin/context/coverage": {
    counts: {
      covered: 6,
      provisional: 2,
      notModeled: 3,
      uncoveredDescribed: 1,
      uncoveredUndescribed: 1,
    },
    percent: 80,
    target: null,
    uncovered: [],
    hidden: 0,
  },
  "/admin/glossary/drift": {
    has_history: true,
    cutoff: "2026-11-01T00:00:00Z",
    base: { sha: "abc", committed_at: "2026-10-31T00:00:00Z" },
    terms: [],
    counts: { lost: 2, gained: 1, new: 4 },
  },
  "/admin/context/tags/lost": { cutoff: "2026-10-01T00:00:00Z", count: 3, hidden: 3, losses: [] },
  "/admin/context/source-losses": {
    count: 2,
    hidden: 1,
    losses: [{ tableId: 9, tableRef: LONG_NAME, column: "breed", foundAt: "2026-10-02T00:00:00Z" }],
  },
  "/admin/context/classification/awaiting": {
    tables: [{ tableId: 9, tableRef: LONG_NAME, awaiting: 3 }],
    hidden: 2,
  },
  "/admin/reference-library/reviews-due": {
    documents: [{ id: 11, title: LONG_NAME, reviews: 2 }],
  },
  "/admin/syncing": {
    entries: [
      {
        id: LONG_NAME,
        type: "data_catalog",
        direction: "export",
        role: "steward",
        domains: [],
        last_run: null,
      },
      {
        id: "collibra",
        type: "data_catalog",
        direction: "export",
        role: "steward",
        domains: [],
        last_run: null,
      },
    ],
  },
  "/admin/entities": { can_create: true, entities: [] },
  "/admin/entities/vetoes": { vetoes: [], hidden_count: 2 },
  "/admin/entities/unresolvable": { tables: [], hidden_count: 2 },
  "/admin/entities/blocks": { blocks: [], hidden_count: 2 },
  "/admin/entities/crosswalk-refusals": { refusals: [], hidden_count: 2 },
  "/admin/entities/held": { held: [], hidden_count: 2 },
  "/admin/relationships/suspicious": {
    suspicious: [
      {
        check: "hierarchy_cycle",
        relationships: [LONG_NAME],
        name: null,
        count: 1,
        sample: [],
        kinds: [],
      },
    ],
    unread: 0,
    scheduled: { ran_at: "2026-12-03T04:00:00Z", counts: { hierarchy_cycle: 1 }, unread: 0 },
  },
  "/admin/relationships/consistency": {
    uncovered: {
      count: 3,
      pairs: [
        {
          terms: [1, 4],
          names: [LONG_NAME, "Order"],
          specific: true,
          count: 3,
          relationships: [LONG_NAME],
        },
      ],
    },
    unstated: [EDGE],
    no_entity_edges: [EDGE],
    waiting: {
      count: 17,
      relationships: [{ id: LONG_NAME, terms: [{ id: 6, name: "Shipment" }] }],
    },
    proposed: [EDGE],
    keyed: ["Ticket"],
  },
};

/** Every count the answers above draw that has an id of its own. */
export const COUNTS = [
  "health-terms-agent-visible",
  "health-terms-from-data",
  "health-terms-no-data",
  "health-terms-drafts",
  "health-coverage-percent",
  "health-coverage-covered",
  "health-coverage-provisional",
  "health-coverage-not-modeled",
  "health-coverage-uncovered-described",
  "health-coverage-uncovered-undescribed",
  "health-drift-lost",
  "health-drift-gained",
  "health-drift-new",
  "health-source-losses-total",
  "health-tags-lost-total",
  "health-classification-total",
  "health-documents-total",
  `health-sync-waiting-${LONG_NAME}`,
  "health-sync-waiting-collibra",
  "health-entities-resolved",
  "health-entities-keyed",
  "health-vetoes-total",
  "health-unresolvable-total",
  "health-blocks-total",
  "health-crosswalk-total",
  "health-held-total",
  "health-relationships-total",
  "health-relationships-scheduled",
  "health-consistency-uncovered-total",
  "health-consistency-pair-1-4-count",
  "health-consistency-unstated-total",
  "health-consistency-no-entity-edges-total",
  "health-consistency-waiting",
  "health-consistency-proposed-total",
  "health-consistency-keyed-total",
];

/** Answers the page's card reads with every kind of counted row. */
export async function answerHealthReads(page: Page): Promise<void> {
  await page.route(
    (url) => url.pathname in ANSWERS,
    (route) => route.fulfill({ json: ANSWERS[new URL(route.request().url()).pathname] }),
  );
  await page.route(
    (url) => /^\/admin\/syncing\/[^/]+\/review$/.test(url.pathname),
    (route) => route.fulfill({ json: { id: "x", total: 5 } }),
  );
}

/** Lays every card out ``width`` px wide. */
export async function cardsAt(page: Page, width: number): Promise<void> {
  await page.addStyleTag({
    content: `[data-testid="context-health"] .mantine-Card-root { width: ${width}px; }`,
  });
}

/** Draws ``value`` as the number of every count, and names each count not drawn whole: on more than
 * one line, past its own box, or past its card's or a clipping ancestor's edge. */
export async function cutCounts(page: Page, value: number): Promise<string[]> {
  return page.evaluate(
    ({ ids, value }) => {
      const cut: string[] = [];
      const cells = [...document.querySelectorAll<HTMLElement>("[data-count-cell]")]
        .filter((el) => el.textContent !== "")
        .map((el) => [`cell ${el.textContent}`, el] as const);
      const named = ids.map((id) => {
        const el = document.querySelector<HTMLElement>(`[data-testid="${id}"]`);
        if (el === null) throw new Error(`no count ${id}`);
        return [id, el] as const;
      });
      for (const [name, el] of [...named, ...cells]) {
        const texts = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        while (texts.nextNode()) {
          const text = texts.currentNode as Text;
          text.data = text.data.replace(/\d+/, String(value));
        }
        const range = document.createRange();
        range.selectNodeContents(el);
        const drawn = range.getBoundingClientRect();
        const why: string[] = [];
        // An inline element has no box of its own to scroll: its scrollWidth is 0.
        for (const box of [el, ...el.querySelectorAll<HTMLElement>("*")])
          if (box.scrollWidth > box.clientWidth && getComputedStyle(box).display !== "inline")
            why.push(`scrollWidth ${box.scrollWidth} in ${box.clientWidth}`);
        if (drawn.height > 1.6 * parseFloat(getComputedStyle(el).lineHeight))
          why.push(`${drawn.height.toFixed(1)} tall`);
        for (let at: HTMLElement | null = el; at !== null; at = at.parentElement) {
          const card = at.classList.contains("mantine-Card-root");
          const edge = at.getBoundingClientRect();
          const clips = card || getComputedStyle(at).overflowX !== "visible";
          if (clips && (drawn.right > edge.right + 0.5 || drawn.left < edge.left - 0.5))
            why.push(`${drawn.width.toFixed(1)} drawn in ${edge.width.toFixed(1)}`);
          if (card) break;
        }
        if (why.length > 0) cut.push(`${name}: ${why.join(", ")}`);
      }
      return cut;
    },
    { ids: COUNTS, value },
  );
}
