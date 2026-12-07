// Copyright (c) 2026 Kenneth Stott
// Canary: 4a7b2d9e-1c6f-4e83-b5d1-9f0e3c8a7b2d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2365 (editor): beneath the MultiSelect of explicitly chosen roles, a read-only line
// "Also admits N roles through inheritance" that expands to list them; absent when there are none.

import { describe, it, expect, vi } from "vitest";
// REQ-2277 rule 6: each role name links to its role for a viewer who opens Roles (EntityLink).
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["access_config"] }),
}));
import { fireEvent, render, screen } from "../../test-utils/render";
import "../../i18n";
import { RestrictedToInherited } from "../RestrictedToInherited";

const ROLES = [
  { id: "analyst", parents: [] },
  { id: "finance_analyst", parents: ["analyst"] },
  { id: "emea_analyst", parents: ["analyst"] },
  { id: "steward", parents: [] },
  { id: "region__eu", parents: [] },
  { id: "eu_finance", parents: ["finance_analyst", "region__eu"] },
];

describe("RestrictedToInherited", () => {
  it("shows nothing when there are no inherited roles", () => {
    render(<RestrictedToInherited value={["steward"]} roles={ROLES} testId="ri" />);
    expect(screen.queryByTestId("ri")).toBeNull();
    expect(screen.queryByTestId("ri-summary")).toBeNull();
  });

  it("shows the count of roles admitted by inheritance", () => {
    render(<RestrictedToInherited value={["analyst"]} roles={ROLES} testId="ri" />);
    expect(screen.getByTestId("ri-summary")).toHaveTextContent("Also admits 3 roles through inheritance");
  });

  it("singular form for one inherited role", () => {
    render(
      <RestrictedToInherited
        value={["finance_analyst"]}
        roles={ROLES}
        testId="ri"
      />,
    );
    expect(screen.getByTestId("ri-summary")).toHaveTextContent("Also admits 1 role through inheritance");
  });

  it("is collapsed by default; expands on click", () => {
    render(<RestrictedToInherited value={["analyst"]} roles={ROLES} testId="ri" />);
    expect(screen.queryByTestId("ri-list")).toBeNull();
    fireEvent.click(screen.getByTestId("ri-toggle"));
    const list = screen.getByTestId("ri-list");
    expect(list).toHaveTextContent("finance_analyst");
    expect(list).toHaveTextContent("emea_analyst");
    expect(list).toHaveTextContent("eu_finance");
  });

  it("collapses again on a second click", () => {
    render(<RestrictedToInherited value={["analyst"]} roles={ROLES} testId="ri" />);
    fireEvent.click(screen.getByTestId("ri-toggle"));
    expect(screen.getByTestId("ri-list")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("ri-toggle"));
    expect(screen.queryByTestId("ri-list")).toBeNull();
  });

  it("excludes explicitly named roles from the count and list", () => {
    // analyst + finance_analyst both named: finance_analyst is explicit, not inherited
    render(
      <RestrictedToInherited value={["analyst", "finance_analyst"]} roles={ROLES} testId="ri" />,
    );
    // inherited: emea_analyst (from analyst), eu_finance (from both analyst via finance_analyst and region__eu — but region__eu not named, so eu_finance not admitted by just analyst+finance_analyst)
    // actually: eu_finance needs both finance_analyst AND region__eu as ancestors.
    // inheritingRoles("analyst", ROLES) = finance_analyst, emea_analyst, eu_finance
    // inheritingRoles("finance_analyst", ROLES) = eu_finance (since eu_finance's parents are finance_analyst and region__eu, and we only check finance_analyst)
    // Wait - inheritingRoles checks that ALL parts are ancestors. For eu_finance and entry "finance_analyst":
    //   parts = ["finance_analyst"], ancestors of eu_finance include finance_analyst → yes, admitted
    // For eu_finance and entry "analyst":
    //   parts = ["analyst"], ancestors of eu_finance include analyst (via finance_analyst) → yes, admitted
    // So inherited from ["analyst", "finance_analyst"] = union(inheritingRoles("analyst"), inheritingRoles("finance_analyst")) minus {analyst, finance_analyst}
    //   = {finance_analyst, emea_analyst, eu_finance} union {eu_finance} minus {analyst, finance_analyst}
    //   = {emea_analyst, eu_finance}
    // So 2 inherited roles
    expect(screen.getByTestId("ri-summary")).toHaveTextContent("Also admits 2 roles through inheritance");
    fireEvent.click(screen.getByTestId("ri-toggle"));
    const list = screen.getByTestId("ri-list");
    expect(list).toHaveTextContent("emea_analyst");
    expect(list).toHaveTextContent("eu_finance");
    expect(list).not.toHaveTextContent("finance_analyst");
  });

  it("shows nothing when no roles are named", () => {
    render(<RestrictedToInherited value={[]} roles={ROLES} testId="ri" />);
    expect(screen.queryByTestId("ri")).toBeNull();
    expect(screen.queryByTestId("ri-summary")).toBeNull();
  });

  it("links each inherited role to that role (REQ-2277 rule 6)", () => {
    render(<RestrictedToInherited value={["analyst"]} roles={ROLES} testId="ri" />);
    fireEvent.click(screen.getByTestId("ri-toggle"));
    const links = [...screen.getByTestId("ri-list").querySelectorAll("a")];
    expect(links.map((a) => a.textContent).sort()).toEqual([
      "emea_analyst",
      "eu_finance",
      "finance_analyst",
    ]);
    expect(links.every((a) => a.getAttribute("href")?.startsWith("/security/roles"))).toBe(true);
  });
});
