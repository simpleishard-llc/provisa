// Copyright (c) 2026 Kenneth Stott
// Canary: 46ec1816-8a27-441a-8739-af3c27ab37fb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: the favorite the page's link names (?favorite=), as the person may read it now.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useSearchParams } from "react-router-dom";
import { fetchFavorite, type OpenedFavorite } from "../api/favorites";

/** The router-state key that marks a link pressed in Favorites, with when it was. */
export const FAVORITE_OPENED = "favoriteOpened";

/** One opening of a favorite: the same one opened again from Favorites is another. */
export interface Opening {
  id: number;
  /** When it was pressed in Favorites; null from a link, and once the page writes its own link. */
  pressed: number | null;
}

/** The opening the link asks for; null with none. */
export function useFavoriteOpening(): Opening | null {
  const [params] = useSearchParams();
  const named = params.get("favorite");
  const favorite = named === null ? null : Number(named);
  const press =
    (useLocation().state as { [FAVORITE_OPENED]?: number } | null)?.[FAVORITE_OPENED] ?? null;
  const [opening, setOpening] = useState<Opening | null>(null);
  if (favorite === null) {
    if (opening !== null) setOpening(null);
  } else if (
    opening === null ||
    opening.id !== favorite ||
    (press !== null && press !== opening.pressed)
  ) {
    setOpening({ id: favorite, pressed: press });
  }
  return opening;
}

/** The favorite ``opening`` reads, with a state to stand; or why it did not open. */
export function useOpenedFavorite(opening: Opening | null): {
  favorite: OpenedFavorite | null;
  error: string | null;
} {
  const { t } = useTranslation();
  const [read, setRead] = useState<{
    opening: Opening;
    favorite: OpenedFavorite | null;
    error: string | null;
  } | null>(null);
  useEffect(() => {
    if (opening === null) return;
    let live = true;
    fetchFavorite(opening.id).then(
      (favorite) => {
        if (!live) return;
        setRead(
          favorite.state === null
            ? { opening, favorite: null, error: t("favorites.unavailableHint") }
            : { opening, favorite, error: null },
        );
      },
      (e: Error) => {
        if (live) setRead({ opening, favorite: null, error: e.message });
      },
    );
    return () => {
      live = false;
    };
  }, [opening, t]);
  const answer = read !== null && read.opening === opening ? read : null;
  return { favorite: answer?.favorite ?? null, error: answer?.error ?? null };
}
