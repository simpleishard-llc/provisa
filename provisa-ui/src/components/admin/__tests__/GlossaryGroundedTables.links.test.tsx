// Copyright (c) 2026 Kenneth Stott
// Canary: 3f6c2a1e-8b4d-4e7f-9c2a-5d1b7e6f0a93
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2384: on a term's read view, each table in Grounded in tables links to its table's page; a
// viewer who cannot open that page reads its name as plain text.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
import type { GlossaryTermTable } from "../../../api/glossary";

const auth = vi.hoisted(() => ({ capabilities: [] as string[] }));
vi.mock("../../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../context/AuthContext")>()),
  useAuth: () => auth,
}));
vi.mock("../../../hooks/useAdminQueries", () => ({
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
}));
const grounded: GlossaryTermTable[] = [
  {
    table_id: 12,
    source_id: "sales-pg",
    schema_name: "public",
    table_name: "orders",
    alias: null,
    domain_id: "sales",
    edge_kind: "class",
  },
  {
    table_id: 31,
    source_id: "crm",
    schema_name: "public",
    table_name: "acct_v2",
    alias: "accounts",
    domain_id: "crm",
    edge_kind: "class",
  },
];
vi.mock("../../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/glossary")>()),
  listTermTables: () => Promise.resolve(grounded),
}));

import { GlossaryGroundedTables } from "../GlossaryGroundedTables";

const view = () => (
  <GlossaryGroundedTables termId={1} canEdit={false} onChanged={() => undefined} />
);

describe("a term's grounded tables, read", () => {
  beforeEach(() => window.localStorage.clear());

  // orders has no alias; acct_v2 is served as accounts.
  it("links each table to its table's page, named as SQL serves it", async () => {
    auth.capabilities = ["table_registration"];
    render(view());
    const list = await screen.findByTestId("glossary-grounded-tables-list");
    expect(within(list).getByRole("link", { name: "sales.orders" })).toHaveAttribute(
      "href",
      "/tables?table=12",
    );
    expect(within(list).getByRole("link", { name: "crm.accounts" })).toHaveAttribute(
      "href",
      "/tables?table=31",
    );
  });

  it("names each as plain text to a viewer who cannot open the Tables page", async () => {
    auth.capabilities = ["glossary_read"];
    render(view());
    const list = await screen.findByTestId("glossary-grounded-tables-list");
    expect(within(list).queryByRole("link")).toBeNull();
    expect(list).toHaveTextContent("sales.orders class, crm.accounts class");
  });
});
