// Copyright (c) 2026 Kenneth Stott
// Canary: ca2a66b5-a532-482f-bcf5-5c4beb1ff492
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { test, expect } from "./coverage";
import type { APIRequestContext, Page } from "@playwright/test";

// REQ-062, SEE IT IN: the GraphQL page's Provisa panel opens its query on the gRPC, JSON:API and
// OpenAPI pages, which run it and answer its rows, in its order.

const HEADERS = { "Content-Type": "application/json", "X-Provisa-Role": "org_admin" };

async function graphql(request: APIRequestContext, query: string) {
  const res = await request.post("/data/graphql", { headers: HEADERS, data: { query } });
  const body = await res.json();
  expect(res.ok(), JSON.stringify(body)).toBe(true);
  expect(body.errors ?? [], JSON.stringify(body)).toEqual([]);
  return body.data;
}

interface ReadType {
  fields?: { name: string }[] | null;
  ofType?: ReadType | null;
}

/** The fields of the object ``type`` is, or is a list of. */
const fieldsOf = (type: ReadType): string[] =>
  type.ofType ? fieldsOf(type.ofType) : (type.fields ?? []).map((f) => f.name);

/** The root field of the shelter's assignments: the one whose rows have a breed and an employee. */
async function assignmentsField(request: APIRequestContext): Promise<string> {
  const { __schema: schema } = await graphql(
    request,
    "{ __schema { queryType { fields { name type { fields { name } ofType { fields { name } " +
      "ofType { fields { name } ofType { fields { name } } } } } } } } }",
  );
  const field = schema.queryType.fields.find((f: { type: ReadType }) =>
    ["breed", "employee", "breedName"].every((name) => fieldsOf(f.type).includes(name)),
  );
  expect(field, "the schema serves the shelter's assignments").toBeTruthy();
  return field.name;
}

/** Opens the GraphQL page on `query`, its Provisa panel showing. */
async function openQuery(page: Page, query: string) {
  await page.goto("/query");
  await page.evaluate((q) => {
    window.history.replaceState({ usr: { query: q }, key: "see-it-in", idx: 0 }, "", "/query");
  }, query);
  await page.reload();
  const panel = page.getByTestId("provisa-tools-see-it-in");
  const toggle = page.getByRole("button", { name: /Provisa/ }).first();
  await expect(panel.or(toggle).first()).toBeVisible({ timeout: 60000 });
  if (!(await panel.isVisible())) await toggle.click();
  await expect(panel).toBeVisible({ timeout: 30000 });
}

/** Every value reached by `path` through objects and lists, wrappers around the rows included. */
function valuesAt(value: unknown, path: string[]): unknown[] {
  if (Array.isArray(value)) return value.flatMap((v) => valuesAt(v, path));
  if (path.length === 0) return [value];
  if (value === null || typeof value !== "object") return [];
  const record = value as Record<string, unknown>;
  if (path[0] in record) return valuesAt(record[path[0]], path.slice(1));
  return Object.values(record).flatMap((v) => valuesAt(v, path));
}

const SURFACES = [
  { link: "grpc", at: "/data/grpc/" },
  { link: "jsonapi", at: "/data/jsonapi/shelter/" },
  { link: "rest", at: "/data/rest/shelter/" },
];

for (const width of [1280, 1900]) {
  for (const { link, at } of SURFACES) {
    test(`a query opens on ${link} with its rows at ${width}`, async ({ page }, info) => {
      await page.setViewportSize({ width, height: 1000 });
      const field = await assignmentsField(page.request);
      const query =
        `{ ${field}(where: {_or: [{employee: {id: {gt: 2}}}, {id: {lt: 3}}]}, ` +
        "order_by: [{id: desc}], limit: 4, offset: 1) { key: id breedName " +
        "breed { name pets(order_by: [{id: desc}], limit: 1) { id } } } }";
      const asked = (await graphql(page.request, query))[field];
      expect(asked.length).toBeGreaterThan(1);

      await openQuery(page, query);
      const panel = page.getByTestId("provisa-tools-see-it-in");
      for (const other of SURFACES) {
        await expect(panel.getByTestId(`see-it-in-query-${other.link}`)).toBeInViewport();
      }
      await page.screenshot({ path: info.outputPath(`panel-${width}.png`) });

      const answered = page.waitForResponse(
        (r) => r.url().includes(at) && !r.url().includes("openapi.json"),
        { timeout: 90000 },
      );
      await panel.getByTestId(`see-it-in-query-${link}`).click();
      const response = await answered;
      const body = await response.json();
      expect(response.ok(), JSON.stringify(body)).toBe(true);
      const keys = valuesAt(asked, ["key"]).map(String);
      const petIds = valuesAt(asked, ["breed", "pets", "id"]).map(String).sort();
      if (link === "jsonapi") {
        expect(body.data.map((r: { id: string }) => String(r.id))).toEqual(keys);
        const pets = (body.included as { type: string; id: string }[]).filter(
          (r) => r.type === "pets",
        );
        expect(pets.map((r) => String(r.id)).sort()).toEqual([...new Set(petIds)]);
      } else {
        const rows = link === "rest" && body.data !== undefined ? body.data : body;
        expect(valuesAt(rows, ["id"]).map(String)).toEqual(keys);
        expect(valuesAt(rows, ["breed", "pets", "id"]).map(String).sort()).toEqual(petIds);
      }
      await page.screenshot({ path: info.outputPath(`${link}-${width}.png`) });
    });
  }
}
