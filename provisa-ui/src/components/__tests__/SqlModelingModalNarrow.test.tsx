// Copyright (c) 2026 Kenneth Stott
// Canary: f01ba01c-3cc1-4860-ab4a-13b9545df877
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-24, POLLY LEAVES THE PAGE ITS ROOM): the SQL modeling dialog folds its
// schema pane while it is narrow, with a control that opens it. jsdom lays nothing out, so the
// body's width is given here; e2e/dialogs-beside-polly.spec.ts measures the controls in a browser.

import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { act, fireEvent, render, screen } from "../../test-utils/render";
import i18n from "../../i18n";
import { setStored } from "../../lib/browserStorage";

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({ actingRoles: "analyst" }),
}));
vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useRoles: () => ({ roles: [{ id: "analyst" }] }),
  useDomains: () => ({ domains: [] }),
}));

import { SqlModelingModal } from "../SqlModelingModal";

let bodyWidth = 0;
const observers = new Set<() => void>();
class WidthObserver {
  private readonly changed: () => void;
  constructor(changed: ResizeObserverCallback) {
    this.changed = () => changed([], this as unknown as ResizeObserver);
  }
  observe() {
    observers.add(this.changed);
  }
  unobserve() {}
  disconnect() {
    observers.delete(this.changed);
  }
}

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal("ResizeObserver", WidthObserver);
  vi.spyOn(Element.prototype, "clientWidth", "get").mockImplementation(function (this: Element) {
    return this.getAttribute("data-testid") === "sql-modeling-body" ? bodyWidth : 0;
  });
});
afterEach(() => {
  observers.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function modalAt(width: number) {
  bodyWidth = width;
  render(<SqlModelingModal tables={[]} existingRels={[]} onClose={() => {}} />);
}

function resizeTo(width: number) {
  bodyWidth = width;
  act(() => observers.forEach((changed) => changed()));
}

/** What the pane's control does next: it says "expand" while the pane is folded. */
const control = () => screen.getByTestId("schema-sidebar-toggle");
const folded = () => control().getAttribute("aria-label") === i18n.t("schemaSidebar.expand");
const paneWidth = () =>
  parseFloat((control().parentElement?.querySelector("div") as HTMLElement).style.width);

describe("SqlModelingModal's schema pane in a narrow dialog", () => {
  it("is folded while the dialog is narrow, and its control opens it", () => {
    modalAt(352);
    expect(folded()).toBe(true);
    expect(paneWidth()).toBe(0);
    fireEvent.click(control());
    expect(folded()).toBe(false);
    // Its least width, so the controls beside it keep the rest.
    expect(paneWidth()).toBe(160);
  });

  it("folds as Polly narrows the dialog and comes back with the room", () => {
    modalAt(1152);
    expect(folded()).toBe(false);
    resizeTo(352);
    expect(folded()).toBe(true);
    resizeTo(1152);
    expect(folded()).toBe(false);
  });

  it("stays closed in a wide dialog once the reader closed it", () => {
    modalAt(1152);
    fireEvent.click(control());
    resizeTo(352);
    fireEvent.click(control());
    expect(folded()).toBe(false);
    resizeTo(1152);
    expect(folded()).toBe(true);
  });

  it("is drawn no wider than leaves the controls their room, and keeps the width chosen", () => {
    setStored("provisa.sqlModeling.schemaWidth", "640");
    modalAt(780);
    expect(paneWidth()).toBeLessThanOrEqual(780 - 320);
    resizeTo(1700);
    expect(paneWidth()).toBe(640);
  });

  it("is open where nothing has been laid out", () => {
    modalAt(0);
    expect(folded()).toBe(false);
    expect(paneWidth()).toBe(210);
  });
});
