// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 5a9d2c7e-41b6-4f83-9e05-c3b8a7f16d24
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1375 (amended 2026-12-08, TECHNICAL TABLES and TECHNICAL DOMAINS): technical is offered on a
// table and on a domain. A table of a technical domain shows technical through its domain, with no
// tag of its own; taking it off names the table to the server, which records the removal; a table
// whose removal is recorded shows no technical.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "../test-utils/render";
import { offeredTagsFor } from "../test-utils/offeredTags";
import type { Tag, TagAssignment, TagTarget, TechnicalScope } from "../types/admin";
import { TagControl } from "../components/TagControl";

const unassignSpy = vi.fn(async (_input: TagAssignment) => ({ success: true, message: "ok" }));
const assignSpy = vi.fn(async (_input: TagAssignment) => ({ success: true, message: "ok" }));

const TECHNICAL: Tag = {
  id: "technical",
  description: "Technical plumbing with no business meaning",
  appliesTo: ["column", "table", "domain"],
  isSystem: true,
  derived: false,
  reasonPolicy: "hidden",
  expiresPolicy: "hidden",
  paramPolicy: "none",
  copyToDerived: "never",
  sensitive: false,
  requiresCitation: false,
  required: false,
  allowedDomains: [],
  citations: [],
  needsReview: false,
  paramValues: [],
};

let mockAssignments: TagAssignment[] = [];
let mockScope: TechnicalScope = { domains: [], builtInDomains: [], removedTableIds: [] };

vi.mock("../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useTagQueries")>()),
  useTags: () => ({ tags: [TECHNICAL], loading: false }),
  useTagAssignments: () => ({ tagAssignments: mockAssignments, refetch: vi.fn() }),
  useAssignTag: () => ({ assignTag: assignSpy }),
  useUnassignTag: () => ({ unassignTag: unassignSpy }),
  useOfferedTags: (target: TagTarget) => offeredTagsFor([TECHNICAL], target, new Set()),
  useTechnicalScope: () => ({ technicalScope: mockScope, loaded: true }),
}));

describe("technical on a table and a domain", () => {
  beforeEach(() => {
    unassignSpy.mockClear();
    assignSpy.mockClear();
    mockAssignments = [];
    mockScope = {
      domains: ["meta", "ontology", "ops", "staging"],
      builtInDomains: ["meta", "ontology", "ops"],
      removedTableIds: [],
    };
  });

  it.each([
    ["a table", { objectType: "table" as const, tableId: 3, domainId: "sales" }],
    ["a domain", { objectType: "domain" as const, domainId: "sales" }],
  ])("is offered on %s", async (_name, props) => {
    render(<TagControl {...props} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    expect(await screen.findByTestId("tag-option-technical")).toBeInTheDocument();
  });

  it("shows on a table of a technical domain, through the domain", () => {
    render(<TagControl objectType="table" tableId={3} domainId="staging" />);
    expect(screen.getByTestId("tag-pill-technical")).toBeInTheDocument();
  });

  it("does not show on a table of a domain that is not technical", () => {
    render(<TagControl objectType="table" tableId={3} domainId="sales" />);
    expect(screen.queryByTestId("tag-pill-technical")).toBeNull();
  });

  it("is taken off a table of a technical domain by naming the table", async () => {
    const onChanged = vi.fn();
    render(<TagControl objectType="table" tableId={3} domainId="staging" onChanged={onChanged} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-technical"));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(unassignSpy).toHaveBeenCalledWith(
      expect.objectContaining({ tagId: "technical", objectType: "table", tableId: 3 }),
    );
  });

  it("stays off a table whose removal the server recorded", () => {
    mockScope = { ...mockScope, removedTableIds: [3] };
    render(<TagControl objectType="table" tableId={3} domainId="staging" />);
    expect(screen.queryByTestId("tag-pill-technical")).toBeNull();
  });
});
