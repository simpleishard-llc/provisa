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
// as the person may read it now; the page's settings it holds -- the ticked domains, Show withdrawn,
// the parameterized tables -- replace the current ones and stay so; then it is handed over to be
// stood as a saved layout is (useErdSavedLayouts).

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router-dom";
import { fetchFavorite } from "../../api/favorites";
import type { ErdDiagramState } from "../../api/erdLayouts";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { useErdParameterized } from "./useErdOptions";
import { useErdView } from "./useErdView";

/** One opening of a favorite: the same one opened again from Favorites is another. */
interface Opening {
  id: number;
  /** When it was pressed in Favorites; null from a link, and once the page writes its own link. */
  pressed: number | null;
}

export function useErdFavorite(setWithdrawn: (shown: boolean) => void): {
  /** The opening asked for; null with none. */
  opening: Opening | null;
  /** What it holds, once the page's settings are its own. */
  opened: ErdDiagramState | null;
  /** Why it did not open. */
  error: string | null;
} {
  const { t } = useTranslation();
  const { favorite } = useErdView();
  const pressed =
    (useLocation().state as { favoriteOpened?: number } | null)?.favoriteOpened ?? null;
  const { selectDomains, domainsPending } = useDomainFilter();
  const [, includeParameterized] = useErdParameterized();
  const [opening, setOpening] = useState<Opening | null>(null);
  if (favorite === null) {
    if (opening !== null) setOpening(null);
  } else if (
    opening === null ||
    opening.id !== favorite ||
    (pressed !== null && pressed !== opening.pressed)
  ) {
    setOpening({ id: favorite, pressed });
  }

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

  const [applied, setApplied] = useState<ErdDiagramState | null>(null);
  useEffect(() => {
    // The ticked domains are restored for the roles first: a selection made before that is lost.
    if (state === null || state === applied || domainsPending) return;
    selectDomains(state.tickedDomains);
    setWithdrawn(state.showWithdrawn);
    includeParameterized(state.includeParameterized);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the settings above are now its own
    setApplied(state);
  }, [state, applied, domainsPending, selectDomains, setWithdrawn, includeParameterized]);

  return {
    opening,
    opened: state !== null && state === applied ? state : null,
    error: answer?.error ?? null,
  };
}
