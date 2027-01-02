// Copyright (c) 2027 Kenneth Stott
// Canary: c47e0a93-2d5b-4f16-b8a1-6e93d07f2c58
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1387 (amended 2026-11-14, A SOURCE LOSS IS A FINDING): Context Health lists each table and
// column missing at its source, linked to it, with when it was found; those the viewer does not
// read are counted.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "../../../test-utils/render";

const auth = vi.hoisted(() => ({ capabilities: [] as string[] }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("../../../context/DomainFilterContext", async () => ({
  useDomainFilter: (await import("../../../test-utils/navDomains")).useNavDomainFilter,
}));
import { navDomains } from "../../../test-utils/navDomains";

const api = vi.hoisted(() => ({ fetchSourceLosses: vi.fn() }));
vi.mock("../../../api/contextViews", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/contextViews")>()),
  ...api,
}));

import { SourceLossesCard } from "../ContextHealthCards";

const loss = (tableId: number, tableRef: string, column: string | null) => ({
  tableId,
  tableRef,
  column,
  foundAt: "2026-11-20T14:00:00+00:00",
});

beforeEach(() => {
  navDomains.reset();
  auth.capabilities = ["glossary_read", "table_registration"];
  api.fetchSourceLosses.mockResolvedValue({
    count: 3,
    hidden: 1,
    losses: [loss(8, "pg.public.carts", null), loss(9, "pg.public.customers", "fax")],
  });
});

describe("SourceLossesCard", () => {
  it("lists each table and column missing at its source, linked to it, and counts the rest", async () => {
    render(<SourceLossesCard />);
    expect(await screen.findByTestId("health-source-losses-total")).toHaveTextContent("3");
    const [table, column] = [0, 1].map((i) =>
      screen.getByTestId(`health-source-losses-object-${i}`),
    );
    expect(table).toHaveTextContent("pg.public.carts");
    expect(table.getAttribute("href")).toContain("/tables?table=8");
    expect(column).toHaveTextContent("pg.public.customers.fax");
    expect(column).toHaveAttribute("href", "/tables?table=9&section=columns&column=fax");
    expect(screen.getByTestId("health-source-losses-1")).toHaveTextContent("First found missing");
    expect(screen.getByTestId("health-source-losses-hidden")).toHaveTextContent(
      "1 more you cannot read",
    );
    expect(api.fetchSourceLosses).toHaveBeenLastCalledWith(null);
  });

  it("names them as plain text for a viewer without the table page's right", async () => {
    auth.capabilities = ["glossary_read"];
    render(<SourceLossesCard />);
    expect((await screen.findByTestId("health-source-losses-object-0")).tagName).toBe("SPAN");
  });
});
