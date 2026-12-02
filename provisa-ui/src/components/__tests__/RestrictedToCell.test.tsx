// Copyright (c) 2026 Kenneth Stott
// Canary: 5b8e2c14-7a3d-4f90-a1c6-2e9d0b7f3a65
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2365: a column restriction's cell shows the topmost roles it admits, each as a chip; a chip
// whose role has descendants carries +N, which opens in place, nested, to the roles inheriting
// directly from it, each with its own +N; the cell is
// at most three chip rows tall and scrolls inside itself. The list is an allow-list: one admitting
// only the org's default read roles' readers shows nothing, any other shows its roles, an empty one
// "No role".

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
import {
  admitsOnlyTheDefault,
  entrySuccessors,
  inheritingRoles,
  topmostEntries,
} from "../restrictedToRoles";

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

// REQ-2365 (amended: the topmost admitted roles): a role the list names whose parent the list also
// admits is not a chip of its own; it is reached through its parent's expansion.
describe("topmostEntries", () => {
  it("drops a named role whose parent is named", () => {
    expect(topmostEntries(["analyst", "finance_analyst"], ROLES)).toEqual(["analyst"]);
    expect(topmostEntries(["finance_analyst", "analyst"], ROLES)).toEqual(["analyst"]);
  });

  it("drops a named role whose parent is admitted by inheritance only", () => {
    expect(topmostEntries(["analyst", "eu_finance"], ROLES)).toEqual(["analyst"]);
  });

  it("keeps every root, in list order", () => {
    expect(topmostEntries(["steward", "analyst", "region__eu"], ROLES)).toEqual([
      "steward",
      "analyst",
      "region__eu",
    ]);
  });

  it("keeps a composite entry, which names no single role", () => {
    expect(topmostEntries(["analyst+region__eu"], ROLES)).toEqual(["analyst+region__eu"]);
  });

  it("drops a named role whose parent a composite entry admits", () => {
    const tree = [...ROLES, { id: "eu_finance_lead", parents: ["eu_finance"] }];
    expect(topmostEntries(["analyst+region__eu", "eu_finance_lead"], tree)).toEqual([
      "analyst+region__eu",
    ]);
  });

  it("keeps a named role the caller is not shown", () => {
    expect(topmostEntries(["hidden", "analyst"], ROLES)).toEqual(["hidden", "analyst"]);
  });
});

describe("entrySuccessors", () => {
  it("is, for a role, the roles inheriting directly from it", () => {
    expect(entrySuccessors("analyst", ROLES)).toEqual(["finance_analyst", "emea_analyst"]);
    expect(entrySuccessors("finance_analyst", ROLES)).toEqual(["eu_finance"]);
    expect(entrySuccessors("steward", ROLES)).toEqual([]);
  });

  it("is, for a composite, the topmost roles it admits", () => {
    const tree = [...ROLES, { id: "eu_finance_lead", parents: ["eu_finance"] }];
    expect(entrySuccessors("analyst+region__eu", tree)).toEqual(["eu_finance"]);
  });
});

// A new column's list is the default read roles plus the registering role; org_admin inherits from
// viewer, so it admits no reader viewer does not.
const ORG = [
  { id: "viewer", parents: [] },
  { id: "org_admin", parents: ["viewer"] },
  { id: "steward", parents: [] },
  { id: "analyst", parents: ["viewer"] },
  { id: "senior_analyst", parents: ["analyst"] },
];

describe("admitsOnlyTheDefault", () => {
  it("holds for the default itself, in any order", () => {
    expect(admitsOnlyTheDefault(["viewer"], ["viewer"], ORG)).toBe(true);
    expect(admitsOnlyTheDefault(["analyst", "viewer"], ["viewer", "analyst"], ORG)).toBe(true);
  });

  it("holds for the default plus a role inheriting from a default role", () => {
    expect(admitsOnlyTheDefault(["org_admin", "viewer"], ["viewer"], ORG)).toBe(true);
  });

  it("follows inheritance through parents, transitively", () => {
    expect(admitsOnlyTheDefault(["viewer", "senior_analyst"], ["viewer"], ORG)).toBe(true);
  });

  it("fails for a list naming a role outside the default and its descendants", () => {
    expect(admitsOnlyTheDefault(["viewer", "steward"], ["viewer"], ORG)).toBe(false);
  });

  it("fails for a list omitting a default role", () => {
    expect(admitsOnlyTheDefault(["org_admin"], ["viewer"], ORG)).toBe(false);
    expect(admitsOnlyTheDefault(["viewer"], ["viewer", "steward"], ORG)).toBe(false);
  });

  it("counts a default role admitted by inheritance from a named default role as represented", () => {
    expect(admitsOnlyTheDefault(["viewer"], ["viewer", "analyst"], ORG)).toBe(true);
  });

  it("fails for a composite naming a role outside the default", () => {
    expect(admitsOnlyTheDefault(["viewer", "analyst+steward"], ["viewer"], ORG)).toBe(false);
  });

  it("fails for an empty list, which admits no role", () => {
    expect(admitsOnlyTheDefault([], ["viewer"], ORG)).toBe(false);
  });

  it("places a role whose definition is withheld under none", () => {
    expect(admitsOnlyTheDefault(["viewer", "hidden"], ["viewer"], [{ id: "viewer" }])).toBe(false);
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

  it("shows nothing for a new column's list, the default plus a role inheriting from it", async () => {
    render(
      <>
        <div data-testid="host">
          <RestrictedToCell entries={["org_admin", "viewer"]} roles={ORG} />
        </div>
        <RestrictedToCell entries={["steward"]} roles={ORG} testId="other" />
      </>,
    );
    await screen.findByTestId("other-chip-steward");
    expect(screen.getByTestId("host")).toBeEmptyDOMElement();
  });

  it("shows Restricted to's roles for a list naming a role outside the default", async () => {
    render(<RestrictedToCell entries={["org_admin", "viewer", "steward"]} roles={ORG} />);
    expect(await screen.findByTestId("restricted-to-chip-steward")).toBeInTheDocument();
    expect(screen.getByTestId("restricted-to-chip-viewer")).toBeInTheDocument();
    // org_admin inherits from viewer, which the list admits: it is under viewer's +, not a chip.
    expect(screen.queryByTestId("restricted-to-chip-org_admin")).toBeNull();
    fireEvent.click(screen.getByTestId("restricted-to-more-viewer"));
    expect(screen.getByTestId("restricted-to-inherited-viewer-org_admin")).toBeInTheDocument();
  });

  it("shows Restricted to's roles for a list omitting a default role", async () => {
    render(<RestrictedToCell entries={["org_admin"]} roles={ORG} />);
    expect(await screen.findByTestId("restricted-to-chip-org_admin")).toBeInTheDocument();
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

  it("shows a list naming a parent and its child as one chip, the child under its +", async () => {
    render(<RestrictedToCell entries={["analyst", "finance_analyst"]} roles={ROLES} />);
    expect(await screen.findByTestId("restricted-to-chip-analyst")).toBeInTheDocument();
    const cell = screen.getByTestId("restricted-to");
    expect(cell.querySelectorAll("[data-testid^='restricted-to-chip-']")).toHaveLength(1);
    expect(screen.queryByTestId("restricted-to-chip-finance_analyst")).toBeNull();
    expect(screen.queryByText("finance_analyst")).toBeNull();
    fireEvent.click(screen.getByTestId("restricted-to-more-analyst"));
    expect(screen.getByTestId("restricted-to-inherited-analyst-finance_analyst")).toHaveTextContent(
      "finance_analyst",
    );
  });

  it("shows a role admitted by inheritance only under its admitted parent, nested", async () => {
    render(<RestrictedToCell entries={["analyst"]} roles={ROLES} />);
    const more = await screen.findByTestId("restricted-to-more-analyst");
    // Every role admitted through analyst, its grandchild eu_finance included.
    expect(more).toHaveTextContent("+3");
    fireEvent.click(more);
    // Its children show; the grandchild waits behind its own parent's +.
    expect(
      screen.getByTestId("restricted-to-inherited-analyst-finance_analyst"),
    ).toBeInTheDocument();
    expect(screen.getByTestId("restricted-to-inherited-analyst-emea_analyst")).toBeInTheDocument();
    expect(screen.queryByText("eu_finance")).toBeNull();
    expect(screen.queryByTestId("restricted-to-more-analyst/emea_analyst")).toBeNull();
    const nested = screen.getByTestId("restricted-to-more-analyst/finance_analyst");
    expect(nested).toHaveTextContent("+1");
    expect(nested).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(nested);
    const grandchild = screen.getByTestId(
      "restricted-to-inherited-analyst/finance_analyst-eu_finance",
    );
    expect(grandchild).toHaveTextContent("eu_finance");
    // Nested inside its parent's successors, which sit inside analyst's.
    const outer = screen.getByTestId("restricted-to-successors-analyst");
    const inner = screen.getByTestId("restricted-to-successors-analyst/finance_analyst");
    expect(outer).toContainElement(inner);
    expect(inner).toContainElement(grandchild);
    // Collapsing analyst hides the whole subtree.
    fireEvent.click(more);
    expect(screen.queryByText("eu_finance")).toBeNull();
    expect(screen.queryByText("finance_analyst")).toBeNull();
  });

  it("gives each of several roots a chip of its own", async () => {
    render(<RestrictedToCell entries={["steward", "analyst", "region__eu"]} roles={ROLES} />);
    await screen.findByTestId("restricted-to-chip-steward");
    const cell = screen.getByTestId("restricted-to");
    const chips = [...cell.querySelectorAll("[data-testid^='restricted-to-chip-']")];
    expect(chips.map((c) => c.getAttribute("data-testid"))).toEqual([
      "restricted-to-chip-steward",
      "restricted-to-chip-analyst",
      "restricted-to-chip-region__eu",
    ]);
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
