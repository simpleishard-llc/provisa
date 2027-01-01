// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 17b5fba5-68b9-472a-a001-86a1cedbbec0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE): Context Health names each row of a table
// marked as an MDM mapping that is not applied, with its table, the record it names and why; the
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

const RECORD = 'crm.accounts ["id"] [1007]';
const row = (reason: string, master: string | null) => ({
  entity: "party" as string | null,
  domain_id: "mdm",
  table_name: "party_crosswalk",
  reason,
  record: RECORD,
  master_id: master,
});
/** Every reason the server gives, and what the card says of it. */
const REASONS: [string, string][] = [
  ["unknown_table", "No such table feeds the entity"],
  ["unknown_columns", "No such columns in the table"],
  ["bad_keys", "Its keys cannot be read"],
  ["unknown_key", "No row has these keys"],
  ["several_rows", "Several rows have these keys"],
  ["mdms_disagree", "MDMs disagree about this record"],
];

beforeEach(() => {
  navDomains.reset();
  api.fetchCrosswalkRefusals.mockResolvedValue({
    refusals: [row("no_master_id", null), ...REASONS.map(([reason], i) => row(reason, `M-${i}`))],
    hidden_count: 1,
  });
});

describe("CrosswalkRefusalsCard", () => {
  it("names each row not applied, the record it names and why, and counts the rest", async () => {
    render(<CrosswalkRefusalsCard />);
    expect(await screen.findByTestId("health-crosswalk-total")).toHaveTextContent("8");
    const named = `party in mdm: party_crosswalk, ${RECORD}`;
    const texts = screen
      .getAllByTestId(/^health-crosswalk-row-/)
      .map((element) => element.textContent);
    expect(texts).toEqual([
      `${named}No master id`,
      ...REASONS.map(([, words], i) => `${named}${words} (master id M-${i})`),
    ]);
    expect(screen.getByTestId("health-crosswalk-hidden")).toHaveTextContent(
      "1 more you cannot read",
    );
    expect(api.fetchCrosswalkRefusals).toHaveBeenLastCalledWith(null);
  });

  it("names a row naming no entity in service by what it wrote, or as naming none", async () => {
    api.fetchCrosswalkRefusals.mockResolvedValue({
      refusals: [
        { ...row("unknown_entity", "M-1"), entity: "parti" },
        { ...row("unknown_entity", "M-2"), entity: null },
        { ...row("unknown_entity", "M-3"), entity: "" },
      ],
      hidden_count: 0,
    });
    render(<CrosswalkRefusalsCard />);
    expect(await screen.findByTestId("health-crosswalk-total")).toHaveTextContent("3");
    const texts = screen
      .getAllByTestId(/^health-crosswalk-row-/)
      .map((element) => element.textContent);
    const why = (master: string) => `Names no entity in service (master id ${master})`;
    expect(texts).toEqual([
      `parti in mdm: party_crosswalk, ${RECORD}${why("M-1")}`,
      `No entity in mdm: party_crosswalk, ${RECORD}${why("M-2")}`,
      `No entity in mdm: party_crosswalk, ${RECORD}${why("M-3")}`,
    ]);
  });

  it("shows the server's refusal in words", async () => {
    api.fetchCrosswalkRefusals.mockRejectedValue(new Error("reading refusals failed"));
    render(<CrosswalkRefusalsCard />);
    expect(await screen.findByTestId("health-crosswalk-error")).toHaveTextContent(
      "reading refusals failed",
    );
  });
});
