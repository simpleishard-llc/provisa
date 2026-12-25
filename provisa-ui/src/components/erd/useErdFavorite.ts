// Copyright (c) 2026 Kenneth Stott
// Canary: 69790dc2-a56f-4fe0-b29e-53241889f1a8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: a diagram favorite opened on an ERD, named by the link's ?favorite=. Its state is read
// as the person may read it now. Pressed in Favorites, the page's settings it holds -- the ticked domains, Show withdrawn,
// the parameterized tables -- replace the current ones and stay so; a
// reload, Back or the bare link opens the page as the reader left it since, and takes the
// arrangement alone. Either way it is stood as a saved layout is (useErdSavedLayouts).

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router-dom";
import { fetchFavorite } from "../../api/favorites";
import type { ErdDiagramState } from "../../api/erdLayouts";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { useErdParameterized, type ErdPlace } from "./useErdOptions";
import { useErdView } from "./useErdView";

/** One opening of a favorite: the same one opened again from Favorites is another. */
interface Opening {
  id: number;
  /** When it was pressed in Favorites; null from a link, and once the page writes its own link. */
  pressed: number | null;
}

/** The opening the link asks for; null with none. */
export function useFavoriteOpening(): Opening | null {
  const { favorite } = useErdView();
  const press = (useLocation().state as { favoriteOpened?: number } | null)?.favoriteOpened ?? null;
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

export function useErdFavorite(
  place: ErdPlace,
  setWithdrawn: (shown: boolean) => void,
): {
  /** What it holds, once the page's settings are its own. */
  opened: ErdDiagramState | null;
  /** It was pressed in Favorites: what it holds replaces the page's settings. */
  pressed: boolean;
  /** Why it did not open. */
  error: string | null;
} {
  const { t } = useTranslation();
  const opening = useFavoriteOpening();
  const { selectDomains, domainsPending } = useDomainFilter();
  const [, includeParameterized] = useErdParameterized(place);

  const [read, setRead] = useState<{
    opening: Opening;
    state: ErdDiagramState | null;
    error: string | null;
  } | null>(null);
  useEffect(() => {
    if (opening === null) return;
    let live = true;
    fetchFavorite(opening.id).then(
      ({ state }) => {
        if (!live) return;
        setRead({
          opening,
          state,
          error: state === null ? t("favorites.unavailableHint") : null,
        });
      },
      (e: Error) => {
        if (live) setRead({ opening, state: null, error: e.message });
      },
    );
    return () => {
      live = false;
    };
  }, [opening, t]);
  const answer = read !== null && read.opening === opening ? read : null;
  const state = answer?.state ?? null;

  const pressed = opening !== null && opening.pressed !== null;
  const [applied, setApplied] = useState<ErdDiagramState | null>(null);
  useEffect(() => {
    // The ticked domains are restored for the roles first: a selection made before that is lost.
    if (!pressed || state === null || state === applied || domainsPending) return;
    selectDomains(state.tickedDomains);
    setWithdrawn(state.showWithdrawn);
    includeParameterized(state.includeParameterized);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the settings above are now its own
    setApplied(state);
  }, [pressed, state, applied, domainsPending, selectDomains, setWithdrawn, includeParameterized]);

  return {
    opened: !pressed || state === applied ? state : null,
    pressed,
    error: answer?.error ?? null,
  };
}
