// Copyright (c) 2026 Kenneth Stott
// Canary: b5d856ad-1c23-4a46-9950-bf78f4c4007e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1375, REQ-1377: every kind of object the server lets a tag be on (provisa/core/models.py) has
// a tab on the Tags page, a box in its form, and a name in every language. The list is the server's
// own, so a kind added there fails here until the page knows it.

import { readFileSync, readdirSync } from "fs";
import { resolve } from "path";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "../../../test-utils/render";

vi.mock("../../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../context/AuthContext")>()),
  useAuth: () => ({ capabilities: ["table_registration", "glossary_read"] }),
}));
vi.mock("../../../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useTagQueries")>()),
  useTags: () => ({ tags: [], loading: false, refetch: vi.fn() }),
  useTagAssignments: () => ({ tagAssignments: [], loading: false }),
}));
vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useDomains: () => ({ domains: [], loading: false, error: undefined, refetch: vi.fn() }),
}));
vi.mock("../../../api/contextViews", () => ({
  fetchContextTags: vi.fn(async () => ({ tags: [] })),
  fetchContextClassification: vi.fn(),
}));

import { TagsTab } from "../TagsTab";

const UI = resolve(__dirname, "../../../..");

function serverKinds(): string[] {
  const models = readFileSync(resolve(UI, "../provisa/core/models.py"), "utf8");
  const block = /^TAG_OBJECT_TYPES = \(\n([\s\S]*?)^\)/m.exec(models);
  if (block === null) throw new Error("TAG_OBJECT_TYPES not found in provisa/core/models.py");
  const code = block[1].replace(/#.*$/gm, "");
  return [...code.matchAll(/"(\w+)"/g)].map((m) => m[1]);
}

const KINDS = serverKinds();
const LOCALES = resolve(UI, "src/i18n/locales");
const LANGUAGES = readdirSync(LOCALES, { withFileTypes: true })
  .filter((entry) => entry.isDirectory())
  .map((entry) => entry.name);

describe("the kinds of object a tag may be on", () => {
  it("reads the server's list", () => {
    expect(KINDS).toEqual(expect.arrayContaining(["source", "domain", "table", "section"]));
  });

  it.each([
    ["the editor", false],
    ["the Context view", true],
  ])("each has a tab in %s", (_view, readOnly) => {
    render(<TagsTab title="Tags" readOnly={readOnly} />);
    const tabs = within(screen.getByTestId("tags-scope-bar")).getAllByRole("tab");
    expect(tabs.map((tab) => tab.getAttribute("data-testid")).sort()).toEqual(
      KINDS.map((kind) => `tags-scope-${kind}`).sort(),
    );
    // Domain comes after Source.
    expect(tabs.slice(0, 2).map((tab) => tab.textContent)).toEqual(["Source", "Domain"]);
    for (const tab of tabs) expect(tab.textContent).not.toMatch(/scope_/);
  });

  it("each has a box in the form", () => {
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-create-button"));
    const boxes = screen.getAllByRole("checkbox").map((box) => box.getAttribute("value"));
    expect(boxes).toEqual(expect.arrayContaining(KINDS));
  });

  it.each(LANGUAGES)("each has a name in %s", (locale) => {
    const { tagsTab } = JSON.parse(readFileSync(resolve(LOCALES, locale, "tagsTab.json"), "utf8"));
    expect(KINDS.filter((kind) => !tagsTab[`scope_${kind}`])).toEqual([]);
  });
});
