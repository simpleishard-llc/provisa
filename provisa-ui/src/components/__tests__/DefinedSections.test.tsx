// Copyright (c) 2026 Kenneth Stott
// Canary: 9a5c3e18-4b7d-4f62-8e01-c63d2f9b7a45
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2179, REQ-2208, REQ-2281 (amended 2026-12-16): a term's defining sections, read from its
// Defined tag: each section by its document and heading path (a page, or the whole document, when it
// has no heading), a changed one marked for review, and a term no section defines said so.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, within } from "../../test-utils/render";
import type { DefiningSection } from "../../api/referenceLibrary";

const auth = vi.hoisted(() => ({ capabilities: ["glossary_read"] as string[] }));
vi.mock("../../context/AuthContext", () => ({ useAuth: () => auth }));

const api = vi.hoisted(() => ({ fetchTermDefiningSections: vi.fn() }));
vi.mock("../../api/referenceLibrary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/referenceLibrary")>()),
  ...api,
}));

import { DefinedSections } from "../DefinedSections";

const section = (over: Partial<DefiningSection>): DefiningSection => ({
  key: "section:3:heading:Definitions",
  document_id: 3,
  document_title: "Client policy",
  section_heading: "Definitions",
  heading_path: "Policy > Definitions",
  section_page: null,
  state: "current",
  needs_review: false,
  cited_by: null,
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
});

describe("DefinedSections", () => {
  it("lists each section that defines the term, a changed one marked", async () => {
    api.fetchTermDefiningSections.mockResolvedValue([
      section({}),
      section({
        key: "section:3:page:4",
        section_heading: null,
        heading_path: null,
        section_page: 4,
        state: "drifted",
        needs_review: true,
      }),
    ]);
    render(<DefinedSections termId={7} testId="defined" />);
    const list = await screen.findByTestId("defined");
    expect(within(list).getByTestId("defined-section:3:heading:Definitions")).toHaveTextContent(
      "Client policy · Policy > Definitions",
    );
    expect(within(list).getByTestId("defined-section:3:page:4")).toHaveTextContent(
      "Client policy · Page 4",
    );
    expect(screen.getByTestId("citation-state-drifted")).toBeInTheDocument();
    expect(api.fetchTermDefiningSections).toHaveBeenCalledWith(7);
  });

  it("says so when no section defines the term", async () => {
    api.fetchTermDefiningSections.mockResolvedValue([]);
    render(<DefinedSections termId={7} testId="defined" />);
    expect(await screen.findByTestId("defined-empty")).toHaveTextContent(
      "No document section defines it yet",
    );
  });

  it("shows why the sections could not be read", async () => {
    api.fetchTermDefiningSections.mockRejectedValue(new Error("Defining sections failed: 403"));
    render(<DefinedSections termId={7} testId="defined" />);
    expect(await screen.findByTestId("defined-error")).toHaveTextContent(
      "Defining sections failed: 403",
    );
  });
});
