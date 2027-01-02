// Copyright (c) 2026 Kenneth Stott
// Canary: bd6aacd8-527b-44b6-a5a9-90caa26b8152
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2145, REQ-2208: a term is tagged from its panel on the Ontology page, drawn at 1280 and 1900
// wide. The panel's fields are read, and the tag's form opened from them is a form: a tick opens it,
// a reason is typed, a citation added, Save puts the chip on the panel, and the chip opens the form
// filled with both. A tick closed without Save is not kept. The term, the library and the tags are
// the routes' answers; what is saved is answered from then on, as the server does.

import type { Page, Route } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;
const TERM_ID = 1;

const SUMMARY = {
  id: TERM_ID,
  name: "customer email",
  definition: "Where a customer is written to.",
  calculation_method: null,
  is_abstract: true,
  deprecated: false,
  ref_count: 0,
  table_count: 0,
  related_to: 0,
  identity_gap: false,
  export_excluded: false,
  retired: false,
  grounding: "not_grounded",
  agent_visible: true,
  domains: ["pet-store"],
  findings: 0,
  status: "approved",
  status_reason: null,
  status_by: null,
  retire_on: null,
  grounded_to: null,
  relationships: 0,
};

const PII = {
  __typename: "TagType",
  id: "pii",
  description: "Personally identifiable information",
  appliesTo: ["term", "column"],
  isSystem: true,
  derived: false,
  reasonPolicy: "optional",
  expiresPolicy: "hidden",
  paramPolicy: "none",
  copyToDerived: "never",
  sensitive: false,
  paramValues: [],
  requiresCitation: true,
  required: false,
  allowedDomains: [],
  needsReview: false,
  citations: [],
};

const DOCUMENT = {
  id: 3,
  title: "Data Protection Policy",
  source_kind: "url",
  source: "https://example.com/policy",
  media_type: "text/markdown",
  status: "kept",
  index_status: "ready",
  index_error: null,
  index_step: null,
  index_done: null,
  index_total: null,
  terms_note: null,
  domains: ["pet-store"],
  passages: 1,
  added_by: "admin",
  added_at: "2026-11-01T09:00:00+00:00",
  refreshed_at: null,
  replaced_at: null,
  collection_id: null,
  member_path: null,
  authored: false,
};

type Saved = {
  input: { tagId: string; termId: number; reason: string | null };
  citations: {
    documentId: number;
    sectionHeading: string | null;
    sectionPage: number | null;
  }[];
};

/** The term, the library and the tags, answered; what each Save sent, in order. */
async function stub(page: Page) {
  const saves: Saved[] = [];
  await page.route(
    (url) => url.pathname === "/admin/glossary/terms",
    (route) => route.fulfill({ json: [SUMMARY] }),
  );
  await page.route(/\/admin\/glossary\/terms\/\d+$/, (route) =>
    route.fulfill({
      json: {
        ...SUMMARY,
        refs: [],
        command_refs: [],
        edges_out: [],
        edges_in: [],
        uncovered: [],
        table_relationships: [],
        edges_rejected: [],
        experts: [],
        tags: saves.map((s) => ({ tag_id: s.input.tagId, reason: s.input.reason })),
        pending_on: [],
        grounding_metrics: [],
        iri: null,
        entity: null,
        can_make_entity: false,
        definition_generated: false,
        measured_by: [],
        curatable: true,
      },
    }),
  );
  await page.route(/\/admin\/glossary\/terms\/\d+\/tables$/, (route) =>
    route.fulfill({ json: [] }),
  );
  await page.route(/\/admin\/reference-library\/terms\/\d+\/citations$/, (route) =>
    route.fulfill({ json: { citations: [] } }),
  );
  await page.route(/\/admin\/reference-library\/terms\/\d+\/defined$/, (route) =>
    route.fulfill({ json: { sections: [] } }),
  );
  await page.route(
    (url) => url.pathname === "/admin/reference-library/documents",
    (route) => route.fulfill({ json: { documents: [DOCUMENT] } }),
  );
  await page.route(
    (url) => url.pathname === `/admin/reference-library/documents/${DOCUMENT.id}/terms`,
    (route) =>
      route.fulfill({
        json: {
          state: "done",
          reason: null,
          step: null,
          batch: null,
          batches: null,
          scan_id: null,
          found: 0,
          waiting: 0,
          terms: [],
        },
      }),
  );
  await page.route(
    (url) => url.pathname === `/admin/reference-library/documents/${DOCUMENT.id}`,
    (route) =>
      route.fulfill({
        json: {
          ...DOCUMENT,
          markdown: null,
          editable: false,
          read_only_reason: null,
          reading: null,
          passage_list: [
            {
              ordinal: 0,
              section: "Personal data",
              heading_path: "Personal data",
              page: null,
              parent: null,
              continues: false,
              text: "An email address names a person.",
            },
          ],
        },
      }),
  );
  const assignment = (s: Saved) => ({
    __typename: "TagAssignmentType",
    tagId: s.input.tagId,
    objectType: "term",
    sourceId: null,
    domainId: null,
    tableId: null,
    columnName: null,
    relationshipId: null,
    commandName: null,
    productId: null,
    termId: s.input.termId,
    documentId: null,
    sectionHeading: null,
    sectionPage: null,
    rlsRuleId: null,
    roleId: null,
    metricName: null,
    agentName: null,
    tableRef: null,
    reason: s.input.reason,
    expiresOn: null,
    objectKey: `term:${s.input.termId}`,
    needsReview: false,
    citationGap: s.citations.length === 0,
    citations: s.citations.map((c) => ({
      __typename: "LibraryCitationType",
      ...c,
      documentTitle: DOCUMENT.title,
      documentSource: DOCUMENT.source,
      headingPath: c.sectionHeading,
      textSha256: "a",
      citedBy: "admin",
      citedAt: "2026-12-24T00:00:00",
      state: "current",
      needsReview: false,
    })),
  });
  await page.route("**/admin/graphql", (route: Route) => {
    const body = route.request().postDataJSON() as {
      operationName?: string;
      variables: Saved;
    } | null;
    switch (body?.operationName) {
      case "TagsQuery":
        return route.fulfill({ json: { data: { tags: [PII] } } });
      case "OfferedTags":
        return route.fulfill({ json: { data: { offeredTags: ["pii"] } } });
      case "TagAssignmentsQuery":
        return route.fulfill({ json: { data: { tagAssignments: saves.map(assignment) } } });
      case "AssignTag":
        saves.push(body.variables);
        return route.fulfill({
          json: {
            data: {
              assignTag: {
                __typename: "MutationResult",
                success: true,
                message: "",
                code: null,
                params: null,
              },
            },
          },
        });
      default:
        return route.fallback();
    }
  });
  return saves;
}

async function shot(page: Page, name: string) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` });
}

/** Wholly inside the window, on every side. */
async function onScreen(page: Page, testId: string) {
  const box = (await page.getByTestId(testId).boundingBox())!;
  const size = page.viewportSize()!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(size.width);
  expect(box.y + box.height).toBeLessThanOrEqual(size.height);
}

for (const width of [1280, 1900]) {
  test(`a term is tagged from its panel at ${width}px`, async ({ page }) => {
    const saves = await stub(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/ontology");
    await page.getByTestId(`glossary-item-${TERM_ID}`).click({ timeout: 90_000 });
    const control = page.getByTestId(`tag-control-term-${TERM_ID}`);
    const toggle = control.getByTestId("tag-picker-toggle");
    const option = page.getByTestId("tag-option-pii");

    // Ticked and closed without Save: nothing was assigned, so the box is not ticked.
    await toggle.click();
    await option.check();
    await expect(page.getByTestId("tag-form-pii")).toBeVisible();
    await toggle.click();
    await expect(option).toHaveCount(0);
    await toggle.click();
    await expect(option).not.toBeChecked();

    await option.check();
    await page.getByTestId("tag-reason-pii").fill("Names a person");
    await page.getByTestId("tag-citations-pii-picker-document").click();
    await page.getByRole("option", { name: DOCUMENT.title }).click();
    await page.getByTestId("tag-citations-pii-picker-section").click();
    await shot(page, `tag-form-sections-${width}`);
    await page.getByRole("option", { name: "Personal data" }).click();
    await page.getByTestId("tag-citations-pii-picker-add").click();
    await expect(page.getByTestId("tag-citations-pii-row-3-h:Personal data")).toBeVisible();
    await onScreen(page, "tag-apply-pii");
    await onScreen(page, "tag-cancel-pii");
    await shot(page, `tag-form-${width}`);
    await page.getByTestId("tag-apply-pii").click();

    const chip = control.getByTestId("tag-pill-pii");
    await expect(chip).toBeVisible();
    await expect(option).toBeChecked();
    expect(saves).toHaveLength(1);
    expect(saves[0].input).toMatchObject({ termId: TERM_ID, reason: "Names a person" });
    expect(saves[0].citations).toEqual([
      { documentId: 3, sectionHeading: "Personal data", sectionPage: null },
    ]);

    await toggle.click();
    await expect(option).toHaveCount(0);
    await shot(page, `tag-chip-${width}`);
    await chip.click();
    const form = page.getByTestId("tag-detail-pii");
    await expect(form.getByTestId("tag-reason-pii")).toHaveValue("Names a person");
    await expect(form.getByTestId("tag-citations-pii-row-3-h:Personal data")).toContainText(
      DOCUMENT.title,
    );
    await onScreen(page, "tag-apply-pii");
    await shot(page, `tag-reopened-${width}`);
  });
}
