// Copyright (c) 2026 Kenneth Stott
// Canary: 5b8e2c14-7a3d-4f90-a1c6-2e9d0b7f3a65
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2365: a read grants cell names the roles granted, each as a chip; a chip whose role has
// descendants carries +N, which lists the roles inheriting the grant in place; the cell is at most
// three chip rows tall and scrolls inside itself.

import { describe, it, expect, vi } from "vitest";
// REQ-2277 rule 6: each role name links to its role for a viewer who opens Roles (EntityLink).
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["access_config"] }),
}));
import { fireEvent, render, screen } from "../../test-utils/render";
import { GRANT_CELL_MAX_HEIGHT, GrantRolesCell } from "../GrantRolesCell";
import { inheritingRoles } from "../grantRoles";

const ROLES = [
  { id: "analyst", parents: [] },
  { id: "finance_analyst", parents: ["analyst"] },
  { id: "emea_analyst", parents: ["analyst"] },
  { id: "steward", parents: [] },
  { id: "region__eu", parents: [] },
  { id: "eu_finance", parents: ["finance_analyst", "region__eu"] },
];

describe("inheritingRoles", () => {
  it("is every role below the granted one, transitively", () => {
    expect(inheritingRoles("analyst", ROLES)).toEqual([
      "finance_analyst",
      "emea_analyst",
      "eu_finance",
    ]);
    expect(inheritingRoles("steward", ROLES)).toEqual([]);
  });

  it("is, for a composite entry, the roles below every role it names", () => {
    expect(inheritingRoles("analyst+region__eu", ROLES)).toEqual(["eu_finance"]);
  });

  it("places a role whose definition is withheld under none", () => {
    expect(inheritingRoles("analyst", [{ id: "analyst" }, { id: "hidden" }])).toEqual([]);
  });
});

describe("GrantRolesCell", () => {
  const TREE = ROLES.slice(0, 4);

  it("shows the granted role as a chip with +2, which lists the two inheriting roles", () => {
    render(<GrantRolesCell entries={["analyst"]} roles={TREE} allLabel="All" />);
    expect(screen.getByTestId("grant-roles-chip-analyst")).toHaveTextContent("analyst");
    const more = screen.getByTestId("grant-roles-more-analyst");
    expect(more).toHaveTextContent("+2");
    expect(more).toHaveAttribute("aria-expanded", "false");
    // Collapsed by default: the inheriting roles are not named until asked.
    expect(screen.queryByText("finance_analyst")).toBeNull();

    fireEvent.click(more);
    expect(more).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByTestId("grant-roles-inherited-analyst-finance_analyst")).toHaveTextContent(
      "finance_analyst",
    );
    expect(screen.getByTestId("grant-roles-inherited-analyst-emea_analyst")).toHaveTextContent(
      "emea_analyst",
    );

    fireEvent.click(more);
    expect(screen.queryByText("finance_analyst")).toBeNull();
  });

  it("gives a role with no descendants no +N", () => {
    render(<GrantRolesCell entries={["steward"]} roles={TREE} allLabel="All" />);
    expect(screen.getByTestId("grant-roles-chip-steward")).toBeInTheDocument();
    expect(screen.queryByTestId("grant-roles-more-steward")).toBeNull();
  });

  it("keeps a cell of many roles three chip rows tall, scrolling inside itself", () => {
    const many = Array.from({ length: 40 }, (_, i) => `role_${i}`);
    render(
      <GrantRolesCell
        entries={many}
        roles={many.map((id) => ({ id, parents: [] }))}
        allLabel="All"
      />,
    );
    const cell = screen.getByTestId("grant-roles");
    expect(GRANT_CELL_MAX_HEIGHT).toBe("calc(3 * 1.125rem * var(--mantine-scale) + 8px)");
    expect(cell.style.maxHeight).toBe(GRANT_CELL_MAX_HEIGHT);
    expect(cell.style.overflowY).toBe("auto");
    expect(cell.querySelectorAll("[data-testid^='grant-roles-chip-']")).toHaveLength(40);
  });

  it("says the public grant in words", () => {
    render(<GrantRolesCell entries={[]} roles={TREE} allLabel="All" />);
    expect(screen.getByTestId("grant-roles-all")).toHaveTextContent("All");
  });

  it("names a composite entry's roles together", () => {
    render(<GrantRolesCell entries={["analyst+region__eu"]} roles={ROLES} allLabel="All" />);
    expect(screen.getByTestId("grant-roles-chip-analyst+region__eu")).toHaveTextContent(
      "analyst and region__eu",
    );
    expect(screen.getByTestId("grant-roles-more-analyst+region__eu")).toHaveTextContent("+1");
  });

  it("links every role it names to that role (REQ-2277 rule 6), the +N staying a button", () => {
    render(<GrantRolesCell entries={["analyst+region__eu"]} roles={ROLES} allLabel="All" />);
    const chip = screen.getByTestId("grant-roles-chip-analyst+region__eu");
    const links = [...chip.querySelectorAll("a")];
    expect(links.map((a) => a.textContent)).toEqual(["analyst", "region__eu"]);
    expect(links.map((a) => a.getAttribute("href"))).toEqual([
      expect.stringContaining("analyst"),
      expect.stringContaining("region__eu"),
    ]);
    expect(links.every((a) => a.getAttribute("href")?.startsWith("/security/roles"))).toBe(true);

    const more = screen.getByTestId("grant-roles-more-analyst+region__eu");
    expect(more.tagName).toBe("BUTTON");
    expect(more.querySelector("a")).toBeNull();
    fireEvent.click(more);
    const inherited = screen.getByTestId("grant-roles-inherited-analyst+region__eu-eu_finance");
    const link = inherited.querySelector("a");
    expect(link).toHaveTextContent("eu_finance");
    expect(link?.getAttribute("href")).toMatch(/^\/security\/roles.*eu_finance/);
  });
});
