// Copyright (c) 2026 Kenneth Stott
// Canary: 5f0c2e8d-71a4-4b36-9c1f-e46d8a03b7f2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425 (amended 2026-12-23): the favorites a browser kept are copied to the server once: none
// is lost when a copy fails, none is doubled by a second tab or visit, and once copied the browser's
// own are gone.

import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../../../api/favorites";
import type { Favorite } from "../../../api/favorites";
import { getStoredJson, setStored, storageKey } from "../../../lib/browserStorage";
import { copyBrowserFavorites } from "../browserFavorites";

vi.mock("../../../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/favorites")>()),
  fetchFavorites: vi.fn(),
  createFavorite: vi.fn(),
}));
const fetchFavorites = vi.mocked(api.fetchFavorites);
const createFavorite = vi.mocked(api.createFavorite);

const KEY = "provisa.graph.favorites";
const stored = (id: string, ts: number, query = `MATCH (n:${id}) RETURN n`) => ({
  id,
  query,
  label: `Label ${id}`,
  ts,
});

// The server: one favorite per browser id, as tests/unit/test_favorites.py holds it to.
let server: (Favorite & { copiedFrom?: string })[];
let refuse: Set<string>;

describe("copying the browser's favorites", () => {
  beforeEach(() => {
    localStorage.clear();
    server = [];
    refuse = new Set();
    fetchFavorites.mockReset().mockImplementation(async () => ({ favorites: [...server] }));
    createFavorite.mockReset().mockImplementation(async (label, target, copiedFrom) => {
      if (refuse.has(label)) throw new Error("no answer");
      const held = server.find((f) => f.copiedFrom === copiedFrom);
      if (held) return held;
      const kept = {
        id: server.length + 1,
        label,
        createdAt: "2026-12-23T00:00:00Z",
        available: true,
        target: null,
        objectId: null,
        ...target,
        copiedFrom,
      } as Favorite & { copiedFrom?: string };
      server.push(kept);
      return kept;
    });
  });

  it("copies each once, oldest first, and leaves none in the browser", async () => {
    setStored(KEY, JSON.stringify([stored("b", 2), stored("a", 1)]));
    await copyBrowserFavorites("cypher");
    expect(server.map((f) => [f.label, f.language, f.text])).toEqual([
      ["Label a", "cypher", "MATCH (n:a) RETURN n"],
      ["Label b", "cypher", "MATCH (n:b) RETURN n"],
    ]);
    expect(localStorage.getItem(storageKey(KEY))).toBeNull();
    // The next visit has nothing to copy and asks the server nothing.
    fetchFavorites.mockClear();
    await copyBrowserFavorites("cypher");
    expect(fetchFavorites).not.toHaveBeenCalled();
    expect(server).toHaveLength(2);
  });

  it("copies SPARQL's own list as SPARQL", async () => {
    setStored(KEY, JSON.stringify([stored("a", 1)]));
    setStored("provisa.sparql.favorites", JSON.stringify([stored("s", 1, "ASK { ?s ?p ?o }")]));
    await copyBrowserFavorites("sparql");
    expect(server.map((f) => [f.language, f.text])).toEqual([["sparql", "ASK { ?s ?p ?o }"]]);
    expect(getStoredJson(KEY)).toHaveLength(1);
  });

  it("keeps one whose copy fails, copies the rest, and sends it on the next visit", async () => {
    setStored(KEY, JSON.stringify([stored("a", 1), stored("b", 2), stored("c", 3)]));
    refuse.add("Label b");
    await expect(copyBrowserFavorites("cypher")).rejects.toThrow("no answer");
    expect(server.map((f) => f.label)).toEqual(["Label a", "Label c"]);
    expect(getStoredJson<{ id: string }[]>(KEY)?.map((f) => f.id)).toEqual(["b"]);
    refuse.clear();
    await copyBrowserFavorites("cypher");
    expect(server.map((f) => f.label)).toEqual(["Label a", "Label c", "Label b"]);
    expect(localStorage.getItem(storageKey(KEY))).toBeNull();
  });

  it("keeps all of them when the list cannot be read", async () => {
    setStored(KEY, JSON.stringify([stored("a", 1), stored("b", 2)]));
    fetchFavorites.mockRejectedValueOnce(new Error("down"));
    await expect(copyBrowserFavorites("cypher")).rejects.toThrow("down");
    expect(getStoredJson(KEY)).toHaveLength(2);
    expect(server).toEqual([]);
  });

  it("sends each with its browser id, so a copy whose answer was lost is not doubled", async () => {
    setStored(KEY, JSON.stringify([stored("a", 1)]));
    await copyBrowserFavorites("cypher");
    // Another tab read the same list before this one emptied it.
    setStored(KEY, JSON.stringify([stored("a", 1)]));
    fetchFavorites.mockResolvedValueOnce({ favorites: [] });
    await copyBrowserFavorites("cypher");
    expect(createFavorite.mock.calls.map((c) => c[2])).toEqual(["a", "a"]);
    expect(server).toHaveLength(1);
  });

  it("does not copy a query the person already keeps, and drops an entry with no query", async () => {
    setStored(KEY, JSON.stringify([stored("a", 1), stored("blank", 2, "")]));
    server.push({
      id: 9,
      kind: "query",
      label: "Kept elsewhere",
      language: "cypher",
      text: "MATCH (n:a) RETURN n",
      objectId: null,
      createdAt: "2026-12-23T00:00:00Z",
      available: true,
      target: null,
    });
    await copyBrowserFavorites("cypher");
    expect(createFavorite).not.toHaveBeenCalled();
    expect(localStorage.getItem(storageKey(KEY))).toBeNull();
  });

  it("two calls at once share one copy", async () => {
    setStored(KEY, JSON.stringify([stored("a", 1)]));
    await Promise.all([copyBrowserFavorites("cypher"), copyBrowserFavorites("cypher")]);
    expect(createFavorite).toHaveBeenCalledTimes(1);
  });
});
