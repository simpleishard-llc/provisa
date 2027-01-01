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
import { notifications } from "@mantine/notifications";
import * as favoritesApi from "../../api/favorites";

const auth = vi.hoisted(() => ({ authEnabled: true }));
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ authEnabled: auth.authEnabled }),
}));
vi.mock("../../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/favorites")>()),
  createFavorite: vi.fn(),
  deleteFavorite: vi.fn(async (id: number) => ({ deleted: id })),
  fetchFavorites: vi.fn(async () => ({ favorites: [] as unknown[] })),
}));
const createFavorite = vi.mocked(favoritesApi.createFavorite);
const deleteFavorite = vi.mocked(favoritesApi.deleteFavorite);
const fetchFavorites = vi.mocked(favoritesApi.fetchFavorites);
const VIEW: favoritesApi.Favorite = {
  id: 1,
  kind: "view",
  label: "CTRs",
  language: null,
  text: null,
  objectId: "7",
  createdAt: "2026-12-20T00:00:00Z",
  available: true,
  target: "view_ctr_required",
};
const OTHER = { ...VIEW, id: 2, objectId: "8" };

import { FavoriteButton } from "../FavoriteButton";

const Star = ({ objectId }: { objectId: string }) => (
  <FavoriteButton label="CTRs" target={{ kind: "view", objectId }} data-testid="favorite" />
);

/** The star, once the favorites are read. */
const ready = async () => {
  const button = screen.getByTestId("favorite");
  await waitFor(() => expect(button).toBeEnabled());
  return button;
};

describe("FavoriteButton", () => {
  beforeEach(() => {
    auth.authEnabled = true;
    createFavorite.mockReset();
    deleteFavorite.mockClear();
    fetchFavorites.mockReset();
    fetchFavorites.mockResolvedValue({ favorites: [] });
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
    const button = await ready();
    expect(button.querySelector("svg.lucide-star")).toBeTruthy();
    expect(button).toHaveAttribute("aria-label", "Add to favorites");
    fireEvent.click(button);
    await waitFor(() =>
      expect(createFavorite).toHaveBeenCalledWith("CTRs", { kind: "view", objectId: "7" }),
    );
  });

  it("is filled in for an item in the favorites, and a press takes every copy out", async () => {
    // One kept twice before the server kept each once.
    fetchFavorites.mockResolvedValueOnce({ favorites: [VIEW, OTHER, { ...VIEW, id: 3 }] });
    render(<Star objectId="7" />);
    const button = await ready();
    await waitFor(() => expect(button).toHaveAttribute("data-filled", "true"));
    expect(button).toHaveAccessibleName("Remove from favorites");
    expect(button.querySelector("svg.lucide-star")).toHaveAttribute("fill", "currentColor");
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute("data-filled", "false"));
    expect(deleteFavorite.mock.calls).toEqual([[1], [3]]);
    expect(createFavorite).not.toHaveBeenCalled();
    expect(button).toHaveAccessibleName("Add to favorites");
  });

  it("is hollow for an item that is not in them, and filled in once kept", async () => {
    fetchFavorites.mockResolvedValueOnce({ favorites: [OTHER] });
    createFavorite.mockResolvedValue(VIEW);
    render(<Star objectId="7" />);
    const button = await ready();
    expect(button).toHaveAttribute("data-filled", "false");
    expect(button.querySelector("svg.lucide-star")).toHaveAttribute("fill", "none");
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute("data-filled", "true"));
  });

  it("knows a query by its language and its text, but for the space around it", async () => {
    const query = { ...VIEW, kind: "query", objectId: null, language: "sql", text: "select 1\n" };
    fetchFavorites.mockResolvedValue({ favorites: [query as favoritesApi.Favorite] });
    const star = (language: "sql" | "graphql", text: string) => (
      <FavoriteButton label="Q" target={{ kind: "query", language, text }} data-testid="favorite" />
    );
    const { rerender } = render(star("sql", " select 1"));
    const button = await ready();
    await waitFor(() => expect(button).toHaveAttribute("data-filled", "true"));
    rerender(star("sql", "select 2"));
    await waitFor(() => expect(button).toHaveAttribute("data-filled", "false"));
    rerender(star("graphql", "select 1"));
    await waitFor(() => expect(button).toHaveAttribute("data-filled", "false"));
  });

  it("does nothing until the favorites are read", async () => {
    let read = (_: { favorites: favoritesApi.Favorite[] }) => {};
    fetchFavorites.mockReturnValueOnce(new Promise((resolve) => (read = resolve)));
    render(<Star objectId="7" />);
    expect(screen.getByTestId("favorite")).toBeDisabled();
    read({ favorites: [VIEW] });
    const button = await ready();
    await waitFor(() => expect(button).toHaveAttribute("data-filled", "true"));
  });

  it("says why the favorites were not read, and keeps nothing", async () => {
    fetchFavorites.mockRejectedValueOnce(new Error("Database unavailable"));
    const said = vi.spyOn(notifications, "show");
    render(<Star objectId="7" />);
    fireEvent.click(await ready());
    await waitFor(() =>
      expect(said).toHaveBeenCalledWith({ color: "red", message: "Database unavailable" }),
    );
    expect(createFavorite).not.toHaveBeenCalled();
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
    fireEvent.click(await ready());
    await waitFor(() =>
      expect(createFavorite).toHaveBeenCalledWith("Q", {
        kind: "query",
        language: "sql",
        text: "select 1",
      }),
    );
  });
});
