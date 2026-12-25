// Copyright (c) 2026 Kenneth Stott
// Canary: acb105cd-11b7-4fe3-8164-594529dbc34d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 15: a work surface's one header: the status chip where the other pages have their
// filter and pills, and the primary action at the right. No page title (amended 2026-12-24): its
// (?) help is at the foot of the section's list. No breadcrumb: the navbar shows the section.

import { Button } from "@mantine/core";
import { describe, expect, it } from "vitest";
import { render, screen, within } from "../../test-utils/render";
import { WorkSurfaceHeader } from "../WorkSurfaceHeader";
import { surfaceTrail } from "../surfaceTrail";

const header = (action = <Button data-testid="primary">Trace</Button>) => (
  <WorkSurfaceHeader status={{ label: "Not analyzed", color: "gray" }} action={action} />
);

describe("WorkSurfaceHeader", () => {
  it("is the page header, with no title and no help of its own", () => {
    render(header(), { initialEntries: ["/lineage"] });
    expect(screen.getByTestId("work-surface-header")).toHaveClass("page-header");
    expect(screen.queryByTestId("page-title")).toBeNull();
    expect(screen.queryByRole("heading")).toBeNull();
    expect(screen.queryByRole("button", { name: "About this page" })).toBeNull();
  });

  it("draws no breadcrumb", () => {
    render(header(), { initialEntries: ["/lineage"] });
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(screen.queryByText("Data")).toBeNull();
  });

  it("draws the status chip where the filter stands, the primary action last at the right", () => {
    render(header(), { initialEntries: ["/lineage"] });
    const head = screen.getByTestId("work-surface-header");
    expect(head.children).toHaveLength(2);
    const [status, actions] = Array.from(head.children);
    expect(status).toBe(screen.getByTestId("work-surface-status"));
    expect(status).toHaveStyle({ gridColumn: "2" });
    expect(actions).toHaveStyle({ gridColumn: "3" });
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
