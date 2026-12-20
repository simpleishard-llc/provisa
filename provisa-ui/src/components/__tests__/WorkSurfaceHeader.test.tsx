// Copyright (c) 2026 Kenneth Stott
// Canary: acb105cd-11b7-4fe3-8164-594529dbc34d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 15: a work surface's one header. The same head as every page (PageTitle: its icon,
// its name and the (?) help), then the status chip, and the primary action at the right of that row.
// No breadcrumb: the navbar shows the section.

import { Button } from "@mantine/core";
import { GitBranch } from "lucide-react";
import { describe, expect, it } from "vitest";
import { render, screen, within } from "../../test-utils/render";
import { WorkSurfaceHeader } from "../WorkSurfaceHeader";
import { surfaceTrail } from "../surfaceTrail";

const header = (action = <Button data-testid="primary">Trace</Button>) => (
  <WorkSurfaceHeader
    icon={GitBranch}
    title="Data Lineage"
    status={{ label: "Not analyzed", color: "gray" }}
    action={action}
  />
);

describe("WorkSurfaceHeader", () => {
  it("heads the surface with the page title every page draws: icon, name and help", () => {
    render(header(), { initialEntries: ["/lineage"] });
    const head = screen.getByTestId("work-surface-header");
    expect(head).toHaveClass("page-header");
    const title = within(head).getByTestId("page-title");
    expect(within(title).getByRole("heading", { level: 2, name: "Data Lineage" })).toBeTruthy();
    expect(title.querySelector("svg.lucide-git-branch")).not.toBeNull();
    expect(within(title).getByRole("button", { name: "About this page" })).toBeTruthy();
  });

  it("draws no breadcrumb", () => {
    render(header(), { initialEntries: ["/lineage"] });
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(screen.queryByText("Data")).toBeNull();
  });

  it("follows the title with the status chip, the primary action last at the right", () => {
    render(header(), { initialEntries: ["/lineage"] });
    const head = screen.getByTestId("work-surface-header");
    const [title, status, actions] = Array.from(head.children);
    expect(title).toBe(screen.getByTestId("page-title"));
    expect(status).toBe(screen.getByTestId("work-surface-status"));
    expect(status).toHaveTextContent("Not analyzed");
    expect(actions).toBe(screen.getByTestId("work-surface-action"));
    expect(within(actions as HTMLElement).getByTestId("primary")).toBeTruthy();
  });

  it("resolves a route to its section and page, and refuses a route the navigation lacks", () => {
    expect(surfaceTrail("/lineage")).toMatchObject({
      section: "navBar.groupData",
      page: { to: "/lineage", labelKey: "navBar.itemLineage" },
    });
    expect(surfaceTrail("/context/ontology/imports")).toMatchObject({
      page: { to: "/context/ontology" },
    });
    // A page the bar links to directly stands in no section: its trail starts at the page.
    expect(surfaceTrail("/data-products")).toEqual({
      section: null,
      page: { to: "/data-products", labelKey: "navBar.itemDataProducts" },
    });
    expect(() => surfaceTrail("/no-such-page")).toThrow(/no page of the navigation/);
  });
});
