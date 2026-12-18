// Copyright (c) 2026 Kenneth Stott
// Canary: 8b5d2e19-6f4a-4c37-a0e8-2d9c7b1f5a64
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-16): on the Context pages that describe the business, the system
// domains (meta, ops, ontology, entities) are never in view, so their terms, tables and counts
// reach none of those pages' lists, graphs or totals; every other page keeps them.

import { describe, expect, it, vi } from "vitest";
import { renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import {
  SYSTEM_DOMAINS_HIDDEN_ROUTES,
  SystemDomainsHiddenByRoute,
  hidesSystemDomains,
} from "../systemDomainsHidden";
import { useViewDomains, viewDomainsWithoutSystem } from "../../lib/viewDomains";

const DOMAINS = ["hr", "entities", "meta", "finance", "ontology", "ops"];
const filter = vi.hoisted(() => ({ checked: new Set<string>() }));
vi.mock("../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    domains: DOMAINS,
    checkedDomains: filter.checked,
    domainsEnabled: true,
  }),
}));

function at(path: string) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <MemoryRouter initialEntries={[path]}>
        <SystemDomainsHiddenByRoute>{children}</SystemDomainsHiddenByRoute>
      </MemoryRouter>
    );
  };
}

describe("the pages that hide the system domains", () => {
  it("are the Context pages of the amendment, Entities and Sync not among them", () => {
    expect([...SYSTEM_DOMAINS_HIDDEN_ROUTES].sort()).toEqual(
      [
        "/context/ontology",
        "/context/glossary",
        "/context/health",
        "/context/metrics",
        "/context/tags",
        "/context/classification",
        "/context/search",
        "/context/documents",
      ].sort(),
    );
    expect(hidesSystemDomains("/context/entities")).toBe(false);
    expect(hidesSystemDomains("/context/sync")).toBe(false);
    expect(hidesSystemDomains("/tables")).toBe(false);
  });
});

describe("the domains in view without the system domains", () => {
  it("is every other domain where the selection narrows nothing", () => {
    expect(viewDomainsWithoutSystem(DOMAINS, new Set(DOMAINS), true)).toEqual(
      new Set(["hr", "finance"]),
    );
    expect(viewDomainsWithoutSystem(DOMAINS, new Set(), true)).toEqual(new Set(["hr", "finance"]));
  });

  it("is every other domain where only system domains are unchecked", () => {
    expect(viewDomainsWithoutSystem(DOMAINS, new Set(["hr", "finance"]), true)).toEqual(
      new Set(["hr", "finance"]),
    );
  });

  it("is the checked other domains, a checked system domain left out", () => {
    expect(viewDomainsWithoutSystem(DOMAINS, new Set(["hr", "entities", "ops"]), true)).toEqual(
      new Set(["hr"]),
    );
  });

  it("is every other domain where domains are off", () => {
    expect(viewDomainsWithoutSystem(DOMAINS, new Set(["hr"]), false)).toEqual(
      new Set(["hr", "finance"]),
    );
  });

  it("is the plain narrowing where no system domain is offered", () => {
    expect(
      viewDomainsWithoutSystem(["hr", "finance"], new Set(["hr", "finance"]), true),
    ).toBeNull();
  });
});

describe("useViewDomains", () => {
  it.each(SYSTEM_DOMAINS_HIDDEN_ROUTES)("leaves out every system domain on %s", (path) => {
    filter.checked = new Set(DOMAINS);
    const { result } = renderHook(() => useViewDomains(), { wrapper: at(path) });
    expect(result.current).toEqual(new Set(["hr", "finance"]));
  });

  it.each(["/context/entities", "/tables", "/graph"])("keeps them on %s", (path) => {
    filter.checked = new Set(DOMAINS);
    const { result } = renderHook(() => useViewDomains(), { wrapper: at(path) });
    expect(result.current).toBeNull();
  });

  it("answers the same set while the selection is the same, so a read keyed by it runs once", () => {
    filter.checked = new Set(DOMAINS);
    const { result, rerender } = renderHook(() => useViewDomains(), {
      wrapper: at("/context/ontology"),
    });
    const first = result.current;
    rerender();
    expect(result.current).toBe(first);
    filter.checked = new Set(["hr", "meta"]);
    rerender();
    expect(result.current).toEqual(new Set(["hr"]));
    expect(result.current).not.toBe(first);
  });
});
