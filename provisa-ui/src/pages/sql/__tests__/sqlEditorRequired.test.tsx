// Copyright (c) 2026 Kenneth Stott
// Canary: 0c788398-c7d4-4fce-857b-5c8190532c0c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1968, REQ-2277 rule 2: no action of the SQL editor is disabled by an empty statement. Its press
// marks the editor required, puts the cursor in it and does nothing else. The NL box is held to the
// same rule by Generate and Enter.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { renderWithProviders } from "../../../test-utils/render";
import * as adminApi from "../../../api/admin";
import type { RegisteredTable } from "../../../types/admin";
import { SqlEditorPanel } from "../SqlEditorPanel";
import type { SqlTab } from "../types";

vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  nlToSql: vi.fn(),
}));
const nlToSql = vi.mocked(adminApi.nlToSql);

const noop = () => {};
const TAB = { id: "t1", title: "Orders by region" } as SqlTab;
const props = {
  tabs: [TAB],
  activeTabId: "t1",
  switchTab: noop,
  addTab: noop,
  closeTab: noop,
  renameTab: noop,
  nlText: "",
  setNlText: noop,
  nlLoading: false,
  setNlLoading: noop,
  nlError: "",
  setNlError: noop,
  setSqlText: noop,
  role: "analyst",
  sqlExtensions: [],
  outside: [],
  outsideError: null,
  editorViewRef: { current: null },
  copied: false,
  handleCopy: noop,
  running: false,
  handleRun: noop,
  handleStop: noop,
  handleAnalyze: noop,
  analyzeChoices: null,
  chooseAnalyze: noop,
  dismissAnalyzeChoices: noop,
  analyzing: false,
  sampleMode: "first" as const,
  setSampleMode: noop,
  sampleSize: 100,
  setSampleSize: noop,
  roles: ["analyst"],
  allRoles: null,
  setRole: noop,
  asOf: null,
  setAsOf: noop,
  asRecorded: null,
  setAsRecorded: noop,
  timesOffered: { asOf: false, asRecorded: false },
  boundParams: [],
  viewTable: null,
  viewSaving: false,
  setViewSaving: noop,
  updateTable: async () => ({ success: true, message: "" }),
  onViewSaved: noop,
  canCreateView: false,
  canRequestView: false,
  onOpenViewModal: noop,
};

const acted = {
  handleRun: vi.fn(),
  handleAnalyze: vi.fn(),
  handleCopy: vi.fn(),
  setSqlText: vi.fn(),
  setViewSaving: vi.fn(),
  updateTable: vi.fn(async () => ({ success: true, message: "" })),
  onOpenViewModal: vi.fn(),
};
const view = { tableName: "v_orders", version: 1, columns: [] } as unknown as RegisteredTable;
const all = { ...props, ...acted, viewTable: view, canCreateView: true };
const editor = () => document.querySelector(".sql-editor-input .cm-content");

describe("the SQL editor's actions on an empty statement", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it.each([
    ["sql-analyze", acted.handleAnalyze],
    ["sql-copy", acted.handleCopy],
    ["sql-prettify", acted.setSqlText],
    ["sql-update-view", acted.updateTable],
    ["sql-open-view-modal", acted.onOpenViewModal],
  ])("%s marks the editor, focuses it and does nothing else", (testId, action) => {
    renderWithProviders(<SqlEditorPanel {...all} sqlText=" " />);
    const button = screen.getByTestId(testId);
    expect(button).toBeEnabled();
    expect(screen.queryByText("Required")).toBeNull();
    fireEvent.click(button);
    expect(screen.getByText("Required")).toBeInTheDocument();
    expect(editor()).toHaveFocus();
    expect(action).not.toHaveBeenCalled();
    expect(acted.setViewSaving).not.toHaveBeenCalled();
  });

  it("Run marks the editor and focuses it; the page says there is no query", () => {
    renderWithProviders(<SqlEditorPanel {...all} sqlText="" />);
    fireEvent.click(screen.getByTestId("sql-run"));
    expect(screen.getByText("Required")).toBeInTheDocument();
    expect(editor()).toHaveFocus();
    expect(acted.handleRun).toHaveBeenCalledTimes(1);
  });

  it("each acts on a typed statement, and marks nothing", async () => {
    renderWithProviders(<SqlEditorPanel {...all} sqlText="select 1" />);
    for (const id of ["sql-run", "sql-analyze", "sql-copy", "sql-prettify", "sql-open-view-modal"])
      fireEvent.click(screen.getByTestId(id));
    fireEvent.click(screen.getByTestId("sql-update-view"));
    await waitFor(() => expect(acted.updateTable).toHaveBeenCalledTimes(1));
    for (const action of [
      acted.handleRun,
      acted.handleAnalyze,
      acted.handleCopy,
      acted.setSqlText,
      acted.onOpenViewModal,
    ])
      expect(action).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("Required")).toBeNull();
  });

  it("another tab's empty editor starts unmarked", () => {
    const tabs = [TAB, { id: "t2", title: "Query 2" } as SqlTab];
    const { rerender } = renderWithProviders(<SqlEditorPanel {...all} tabs={tabs} sqlText="" />);
    fireEvent.click(screen.getByTestId("sql-run"));
    expect(screen.getByText("Required")).toBeInTheDocument();
    rerender(<SqlEditorPanel {...all} tabs={tabs} activeTabId="t2" sqlText="" />);
    expect(screen.queryByText("Required")).toBeNull();
  });
});

describe("Generate on an empty NL box", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it.each([
    ["the button", () => fireEvent.click(screen.getByTestId("sql-nl-generate"))],
    ["Enter", () => fireEvent.keyDown(screen.getByTestId("sql-nl-input"), { key: "Enter" })],
  ])("%s marks the box, focuses it and asks nothing", (_name, press) => {
    // The statement is not what Generate needs: only the box is marked.
    renderWithProviders(<SqlEditorPanel {...all} sqlText="" />);
    expect(screen.getByTestId("sql-nl-generate")).toBeEnabled();
    press();
    expect(screen.getAllByText("Required")).toHaveLength(1);
    expect(screen.getByTestId("sql-nl-input")).toHaveFocus();
    expect(nlToSql).not.toHaveBeenCalled();
  });
});
