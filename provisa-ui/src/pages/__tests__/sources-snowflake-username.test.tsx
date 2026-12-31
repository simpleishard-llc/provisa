// Copyright (c) 2026 Kenneth Stott
// Canary: 27253e06-e0d0-4e3b-9d79-4b8c52bfd7e8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// An edited Snowflake source opens with the username it holds, and is saved again with it: the form
// keeps the sign-in in its auth fields, which its seed fills.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "../../test-utils/render";
import { sourceFormAnswer } from "../../test-utils/sourceForm";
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
    id: "warehouse",
    type: "snowflake",
    host: "org-acct.snowflakecomputing.com",
    port: 443,
    database: "SALES",
    username: "reader",
    path: "",
    cacheEnabled: true,
    cacheTtl: 120,
    changeSignal: "ttl",
    mappingJson: null,
    passwordRef: "${secret:sf}",
    description: "",
    allowedDomains: [],
    ...over,
    setupOutcomes: { tables: null, relationships: null, query: null, decidedAt: null },
  }) as unknown as Source;

let SOURCES: Source[] = [];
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
    // A Snowflake source's form asks for the logs it holds.
    if (asked.includes("/admin/logs/held")) return sourceFormAnswer(asked);
    return new Response(JSON.stringify({}));
  });
});

async function openEdit(hints: Record<string, string>): Promise<void> {
  SOURCES = [source({ federationHintsJson: JSON.stringify(hints) })];
  render(<SourcesPage />);
  await userEvent.click(await screen.findByTestId("sources-row-warehouse"));
  await userEvent.click(await screen.findByTestId("source-detail-edit"));
  await userEvent.click(await screen.findByTestId("source-section-authentication"));
}

describe("a saved snowflake source's username", () => {
  it.each([
    ["with a warehouse and role", { warehouse: "COMPUTE_WH", role: "ANALYST" }],
    ["with no other setting", {}],
  ])("%s, is in its edit form and in what the form saves", async (_name, hints) => {
    await openEdit(hints);
    expect(await screen.findByLabelText(/^Username/)).toHaveValue("reader");
    await userEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(updateSource).toHaveBeenCalledTimes(1));
    expect(updateSource.mock.calls[0][0]).toMatchObject({
      username: "reader",
      password: "${secret:sf}",
    });
  });
});
