// Copyright (c) 2026 Kenneth Stott
// Canary: af66ebd9-de47-4f85-9068-fc4306f4ef5f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2506: what the "How do these connect?" panel asks the server, as its address says it.

import { afterEach, expect, it, vi } from "vitest";
import { fetchTableRoutes } from "../admin";

afterEach(() => vi.unstubAllGlobals());

const asked = async (domains: string[] | null, joined: number[][]) => {
  const fetched = vi.fn(async () => new Response(JSON.stringify({ routes: [], cut: false })));
  vi.stubGlobal("fetch", fetched);
  await fetchTableRoutes({ tables: [1, 4, 7], domains, joined });
  const [url] = fetched.mock.calls[0] as unknown as [string];
  return new URL(url, "http://provisa.test").searchParams;
};

it("asks for the tables, the domains in view and what is joined already", async () => {
  const query = await asked(["pet-store", "R&D"], [[0, 2], [1]]);
  expect(query.getAll("tables")).toEqual(["1", "4", "7"]);
  expect(query.getAll("domains")).toEqual(["pet-store", "R&D"]);
  expect(query.getAll("joined")).toEqual(["0,2", "1"]);
});

it("tells every domain from none", async () => {
  expect((await asked(null, [])).has("domains")).toBe(false);
  expect((await asked([], [])).getAll("domains")).toEqual([""]);
});
