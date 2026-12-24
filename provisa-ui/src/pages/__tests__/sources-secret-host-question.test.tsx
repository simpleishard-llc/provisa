// Copyright (c) 2026 Kenneth Stott
// Canary: 64340892-2744-42aa-b455-b2c9463379d2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2457 rule 4: the question is raised by the Sources page's own Save, pressed by Polly, and is
// answered by the person alone.

import { afterEach, describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../test-utils/render";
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
const SOURCES = [
  {
    id: "api",
    type: "openapi",
    host: "",
    port: 0,
    database: "",
    username: "",
    path: "https://pets.test/openapi.json",
    cacheEnabled: true,
    cacheTtl: 300,
    changeSignal: "ttl",
    mappingJson: null,
    setupOutcomes: { tables: null, relationships: null, query: null, decidedAt: null },
  } as unknown as Source,
];

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useSources: () => ({ sources: SOURCES, loading: false, refetch: vi.fn().mockResolvedValue({}) }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
  useUpdateSource: () => ({ updateSource: vi.fn().mockResolvedValue(ok) }),
  useRenameSource: () => ({ renameSource: vi.fn().mockResolvedValue(ok) }),
}));

import { SecretHostConfirm } from "../../components/SecretHostConfirm";
import { installAuthFetch } from "../../lib/authFetch";
import { HOSTS_CONFIRMED_HEADER } from "../../lib/secretHostConfirm";
import { runUiActions } from "../../mcp/uiActions";
import { SourcesPage } from "../SourcesPage";

const YES = "secret-host-confirm-yes";
const at = (testId: string) => ({ testId });
const said = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

afterEach(() => vi.restoreAllMocks());

/** The page with its source open for edit; `saves` gets the confirmation each save carries. The
 *  server asks until it is given one. */
async function editing(saves: (string | null)[]) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    const asked = String(url);
    if (asked.includes("/admin/openapi/list")) {
      return said([
        {
          source_id: "api",
          spec_path: "https://pets.test/openapi.json",
          base_url: "https://pets.test",
          cache_ttl: 300,
          auth_config: null,
          setup: {},
        },
      ]);
    }
    if (asked.includes("/admin/openapi/register")) {
      const agreed = new Headers(init?.headers).get(HOSTS_CONFIRMED_HEADER);
      saves.push(agreed);
      if (agreed !== null) return said({ success: true });
      return said(
        {
          code: "secrets.other_host",
          params: {
            uses: [{ name: "PETS", saved_for: ["pets.test"], used_for: ["other.example"] }],
          },
        },
        409,
      );
    }
    if (asked.includes("/admin/source-kinds/")) return said({ cache_ttl_required: false });
    return said({});
  });
  installAuthFetch();
  render(
    <>
      <SourcesPage />
      <SecretHostConfirm />
    </>,
  );
  await userEvent.click(await screen.findByText("api"));
  await userEvent.click(await screen.findByTestId("source-detail-edit"));
  await waitFor(() => expect(screen.getByTestId("sources-edit-submit")).toBeEnabled());
}

describe("Polly saves a source whose secret would go to another host", () => {
  it.each([
    { do: "press" as const, target: at(YES) },
    { do: "choose" as const, target: at(YES), option: "Send it there" },
    { do: "choose" as const, target: at("secret-host-confirm"), option: "Send it there" },
  ])("the question the save raises is not hers to answer: %j", async (answer) => {
    const saves: (string | null)[] = [];
    await editing(saves);
    const ctx = { confirm: vi.fn(async () => true), paceMs: 0, waitMs: 500 };
    await runUiActions([{ do: "press", target: at("sources-edit-submit") }, answer], ctx);
    await screen.findByTestId(YES);
    const again = await runUiActions([answer], ctx);
    expect(again.success).toBe(false);
    expect(screen.getByTestId(YES)).toBeInTheDocument();
    expect(saves).toEqual([null]);

    fireEvent.click(screen.getByTestId(YES)); // the person
    await waitFor(() => expect(saves).toHaveLength(2));
    expect(decodeURIComponent(saves[1]!)).toBe('[["PETS","other.example"]]');
  });
});
