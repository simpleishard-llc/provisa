// Copyright (c) 2026 Kenneth Stott
// Canary: efa17260-24a3-4634-94e6-770aedeacd21
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2145, REQ-2277: the pii toggle asks its reason wherever the panel's head draws it: beside
// the title, or in the head's (...) menu, which stays open while the reason is given.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import type { GlossaryTermDetail } from "../../../api/glossary";
import { PanelActions, SplitPane } from "../../list/SplitPane";
import { TermPiiToggle } from "../TermPiiToggle";

const assignTag = vi.hoisted(() => vi.fn(async () => ({ success: true, message: "" })));
vi.mock("../../../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useTagQueries")>()),
  useAssignTag: () => ({ assignTag, loading: false }),
  useUnassignTag: () => ({ unassignTag: vi.fn(), loading: false }),
}));

// A Property: it means columns and is grounded in no table.
const TERM = {
  id: 48,
  name: "neighborhood",
  definition: "The area of a city a place is in.",
  refs: [{ table_id: 1, column_name: "neighborhood" }],
  ref_count: 1,
  table_count: 0,
  tags: [],
} as unknown as GlossaryTermDetail;

const onChanged = vi.fn();

/** The term's head. jsdom lays nothing out: `narrow` says its actions overflow it. */
function renderHead(narrow: boolean) {
  vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return narrow && this.classList.contains("panel-head-actions") ? 100 : 0;
  });
  render(
    <SplitPane
      testId="split"
      storageKey="provisa.test.termPiiToggle"
      labels={{
        panel: "Term",
        resize: "Resize",
        expand: "Enlarge",
        restore: "Restore",
        close: "Close",
        backToList: "Back",
      }}
      title="neighborhood"
      onClose={() => undefined}
      list={<div>list</div>}
    >
      <PanelActions>
        <TermPiiToggle term={TERM} onChanged={onChanged} />
      </PanelActions>
    </SplitPane>,
  );
}

/** A mouse click: the press is what an open menu or popover reads as inside it or outside. */
function mouseClick(el: HTMLElement) {
  fireEvent.mouseDown(el);
  fireEvent.mouseUp(el);
  fireEvent.click(el);
}

async function giveReason() {
  const reason = await screen.findByTestId("glossary-pii-reason");
  mouseClick(reason);
  fireEvent.change(reason, { target: { value: "Locates a home" } });
}

async function saved() {
  mouseClick(screen.getByTestId("glossary-pii-apply"));
  await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
  expect(assignTag).toHaveBeenCalledWith({
    tagId: "pii",
    objectType: "term",
    termId: 48,
    reason: "Locates a home",
  });
}

beforeEach(() => vi.clearAllMocks());
afterEach(() => vi.restoreAllMocks());

describe("the pii toggle's reason form", () => {
  it("marks the term from the head", async () => {
    renderHead(false);
    expect(screen.queryByTestId("panel-actions-more")).toBeNull();
    mouseClick(screen.getByTestId("glossary-pii-toggle"));
    await giveReason();
    await saved();
  });

  it("marks the term from the (...) menu, which stays open for it", async () => {
    renderHead(true);
    const more = screen.getByTestId("panel-actions-more");
    mouseClick(more);
    const menu = within(screen.getByTestId("panel-actions-menu"));
    mouseClick(menu.getByTestId("glossary-pii-toggle"));
    await giveReason();
    expect(more).toHaveAttribute("aria-expanded", "true");
    expect(menu.getByTestId("glossary-pii-form")).toBeInTheDocument();
    await saved();
  });

  // The menu draws the toggle inside the label that names it, and the form with it: a browser
  // answers a click on the form's ground by pressing the toggle, which closes the form. jsdom does
  // not (it takes the dropdown's tabindex for a control), so what is read is whether the form
  // keeps the click from the label.
  it("keeps a click on its ground from the label it stands in, and leaves its controls theirs", async () => {
    renderHead(true);
    mouseClick(screen.getByTestId("panel-actions-more"));
    mouseClick(screen.getByTestId("glossary-pii-toggle"));
    const reason = await screen.findByTestId("glossary-pii-reason");
    const form = screen.getByTestId("glossary-pii-form");
    expect(form.closest("label")).not.toBeNull();
    const notPrevented = fireEvent.click;
    expect(notPrevented(form)).toBe(false);
    expect(notPrevented(reason)).toBe(true);
    expect(notPrevented(screen.getByTestId("glossary-pii-apply"))).toBe(true);
  });
});
