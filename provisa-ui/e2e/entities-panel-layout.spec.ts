// Copyright (c) 2026 SimpleIsHard LLC
// Canary: b790b4b0-9d28-4276-b032-5a6d3b9df6e6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01), REQ-2277 rule 7: the Entities page's detail panel lays its body
// out with the standard rhythm (PanelBody and its sections, in its Overview, Sources, Matching and
// References tabs: scan; groundings, attributes, canonical sources; normalization, aliases,
// exclusions; references, edges) at 1280 and 1900 wide, with
// nothing pushing the page wider than the window. The entity, its references and the entity graph
// are the routes' answers, so the panel shows every section whatever the backend holds. REQ-2372: the
// edit form's common-name threshold sits beside the fuzzy-match threshold at both widths. REQ-2281
// (amended 2026-12-07): the Sources tab lists the attributes from the term, and the edit form
// holds each attribute's survivorship rule. REQ-2281 (amended 2026-12-10): a foreign key adds a
// Referenced by section to the Sources tab (entity-referenced-by-render.spec.ts); party has none.
// REQ-2281 (amended 2026-12-16): the Overview tab holds a Defined section, the library sections
// that define the entity's term, beside its column scan.

import { test, expect } from "./coverage";
import { clickHeadAction } from "./source-to-query-helpers";

test.describe.configure({ timeout: 180_000 });

const SCAN = { state: "built", refreshed_at: "2026-11-30 10:00:00", domains: ["crm"], error: null };

const source = (table_id: number, table_name: string, column_name: string, role: string) => ({
  domain_id: "crm",
  table_id,
  table_name,
  column_name,
  term_id: 7,
  role,
  key_space: role === "identifier" ? "email_address" : null,
  survivorship: null,
});

const PARTY = {
  name: "party",
  term_id: 7,
  definition: "Someone we deal with",
  normalization: {},
  canonical: [{ table_id: 1, column_name: "full_name" }],
  closed: false,
  disclosure: "count",
  survivorship: "most_complete",
  fuzzy_threshold: 0.85,
  name_frequency_threshold: 0.02,
  // REQ-2374: the route always sends both; null blocks by the roles' defaults.
  blocking_keys: null,
  block_size_limit: 1000,
  owner: "steward@acme",
  created_at: "2026-11-30T10:00:00Z",
  // Its class term's domains, as GET /admin/entities lists them (entities_router.py): a whole-org
  // term, so the navbar's narrowing of the e2e org's domains never hides it (EntitiesPage.tsx).
  domains: ["*"],
  sources: [
    source(1, "customers", "email", "identifier"),
    source(1, "customers", "full_name", "name"),
  ],
  hidden_sources: 1,
  scan: SCAN,
};

// Every field the route answers for a grounding (entities_router._grounding_row). `references` is
// null: neither column is a foreign key, so the Sources tab draws no Referenced by section.
const grounding = (s: ReturnType<typeof source>) => ({
  term_id: s.term_id,
  term_name: "party",
  domain_id: s.domain_id,
  table_id: s.table_id,
  table_name: s.table_name,
  alias: null,
  column_name: s.column_name,
  column_alias: null,
  data_type: "varchar",
  integer: false,
  text: true,
  value_kind: false,
  key: false,
  role: s.role,
  key_space: s.key_space,
  separator: null,
  text_array: false,
  suggested: { role: s.role, key_space: s.key_space },
  source: true,
  not_a_source: null,
  references: null,
});

const DETAIL = {
  ...PARTY,
  can_edit: true,
  // REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): the attributes its term's Classes
  // give it, each with its rule.
  attributes: [
    {
      attribute: "tier",
      survivorship: "most_complete",
      columns: [
        {
          domain_id: "crm",
          table_id: 1,
          table_name: "customers",
          alias: null,
          column_name: "tier",
          column_alias: null,
          term_id: 7,
        },
      ],
      hidden_columns: 0,
    },
  ],
  groundings: PARTY.sources.map(grounding),
  hidden_groundings: 1,
  kinds: [{ id: "email_address", label: "Email address", numeric: false }],
  aliases: [
    { alias: "noreply@x.com", canonical: null, negative: true, reason: "system" },
    { alias: "bob@old.com", canonical: "bob@new.com", negative: false, reason: null },
  ],
  alias_lists: [
    {
      table_id: 4,
      canonical_column: "canon",
      alias_column: "nick",
      score_column: null,
      cutoff: null,
      hidden: false,
      domain_id: "ref",
      table_name: "nicknames",
      canonical: "ref.nicknames.canon",
      alias: "ref.nicknames.nick",
      score: null,
      shown: { canonical: "ref.nicknames.canon", alias: "ref.nicknames.nick", score: null },
    },
  ],
  // REQ-2281 (amended 2026-12-20, THE MDM ADAPTER IS BACK IN SCOPE): one cross-reference table.
  crosswalks: [
    {
      table_id: 6,
      golden_column: "rowid_object",
      system_column: "rowid_system",
      source_table_column: null,
      key_column: "pkey_src_object",
      hidden: false,
      table: "mdm.c_party_xref",
      mappings: [
        {
          system: "CRM",
          source_table: null,
          table_id: 1,
          separator: null,
          columns: ["id"],
          table: "crm.customers",
        },
      ],
      shown: {
        table: "mdm.c_party_xref",
        golden_column: "rowid_object",
        system_column: "rowid_system",
        key_column: "pkey_src_object",
        mappings: [{ system: "CRM", source_table: null, table: "crm.customers" }],
      },
    },
  ],
  exclusions: [
    {
      id: 3,
      hub_key: "k1",
      reason: "another Bob",
      excluded_by: "steward@acme",
      reversed: false,
      reversal_reason: null,
      domain_id: null,
      hidden: false,
    },
  ],
};

const REFERENCES = {
  references: {
    crm: { customers: { email: [{ raw_value: "bob@x.com", hub_key: "k1", score: 1 }] } },
  },
  names: { crm: { customers: { email: { alias: null, column_alias: null } } } },
  hidden_count: 1,
};

// REQ-2281 (amended 2026-12-03): the materialized view crm adopted party's records as.
const GOLDEN = {
  views: [
    {
      table_id: 31,
      domain_id: "crm",
      table_name: "golden_party",
      made_by: "steward@acme",
      made_at: "2026-12-12T10:00:00+00:00",
      refresh_interval: 900,
    },
  ],
  hidden_count: 1,
  domains: ["crm", "finance"],
};

const TYPES = {
  can_create: false,
  scan: SCAN,
  types: [
    {
      name: "EMPLOYS",
      from_entity: "company",
      to_entity: "party",
      inverse_name: "EMPLOYED_BY",
      hierarchical: false,
      transitive: false,
      description: null,
      cypher_type: "EMPLOYS",
    },
  ],
};

const STATING = {
  hidden_count: 0,
  relationships: [
    {
      id: "rel-9",
      relationship_id: "rel-9",
      table_id: 21,
      table_name: "staff",
      domain_id: "hr",
      source_column: "employer_id",
      target_table_id: 20,
      target_table_name: "companies",
      target_column: "id",
      alias: null,
      column_alias: null,
      target_alias: null,
      target_column_alias: null,
      edge_type: "EMPLOYS",
      origin: "accepted",
      row_entity: "party",
      end_entity: "company",
    },
  ],
};

// Every field the defined route answers for a section (fetchTermDefiningSections).
const DEFINED = {
  sections: [
    {
      key: "doc-3-s-12",
      document_id: 3,
      document_title: "Customer data policy",
      section_heading: "Parties",
      heading_path: "Definitions > Parties",
      section_page: 4,
      state: "current",
      needs_review: false,
      cited_by: "steward@acme",
    },
  ],
};

for (const width of [1280, 1900]) {
  test(`the Entities detail panel keeps the standard body at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/entities",
      (route) =>
        route.fulfill({ json: { can_create: true, entities: [{ ...PARTY, domains: [] }] } }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entities/party",
      (route) => route.fulfill({ json: DETAIL }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entities/party/golden",
      (route) => route.fulfill({ json: GOLDEN }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entities/party/references",
      (route) => route.fulfill({ json: REFERENCES }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-graph/types",
      (route) => route.fulfill({ json: TYPES }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-graph/stating",
      (route) => route.fulfill({ json: STATING }),
    );
    await page.route(
      (url) => url.pathname === "/admin/reference-library/terms/7/defined",
      (route) => route.fulfill({ json: DEFINED }),
    );
    // REQ-2450: the Records tab, the first, counts what went into the entity's records.
    await page.route(
      (url) => url.pathname === "/admin/entities/party/records",
      (route) =>
        route.fulfill({ json: { built: true, records: 1204, source_rows: 3310, review: 2 } }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-graph/rows",
      (route) => route.fulfill({ json: { rows: [], more: false } }),
    );
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/entities?entity=party");
    const panel = page.getByTestId("entity-detail-party");
    await expect(panel).toBeVisible({ timeout: 90_000 });
    await expect(panel).toHaveClass(/panel-body/);
    // Each tab holds its own sections; each is laid out at this width. The overview holds the
    // sections defining the entity (REQ-2281, amended 2026-12-16) and its scan; matching holds the
    // cross-reference tables (amended 2026-12-20, THE MDM ADAPTER IS BACK IN SCOPE).
    const TABS: [string, number, string][] = [
      ["records", 0, "entity-records-counts"],
      ["overview", 2, "entity-defined-party-doc-3-s-12"],
      ["sources", 3, "entity-attribute-tier"],
      ["matching", 4, "entity-crosswalks-section"],
      ["references", 2, "entity-edge-rel-9"],
    ];
    for (const [tab, sections, shown] of TABS) {
      await panel.getByTestId(`entity-tab-${tab}`).click();
      await expect(page.getByTestId(shown)).toBeVisible();
      await expect(panel.locator(".panel-section")).toHaveCount(sections);
      await expect(panel.getByTestId("entity-referenced-by")).toHaveCount(0);
      await testInfo.attach(`entities-panel-${tab}-${width}.png`, {
        body: await page.screenshot({ fullPage: false }),
        contentType: "image/png",
      });
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow, `${tab} tab wider than the window`).toBeLessThanOrEqual(0);
    }
    // The golden records stand under the tabs, whichever is open, and are adopted in a dialog.
    const golden = page.getByTestId("entity-golden");
    await golden.scrollIntoViewIfNeeded();
    await expect(golden).toContainText("crm.golden_party");
    await testInfo.attach(`entities-golden-section-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    await page.getByTestId("entity-golden-adopt").click();
    await expect(page.getByTestId("golden-name")).toBeVisible();
    await testInfo.attach(`entities-golden-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("golden-form")).toHaveCount(0);
    await panel.getByTestId("entity-tab-sources").click();
    await expect(page.getByTestId("entity-canonical-list")).toContainText(
      "crm.customers.full_name",
    );
    await expect(page.getByTestId("entity-grounding-1.email")).toBeVisible();
    await panel.getByTestId("entity-tab-references").click();
    await expect(page.getByTestId("entity-references-crm")).toBeVisible();
    await expect(page.getByTestId("entity-edge-rel-9")).toContainText("EMPLOYS");
    await panel.getByTestId("entity-tab-matching").click();
    await expect(page.getByTestId("entity-matching-party")).toContainText("Common-name threshold");
    await clickHeadAction(page.getByTestId("entity-edit-party"));
    const threshold = page.getByTestId("entity-name-frequency-threshold");
    await expect(threshold).toBeVisible();
    await expect(threshold).toHaveValue("0.02");
    await expect(page.getByTestId("entity-fuzzy-threshold")).toBeVisible();
    await expect(page.getByTestId("entity-edit-attribute-survivorship-tier")).toBeVisible();
    await testInfo.attach(`entities-edit-form-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    const editOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(editOverflow, "edit form wider than the window").toBeLessThanOrEqual(0);
    // REQ-2281 (amended 2026-12-09, ONE ALIASES SECTION): typed entries and alias tables in one
    // Aliases fold, with the typed entry's fields and the table pickers below the list.
    const aliases = page.getByTestId("entity-edit-aliases");
    await aliases.scrollIntoViewIfNeeded();
    await expect(aliases.getByRole("listitem")).toHaveCount(3);
    await page.getByTestId("entity-edit-alias-list-add").scrollIntoViewIfNeeded();
    await testInfo.attach(`entities-edit-aliases-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    // REQ-2281 (amended 2026-12-20, THE MDM ADAPTER IS BACK IN SCOPE): the cross-reference
    // tables, held ones listed above the table, column and mapping pickers.
    const crosswalks = page.getByTestId("entity-edit-crosswalks");
    await crosswalks.scrollIntoViewIfNeeded();
    await expect(crosswalks.getByRole("listitem")).toHaveCount(1);
    await page.getByTestId("entity-edit-crosswalk-add").scrollIntoViewIfNeeded();
    await testInfo.attach(`entities-edit-crosswalks-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    const crosswalkOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(crosswalkOverflow, "cross-reference fields wider than the window").toBeLessThanOrEqual(
      0,
    );
  });
}
