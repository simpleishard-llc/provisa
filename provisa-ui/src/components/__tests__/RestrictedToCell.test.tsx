// Copyright (c) 2026 Kenneth Stott
// Canary: 5b8e2c14-7a3d-4f90-a1c6-2e9d0b7f3a65
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2365: a column restriction's cell names the roles it lists, each as a chip; a chip whose role
// has descendants carries +N, which lists the roles it admits by inheritance in place; the cell is
// at most three chip rows tall and scrolls inside itself. The list is an allow-list: one equal to the
// org's default read roles shows nothing, one that differs shows its roles, an empty one "No role".

import { beforeEach, describe, it, expect, vi } from "vitest";
// REQ-2277 rule 6: each role name links to its role for a viewer who opens Roles (EntityLink).
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["access_config"] }),
}));
// The org's default read roles, as GET /admin/settings answers them.
const settings = vi.hoisted(() => ({ defaults: ["viewer"] as string[] }));
vi.mock("../../api/admin", () => ({
  fetchSettings: vi.fn(async () => ({ columns: { default_read_roles: settings.defaults } })),
}));
import { fireEvent, render, screen } from "../../test-utils/render";
import { forgetDefaultReadRoles } from "../../hooks/useDefaultReadRoles";
import { RESTRICTED_CELL_MAX_HEIGHT, RestrictedToCell } from "../RestrictedToCell";
import { inheritingRoles } from "../restrictedToRoles";

const ROLES = [
  { id: "analyst", parents: [] },
  { id: "finance_analyst", parents: ["analyst"] },
  { id: "emea_analyst", parents: ["analyst"] },
  { id: "steward", parents: [] },
  { id: "region__eu", parents: [] },
  { id: "eu_finance", parents: ["finance_analyst", "region__eu"] },
];

describe("inheritingRoles", () => {
  it("is every role below the named one, transitively", () => {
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

describe("RestrictedToCell", () => {
  const TREE = ROLES.slice(0, 4);

  beforeEach(() => {
    settings.defaults = ["viewer"];
    forgetDefaultReadRoles();
  });

  it("shows the named role as a chip with +2, which lists the two inheriting roles", async () => {
    render(<RestrictedToCell entries={["analyst"]} roles={TREE} />);
    expect(await screen.findByTestId("restricted-to-chip-analyst")).toHaveTextContent("analyst");
    const more = screen.getByTestId("restricted-to-more-analyst");
    expect(more).toHaveTextContent("+2");
    expect(more).toHaveAttribute("aria-expanded", "false");
    // Collapsed by default: the inheriting roles are not named until asked.
    expect(screen.queryByText("finance_analyst")).toBeNull();

    fireEvent.click(more);
    expect(more).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByTestId("restricted-to-inherited-analyst-finance_analyst")).toHaveTextContent(
      "finance_analyst",
    );
    expect(screen.getByTestId("restricted-to-inherited-analyst-emea_analyst")).toHaveTextContent(
      "emea_analyst",
    );

    fireEvent.click(more);
    expect(screen.queryByText("finance_analyst")).toBeNull();
  });

  it("gives a role with no descendants no +N", async () => {
    render(<RestrictedToCell entries={["steward"]} roles={TREE} />);
    expect(await screen.findByTestId("restricted-to-chip-steward")).toBeInTheDocument();
    expect(screen.queryByTestId("restricted-to-more-steward")).toBeNull();
  });

  it("keeps a cell of many roles three chip rows tall, scrolling inside itself", async () => {
    const many = Array.from({ length: 40 }, (_, i) => `role_${i}`);
    render(<RestrictedToCell entries={many} roles={many.map((id) => ({ id, parents: [] }))} />);
    const cell = await screen.findByTestId("restricted-to");
    expect(RESTRICTED_CELL_MAX_HEIGHT).toBe("calc(3 * 1.125rem * var(--mantine-scale) + 8px)");
    expect(cell.style.maxHeight).toBe(RESTRICTED_CELL_MAX_HEIGHT);
    expect(cell.style.overflowY).toBe("auto");
    expect(cell.querySelectorAll("[data-testid^='restricted-to-chip-']")).toHaveLength(40);
  });

  // A differing list rendered beside it shows the default has been read when the same list shows
  // nothing.
  it("shows nothing for a list equal to the org's default read roles", async () => {
    render(
      <>
        <div data-testid="host">
          <RestrictedToCell entries={["viewer"]} roles={TREE} />
        </div>
        <RestrictedToCell entries={["steward"]} roles={TREE} testId="other" />
      </>,
    );
    await screen.findByTestId("other-chip-steward");
    expect(screen.getByTestId("host")).toBeEmptyDOMElement();
  });

  it("compares with the default as a set, whatever the order", async () => {
    settings.defaults = ["viewer", "analyst"];
    render(
      <>
        <div data-testid="host">
          <RestrictedToCell entries={["analyst", "viewer"]} roles={TREE} />
        </div>
        <RestrictedToCell entries={["viewer"]} roles={TREE} testId="other" />
      </>,
    );
    await screen.findByTestId("other-chip-viewer");
    expect(screen.getByTestId("host")).toBeEmptyDOMElement();
  });

  it("shows Restricted to's roles for a list that differs from the default", async () => {
    render(<RestrictedToCell entries={["steward", "viewer"]} roles={TREE} />);
    expect(await screen.findByTestId("restricted-to-chip-steward")).toBeInTheDocument();
    expect(screen.getByTestId("restricted-to-chip-viewer")).toBeInTheDocument();
  });

  it("follows a changed setting: viewer alone is then a restriction", async () => {
    settings.defaults = ["analyst"];
    render(<RestrictedToCell entries={["viewer"]} roles={TREE} />);
    expect(await screen.findByTestId("restricted-to-chip-viewer")).toBeInTheDocument();
  });

  it("says No role for an empty list, which admits no role", () => {
    render(<RestrictedToCell entries={[]} roles={TREE} />);
    expect(screen.getByTestId("restricted-to-no-role")).toHaveTextContent("No role");
    expect(screen.queryByTestId("restricted-to")).toBeNull();
  });

  it("says the inheriting roles with no grant wording", async () => {
    render(<RestrictedToCell entries={["analyst"]} roles={TREE} />);
    const more = await screen.findByTestId("restricted-to-more-analyst");
    expect(more).toHaveAttribute("aria-label", "Show the 2 roles inheriting from analyst");
    fireEvent.click(more);
    expect(more).toHaveAttribute("aria-label", "Hide the 2 roles inheriting from analyst");
  });

  it("names a composite entry's roles together", async () => {
    render(<RestrictedToCell entries={["analyst+region__eu"]} roles={ROLES} />);
    expect(await screen.findByTestId("restricted-to-chip-analyst+region__eu")).toHaveTextContent(
      "analyst and region__eu",
    );
    expect(screen.getByTestId("restricted-to-more-analyst+region__eu")).toHaveTextContent("+1");
  });

  it("links every role it names to that role (REQ-2277 rule 6), the +N a button", async () => {
    render(<RestrictedToCell entries={["analyst+region__eu"]} roles={ROLES} />);
    const chip = await screen.findByTestId("restricted-to-chip-analyst+region__eu");
    const links = [...chip.querySelectorAll("a")];
    expect(links.map((a) => a.textContent)).toEqual(["analyst", "region__eu"]);
    expect(links.map((a) => a.getAttribute("href"))).toEqual([
      expect.stringContaining("analyst"),
      expect.stringContaining("region__eu"),
    ]);
    expect(links.every((a) => a.getAttribute("href")?.startsWith("/security/roles"))).toBe(true);

    const more = screen.getByTestId("restricted-to-more-analyst+region__eu");
    expect(more.tagName).toBe("BUTTON");
    expect(more.querySelector("a")).toBeNull();
    fireEvent.click(more);
    const inherited = screen.getByTestId("restricted-to-inherited-analyst+region__eu-eu_finance");
    const link = inherited.querySelector("a");
    expect(link).toHaveTextContent("eu_finance");
    expect(link?.getAttribute("href")).toMatch(/^\/security\/roles.*eu_finance/);
  });
});
