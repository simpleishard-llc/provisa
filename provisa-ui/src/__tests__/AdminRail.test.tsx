// Copyright (c) 2026 Kenneth Stott
// Canary: 6b2d4f18-91c7-4a52-8e30-7d5a9c1f2b64
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1559: Admin's entries stand in its section's list at the left (REQ-2277) on an admin route.
// What is worth testing is that the list shows exactly the surfaces the person's rights reach — a link to
// one they do not hold leads straight to a permission error.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { cleanup, render, screen } from "../test-utils/render";
import { SectionNav } from "../components/SectionNav";

const auth = {
  loading: false,
  capabilities: ["org_settings"] as string[],
  // REQ-1602: rights this role is SHOWN without holding. Empty here -- the rail's entries are
  // either held or absent; the demonstration path is covered in CapabilityGate.test.tsx.
  demonstrated: [] as string[],
  billing: false,
  activeOrgId: null as string | null,
};
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));

beforeEach(() => {
  auth.capabilities = ["org_settings"];
  auth.demonstrated = [];
  auth.billing = false;
});

function renderAt(path: string) {
  render(<SectionNav />, { initialEntries: [path] });
}

describe("Admin's list", () => {
  it("stands on an admin route", () => {
    renderAt("/admin/domains");
    expect(screen.getByTestId("section-nav")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Domains" })).toHaveAttribute("href", "/admin/domains");
  });

  it("is absent everywhere else: another section's list holds none of its entries", () => {
    auth.capabilities = ["org_settings", "query_development"];
    renderAt("/query");
    expect(screen.getByTestId("section-nav")).toHaveAttribute("data-section", "explore");
    expect(screen.queryByRole("link", { name: "Domains" })).toBeNull();
  });

  it("offers an org administrator no deployment-wide surface", () => {
    // REQ-1573: the seeded org_admin carries the environments right alongside org_settings.
    auth.capabilities = ["org_settings", "environment_management"];
    renderAt("/admin/tags");
    // Security is platform_settings; an org admin holding only org_settings must not see a link
    // that answers with "You do not have permission to view this page."
    expect(screen.queryByRole("link", { name: "Security" })).toBeNull();
    expect(screen.getByRole("link", { name: "DataOps" })).toBeInTheDocument();
  });

  it("offers Environments on its own right and not on org settings", () => {
    // REQ-1573: a developer manages environments while holding no org settings at all, and an
    // org_settings holder without the right sees no link to a page that would refuse them.
    auth.capabilities = ["environment_management"];
    renderAt("/admin/tags");
    expect(screen.getByRole("link", { name: "DataOps" })).toBeInTheDocument();
    cleanup();
    auth.capabilities = ["org_settings"];
    renderAt("/admin/tags");
    expect(screen.queryByRole("link", { name: "DataOps" })).toBeNull();
  });

  it("offers a platform administrator the deployment-wide surfaces", () => {
    auth.capabilities = ["platform_settings", "cross_org"];
    renderAt("/admin/security");
    expect(screen.getByRole("link", { name: "Security" })).toHaveAttribute(
      "href",
      "/admin/security",
    );
  });

  it("offers a single-tenant org administrator no page the deployment check refuses", () => {
    // REQ-1327: it holds platform_settings, never cross_org, and every call on these pages asks both.
    auth.capabilities = ["platform_settings", "org_settings"];
    renderAt("/admin/domains");
    expect(screen.queryByRole("link", { name: "Security" })).toBeNull();
  });

  it("carries no entry of its own for Secrets, which is a Security sub-tab", () => {
    auth.capabilities = ["org_settings", "platform_settings"];
    renderAt("/admin/tags");
    expect(screen.queryByRole("link", { name: "Secrets" })).toBeNull();
  });
});
