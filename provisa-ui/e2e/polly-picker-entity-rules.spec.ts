// Copyright (c) 2026 SimpleIsHard LLC
// Canary: af806a15-a03e-4b1a-8f5d-ebba30b8abb9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2115 (#434): Polly can use a picker. Asked to set an entity's tax_id rules to trim and
// digits only, her steps open the entity's edit form, choose both rules in the "tax_id rules"
// multi-select by their labels, and press Save on the user's yes; the form sends the rules it
// holds. The chat stream is mocked (it plays Polly's navigate call with its steps), and so are the
// entity's routes, so the entity is the same whatever the instance holds; the steps run in the
// browser on the real page. A fill on the picker is refused, naming the options it offers.

import type { Page } from "@playwright/test";
import { test, expect } from "./coverage";
import { serveRecordsTab } from "./entityRecords";
import { headActionOffered } from "./source-to-query-helpers";

test.describe.configure({ timeout: 180_000 });

const SCAN = { state: "built", refreshed_at: "2026-11-30 10:00:00", domains: ["crm"], error: null };

const source = (column_name: string, role: string, key_space: string | null) => ({
  domain_id: "crm",
  table_id: 1,
  table_name: "companies",
  column_name,
  term_id: 9,
  role,
  key_space,
  survivorship: null,
});

const COMPANY = {
  name: "company",
  term_id: 9,
  definition: "A business we deal with",
  normalization: {},
  canonical: [{ table_id: 1, column_name: "legal_name" }],
  closed: false,
  disclosure: "count",
  survivorship: "most_complete",
  fuzzy_threshold: 0.85,
  text_type: null,
  definition_generated: false,
  name_frequency_threshold: 0.02,
  blocking_keys: null,
  block_size_limit: 1000,
  hub_size_limit: 1000,
  owner: "steward@acme",
  created_at: "2026-11-30T10:00:00Z",
  // Its class term's domains, as GET /admin/entities lists them (entities_router.py): a whole-org
  // term, so the navbar's narrowing of the e2e org's domains never hides it (EntitiesPage.tsx).
  domains: ["*"],
  sources: [source("tax_id", "identifier", "tax_id"), source("legal_name", "name", null)],
  hidden_sources: 0,
  scan: SCAN,
};

// Every field the route answers for a grounding (entities_router._grounding_row).
const grounding = (s: ReturnType<typeof source>) => ({
  term_id: s.term_id,
  term_name: "company",
  domain_id: s.domain_id,
  table_id: s.table_id,
  table_name: s.table_name,
  column_name: s.column_name,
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
  ...COMPANY,
  can_edit: true,
  attributes: [],
  groundings: COMPANY.sources.map(grounding),
  hidden_groundings: 0,
  kinds: [{ id: "tax_id", label: "tax_id", numeric: false }],
  aliases: [],
  alias_lists: [],
  exclusions: [],
};

const RULES = "tax_id rules";

function sse(events: object[]): string {
  return events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
}

function awaiting(id: string, name: string, input: object): object[] {
  const call = { id, name, input };
  return [
    {
      type: "awaiting_client_tools",
      assistant_content: [{ type: "tool_use", ...call }],
      server_tool_results: [],
      pending: [call],
    },
    { type: "done" },
  ];
}

/** The browser's result for Polly's last client tool call, from the resumed turn's body. */
function lastResult(body: string): { success: boolean; message: string } {
  const { messages } = JSON.parse(body) as {
    messages: { role: string; content: { type: string; content?: string }[] | string }[];
  };
  const last = messages[messages.length - 1];
  const result = (last.content as { type: string; content?: string }[]).find(
    (b) => b.type === "tool_result",
  );
  return JSON.parse(result!.content!) as { success: boolean; message: string };
}

async function entityRoutes(page: Page, saved: object[]) {
  await serveRecordsTab(page, "company");
  await page.route(
    (url) => url.pathname === "/admin/entities",
    (route) =>
      route.fulfill({ json: { can_create: true, entities: [{ ...COMPANY, domains: [] }] } }),
  );
  await page.route(
    (url) => url.pathname === "/admin/entities/company",
    (route) => {
      if (route.request().method() === "PATCH") {
        saved.push(route.request().postDataJSON() as object);
        return route.fulfill({ json: { name: "company" } });
      }
      return route.fulfill({ json: DETAIL });
    },
  );
  await page.route(
    (url) => url.pathname === "/admin/entities/company/golden",
    (route) =>
      route.fulfill({
        json: { views: [], hidden_count: 0, domains: ["crm"], request_domains: [], built: true },
      }),
  );
  await page.route(
    (url) => url.pathname === "/admin/entities/company/references",
    (route) => route.fulfill({ json: { references: {}, hidden_count: 0 } }),
  );
  await page.route(
    (url) => url.pathname === "/admin/entity-graph/types",
    (route) => route.fulfill({ json: { can_create: false, scan: SCAN, types: [] } }),
  );
  await page.route(
    (url) => url.pathname === "/admin/entity-graph/stating",
    (route) => route.fulfill({ json: { hidden_count: 0, relationships: [] } }),
  );
}

/** The chat plays Polly's turns: each a navigate call with `steps`, then a closing line. Each
 * browser result is kept. */
async function polly(
  page: Page,
  turns: object[][],
  results: { success: boolean; message: string }[],
) {
  await page.route("**/admin/mcp/chat/status", (route) =>
    route.fulfill({ json: { configured: true, reason: "" } }),
  );
  let turn = 0;
  await page.route("**/admin/mcp/chat", (route) => {
    if (turn > 0) results.push(lastResult(route.request().postData()!));
    const steps = turns[turn];
    turn += 1;
    const events =
      steps !== undefined
        ? awaiting(`c${turn}`, "navigate", {
            route: "/context/entities?entity=company",
            actions: steps,
          })
        : [{ type: "text", text: "Done." }, { type: "done" }];
    return route.fulfill({ status: 200, contentType: "text/event-stream", body: sse(events) });
  });
}

async function ask(page: Page, question: string) {
  await page.getByTestId("chat-panel-toggle").click();
  await page
    .getByTestId("chat-panel")
    .getByPlaceholder("Ask me a question, or tell me what to do.")
    .fill(question);
  await page.getByTestId("chat-panel-send").click();
}

test("Polly sets an entity's tax_id rules in the picker and saves them on the user's yes", async ({
  page,
}) => {
  const saved: object[] = [];
  const results: { success: boolean; message: string }[] = [];
  await entityRoutes(page, saved);
  await polly(
    page,
    [
      [
        { do: "press", target: { testId: "entity-edit-company" } },
        {
          do: "choose",
          target: { role: "combobox", name: RULES },
          option: ["Trim spaces", "Digits only"],
        },
        { do: "press", target: { testId: "entity-edit-submit" } },
      ],
    ],
    results,
  );
  await page.goto("/context/entities?entity=company");
  await headActionOffered(page.getByTestId("entity-edit-company"), 90_000);

  await ask(page, "Set the tax_id rules to trim and digits only, and save");
  // Save changes the entity: the steps wait for the user's yes in the chat's choice modal (the
  // transcript shows the question too).
  const yes = page.getByRole("button", { name: "Yes", exact: true });
  await expect(yes).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText('Press "Save"? It changes something.').first()).toBeVisible();
  // The picker is the ARIA combobox it is, holding both rules by the time Save is asked.
  const picker = page.getByRole("combobox", { name: RULES });
  await expect(picker).toBeVisible();
  await expect(page.getByTestId("entity-edit-kind-rules-tax_id")).toContainText("Trim spaces");
  await expect(page.getByTestId("entity-edit-kind-rules-tax_id")).toContainText("Digits only");
  await yes.click();

  await expect(page.getByTestId("chat-panel").getByText("Done.")).toBeVisible({ timeout: 30_000 });
  expect(saved).toHaveLength(1);
  expect(saved[0]).toMatchObject({
    normalization: { identifier: { tax_id: ["trim", "digits_only"] } },
  });
  expect(results).toHaveLength(1);
  expect(results[0].success).toBe(true);
  expect(results[0].message).toContain(
    `Chose "Trim spaces", "Digits only" in the combobox named "${RULES}"; ` +
      'it now holds "Trim spaces", "Digits only".',
  );
});

test("a fill on the rules picker is refused, naming the options it offers", async ({ page }) => {
  const saved: object[] = [];
  const results: { success: boolean; message: string }[] = [];
  await entityRoutes(page, saved);
  await polly(
    page,
    [
      [
        { do: "press", target: { testId: "entity-edit-company" } },
        { do: "fill", target: { role: "combobox", name: RULES }, value: "trim, digits_only" },
      ],
    ],
    results,
  );
  await page.goto("/context/entities?entity=company");
  await headActionOffered(page.getByTestId("entity-edit-company"), 90_000);

  await ask(page, "Set the tax_id rules to trim and digits only");
  await expect(page.getByTestId("chat-panel").getByText("Done.")).toBeVisible({ timeout: 30_000 });
  expect(saved).toHaveLength(0);
  expect(results[0].success).toBe(false);
  expect(results[0].message).toContain(
    `Could not fill the combobox named "${RULES}": it is a picker, not a text field: choose one ` +
      'or more of the options it offers, "Trim spaces", "Collapse spaces", "Strip punctuation", ' +
      '"Digits only"',
  );
});
