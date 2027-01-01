// Copyright (c) 2026 SimpleIsHard LLC
// Canary: d54b5a1d-3261-4d4d-9f5c-eca3882c8ce2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2375: Context Health lists each hub row held for a steward in place of being merged, with why;
// the steward releases it or keeps it apart, and may change that.

import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen } from "../../../test-utils/render";

vi.mock("../../../context/DomainFilterContext", async () => ({
  useDomainFilter: (await import("../../../test-utils/navDomains")).useNavDomainFilter,
}));
import { navDomains } from "../../../test-utils/navDomains";
import type { HeldHubRow } from "../../../api/entities";

const api = vi.hoisted(() => ({ fetchHeldHubRows: vi.fn(), decideHeldHubRow: vi.fn() }));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));

import { HeldHubRowsCard } from "../HeldHubRowsCard";

const email = (raw_value: string) => ({
  domain_id: "crm",
  key_space: "email_address",
  source_table: "customers",
  source_column: "email",
  raw_value,
});
const GROWN: HeldHubRow = {
  entity: "party",
  hub_key: "k1",
  size: 1200,
  size_limit: 1000,
  domains: [
    { domain_id: "billing", name: null },
    { domain_id: "crm", name: "Bob Smith" },
  ],
  identifiers: [],
  decision: null,
  decided_by: null,
};
const GATHERED: HeldHubRow = {
  ...GROWN,
  hub_key: "k2",
  size: 3,
  domains: [{ domain_id: "crm", name: "Ada Lee" }],
  identifiers: ["a@x", "b@x", "c@x", "d@x", "e@x", "f@x", "g@x"].map(email),
  decision: "apart",
  decided_by: "ann",
};

beforeEach(() => {
  navDomains.reset();
  api.decideHeldHubRow.mockReset();
  api.fetchHeldHubRows.mockReset();
  api.fetchHeldHubRows.mockResolvedValue({ held: [GROWN, GATHERED], hidden_count: 1 });
});

describe("HeldHubRowsCard", () => {
  it("lists each held merge with its size and identifiers, and counts those waiting", async () => {
    render(<HeldHubRowsCard />);
    expect(await screen.findByTestId("health-held-total")).toHaveTextContent("2");
    const grown = screen.getByTestId("health-held-row-0");
    expect(grown).toHaveTextContent("party in billing, crm");
    expect(grown).toHaveTextContent("Bob Smith");
    expect(grown).toHaveTextContent("1200 rows if merged, limit 1000");
    expect(screen.queryByTestId("health-held-identifiers-0")).not.toBeInTheDocument();
    expect(screen.getByTestId("health-held-decision-0")).toHaveTextContent(
      "Waiting for a decision",
    );
    expect(screen.getByTestId("health-held-identifiers-1")).toHaveTextContent(
      "Different email_address in crm: a@x, b@x, c@x, d@x, e@x and 2 more",
    );
    expect(screen.getByTestId("health-held-decision-1")).toHaveTextContent("Kept apart");
    expect(screen.getByTestId("health-held-hidden")).toHaveTextContent("1 more you cannot read");
    expect(api.fetchHeldHubRows).toHaveBeenLastCalledWith(null);
  });

  it("releases a held merge or keeps it apart, and shows what was decided", async () => {
    api.decideHeldHubRow.mockResolvedValue({});
    render(<HeldHubRowsCard />);
    const release = await screen.findByTestId("health-held-release-0");
    // What is already decided is not offered again; the other choice is.
    expect(screen.getByTestId("health-held-apart-1")).toBeDisabled();
    expect(screen.getByTestId("health-held-release-1")).toBeEnabled();
    api.fetchHeldHubRows.mockResolvedValue({
      held: [{ ...GROWN, decision: "release", decided_by: "ann" }],
      hidden_count: 0,
    });
    await userEvent.click(release);
    expect(api.decideHeldHubRow).toHaveBeenLastCalledWith("party", "k1", "release");
    expect(await screen.findByText("Released")).toBeInTheDocument();
    expect(screen.getByTestId("health-held-release-0")).toBeDisabled();
    expect(screen.getByTestId("health-held-total")).toHaveTextContent("0");
    await userEvent.click(screen.getByTestId("health-held-apart-0"));
    expect(api.decideHeldHubRow).toHaveBeenLastCalledWith("party", "k1", "apart");
  });

  it("shows the server's refusal of a decision and of the read", async () => {
    api.decideHeldHubRow.mockRejectedValue(new Error("no longer held"));
    const { unmount } = render(<HeldHubRowsCard />);
    await userEvent.click(await screen.findByTestId("health-held-release-0"));
    expect(await screen.findByTestId("health-held-decide-error-0")).toHaveTextContent(
      "no longer held",
    );
    unmount();
    api.fetchHeldHubRows.mockRejectedValue(new Error("reading held failed"));
    render(<HeldHubRowsCard />);
    expect(await screen.findByTestId("health-held-error")).toHaveTextContent("reading held failed");
  });
});
