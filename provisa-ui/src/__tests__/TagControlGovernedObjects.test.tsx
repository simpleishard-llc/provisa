// Copyright (c) 2026 Kenneth Stott
// Canary: 9c2e7a41-3f6b-4d18-a5c0-7b1e8f4d2a63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1634, REQ-2145, REQ-2208: the tag chip tables use, on a data product, a glossary term, a
// reference library document and each of its sections, and a domain (REQ-1375): its pills are that object's own
// assignments, its picker the tags that apply to it, and Apply names the object to the server.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "../test-utils/render";
import { offeredTagsFor } from "../test-utils/offeredTags";
import type { Tag, TagAssignment, TagObjectType, TagTarget } from "../types/admin";
import { TagControl } from "../components/TagControl";

const assignSpy = vi.fn(async (_input: TagAssignment) => ({ success: true, message: "ok" }));
const unassignSpy = vi.fn(async (_input: TagAssignment) => ({ success: true, message: "ok" }));

let mockTags: Tag[] = [];
// The tags the server places outside the object's domains (offeredTags), per test.
const notOffered: ReadonlySet<string> = new Set();
let mockAssignments: TagAssignment[] = [];

// Spread the real module: a replace-everything factory leaks into other files (TagControl.test).
vi.mock("../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useTagQueries")>()),
  useTags: () => ({ tags: mockTags, loading: false }),
  useTagAssignments: () => ({ tagAssignments: mockAssignments, refetch: vi.fn() }),
  useAssignTag: () => ({ assignTag: assignSpy }),
  useUnassignTag: () => ({ unassignTag: unassignSpy }),
  useOfferedTags: (target: TagTarget) => offeredTagsFor(mockTags, target, notOffered),
}));

function tag(id: string, appliesTo: TagObjectType[]): Tag {
  return {
    id,
    description: `${id} tag`,
    appliesTo,
    isSystem: false,
    derived: false,
    reasonPolicy: "optional",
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
}

interface Case {
  name: string;
  props: Parameters<typeof TagControl>[0];
  /** What Apply sends to name the object. */
  target: Partial<TagAssignment>;
  /** Assignments on this object, and on another of its kind. */
  own: TagAssignment;
  other: TagAssignment;
}

const CASES: Case[] = [
  {
    name: "a data product",
    props: { objectType: "product", productId: "sales_kpis" },
    target: { objectType: "product", productId: "sales_kpis" },
    own: { tagId: "certified", objectType: "product", productId: "sales_kpis" },
    other: { tagId: "certified", objectType: "product", productId: "ledger" },
  },
  {
    // REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): a domain, by its id.
    name: "a domain",
    props: { objectType: "domain", domainId: "staging" },
    target: { objectType: "domain", domainId: "staging" },
    own: { tagId: "certified", objectType: "domain", domainId: "staging" },
    other: { tagId: "certified", objectType: "domain", domainId: "sales" },
  },
  {
    name: "a glossary term",
    props: { objectType: "term", termId: 4 },
    target: { objectType: "term", termId: 4 },
    own: { tagId: "certified", objectType: "term", termId: 4 },
    other: { tagId: "certified", objectType: "term", termId: 5 },
  },
  {
    name: "a library document",
    props: { objectType: "document", documentId: 7 },
    target: { objectType: "document", documentId: 7 },
    own: { tagId: "certified", objectType: "document", documentId: 7 },
    other: { tagId: "certified", objectType: "document", documentId: 8 },
  },
  {
    name: "a library section, by its heading",
    props: { objectType: "section", documentId: 7, sectionHeading: "Personal data" },
    target: { objectType: "section", documentId: 7, sectionHeading: "Personal data" },
    own: {
      tagId: "certified",
      objectType: "section",
      documentId: 7,
      sectionHeading: "Personal data",
    },
    other: {
      tagId: "certified",
      objectType: "section",
      documentId: 7,
      sectionHeading: "Retention",
    },
  },
  {
    name: "a library section, by its page",
    props: { objectType: "section", documentId: 9, sectionHeading: null, sectionPage: 3 },
    target: { objectType: "section", documentId: 9, sectionPage: 3 },
    own: { tagId: "certified", objectType: "section", documentId: 9, sectionPage: 3 },
    other: { tagId: "certified", objectType: "section", documentId: 9, sectionPage: 4 },
  },
  {
    // REQ-1159 (amended 2026-11-25): a command's output column, by its command and its name.
    name: "a command's output column",
    props: { objectType: "command_column", commandName: "lookup", columnName: "ssn" },
    target: { objectType: "command_column", commandName: "lookup", columnName: "ssn" },
    own: {
      tagId: "certified",
      objectType: "command_column",
      commandName: "lookup",
      columnName: "ssn",
    },
    other: {
      tagId: "certified",
      objectType: "command_column",
      commandName: "lookup",
      columnName: "region",
    },
  },
];

describe.each(CASES)("the tag chip on $name", ({ props, target, own, other }) => {
  beforeEach(() => {
    assignSpy.mockClear();
    unassignSpy.mockClear();
    mockTags = [
      tag("certified", ["product", "term", "document", "section", "command_column", "domain"]),
      tag("finance", ["table"]),
      tag("reviewed", ["product", "term", "document", "section", "command_column", "domain"]),
    ];
    mockAssignments = [];
  });

  it("shows the object's own tags, not another's of its kind", () => {
    mockAssignments = [other];
    const { unmount } = render(<TagControl {...props} />);
    expect(screen.queryByTestId("tag-pill-certified")).toBeNull();
    unmount();
    mockAssignments = [own];
    render(<TagControl {...props} />);
    expect(screen.getByTestId("tag-pill-certified")).toBeInTheDocument();
  });

  it("offers only the tags that apply to it", async () => {
    render(<TagControl {...props} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    await screen.findByTestId("tag-option-reviewed");
    expect(screen.queryByTestId("tag-option-finance")).toBeNull();
  });

  it("names the object when a tag is applied, then says it changed", async () => {
    const onChanged = vi.fn();
    render(<TagControl {...props} onChanged={onChanged} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-reviewed"));
    fireEvent.click(screen.getByTestId("tag-apply-reviewed"));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(assignSpy).toHaveBeenCalledWith(
      expect.objectContaining({ tagId: "reviewed", ...target }),
      [],
    );
  });

  it("names the object when a tag is taken off, then says it changed", async () => {
    mockAssignments = [own];
    const onChanged = vi.fn();
    render(<TagControl {...props} onChanged={onChanged} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-certified"));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(unassignSpy).toHaveBeenCalledWith(
      expect.objectContaining({ tagId: "certified", ...target }),
    );
  });

  it("is only read where the reader may not change it", () => {
    mockAssignments = [own];
    render(<TagControl {...props} readOnly />);
    expect(screen.getByTestId("tag-pill-certified")).toBeInTheDocument();
    expect(screen.queryByTestId("tag-picker-toggle")).toBeNull();
  });
});

describe("a refused change", () => {
  it("is not said to have changed the object", async () => {
    mockTags = [tag("reviewed", ["product"])];
    mockAssignments = [];
    assignSpy.mockResolvedValueOnce({ success: false, message: "No access to domain 'finance'" });
    const onChanged = vi.fn();
    render(<TagControl objectType="product" productId="ledger" onChanged={onChanged} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-reviewed"));
    fireEvent.click(screen.getByTestId("tag-apply-reviewed"));
    await waitFor(() => expect(assignSpy).toHaveBeenCalled());
    expect(onChanged).not.toHaveBeenCalled();
  });
});
