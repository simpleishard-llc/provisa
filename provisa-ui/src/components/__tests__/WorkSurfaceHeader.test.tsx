// Copyright (c) 2026 Kenneth Stott
// Canary: acb105cd-11b7-4fe3-8164-594529dbc34d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 15: a work surface's one header. A breadcrumb (section, page, and the object when
// the surface shows one), a status chip, the page help (?) and the primary action at the right.

import { Button } from "@mantine/core";
import { describe, expect, it } from "vitest";
import { render, screen, within } from "../../test-utils/render";
import { WorkSurfaceHeader } from "../WorkSurfaceHeader";
import { surfaceTrail } from "../surfaceTrail";

describe("WorkSurfaceHeader", () => {
  it("draws the breadcrumb from the route: the section, then the page as the heading", () => {
    render(
      <WorkSurfaceHeader
        status={{ label: "Not analyzed", color: "gray" }}
        action={<Button>Trace</Button>}
      />,
      { initialEntries: ["/lineage"] },
    );
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getByText("Data")).toBeTruthy();
    expect(within(crumbs).getByRole("heading", { level: 2, name: "Lineage" })).toBeTruthy();
  });

  it("names the object last, the page then linking back to the surface", () => {
    render(
      <WorkSurfaceHeader
        object="orders_by_region"
        status={{ label: "Draft", color: "yellow" }}
        action={<Button>Publish</Button>}
      />,
      { initialEntries: ["/data-products"] },
    );
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getByRole("link", { name: "Products" })).toHaveAttribute(
      "href",
      "/data-products",
    );
    expect(
      within(crumbs).getByRole("heading", { level: 2, name: "orders_by_region" }),
    ).toBeTruthy();
  });

  it("shows the status chip, then the page help, with the primary action last at the right", () => {
    render(
      <WorkSurfaceHeader
        status={{ label: "Not analyzed", color: "gray" }}
        action={<Button data-testid="primary">Trace</Button>}
      />,
      { initialEntries: ["/lineage"] },
    );
    const header = screen.getByTestId("work-surface-header");
    expect(screen.getByTestId("work-surface-status")).toHaveTextContent("Not analyzed");
    expect(within(header).getByRole("button", { name: "About this page" })).toBeTruthy();
    const actions = screen.getByTestId("work-surface-action");
    expect(header.lastElementChild).toBe(actions);
    expect(within(actions).getByTestId("primary")).toBeTruthy();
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
