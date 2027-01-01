// Copyright (c) 2026 Kenneth Stott
// Canary: 5f0c2e98-4b17-4d63-8a29-c1e7b3f54a62
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: SQL Explorer's star keeps its statement in Favorites, as a SQL query under its tab's title.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { renderWithProviders } from "../../../test-utils/render";
import * as favoritesApi from "../../../api/favorites";
import { SqlEditorPanel } from "../SqlEditorPanel";
import type { SqlTab } from "../types";

const auth = vi.hoisted(() => ({ authEnabled: true }));
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ authEnabled: auth.authEnabled }),
}));
vi.mock("../../../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/favorites")>()),
  createFavorite: vi.fn(),
  fetchFavorites: vi.fn(async () => ({ favorites: [] as unknown[] })),
}));
const createFavorite = vi.mocked(favoritesApi.createFavorite);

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

describe("keeping in SQL Explorer", () => {
  beforeEach(() => {
    auth.authEnabled = true;
    createFavorite.mockReset();
  });

  it("keeps the statement with sign-in off, for the dev's Favorites", async () => {
    // REQ-2425 amended 2026-12-21: the server keeps it under the dev identity.
    auth.authEnabled = false;
    createFavorite.mockResolvedValue({
      id: 1,
      kind: "query",
      label: "Orders by region",
      language: "sql",
      text: "select 1",
      objectId: null,
      createdAt: "2026-12-21T00:00:00Z",
      available: true,
      target: null,
    });
    renderWithProviders(<SqlEditorPanel {...props} sqlText="select 1" />);
    await waitFor(() => expect(screen.getByTestId("sql-favorite")).toBeEnabled());
    fireEvent.click(screen.getByTestId("sql-favorite"));
    await waitFor(() =>
      expect(createFavorite).toHaveBeenCalledWith("Orders by region", {
        kind: "query",
        language: "sql",
        text: "select 1",
      }),
    );
  });

  it("keeps the statement as a SQL query under its tab's title", async () => {
    createFavorite.mockResolvedValue({
      id: 1,
      kind: "query",
      label: "Orders by region",
      language: "sql",
      text: "select region from sales.orders",
      objectId: null,
      createdAt: "2026-12-20T00:00:00Z",
      available: true,
      target: null,
    });
    renderWithProviders(<SqlEditorPanel {...props} sqlText="select region from sales.orders" />);
    await waitFor(() => expect(screen.getByTestId("sql-favorite")).toBeEnabled());
    fireEvent.click(screen.getByTestId("sql-favorite"));
    await waitFor(() =>
      expect(createFavorite).toHaveBeenCalledWith("Orders by region", {
        kind: "query",
        language: "sql",
        text: "select region from sales.orders",
      }),
    );
  });

  it("checks an empty statement on the press: marks the editor, focuses it, keeps nothing", () => {
    renderWithProviders(<SqlEditorPanel {...props} sqlText="  " />);
    const star = screen.getByTestId("sql-favorite");
    expect(star).toBeEnabled();
    expect(screen.queryByText("Required")).toBeNull();
    fireEvent.click(star);
    expect(createFavorite).not.toHaveBeenCalled();
    expect(screen.getByText("Required")).toBeInTheDocument();
    expect(document.querySelector(".sql-editor-input .cm-content")).toHaveFocus();
  });
});
