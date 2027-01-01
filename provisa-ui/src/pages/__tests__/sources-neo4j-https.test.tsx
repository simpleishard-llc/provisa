// Copyright (c) 2026 Kenneth Stott
// Canary: 990e42ad-5ede-4871-bfe0-f35e3a92649b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-295: the HTTPS tick of a Neo4j source goes out with its save, as its `use_https` hint, and an
// edited source opens with it as held: its login is sent over what the tick says.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { MutationResult, Source } from "../../types/admin";

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchSettings: vi.fn().mockResolvedValue({
    redirect: { enabled: false, threshold: 10000, default_format: "json", ttl: 3600 },
    sampling: { default_sample_size: 1000 },
    cache: { default_ttl: 300 },
    naming: { domain_prefix: false, convention: "none" },
  }),
  fetchSourceReach: vi.fn().mockResolvedValue(null),
}));

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({
    role: "admin",
    selectedRoles: ["admin"],
    capabilities: ["admin"],
    domainAccess: ["*"],
  }),
}));

const ok: MutationResult = { success: true, message: "" };
const source = (over: Partial<Source>): Source =>
  ({
    id: "graph",
    type: "neo4j",
    host: "neo4j.example.test",
    port: 7473,
    database: "neo4j",
    username: "",
    path: "",
    cacheEnabled: true,
    cacheTtl: 120,
    changeSignal: "ttl",
    mappingJson: null,
    passwordRef: "",
    description: "",
    allowedDomains: [],
    ...over,
    setupOutcomes: { tables: null, relationships: null, query: null, decidedAt: null },
  }) as unknown as Source;

let SOURCES: Source[] = [];
const createSource = vi.fn();
const updateSource = vi.fn();
const refetch = vi.fn();

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useSources: () => ({ sources: SOURCES, loading: false, refetch }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
  useTables: () => ({
    tables: [],
    loading: false,
    refetch: vi.fn(),
  }),
  useCreateSource: () => ({ createSource }),
  useUpdateSource: () => ({ updateSource }),
  useUpdateSourceCache: () => ({ updateSourceCache: vi.fn().mockResolvedValue(ok) }),
  useUpdateSourceLoadProtection: () => ({
    updateSourceLoadProtection: vi.fn().mockResolvedValue(ok),
  }),
  useUpdateSourceAllowedDomains: () => ({
    updateSourceAllowedDomains: vi.fn().mockResolvedValue(ok),
  }),
  // REQ-2234: what the new source's Register tables step lists.
  useAvailableSchemas: () => ({ schemas: ["public"], loading: false }),
  useAvailableTables: () => ({ tables: [], loading: false }),
}));

import { SourcesPage } from "../SourcesPage";
import { forgetSourceKinds } from "../sources/sourceKind";

beforeEach(() => {
  SOURCES = [];
  createSource.mockReset().mockResolvedValue(ok);
  updateSource.mockReset().mockResolvedValue(ok);
  refetch.mockReset().mockResolvedValue({ data: { sources: SOURCES } });
  forgetSourceKinds();
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const asked = String(url);
    if (asked.includes("/admin/source-kinds/")) {
      return new Response(
        JSON.stringify({ cache_ttl_required: false, sentinel_path: true, tables_land: false }),
      );
    }
    return new Response(JSON.stringify({}));
  });
});

const hintsOf = (call: unknown[]) =>
  JSON.parse((call[0] as { federationHintsJson?: string }).federationHintsJson ?? "{}");

async function openEdit(hints: Record<string, string>): Promise<HTMLElement> {
  SOURCES = [source({ federationHintsJson: JSON.stringify(hints) })];
  render(<SourcesPage />);
  await userEvent.click(await screen.findByTestId("sources-row-graph"));
  await userEvent.click(await screen.findByTestId("source-detail-edit"));
  return screen.findByTestId("neo4j-https-checkbox");
}

async function savedEdit(): Promise<Record<string, string>> {
  await userEvent.click(screen.getByRole("button", { name: /save/i }));
  await waitFor(() => expect(updateSource).toHaveBeenCalledTimes(1));
  return hintsOf(updateSource.mock.calls[0]);
}

describe("a neo4j source's HTTPS", () => {
  it.each([
    [true, { use_https: "true" }],
    [false, {}],
  ])("ticked %s is what a new source is saved with", async (ticked, hints) => {
    render(<SourcesPage />);
    await userEvent.click(await screen.findByTestId("sources-add-toggle"));
    await userEvent.click((await screen.findAllByTestId("source-type-option-neo4j"))[0]);
    await userEvent.type(await screen.findByTestId("sources-id-input"), "graph");
    await userEvent.type(screen.getByTestId("neo4j-host-input"), "neo4j.example.test");
    if (ticked) await userEvent.click(screen.getByTestId("neo4j-https-checkbox"));
    await userEvent.click(screen.getByTestId("sources-submit"));
    await waitFor(() => expect(createSource).toHaveBeenCalledTimes(1));
    expect(hintsOf(createSource.mock.calls[0])).toEqual(hints);
  });

  it("opens ticked on a source that uses it, and is saved again with its other hints", async () => {
    expect(await openEdit({ use_https: "true", join: "broadcast" })).toBeChecked();
    expect(await savedEdit()).toEqual({ use_https: "true", join: "broadcast" });
  });

  it("unticked, is taken off the source and nothing else is", async () => {
    await userEvent.click(await openEdit({ use_https: "true", join: "broadcast" }));
    expect(await savedEdit()).toEqual({ join: "broadcast" });
  });

  it("opens unticked on a source that does not use it", async () => {
    expect(await openEdit({})).not.toBeChecked();
  });
});
