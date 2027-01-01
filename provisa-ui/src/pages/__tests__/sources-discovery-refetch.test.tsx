// Copyright (c) 2026 Kenneth Stott
// Canary: 0616eb2c-df54-4bdd-ae4d-3d90e9676399
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-150: the Sources page re-reads its list and settings after a change (a source saved). That
// refetch must not unmount the setup the panel has open, where a table's schema is discovered
// (REQ-2234). Before, the page swapped itself for the full-page loader on every refetch, so the
// panel remounted empty: a topic just typed, or columns just discovered, were gone. Seen in the
// Kafka sampling e2e, whose discovery opened while the new source's save was still finishing.

import { describe, it, expect, vi } from "vitest";
import { useEffect, useState } from "react";
import { fireEvent, render, screen, waitFor, within } from "../../test-utils/render";
import { sourceFormAnswer } from "../../test-utils/sourceForm";
import userEvent from "@testing-library/user-event";
import type { Source } from "../../types/admin";

const SETTINGS = {
  redirect: { enabled: false, threshold: 10000, default_format: "json", ttl: 3600 },
  sampling: { default_sample_size: 1000 },
  cache: { default_ttl: 300 },
  naming: { domain_prefix: false, convention: "none" },
};

// The second settings read (the refetch) is held open, so the test sees the page mid-refetch.
let releaseRefetch: () => void = () => {};
const fetchSettings = vi
  .fn()
  .mockResolvedValueOnce(SETTINGS)
  .mockImplementation(
    () =>
      new Promise((resolve) => {
        releaseRefetch = () => resolve(SETTINGS);
      }),
  );

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchSettings: () => fetchSettings(),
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

const ORDERS = {
  id: "orders-kafka",
  type: "postgresql",
  host: "broker",
  port: 5432,
  database: "orders",
  username: "",
  path: "",
  cacheEnabled: true,
  cacheTtl: null,
  changeSignal: "ttl",
  allowedDomains: [],
  setupOutcomes: { tables: null, relationships: null, query: null, decidedAt: null },
} as unknown as Source;
let SOURCES: Source[] = [];
const ok = { success: true, message: "" };
const createSource = vi.fn().mockResolvedValue(ok);
// The list as the server has it once the source exists.
const refetch = vi.fn(async () => {
  SOURCES = [ORDERS];
  return { data: { sources: SOURCES } };
});

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useSources: () => ({ sources: SOURCES, loading: false, refetch }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
  useCreateSource: () => ({ createSource }),
  useUpdateSourceCache: () => ({ updateSourceCache: vi.fn().mockResolvedValue(ok) }),
  useUpdateSourceReplicate: () => ({ updateSourceReplicate: vi.fn().mockResolvedValue(ok) }),
  useUpdateSourceLoadProtection: () => ({
    updateSourceLoadProtection: vi.fn().mockResolvedValue(ok),
  }),
  useUpdateSourceNaming: () => ({ updateSourceNaming: vi.fn().mockResolvedValue(ok) }),
  useUpdateSourceAllowedDomains: () => ({
    updateSourceAllowedDomains: vi.fn().mockResolvedValue(ok),
  }),
}));

// The setup as the page sees it, with state of its own (a typed topic). Mounts are counted to
// catch a remount.
const mounts = { count: 0 };
vi.mock("../sources/SourceSetupStepper", () => ({
  SourceSetupStepper: ({ open }: { open: boolean }) => {
    const [topic, setTopic] = useState("");
    useEffect(() => {
      mounts.count += 1;
    }, []);
    return open ? (
      <input aria-label="Topic" value={topic} onChange={(e) => setTopic(e.target.value)} />
    ) : null;
  },
}));

import { SourcesPage } from "../SourcesPage";

describe("Sources page refetch with a source's setup open", () => {
  it("keeps the open setup mounted, with what was typed in it, across the refetch", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const asked = String(url);
      if (asked.includes("/admin/logs/held")) return sourceFormAnswer(asked);
      return new Response(
        JSON.stringify({
          cache_ttl_required: false,
          sentinel_path: true,
          tables_land: false,
          configured: true,
        }),
      );
    });
    render(<SourcesPage />);
    await userEvent.click(await screen.findByTestId("sources-add-toggle"));
    await userEvent.click((await screen.findAllByTestId("source-type-option-postgresql"))[0]);
    fireEvent.change(screen.getByTestId("sources-id-input"), { target: { value: "orders-kafka" } });
    const form = within(screen.getByTestId("sources-split-panel"));
    fireEvent.change(form.getByLabelText(/^Host/), { target: { value: "broker" } });
    fireEvent.change(form.getByLabelText(/^Database/), { target: { value: "orders" } });
    await userEvent.click(screen.getByTestId("sources-submit")); // the page refetches its list

    // Mid-refetch: the setup is open, not replaced by the page loader.
    await userEvent.type(await screen.findByLabelText("Topic"), "orders");
    expect(fetchSettings).toHaveBeenCalledTimes(2);
    expect(mounts.count).toBe(1);

    releaseRefetch();
    await waitFor(() => expect(screen.getByLabelText("Topic")).toHaveValue("orders"));
    expect(mounts.count).toBe(1);
  });
});
