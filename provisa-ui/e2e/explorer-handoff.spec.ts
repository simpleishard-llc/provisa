// Copyright (c) 2026 Kenneth Stott
// Canary: 78b38381-3a48-48ed-8e08-1557fd198a75
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { test, expect } from "./coverage";
import type { Page } from "@playwright/test";

// NL "Open in gRPC" / "Open in OpenAPI" (REQ-1929): the explorer runs the row read NL wrote, its
// relationship paths included, and the answer carries the related rows nested. The read is the
// shelter's "show pets and employees assigned to them, including their names".

/** Hands router state to the page already open, as the app's own navigate() does. */
async function hand(page: Page, path: string, state: Record<string, unknown>): Promise<void> {
  await page.evaluate(
    ([to, usr]) => {
      const idx = ((window.history.state as { idx?: number } | null)?.idx ?? 0) + 1;
      window.history.pushState({ usr, key: `handoff${idx}`, idx }, "", to);
      window.dispatchEvent(new PopStateEvent("popstate", { state: window.history.state }));
    },
    [path, state] as const,
  );
}

/** Every value reached by following `path` through objects, and through each element of a list. */
function valuesAt(value: unknown, path: string[]): unknown[] {
  if (Array.isArray(value)) return value.flatMap((v) => valuesAt(v, path));
  if (path.length === 0) return value === undefined ? [] : [value];
  if (value === null || typeof value !== "object") return [];
  const record = value as Record<string, unknown>;
  // A row list may sit under a wrapper key (rows/data): search every member for the path's head.
  if (path[0] in record) return valuesAt(record[path[0]], path.slice(1));
  return Object.values(record).flatMap((v) =>
    v !== null && typeof v === "object" ? valuesAt(v, path) : [],
  );
}

test("Open in gRPC runs NL's read_mask, nested relation paths included", async ({ page }) => {
  const proto = page.waitForResponse((r) => r.url().includes("/data/proto/") && r.ok());
  await page.goto("/grpc");
  const protoText = await (await proto).text();
  const method = protoText.match(/rpc (Query\w*Assignments)\(/)?.[1];
  expect(method, "the role's proto serves the shelter's assignments").toBeTruthy();

  const paths = [
    "id",
    "breed_name",
    "role",
    "breed.name",
    "breed.pets.id",
    "breed.pets.name",
    "breed.pets.species",
    "employee.id",
    "employee.first_name",
    "employee.last_name",
  ];
  const run = page.waitForRequest((r) => r.url().includes("/data/grpc/") && r.method() === "POST");
  const answered = page.waitForResponse((r) => r.url().includes("/data/grpc/"));
  await hand(page, "/grpc", {
    grpcMethod: `${method}(read_mask=[${paths.join(", ")}])`,
    autoRun: true,
  });

  const body = (await run).postDataJSON() as { read_mask: { paths: string[] }; limit: number };
  expect(Object.keys(body).sort()).toEqual(["limit", "read_mask"]);
  expect(body.limit).toBe(20);
  expect([...body.read_mask.paths].sort()).toEqual([...paths].sort());

  const response = await answered;
  expect(response.ok()).toBe(true);
  const rows = await response.json();
  expect(valuesAt(rows, ["employee", "first_name"]).length).toBeGreaterThan(0);
  expect(valuesAt(rows, ["breed", "pets", "species"]).length).toBeGreaterThan(0);
  await expect(page.locator(".grpc-panel-right[data-answered]")).toBeVisible({ timeout: 30000 });
});

test("Open in OpenAPI runs NL's fields and limit, nested paths included", async ({ page }) => {
  await page.goto("/openapi");
  await expect(page.locator("iframe.openapi-frame")).toBeAttached({ timeout: 30000 });

  const fields = [
    "id",
    "breedName",
    "role",
    "breed.name",
    "breed.pets.id",
    "breed.pets.name",
    "breed.pets.species",
    "employee.id",
    "employee.firstName",
    "employee.lastName",
  ];
  const isRead = (url: string) => new URL(url).pathname === "/data/rest/shelter/assignments";
  const run = page.waitForRequest((r) => isRead(r.url()), { timeout: 90000 });
  const answered = page.waitForResponse((r) => isRead(r.url()), { timeout: 90000 });
  await hand(page, "/openapi", {
    openApiUrl: `GET /data/rest/shelter/assignments?fields=${fields.join(",")}&limit=20`,
    autoRun: true,
  });

  const sent = new URL((await run).url()).searchParams;
  expect([...sent.keys()].sort()).toEqual(["fields", "limit"]);
  expect(sent.get("fields")!.split(",")).toEqual(fields);
  expect(sent.get("limit")).toBe("20");

  const response = await answered;
  expect(response.ok()).toBe(true);
  const rows = await response.json();
  expect(valuesAt(rows, ["employee", "firstName"]).length).toBeGreaterThan(0);
  expect(valuesAt(rows, ["breed", "pets", "species"]).length).toBeGreaterThan(0);
  await expect(page.locator(".openapi-page[data-answered]")).toBeAttached({ timeout: 30000 });
});
