// Copyright (c) 2026 Kenneth Stott
// Canary: 6e1f3b82-94c7-4d0a-8b65-2a7c9d41e0f3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: the person's one list of favorites, as every place that shows it holds it. Each reads
// the list from the server, and a favorite kept, renamed or removed in one (the star, the graph
// page's tab, the Favorites dialog) changes in the others.

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  createFavorite,
  deleteFavorite,
  fetchFavorite,
  fetchFavorites,
  renameFavorite,
  type Favorite,
} from "../api/favorites";

type Change = (held: Favorite[]) => Favorite[];

const shown = new Set<(change: Change) => void>();

function announce(change: Change): void {
  for (const apply of shown) apply(change);
}

/** Keep a favorite, as `createFavorite` does. */
export async function keepFavorite(...kept: Parameters<typeof createFavorite>): Promise<Favorite> {
  const favorite = await createFavorite(...kept);
  announce((held) =>
    held.some((f) => f.id === favorite.id)
      ? held.map((f) => (f.id === favorite.id ? favorite : f))
      : [...held, favorite],
  );
  return favorite;
}

export async function relabelFavorite(id: number, label: string): Promise<void> {
  const renamed = await renameFavorite(id, label);
  announce((held) => held.map((f) => (f.id === id ? renamed : f)));
}

export async function removeFavorite(id: number): Promise<void> {
  await deleteFavorite(id);
  announce((held) => held.filter((f) => f.id !== id));
}

/** The person's favorites, oldest first: null until they are read, or when `error` says why not. */
export function useFavorites(): { favorites: Favorite[] | null; error: string } {
  const [favorites, setFavorites] = useState<Favorite[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    // Changes made while the list is being read: the answer may have been taken before them.
    let early: Change[] | null = [];
    const apply = (change: Change) => {
      if (early !== null) early.push(change);
      else setFavorites((held) => (held === null ? null : change(held)));
    };
    shown.add(apply);
    fetchFavorites().then(
      (read) => {
        if (!live) return;
        setFavorites((early ?? []).reduce((held, change) => change(held), read.favorites));
        early = null;
      },
      (e: unknown) => {
        if (live) setError(e instanceof Error ? e.message : String(e));
      },
    );
    return () => {
      live = false;
      shown.delete(apply);
    };
  }, []);

  return { favorites, error };
}

/** What each diagram of `favorites` on `page` keeps, by favorite id; null until every one is read.
 *  `page` is null for what is no diagram, which reads none. `keep` holds the state of one just kept. */
export function useDiagramStates(
  favorites: Favorite[] | null,
  page: string | null,
): {
  states: Map<number, unknown> | null;
  error: string;
  keep: (id: number, state: unknown) => void;
} {
  const [read, setRead] = useState<Map<number, unknown>>(new Map());
  const [error, setError] = useState("");
  const ids = useMemo(
    () =>
      favorites === null || page === null
        ? []
        : favorites
            .filter((f) => f.kind === "diagram" && f.objectId === page && f.available)
            .map((f) => f.id),
    [favorites, page],
  );
  const keep = useCallback(
    (id: number, state: unknown) => setRead((held) => new Map(held).set(id, state)),
    [],
  );
  const missing = ids.filter((id) => !read.has(id)).join(",");
  useEffect(() => {
    if (missing === "") return;
    let live = true;
    Promise.all(missing.split(",").map((id) => fetchFavorite(Number(id)))).then(
      (opened) => {
        if (live)
          setRead((held) => new Map([...held, ...opened.map((f) => [f.id, f.state] as const)]));
      },
      (e: unknown) => {
        if (live) setError(e instanceof Error ? e.message : String(e));
      },
    );
    return () => {
      live = false;
    };
  }, [missing]);
  return { states: favorites === null || missing !== "" ? null : read, error, keep };
}
