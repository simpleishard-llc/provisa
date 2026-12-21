// Copyright (c) 2026 Kenneth Stott
// Canary: 3d8e1b54-7c92-4f06-a3e5-0b6c9f27d481
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: My pins lists the person's pins from the server, grouped by kind; a query opens in its
// surface with the query loaded, a view, metric or report on its page; a pin the person can no
// longer open is shown unavailable and does not open; pins are renamed and removed.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router-dom";
import { render } from "../../test-utils/render";
import * as pinsApi from "../../api/pins";
import type { Pin } from "../../api/pins";

vi.mock("../../api/pins", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/pins")>()),
  fetchPins: vi.fn(),
  renamePin: vi.fn(),
  deletePin: vi.fn(),
}));
const fetchPins = vi.mocked(pinsApi.fetchPins);
const renamePin = vi.mocked(pinsApi.renamePin);
const deletePin = vi.mocked(pinsApi.deletePin);

import { MyPinsModal } from "../MyPinsModal";

const base = { createdAt: "2026-12-20T00:00:00Z", language: null, text: null, objectId: null };
const PINS: Pin[] = [
  { ...base, id: 1, kind: "view", label: "CTRs", objectId: "7", available: true, target: "v" },
  {
    ...base,
    id: 2,
    kind: "query",
    label: "Orders",
    language: "sql",
    text: "SELECT 1",
    available: true,
    target: null,
  },
  {
    ...base,
    id: 3,
    kind: "report",
    label: "Usage",
    objectId: "9",
    available: true,
    target: "usage_by_role",
  },
  { ...base, id: 4, kind: "metric", label: "Gone", objectId: "m", available: false, target: null },
];

function Where() {
  const location = useLocation();
  return (
    <div data-testid="where">{`${location.pathname}${location.search} ${JSON.stringify(location.state)}`}</div>
  );
}

function renderPins() {
  return render(
    <Routes>
      <Route path="/" element={<MyPinsModal onClose={() => {}} />} />
      <Route path="*" element={<Where />} />
    </Routes>,
    { initialEntries: ["/"] },
  );
}

describe("My pins", () => {
  beforeEach(() => {
    fetchPins.mockReset();
    renamePin.mockReset();
    deletePin.mockReset();
    fetchPins.mockResolvedValue({ pins: PINS });
  });

  it("lists the pins grouped by kind", async () => {
    renderPins();
    await screen.findByTestId("my-pin-1");
    const groups = Array.from(document.querySelectorAll('[data-testid^="my-pins-group-"]')).map(
      (g) => g.getAttribute("data-testid"),
    );
    expect(groups).toEqual([
      "my-pins-group-query",
      "my-pins-group-view",
      "my-pins-group-metric",
      "my-pins-group-report",
    ]);
    expect(within(screen.getByTestId("my-pins-group-query")).getByText("Orders")).toBeTruthy();
    expect(within(screen.getByTestId("my-pins-group-view")).getByText("CTRs")).toBeTruthy();
  });

  it("shows a pin the person can no longer open as unavailable, and does not open it", async () => {
    renderPins();
    await screen.findByTestId("my-pin-4");
    expect(screen.getByTestId("my-pin-unavailable-4")).toHaveTextContent("Unavailable");
    expect(screen.queryByTestId("my-pin-open-4")).toBeNull();
    expect(screen.queryByTestId("my-pin-unavailable-1")).toBeNull();
  });

  it("opens a query in its surface with the query loaded", async () => {
    renderPins();
    fireEvent.click(await screen.findByTestId("my-pin-open-2"));
    expect(await screen.findByTestId("where")).toHaveTextContent(
      `/sql ${JSON.stringify({ sql: "SELECT 1" })}`,
    );
  });

  it("opens a view and a report on their pages", async () => {
    const { unmount } = renderPins();
    fireEvent.click(await screen.findByTestId("my-pin-open-1"));
    expect(await screen.findByTestId("where")).toHaveTextContent("/views?table=7");
    unmount();
    renderPins();
    fireEvent.click(await screen.findByTestId("my-pin-open-3"));
    expect(await screen.findByTestId("where")).toHaveTextContent(
      "/admin/reports?report=usage_by_role",
    );
  });

  it("renames a pin", async () => {
    renamePin.mockResolvedValue({ ...PINS[1], label: "By region" });
    renderPins();
    fireEvent.click(await screen.findByTestId("my-pin-rename-2"));
    const input = await screen.findByTestId("pin-rename-input");
    fireEvent.change(input, { target: { value: "By region" } });
    fireEvent.click(screen.getByTestId("pin-rename-save"));
    await waitFor(() => expect(renamePin).toHaveBeenCalledWith(2, "By region"));
    expect(await within(screen.getByTestId("my-pin-2")).findByText("By region")).toBeTruthy();
  });

  it("an empty label does not disable Save: Save marks the field required and renames nothing", async () => {
    renderPins();
    fireEvent.click(await screen.findByTestId("my-pin-rename-2"));
    const input = await screen.findByTestId("pin-rename-input");
    fireEvent.change(input, { target: { value: "  " } });
    const save = screen.getByTestId("pin-rename-save");
    expect(save).not.toBeDisabled();
    fireEvent.click(save);
    expect(await screen.findByText("Required")).toBeTruthy();
    expect(input).toHaveAttribute("required");
    expect(renamePin).not.toHaveBeenCalled();
  });

  it("removes a pin", async () => {
    deletePin.mockResolvedValue({ deleted: 2 });
    renderPins();
    fireEvent.click(await screen.findByTestId("my-pin-remove-2"));
    await waitFor(() => expect(deletePin).toHaveBeenCalledWith(2));
    await waitFor(() => expect(screen.queryByTestId("my-pin-2")).toBeNull());
  });

  it("says so when nothing is pinned", async () => {
    fetchPins.mockResolvedValue({ pins: [] });
    renderPins();
    expect(await screen.findByTestId("my-pins-empty")).toBeTruthy();
  });

  it("offers SQL Explorer, where queries are pinned, when nothing is pinned", async () => {
    fetchPins.mockResolvedValue({ pins: [] });
    renderPins();
    fireEvent.click(await screen.findByTestId("my-pins-empty-action"));
    expect(await screen.findByTestId("where")).toHaveTextContent("/sql");
  });
});
