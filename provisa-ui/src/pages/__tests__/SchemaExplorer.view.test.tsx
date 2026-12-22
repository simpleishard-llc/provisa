// Copyright (c) 2026 Kenneth Stott
// Canary: 8eaef501-2af6-46c2-abe0-735dc6519baa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1976 (amended 2026-12-22): the Schema Explorer opens on the ERD, and the viewer's last choice
// of SDL or ERD is remembered and restored when they return to the page.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "../../test-utils/render";

const auth = vi.hoisted(() => ({
  role: "steward",
  actingRoles: "steward",
  capabilities: ["query_development"] as string[],
}));

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => auth,
}));
// One Set for every render, as the provider's state is (see SchemaExplorer.withdrawn.test.tsx).
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({ domains: ["sales"], checkedDomains }),
}));
vi.mock("../../hooks/useAdminQueries", () => ({
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
  useAllRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
}));
vi.mock("../../components/erd/ErdPanel", () => ({
  ErdPanel: () => <div data-testid="erd" />,
}));

import { SchemaExplorer } from "../SchemaExplorer";

describe("the Schema Explorer's SDL/ERD choice", () => {
  beforeEach(() => {
    // The SDL's introspection never answers: the SDL view shows its loader.
    vi.stubGlobal(
      "fetch",
      vi.fn(() => new Promise(() => {})),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("opens on the ERD on a first visit", () => {
    render(<SchemaExplorer />);
    expect(screen.getByTestId("erd")).toBeInTheDocument();
  });

  it("restores a choice of SDL when the viewer returns to the page", () => {
    const first = render(<SchemaExplorer />);
    fireEvent.click(screen.getByText("SDL"));
    expect(screen.queryByTestId("erd")).not.toBeInTheDocument();
    first.unmount();

    render(<SchemaExplorer />);
    expect(screen.queryByTestId("erd")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Loading schema...")).toBeInTheDocument();
  });

  it("restores a choice of ERD when the viewer returns to the page", () => {
    const first = render(<SchemaExplorer />);
    fireEvent.click(screen.getByText("SDL"));
    fireEvent.click(screen.getByText("ERD"));
    first.unmount();

    render(<SchemaExplorer />);
    expect(screen.getByTestId("erd")).toBeInTheDocument();
  });
});
