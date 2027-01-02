// Copyright (c) 2026 Kenneth Stott
// Canary: 6d0b7a52-93ce-4f18-a4e7-1c58f2b90d36
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { test, expect, type Page } from "./coverage";
import type { APIRequestContext, Route } from "@playwright/test";
import { modelColumnLabel, modelTableLabel, type SqlNamedTable } from "../src/naming";

/**
 * REQ-2136, REQ-2174: a term's graph draws the nodes the query it opens as answers, none more
 * and none fewer, by each setting of its two Include options and in each language it opens as. On
 * the shipped demo, whose data products hold no view: the test adds one product for each of its
 * views, and takes them away. (No product holds a parameterized table: the server refuses it.)
 */

/** The demo's tables the options tell apart; each view is the one table of a product added. */
const STORED = "pets";
const PARAMETERIZED = "get_pet_by_id";
const PASSING_VIEW = "dim_pet"; // every column passes pets' through
// Its id is a COUNT; the term is its pet_id, which passes inquiries' through.
const COMPUTING_VIEW = "fact_pet_inquiries";
const RUN = Date.now().toString(36);
const PRODUCTS = [PASSING_VIEW, COMPUTING_VIEW].map((table) => ({
  table,
  id: `e2e_drawn_${table}_${RUN}`,
}));

/** The term whose graph is opened: the class of pets, dim_pet and get_pet_by_id, and the column
 * pet_id of fact_pet_inquiries. */
const TERM = "pet";

type Settings = { parameterized: boolean; views: boolean };

async function admin(
  request: APIRequestContext,
  query: string,
  variables: Record<string, unknown> = {},
) {
  const res = await request.post("/admin/graphql", { data: { query, variables } });
  expect(res.ok(), await res.text()).toBeTruthy();
  const body = await res.json();
  expect(body.errors ?? [], JSON.stringify(body.errors)).toEqual([]);
  return body.data;
}

async function setMembers(request: APIRequestContext, id: string, tableIds: number[]) {
  const { setDataProductMembers: held } = await admin(
    request,
    "mutation($id: String!, $tableIds: [Int!]!) { setDataProductMembers(id: $id, " +
      "tableIds: $tableIds, commandNames: []) { success message } }",
    { id, tableIds },
  );
  expect(held.success, held.message).toBe(true);
}

interface ReadProduct {
  dataProduct?: { id: string; name: string } | null;
}
interface ReadTable extends SqlNamedTable {
  id: number;
  dataProductTables?: ReadProduct[] | null;
}
interface ReadTerm {
  id: number;
  name: string;
  tables?: ReadTable[] | null;
  refs?:
    | {
        columnKey: string;
        columnName: string;
        columnAlias?: string | null;
        tableId: number;
        tableName: string;
        tableAlias?: string | null;
        domainId: string;
        registeredTable?: { dataProductTables?: ReadProduct[] | null } | null;
      }[]
    | null;
}

/** The nodes a GraphQL read of the ontology answers: each one's id, by its type and the label the
 * graph draws it under. */
function readNodes(terms: ReadTerm[]): Map<string, string> {
  const into = new Map<string, string>();
  const add = (type: string, label: string, id: string) => {
    const key = `${type} ${label}`;
    const seen = into.get(key);
    if (seen !== undefined && seen !== id) throw new Error(`${key} names ${seen} and ${id}`);
    into.set(key, id);
  };
  const products = (rows: ReadProduct[] | null | undefined) => {
    for (const { dataProduct: p } of rows ?? []) if (p) add("product", p.name, `p:${p.id}`);
  };
  for (const t of terms) {
    add("term", t.name, `term:${t.id}`);
    for (const g of t.tables ?? []) {
      add("table", modelTableLabel(g), `t:${g.id}`);
      products(g.dataProductTables);
    }
    for (const r of t.refs ?? []) {
      const table = { domainId: r.domainId, tableName: r.tableName, alias: r.tableAlias };
      add("table", modelTableLabel(table), `t:${r.tableId}`);
      const column = { columnName: r.columnName, alias: r.columnAlias };
      add("column", modelColumnLabel(table, column), `c:${r.columnKey}`);
      products(r.registeredTable?.dataProductTables);
    }
  }
  return into;
}

/** A meta element's node id, by its table's name (its label's or its IRI's) and its key. */
function nodeId(table: string, key: (property: string) => string): string {
  const name = table.toLowerCase().replace(/[^a-z]/g, "");
  if (name.endsWith("terms")) return `term:${key("id")}`;
  if (name.endsWith("tablecolumns")) return `c:${key("columnkey")}`;
  if (name.endsWith("registeredtables")) return `t:${key("id")}`;
  if (name.endsWith("dataproducts")) return `p:${key("id")}`;
  throw new Error(`no node of the graph is a ${table}`);
}

/** The nodes a Cypher answer holds, at any depth of its rows (a relationship's ends apart). A
 * node's `_id` is the server's own key for it, given beside its properties. */
function cypherNodes(rows: unknown, out = new Set<string>()): Set<string> {
  if (Array.isArray(rows)) for (const x of rows) cypherNodes(x, out);
  else if (rows !== null && typeof rows === "object") {
    const o = rows as Record<string, unknown>;
    if ("startNode" in o) return out;
    if (typeof o.label === "string" && o.properties !== undefined) {
      const properties = o.properties as Record<string, unknown>;
      out.add(
        nodeId(o.label, (wanted) => {
          const held = Object.keys(properties).filter(
            (p) => p !== "_id" && p.replace(/_/g, "").toLowerCase() === wanted,
          );
          if (held.length !== 1) throw new Error(`${o.label} has ${held.length} ${wanted}`);
          return String(properties[held[0]]);
        }),
      );
    } else for (const x of Object.values(o)) cypherNodes(x, out);
  }
  return out;
}

/** The nodes a SPARQL answer's subjects are: {public URL}/id/{domain}/{table}/{key}, the table
 * by the name of the control plane's view it is read from (_terms_ontology). A column's key there
 * is its id, which ``columnKeys`` gives the column_key of, the graph's own. */
function sparqlNodes(
  bindings: Record<string, { type: string; value: string }>[],
  columnKeys: Map<string, string>,
): Set<string> {
  const out = new Set<string>();
  for (const b of bindings)
    for (const v of Object.values(b)) {
      const subject = /\/id\/[^/]+\/([^/]+)\/([^/]+)$/.exec(v.value);
      if (subject) {
        const table = subject[1].replace(/_(ops|meta|ontology)$/, "");
        const key = decodeURIComponent(subject[2]);
        out.add(
          nodeId(table, (wanted) => {
            if (wanted !== "columnkey") return key;
            const columnKey = columnKeys.get(key);
            if (columnKey === undefined) throw new Error(`no column has the id ${key}`);
            return columnKey;
          }),
        );
      }
    }
  return out;
}

/** One POST the page made to a query endpoint, with its answer. */
interface Asked {
  path: string;
  posted: string;
  status: number;
  text: string;
}

/** Every POST the page makes to /data/graphql, /data/cypher and /data/sparql, as it is answered.
 * Read in the test process before the page has the answer, as `answersTo` (response-body.ts)
 * does: Chromium's inspector cache evicts bodies. */
async function recordAsked(page: Page): Promise<Asked[]> {
  const asked: Asked[] = [];
  await page.context().route(
    (url) => /^\/data\/(graphql|cypher|sparql)$/.test(url.pathname),
    async (route: Route) => {
      const request = route.request();
      if (request.method() !== "POST") return route.fallback();
      // No timeout of its own: the test's own deadline bounds the wait, as it bounds the page's.
      const response = await route.fetch({ timeout: 0 });
      const text = await response.text();
      asked.push({
        path: new URL(request.url()).pathname,
        posted: request.postData() ?? "",
        status: response.status(),
        text,
      });
      await route.fulfill({ response, body: text });
    },
  );
  return asked;
}

/** The graph's read: the Ontology operation, not the count it makes first. */
const isOntologyRead = (a: Asked) =>
  a.path === "/data/graphql" &&
  /^query Ontology[\s({]/.test((JSON.parse(a.posted) as { query?: string }).query ?? "");

/** The graph of TERM expanded, a hop around it, drawn in 3D with the terms, their columns, tables
 * and data products, by ``set``: the ids of the nodes drawn. */
async function drawnNodes(page: Page, asked: Asked[], set: Settings): Promise<string[]> {
  const res = await page.request.get(`/admin/glossary/terms?q=${encodeURIComponent(TERM)}`);
  expect(res.ok(), await res.text()).toBe(true);
  const term = ((await res.json()) as { id: number; name: string }[]).find((t) => t.name === TERM);
  if (!term) throw new Error(`no glossary term "${TERM}"`);
  asked.length = 0;
  await page.goto(`/context/ontology?term=${term.id}`);
  await page.getByTestId("glossary-term-dag-snippet").scrollIntoViewIfNeeded({ timeout: 90_000 });
  await page.getByTestId("glossary-term-dag-expand").click({ timeout: 60_000 });
  await expect(page.getByRole("dialog", { name: `${TERM}: graph` })).toBeVisible({
    timeout: 60_000,
  });
  // A term's graph opens in 2D; the Layers control is 3D's.
  await page.getByTestId("graph3d-dimension").getByText("3D", { exact: true }).click();
  await expect(page.locator('[data-testid="graph3d-stage"][data-ready]')).toBeVisible({
    timeout: 60_000,
  });
  await page.getByTestId("graph3d-layers-menu").click();
  const options = page.locator('[data-testid^="graph3d-layers-menu-option-"]');
  await expect(options.first()).toBeVisible({ timeout: 30_000 });
  for (let i = 0; i < (await options.count()); i++) {
    const option = options.nth(i);
    const layer = ((await option.getAttribute("data-testid")) as string).split("-").pop() as string;
    const on = (await option.getAttribute("data-combobox-active")) === "true";
    if (on !== ["ontology", "columns", "data"].includes(layer)) await option.click();
  }
  await page.keyboard.press("Escape");
  await page
    .getByTestId("graph3d-depth")
    .getByText("1", { exact: true })
    .click({ timeout: 60_000 });
  for (const what of ["parameterized", "views"] as const)
    await page.getByTestId(`graph3d-include-${what}`).setChecked(set[what], { timeout: 60_000 });

  const labels = () =>
    page
      .getByTestId("graph3d-stage")
      .locator(".p3d-node-label")
      .evaluateAll((els) =>
        els.map((el) => {
          const type = [...el.classList]
            .map((c) => /^g3d-label-(term|table|column|product|domain)$/.exec(c)?.[1])
            .find((c) => c !== undefined);
          // Its name, without the marker of a term's role before it (REQ-2141).
          const mark = el.querySelector(".g3d-role-mark")?.textContent ?? "";
          return `${type} ${el.textContent?.slice(mark.length)}`;
        }),
      );
  // Drawn from the read of the graph as it is now set: Open as query is offered once that read is
  // in, and the drawing no longer changes.
  let seen = "";
  await expect(async () => {
    await expect(page.getByTestId("graph3d-open-as-query")).toBeEnabled();
    const now = (await labels()).sort().join("\n");
    const settled = now !== "" && now === seen;
    seen = now;
    expect(settled, "the drawing has settled").toBe(true);
    expect(now.split("\n")).toContain(`term ${TERM}`);
  }).toPass({ timeout: 60_000, intervals: [1_000] });

  // The graph's last read names every node it can draw: it leaves nothing out, whatever the
  // options.
  const last = asked.filter(isOntologyRead).at(-1);
  if (last === undefined) throw new Error("the graph read nothing");
  const body = JSON.parse(last.text) as { data: { _terms: ReadTerm[] } };
  const named = readNodes(body.data._terms);
  return seen
    .split("\n")
    .map((label) => {
      const id = named.get(label);
      if (id === undefined) throw new Error(`the graph drew "${label}", which it did not read`);
      return id;
    })
    .sort();
}

/** Every column's column_key ({table id}:{column name}) by its id. */
async function columnKeysById(page: Page): Promise<Map<string, string>> {
  const { tables } = (await admin(page.request, "{ tables { id columns { id columnName } } }")) as {
    tables: { id: number; columns: { id: number; columnName: string }[] }[];
  };
  return new Map(
    tables.flatMap((t) => t.columns.map((c) => [String(c.id), `${t.id}:${c.columnName}`] as const)),
  );
}

/** The graph opened as ``language`` and run there: the nodes it answers. */
async function answeredNodes(
  page: Page,
  asked: Asked[],
  language: "graphql" | "cypher" | "sparql",
): Promise<string[]> {
  await page.getByTestId("graph3d-open-as-query").click();
  const item = page.getByTestId(`graph3d-open-as-${language}`);
  await expect(item).toBeEnabled({ timeout: 60_000 });
  await item.click();
  const at = { graphql: "query", cypher: "graph", sparql: "sparql" }[language];
  await page.waitForURL(`**/${at}`, { timeout: 60_000 });
  const run = page.locator(language === "graphql" ? ".graphiql-execute-button" : ".graph-run-btn");
  await expect(run).toBeEnabled({ timeout: 60_000 });
  if (language === "graphql")
    await expect(page.locator(".graphiql-query-editor")).toContainText("query Ontology", {
      timeout: 60_000,
    });
  asked.length = 0;
  await run.click();
  const answers = () =>
    asked.filter((a) =>
      language === "graphql" ? isOntologyRead(a) : a.path === `/data/${language}`,
    );
  await expect
    .poll(() => answers().length, { message: `the ${language} is run`, timeout: 60_000 })
    .toBeGreaterThan(0);
  const [answer] = answers();
  expect(answer.status, `the ${language} is answered`).toBe(200);
  const body = JSON.parse(answer.text);
  if (language === "graphql") {
    expect(body.errors).toBeUndefined();
    return [...readNodes(body.data._terms as ReadTerm[]).values()].sort();
  }
  if (language === "sparql")
    return [...sparqlNodes(body.results.bindings, await columnKeysById(page))].sort();
  expect(body.results).toHaveLength(1);
  expect(body.results[0].body.error).toBeUndefined();
  return [...cypherNodes(body.results[0].body.rows)].sort();
}

test.describe("a term's graph draws what its query answers", () => {
  // Three visits to the view and to a query page, each loading its chunks.
  test.setTimeout(420_000);

  const tableIds = new Map<string, number>();

  // Once for the file: each change of a product's members rebuilds the org's whole schema.
  test.beforeAll(async ({ request }) => {
    test.setTimeout(180_000);
    const { tables } = (await admin(request, "{ tables { id tableName domainId } }")) as {
      tables: { id: number; tableName: string; domainId: string }[];
    };
    const registered = (table: string) => {
      const found = tables.filter((t) => t.tableName === table);
      expect(found, `the demo registers ${table} once`).toHaveLength(1);
      tableIds.set(table, found[0].id);
      return found[0];
    };
    registered(STORED);
    registered(PARAMETERIZED);
    for (const { table, id } of PRODUCTS) {
      const { id: tableId, domainId } = registered(table);
      const made = await admin(
        request,
        "mutation($input: DataProductInput!) { createDataProduct(input: $input) { success message } }",
        { input: { id, domainId, name: id, purpose: "" } },
      );
      expect(made.createDataProduct.success, made.createDataProduct.message).toBe(true);
      await setMembers(request, id, [tableId]);
    }
  });

  test.afterAll(async ({ request }) => {
    test.setTimeout(180_000);
    for (const { id } of PRODUCTS) {
      await setMembers(request, id, []); // a product with members is not deleted (REQ-1918)
      const { deleteDataProduct: gone } = await admin(
        request,
        "mutation($id: String!) { deleteDataProduct(id: $id) { success message } }",
        { id },
      );
      expect(gone.success, gone.message).toBe(true);
    }
  });

  for (const parameterized of [false, true])
    for (const views of [false, true])
      test(`parameterized tables ${parameterized ? "in" : "out"}, views ${views ? "in" : "out"}`, async ({
        page,
      }) => {
        const asked = await recordAsked(page);
        for (const language of ["graphql", "cypher", "sparql"] as const) {
          const drawn = await drawnNodes(page, asked, { parameterized, views });
          // Each option shows in the drawing, and a product goes with its one table.
          const shows = new Map([
            [STORED, true],
            [PARAMETERIZED, parameterized],
            [PASSING_VIEW, views],
            [COMPUTING_VIEW, views],
          ]);
          for (const [table, shown] of shows)
            expect(drawn.includes(`t:${tableIds.get(table)}`), `${table} is drawn`).toBe(shown);
          for (const { table, id } of PRODUCTS)
            expect(drawn.includes(`p:${id}`), `${table}'s product is drawn`).toBe(shows.get(table));
          expect(await answeredNodes(page, asked, language), `${language}'s answer`).toEqual(drawn);
        }
      });
});
