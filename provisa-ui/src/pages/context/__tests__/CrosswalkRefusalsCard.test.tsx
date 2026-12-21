// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 17b5fba5-68b9-472a-a001-86a1cedbbec0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-20, THE MDM ADAPTER IS BACK IN SCOPE): Context Health names each
// cross-reference row an adapter refused, with its table, source system, key text and why; the
// rows in domains the viewer does not reach are counted.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "../../../test-utils/render";

vi.mock("../../../context/DomainFilterContext", async () => ({
  useDomainFilter: (await import("../../../test-utils/navDomains")).useNavDomainFilter,
}));
import { navDomains } from "../../../test-utils/navDomains";

const api = vi.hoisted(() => ({ fetchCrosswalkRefusals: vi.fn() }));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));

import { CrosswalkRefusalsCard } from "../CrosswalkRefusalsCard";

const row = (reason: string, system: string | null, key: string | null, golden: string | null) => ({
  entity: "party",
  domain_id: "mdm",
  table_name: "c_party_xref",
  reason,
  system,
  source_table: null,
  key_text: key,
  golden_id: golden,
});

beforeEach(() => {
  navDomains.reset();
  api.fetchCrosswalkRefusals.mockResolvedValue({
    refusals: [
      row("unmapped_system", "LEGACY", "99", "G4"),
      row("undecodable_key", "CRM", "abc", "G5"),
      row("no_source_row", "CRM", "1000", "G8"),
      row("no_golden_id", "CRM", "42", null),
    ],
    hidden_count: 1,
  });
});

describe("CrosswalkRefusalsCard", () => {
  it("names each refused row, its system, key and why, and counts the rest", async () => {
    render(<CrosswalkRefusalsCard />);
    expect(await screen.findByTestId("health-crosswalk-total")).toHaveTextContent("5");
    const texts = [0, 1, 2, 3].map(
      (i) => screen.getByTestId(`health-crosswalk-row-${i}`).textContent,
    );
    expect(texts).toEqual([
      "party in mdm: c_party_xref, system LEGACY, key 99" +
        "No mapping names its source system (golden id G4)",
      "party in mdm: c_party_xref, system CRM, key abc" +
        "Its key text does not decode into the table's key (golden id G5)",
      "party in mdm: c_party_xref, system CRM, key 1000" +
        "No row of the mapped table has this key (golden id G8)",
      "party in mdm: c_party_xref, system CRM, key 42" + "No golden id",
    ]);
    expect(screen.getByTestId("health-crosswalk-hidden")).toHaveTextContent(
      "1 more you cannot read",
    );
    expect(api.fetchCrosswalkRefusals).toHaveBeenLastCalledWith(null);
  });

  it("shows the server's refusal in words", async () => {
    api.fetchCrosswalkRefusals.mockRejectedValue(new Error("reading refusals failed"));
    render(<CrosswalkRefusalsCard />);
    expect(await screen.findByTestId("health-crosswalk-error")).toHaveTextContent(
      "reading refusals failed",
    );
  });
});
