// Copyright (c) 2026 Kenneth Stott
// Canary: 61b53c72-af31-4721-9f49-fc73f54d42d9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2187: the ERD offers a click only on what its reader may open: the Tables and the Relationships
// pages' own gates, and for a holder of only a hiding right (REQ-1944) the domains that right reaches.

import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

const auth = vi.hoisted(() => ({
  capabilities: [] as string[],
  selectedRoles: [] as { effectiveCapabilities: string[]; domain_access: string[] }[],
}));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

import { useErdOpens } from "../useErdOpens";

const SALES = { domainId: "sales", viewSql: null };
const HR_VIEW = { domainId: "hr", viewSql: "SELECT 1" };

function opensFor(capabilities: string[], domains: string[], viewsPage = false) {
  auth.capabilities = capabilities;
  auth.selectedRoles = [{ effectiveCapabilities: capabilities, domain_access: domains }];
  const { result } = renderHook(() => useErdOpens({ viewsPage }));
  return {
    sales: result.current.table(SALES),
    hrView: result.current.table(HR_VIEW),
    relationships: result.current.relationships,
  };
}

describe("what the ERD opens", () => {
  it.each([
    ["a table registrar", ["table_registration"], ["sales"], [true, true, false]],
    ["a relationship author", ["create_relationship"], ["*"], [false, false, true]],
    ["a hiding right in one domain", ["masking_config"], ["sales"], [true, false, false]],
    ["a hiding right in every domain", ["masking_config"], ["*"], [true, true, false]],
    ["a reader", ["query_development"], ["*"], [false, false, false]],
  ])("to %s", (_who, capabilities, domains, [sales, hrView, relationships]) => {
    expect(opensFor(capabilities, domains)).toEqual({ sales, hrView, relationships });
  });

  it("on the Views page, a view to its author, and no other table", () => {
    expect(opensFor(["create_view"], ["*"], true)).toEqual({
      sales: false,
      hrView: true,
      relationships: false,
    });
  });
});
