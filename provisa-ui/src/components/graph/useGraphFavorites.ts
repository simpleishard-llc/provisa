// Copyright (c) 2026 Kenneth Stott
// Canary: 41c8a7e6-0d3b-4f92-b7a5-6e9d20f4c813
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425, REQ-779: the graph page's favorites: the person's one list on the server, narrowed to
// the queries of the page's language, and what its star and tab do to them.

import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { notifications } from "@mantine/notifications";
import type { Favorite } from "../../api/favorites";
import {
  keepFavorite,
  relabelFavorite,
  removeFavorite,
  useFavorites,
} from "../../hooks/useFavorites";
import { copyBrowserFavorites } from "./browserFavorites";
import type { GraphLanguage } from "./graph-persistence";

const reasonOf = (e: unknown): string => (e instanceof Error ? e.message : String(e));
const refused = (e: unknown): void => {
  notifications.show({ color: "red", message: reasonOf(e) });
};

export interface GraphFavorites {
  /** This language's favorites, oldest first; null until they are read. */
  favorites: Favorite[] | null;
  /** Why they were not read; empty when they were. */
  error: string;
  /** Whether the star can act: the list is read, with what this browser held, and no act runs. */
  ready: boolean;
  isFavorited: (query: string) => boolean;
  /** Keep the query, or remove it when it is kept. */
  toggle: (query: string) => Promise<void>;
  rename: (id: number, label: string) => Promise<void>;
  remove: (id: number) => Promise<void>;
}

export function useGraphFavorites(language: GraphLanguage): GraphFavorites {
  const { t } = useTranslation();
  const { favorites: all, error } = useFavorites();
  const [copied, setCopied] = useState(false);
  const [acting, setActing] = useState(false);

  useEffect(() => {
    let live = true;
    copyBrowserFavorites(language)
      .catch((e: unknown) =>
        notifications.show({
          id: "favorites-copy",
          color: "red",
          message: t("favorites.copyFailed", { reason: reasonOf(e) }),
        }),
      )
      .finally(() => {
        if (live) setCopied(true);
      });
    return () => {
      live = false;
    };
  }, [language, t]);

  const favorites = useMemo(
    () => all && all.filter((f) => f.kind === "query" && f.language === language),
    [all, language],
  );

  const isFavorited = useCallback(
    (query: string) => (favorites ?? []).some((f) => f.text === query.trim()),
    [favorites],
  );

  const toggle = useCallback(
    async (query: string) => {
      const text = query.trim();
      setActing(true);
      try {
        const kept = (favorites ?? []).filter((f) => f.text === text);
        if (kept.length === 0) {
          await keepFavorite(text.split("\n")[0].slice(0, 50), { kind: "query", language, text });
        }
        for (const f of kept) await removeFavorite(f.id);
      } catch (e) {
        refused(e);
      } finally {
        setActing(false);
      }
    },
    [favorites, language],
  );

  const rename = useCallback(
    (id: number, label: string) => relabelFavorite(id, label).catch(refused),
    [],
  );
  const remove = useCallback((id: number) => removeFavorite(id).catch(refused), []);

  return {
    favorites,
    error,
    ready: favorites !== null && copied && !acting,
    isFavorited,
    toggle,
    rename,
    remove,
  };
}
