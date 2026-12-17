// Copyright (c) 2026 Kenneth Stott
// Canary: fb9acf7d-17ee-403a-ada6-c192d5e65f2d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1387 (amended 2026-12-15, CONTEXT HEALTH NEVER INCLUDES THE SYSTEM DOMAINS): the Context
// Health cards whose lists the page narrows itself (entities, Context Sync) count, list and link
// nothing of the system domains only (meta, ontology, ops), with no narrowing and whatever the
// caller reads. The server leaves them out of every other card's read
// (tests/unit/test_context_health_no_system_domains.py).

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "../../../test-utils/render";
import type { SyncEntry } from "../../../api/syncing";
import { blankEntry } from "../../../api/syncing";
import { inContextHealth } from "../../../lib/internalDomains";

vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["glossary_read", "org_settings", "table_registration"] }),
}));
vi.mock("../../../context/DomainFilterContext", async () => ({
  useDomainFilter: (await import("../../../test-utils/navDomains")).useNavDomainFilter,
}));
import { navDomains } from "../../../test-utils/navDomains";

const api = vi.hoisted(() => ({
  fetchEntities: vi.fn(),
  fetchSyncing: vi.fn(),
  fetchReview: vi.fn(),
}));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  fetchEntities: api.fetchEntities,
}));
vi.mock("../../../api/syncing", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/syncing")>()),
  fetchSyncing: api.fetchSyncing,
  fetchReview: api.fetchReview,
}));

import { EntitiesCard, SyncCard } from "../ContextHealthCards";

const entry = (id: string, domains: string[]): SyncEntry => ({
  ...blankEntry("data_catalog"),
  id,
  role: "steward",
  domains,
});

beforeEach(() => {
  navDomains.reset();
  api.fetchReview.mockReset();
  api.fetchReview.mockResolvedValue({ total: 0 });
  api.fetchEntities.mockResolvedValue({
    can_create: true,
    entities: [
      { name: "party", kind: "resolved", domains: ["crm"] },
      { name: "tag", kind: "resolved", domains: ["meta"] },
      { name: "trace", kind: "keyed", domains: ["ops", "ontology"] },
      { name: "inquiry", kind: "keyed", domains: ["sales", "meta"] },
      { name: "place", kind: "keyed", domains: [] },
    ],
  });
  api.fetchSyncing.mockResolvedValue({
    entries: [
      entry("collibra", ["sales"]),
      entry("metasync", ["meta"]),
      entry("opsync", ["ops", "ontology"]),
      entry("purview", []),
    ],
  });
});

describe("Context Health leaves out the system domains (REQ-1387, amended 2026-12-15)", () => {
  it("leaves out only what is of the system domains alone", () => {
    expect(inContextHealth([])).toBe(true);
    expect(inContextHealth(["sales"])).toBe(true);
    expect(inContextHealth(["sales", "meta"])).toBe(true);
    expect(inContextHealth(["entities"])).toBe(true);
    expect(inContextHealth(["meta"])).toBe(false);
    expect(inContextHealth(["ops", "ontology"])).toBe(false);
  });

  it("counts no entity of the system domains only", async () => {
    render(<EntitiesCard />);
    expect(await screen.findByTestId("health-entities-resolved")).toHaveTextContent("1");
    // inquiry is of sales too; place is of no domain.
    expect(screen.getByTestId("health-entities-keyed")).toHaveTextContent("2");
  });

  it("lists no Context Sync entry of the system domains only, and reads none", async () => {
    render(<SyncCard />);
    expect(await screen.findByTestId("health-sync-collibra")).toBeInTheDocument();
    expect(screen.getByTestId("health-sync-purview")).toBeInTheDocument();
    expect(screen.queryByTestId("health-sync-metasync")).not.toBeInTheDocument();
    expect(screen.queryByTestId("health-sync-opsync")).not.toBeInTheDocument();
    const read = api.fetchReview.mock.calls.map(([id]) => id);
    expect(read).toEqual(expect.arrayContaining(["collibra", "purview"]));
    expect(read).not.toContain("metasync");
    expect(read).not.toContain("opsync");
  });
});
