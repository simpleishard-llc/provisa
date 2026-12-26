// Copyright (c) 2026 Kenneth Stott
// Canary: 686ffcdc-37e5-473b-95b2-e9bd7ae9da0f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The MCP and OData explore pages are laid out as the other explore surfaces (gRPC, OpenAPI):
// no page title, no description paragraph above the work, and the page help (?) at the foot of
// the section's list, carrying the description as a paragraph.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "../test-utils/render";
import i18n from "../i18n";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["chat", "query_development"], actingRoles: "analyst" }),
}));

import { McpExplorePage } from "../pages/McpExplorePage";
import { ODataPage } from "../pages/ODataPage";
import { PAGE_HELP } from "../components/pageHelpRegistry";

const t = i18n.getFixedT("en");

describe("MCP and OData explore pages have no page title", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response('<edmx:Edmx xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx"/>'),
      ),
    );
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each([
    ["/explore", "mcp-explore", () => <McpExplorePage />, "mcpExplore.intro"],
    ["/odata", "odata-page", () => <ODataPage />, "odataPage.description"],
  ])("%s draws no title, toolbar or description above its work", (route, testId, page, desc) => {
    render(page(), { initialEntries: [route] });
    expect(screen.getByTestId(testId)).toBeInTheDocument();
    expect(screen.queryByTestId("page-title")).toBeNull();
    expect(screen.queryByTestId(`${testId}-toolbar`)).toBeNull();
    expect(screen.queryByText(t(desc))).toBeNull();
  });

  it("/explore keeps its help, with the description, in its own head (REQ-2465)", () => {
    expect(PAGE_HELP["/explore"]).toMatchObject({ placement: "own", more: ["mcpExplore.intro"] });
  });

  it.each([["/odata", "odataPage.description"]])(
    "%s keeps its help in the section's list, with the description",
    (route, desc) => {
      expect(PAGE_HELP[route]).toMatchObject({ placement: "list", more: [desc] });
      expect(PAGE_HELP[route].placement).toBe(PAGE_HELP["/grpc"].placement);
    },
  );
});
