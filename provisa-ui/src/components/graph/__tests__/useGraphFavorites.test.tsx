// Copyright (c) 2026 Kenneth Stott
// Canary: a84d17c3-6b20-4e9f-b5d8-07f3e1c92b64
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425, REQ-779, REQ-782, REQ-783: the graph page's star and Favorites tab read and write the
// person's one list on the server, narrowed to the page's language; what one place changes, the
// others show.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { Notifications } from "@mantine/notifications";
import { render } from "../../../test-utils/render";
import * as api from "../../../api/favorites";
import type { Favorite } from "../../../api/favorites";
import { useFavorites } from "../../../hooks/useFavorites";
import { useGraphFavorites } from "../useGraphFavorites";

vi.mock("../../../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/favorites")>()),
  fetchFavorites: vi.fn(),
  createFavorite: vi.fn(),
  renameFavorite: vi.fn(),
  deleteFavorite: vi.fn(),
}));
const fetchFavorites = vi.mocked(api.fetchFavorites);
const createFavorite = vi.mocked(api.createFavorite);
const renameFavorite = vi.mocked(api.renameFavorite);
const deleteFavorite = vi.mocked(api.deleteFavorite);

const favorite = (id: number, language: "cypher" | "sparql" | "sql", text: string): Favorite => ({
  id,
  kind: "query",
  label: `F${id}`,
  language,
  text,
  objectId: null,
  createdAt: "2026-12-23T00:00:00Z",
  available: true,
  target: null,
});

const QUERY = "MATCH (n:Orders) RETURN n";

function Page() {
  const f = useGraphFavorites("cypher");
  return (
    <>
      <div data-testid="tab">{f.favorites?.map((x) => x.label).join(",") ?? "unread"}</div>
      <div data-testid="error">{f.error}</div>
      <button
        data-testid="star"
        disabled={!f.ready}
        aria-pressed={f.isFavorited(QUERY)}
        onClick={() => void f.toggle(` ${QUERY} `)}
      />
      <button data-testid="rename" onClick={() => void f.rename(1, "Renamed")} />
      <button data-testid="remove" onClick={() => void f.remove(1)} />
    </>
  );
}

/** Another place that shows the list, as the Favorites dialog does over the page. */
function Dialog() {
  const { favorites } = useFavorites();
  return <div data-testid="dialog">{favorites?.map((x) => x.label).join(",")}</div>;
}

const star = () => screen.getByTestId("star");

describe("the graph page's favorites", () => {
  beforeEach(() => {
    localStorage.clear();
    for (const mock of [fetchFavorites, createFavorite, renameFavorite, deleteFavorite])
      mock.mockReset();
    fetchFavorites.mockResolvedValue({
      favorites: [
        favorite(1, "cypher", "MATCH (a:A) RETURN a"),
        favorite(2, "sql", QUERY),
        favorite(3, "sparql", "ASK { ?s ?p ?o }"),
      ],
    });
  });

  it("shows its language's favorites alone; one in another language does not fill the star", async () => {
    render(<Page />);
    expect(star()).toBeDisabled();
    await waitFor(() => expect(screen.getByTestId("tab")).toHaveTextContent(/^F1$/));
    await waitFor(() => expect(star()).toBeEnabled());
    expect(star()).toHaveAttribute("aria-pressed", "false");
  });

  it("the star keeps the query on the server, then removes it, and the dialog follows", async () => {
    createFavorite.mockResolvedValue(favorite(4, "cypher", QUERY));
    deleteFavorite.mockResolvedValue({ deleted: 4 });
    render(
      <>
        <Page />
        <Dialog />
      </>,
    );
    await waitFor(() => expect(star()).toBeEnabled());
    fireEvent.click(star());
    await waitFor(() => expect(star()).toHaveAttribute("aria-pressed", "true"));
    expect(createFavorite).toHaveBeenCalledWith(QUERY, {
      kind: "query",
      language: "cypher",
      text: QUERY,
    });
    expect(screen.getByTestId("dialog")).toHaveTextContent("F1,F2,F3,F4");
    await waitFor(() => expect(star()).toBeEnabled());
    fireEvent.click(star());
    await waitFor(() => expect(star()).toHaveAttribute("aria-pressed", "false"));
    expect(deleteFavorite).toHaveBeenCalledWith(4);
    expect(screen.getByTestId("dialog")).toHaveTextContent("F1,F2,F3");
  });

  it("renames and removes on the server", async () => {
    renameFavorite.mockResolvedValue({ ...favorite(1, "cypher", "x"), label: "Renamed" });
    deleteFavorite.mockResolvedValue({ deleted: 1 });
    render(<Page />);
    await waitFor(() => expect(screen.getByTestId("tab")).toHaveTextContent("F1"));
    fireEvent.click(screen.getByTestId("rename"));
    await waitFor(() => expect(screen.getByTestId("tab")).toHaveTextContent("Renamed"));
    expect(renameFavorite).toHaveBeenCalledWith(1, "Renamed");
    fireEvent.click(screen.getByTestId("remove"));
    await waitFor(() => expect(screen.getByTestId("tab")).toBeEmptyDOMElement());
  });

  it("a favorite the server refuses to remove stays, and the refusal is shown", async () => {
    deleteFavorite.mockRejectedValue(new Error("refused here"));
    render(
      <>
        <Notifications />
        <Page />
      </>,
    );
    await waitFor(() => expect(screen.getByTestId("tab")).toHaveTextContent("F1"));
    fireEvent.click(screen.getByTestId("remove"));
    expect(await screen.findByText("refused here")).toBeTruthy();
    expect(screen.getByTestId("tab")).toHaveTextContent("F1");
  });

  it("says why the list was not read, and the star stays idle", async () => {
    fetchFavorites.mockRejectedValue(new Error("Sign in to keep favorites"));
    render(<Page />);
    await waitFor(() =>
      expect(screen.getByTestId("error")).toHaveTextContent("Sign in to keep favorites"),
    );
    expect(star()).toBeDisabled();
  });
});
