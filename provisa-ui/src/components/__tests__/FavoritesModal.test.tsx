// Copyright (c) 2026 Kenneth Stott
// Canary: 3d8e1b54-7c92-4f06-a3e5-0b6c9f27d481
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: Favorites lists the person's favorites from the server, grouped by kind; a query
// opens in its surface with the query loaded, a view, metric or report on its page; a favorite the
// person can no longer open is shown unavailable and does not open; favorites are renamed and
// removed.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router-dom";
import { render } from "../../test-utils/render";
import * as favoritesApi from "../../api/favorites";
import type { Favorite } from "../../api/favorites";

vi.mock("../../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/favorites")>()),
  fetchFavorites: vi.fn(),
  renameFavorite: vi.fn(),
  deleteFavorite: vi.fn(),
}));
const fetchFavorites = vi.mocked(favoritesApi.fetchFavorites);
const renameFavorite = vi.mocked(favoritesApi.renameFavorite);
const deleteFavorite = vi.mocked(favoritesApi.deleteFavorite);

const auth = vi.hoisted(() => ({ capabilities: [] as string[] }));
vi.mock("../../context/AuthContext", () => ({ useAuth: () => auth }));

import { FavoritesModal } from "../FavoritesModal";

const base = { createdAt: "2026-12-20T00:00:00Z", language: null, text: null, objectId: null };
const FAVORITES: Favorite[] = [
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

function renderFavorites() {
  return render(
    <Routes>
      <Route path="/" element={<FavoritesModal onClose={() => {}} />} />
      <Route path="*" element={<Where />} />
    </Routes>,
    { initialEntries: ["/"] },
  );
}

describe("Favorites", () => {
  beforeEach(() => {
    fetchFavorites.mockReset();
    renameFavorite.mockReset();
    deleteFavorite.mockReset();
    fetchFavorites.mockResolvedValue({ favorites: FAVORITES });
  });

  it("lists the favorites grouped by kind", async () => {
    renderFavorites();
    await screen.findByTestId("favorite-1");
    const groups = Array.from(document.querySelectorAll('[data-testid^="favorites-group-"]')).map(
      (g) => g.getAttribute("data-testid"),
    );
    expect(groups).toEqual([
      "favorites-group-query",
      "favorites-group-view",
      "favorites-group-metric",
      "favorites-group-report",
    ]);
    expect(within(screen.getByTestId("favorites-group-query")).getByText("Orders")).toBeTruthy();
    expect(within(screen.getByTestId("favorites-group-view")).getByText("CTRs")).toBeTruthy();
  });

  it("shows a favorite the person can no longer open as unavailable, and does not open it", async () => {
    renderFavorites();
    await screen.findByTestId("favorite-4");
    expect(screen.getByTestId("favorite-unavailable-4")).toHaveTextContent("Unavailable");
    expect(screen.queryByTestId("favorite-open-4")).toBeNull();
    expect(screen.queryByTestId("favorite-unavailable-1")).toBeNull();
  });

  it("opens a query in its surface with the query loaded", async () => {
    renderFavorites();
    fireEvent.click(await screen.findByTestId("favorite-open-2"));
    expect(await screen.findByTestId("where")).toHaveTextContent(
      `/sql ${JSON.stringify({ sql: "SELECT 1" })}`,
    );
  });

  it.each([
    ["cypher", "/graph", "MATCH (n:Orders) RETURN n"],
    ["sparql", "/sparql", "SELECT ?s WHERE { ?s a :Order }"],
  ] as const)("opens a %s query on %s, loaded and not run", async (language, route, text) => {
    fetchFavorites.mockResolvedValue({ favorites: [{ ...FAVORITES[1], language, text }] });
    renderFavorites();
    fireEvent.click(await screen.findByTestId("favorite-open-2"));
    expect(await screen.findByTestId("where")).toHaveTextContent(
      `${route} ${JSON.stringify({ query: text, hold: "favorite" })}`,
    );
  });

  it("opens a view and a report on their pages", async () => {
    const { unmount } = renderFavorites();
    fireEvent.click(await screen.findByTestId("favorite-open-1"));
    expect(await screen.findByTestId("where")).toHaveTextContent("/views?table=7");
    unmount();
    renderFavorites();
    fireEvent.click(await screen.findByTestId("favorite-open-3"));
    expect(await screen.findByTestId("where")).toHaveTextContent(
      "/admin/reports?report=usage_by_role",
    );
  });

  it.each([
    ["create_view", "/metrics?metric=revenue"],
    ["glossary_read", "/context/metrics?metric=revenue"],
  ])("opens a metric on the Metrics page %s opens", async (capability, href) => {
    auth.capabilities = [capability];
    const metric = { ...FAVORITES[3], objectId: "revenue", target: "revenue", available: true };
    fetchFavorites.mockResolvedValue({ favorites: [metric] });
    renderFavorites();
    fireEvent.click(await screen.findByTestId("favorite-open-4"));
    expect(await screen.findByTestId("where")).toHaveTextContent(href);
  });

  it.each([
    ["tables", "/tables?view=erd&favorite=5"],
    ["relationships", "/relationships?view=erd&favorite=5"],
    ["views", "/views?view=erd&favorite=5"],
    ["schema", "/schema?favorite=5"],
    ["ontology", "/context/ontology?favorite=5"],
    ["product-map", "/data-products?favorite=5"],
    ["term:14", "/context/ontology?term=14&favorite=5"],
    ["p:c360", "/data-products?product=c360&favorite=5"],
    ["entities", "/context/entities?view=erd&favorite=5"],
  ])("opens a diagram, listed under Diagrams, on the page of %s", async (objectId, href) => {
    fetchFavorites.mockResolvedValue({
      favorites: [
        {
          ...base,
          id: 5,
          kind: "diagram",
          label: "Orders",
          objectId,
          available: true,
          target: null,
        },
      ],
    });
    renderFavorites();
    const group = await screen.findByTestId("favorites-group-diagram");
    expect(within(group).getByText("Diagrams")).toBeTruthy();
    fireEvent.click(screen.getByTestId("favorite-open-5"));
    expect(await screen.findByTestId("where")).toHaveTextContent(`${href} {"favoriteOpened":`);
  });

  it("renames a favorite", async () => {
    renameFavorite.mockResolvedValue({ ...FAVORITES[1], label: "By region" });
    renderFavorites();
    fireEvent.click(await screen.findByTestId("favorite-rename-2"));
    const input = await screen.findByTestId("favorite-rename-input");
    fireEvent.change(input, { target: { value: "By region" } });
    fireEvent.click(screen.getByTestId("favorite-rename-save"));
    await waitFor(() => expect(renameFavorite).toHaveBeenCalledWith(2, "By region"));
    expect(await within(screen.getByTestId("favorite-2")).findByText("By region")).toBeTruthy();
  });

  it("an empty label does not disable Save: Save marks the field required and renames nothing", async () => {
    renderFavorites();
    fireEvent.click(await screen.findByTestId("favorite-rename-2"));
    const input = await screen.findByTestId("favorite-rename-input");
    fireEvent.change(input, { target: { value: "  " } });
    const save = screen.getByTestId("favorite-rename-save");
    expect(save).not.toBeDisabled();
    fireEvent.click(save);
    expect(await screen.findByText("Required")).toBeTruthy();
    expect(input).toHaveAttribute("required");
    expect(renameFavorite).not.toHaveBeenCalled();
  });

  it("removes a favorite", async () => {
    deleteFavorite.mockResolvedValue({ deleted: 2 });
    renderFavorites();
    fireEvent.click(await screen.findByTestId("favorite-remove-2"));
    await waitFor(() => expect(deleteFavorite).toHaveBeenCalledWith(2));
    await waitFor(() => expect(screen.queryByTestId("favorite-2")).toBeNull());
  });

  it("names every place that has a star, with no button, when nothing is kept", async () => {
    // REQ-2277 rule 16, amended 2026-12-30.
    fetchFavorites.mockResolvedValue({ favorites: [] });
    renderFavorites();
    const empty = await screen.findByTestId("favorites-empty");
    for (const place of ["SQL Explorer", "Cypher", "SPARQL", "diagram"])
      expect(empty).toHaveTextContent(place);
    expect(within(empty).queryByRole("button")).toBeNull();
  });
});
