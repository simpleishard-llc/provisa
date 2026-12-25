// Copyright (c) 2026 Kenneth Stott
// Canary: 7a2f9c63-0d41-4e85-b1c7-5e98d2a4f016
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: the one star keeps the current item in the person's favorites on the server, under its
// label; with nothing to keep its press says so to the page (REQ-1968). Where nobody signs in it shows and keeps too: the server
// keeps those favorites under the dev identity (amended 2026-12-21).

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { render } from "../../test-utils/render";
import * as favoritesApi from "../../api/favorites";

const auth = vi.hoisted(() => ({ authEnabled: true }));
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ authEnabled: auth.authEnabled }),
}));
vi.mock("../../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/favorites")>()),
  createFavorite: vi.fn(),
}));
const createFavorite = vi.mocked(favoritesApi.createFavorite);

import { FavoriteButton } from "../FavoriteButton";

describe("FavoriteButton", () => {
  beforeEach(() => {
    auth.authEnabled = true;
    createFavorite.mockReset();
  });

  it("keeps the item under its label", async () => {
    createFavorite.mockResolvedValue({
      id: 1,
      kind: "view",
      label: "CTRs",
      language: null,
      text: null,
      objectId: "7",
      createdAt: "2026-12-20T00:00:00Z",
      available: true,
      target: "view_ctr_required",
    });
    render(
      <FavoriteButton
        label="CTRs"
        target={{ kind: "view", objectId: "7" }}
        data-testid="favorite"
      />,
    );
    const button = screen.getByTestId("favorite");
    expect(button.querySelector("svg.lucide-star")).toBeTruthy();
    expect(button).toHaveAttribute("aria-label", "Add to favorites");
    fireEvent.click(button);
    await waitFor(() =>
      expect(createFavorite).toHaveBeenCalledWith("CTRs", { kind: "view", objectId: "7" }),
    );
  });

  it("reads a target given as a function at the press", async () => {
    createFavorite.mockResolvedValue({} as favoritesApi.Favorite);
    let objectId = "7";
    render(
      <FavoriteButton
        label="CTRs"
        target={() => ({ kind: "view", objectId })}
        data-testid="favorite"
      />,
    );
    objectId = "8";
    fireEvent.click(screen.getByTestId("favorite"));
    await waitFor(() =>
      expect(createFavorite).toHaveBeenCalledWith("CTRs", { kind: "view", objectId: "8" }),
    );
  });

  it("checks on the press with nothing to keep, and keeps nothing", () => {
    const onMissing = vi.fn();
    render(
      <FavoriteButton label="Query 1" target={null} onMissing={onMissing} data-testid="favorite" />,
    );
    const button = screen.getByTestId("favorite");
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(onMissing).toHaveBeenCalledTimes(1);
    expect(createFavorite).not.toHaveBeenCalled();
  });

  it("is shown and keeps where nobody signs in", async () => {
    // REQ-2425 amended 2026-12-21: with sign-in off the dev keeps favorites (the server names them dev).
    auth.authEnabled = false;
    createFavorite.mockResolvedValue({
      id: 2,
      kind: "query",
      label: "Q",
      language: "sql",
      text: "select 1",
      objectId: null,
      createdAt: "2026-12-21T00:00:00Z",
      available: true,
      target: null,
    });
    render(
      <FavoriteButton
        label="Q"
        target={{ kind: "query", language: "sql", text: "select 1" }}
        data-testid="favorite"
      />,
    );
    fireEvent.click(screen.getByTestId("favorite"));
    await waitFor(() =>
      expect(createFavorite).toHaveBeenCalledWith("Q", {
        kind: "query",
        language: "sql",
        text: "select 1",
      }),
    );
  });
});
