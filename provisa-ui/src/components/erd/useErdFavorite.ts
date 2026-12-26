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
import { isGraphState } from "../../api/favorites";
import type { ErdDiagramState } from "../../api/erdLayouts";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { useFavoriteOpening, useOpenedFavorite } from "../../hooks/useOpenedFavorite";
import { useErdParameterized, type ErdPlace } from "./useErdOptions";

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

  const { favorite, error } = useOpenedFavorite(opening);
  const held = favorite?.state ?? null;
  // A graph's favorite is of no ERD: its link names another page.
  const state = held === null || isGraphState(held) ? null : held;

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
    error: held !== null && state === null ? t("favorites.unavailableHint") : error,
  };
}
