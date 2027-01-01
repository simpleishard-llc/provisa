// Copyright (c) 2026 Kenneth Stott
// Canary: 2b9d4e71-5a08-4c63-9f1e-8d37c0a6b512
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: the one star every authoring surface and object page uses. It is filled in while the
// current item -- a query with its language, a view, metric or report, or a diagram as it stands -- is
// in the person's favorites on the server. A press keeps the item there under `label`, and a press on a
// filled one takes it out. With sign-in off it shows too: the server keeps those favorites under the
// dev identity (amended 2026-12-21).

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { Star } from "lucide-react";
import type { DrawnDiagram, FavoriteTarget } from "../api/favorites";
import {
  keepFavorite,
  removeFavorite,
  useDiagramStates,
  useFavorites,
} from "../hooks/useFavorites";
import { keeping } from "../lib/sameFavorite";
import { Tip } from "./Tip";

type FavoriteButtonProps = {
  /** The label the favorite is kept under. */
  label: string;
  "data-testid": string;
} & (
  | {
      /** What is kept. A diagram is read off the canvas. */
      target: FavoriteTarget | DrawnDiagram;
      /** There is nothing to act on: a diagram with no table drawn (REQ-1968). */
      disabled?: boolean;
      onMissing?: undefined;
    }
  | {
      /** What is kept; null while there is nothing to keep (an empty editor). */
      target: FavoriteTarget | null;
      disabled?: undefined;
      /** REQ-1968: the star is not disabled then; its press marks what is missing. */
      onMissing: () => void;
    }
);

/** What `target` is now; null for a diagram that is not drawn. */
function standing(target: FavoriteTarget | DrawnDiagram): FavoriteTarget | null {
  if (!("read" in target)) return target;
  const { read, ...page } = target;
  const state = read();
  return state === null ? null : ({ ...page, state } as FavoriteTarget);
}

export function FavoriteButton({
  label,
  target,
  disabled,
  onMissing,
  "data-testid": testId,
}: FavoriteButtonProps) {
  const { t } = useTranslation();
  const [saving, setSaving] = useState(false);
  const { favorites, error: listError } = useFavorites();
  const diagrams = useDiagramStates(favorites, target?.kind === "diagram" ? target.objectId : null);
  const states = diagrams.states;
  const error = listError || diagrams.error;

  const held = () => {
    const now = target === null ? null : standing(target);
    return now === null || favorites === null || states === null
      ? []
      : keeping(favorites, now, states);
  };
  // A diagram is read off its canvas, which stands only once the page is drawn.
  const [filled, setFilled] = useState(false);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- run after every draw; a yes or no settles
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the canvas is outside React's state
    setFilled(held().length > 0);
  });

  const press = async (item: FavoriteTarget | DrawnDiagram) => {
    setSaving(true);
    try {
      // Until the list is read, whether it is kept is not known.
      if (error !== "") throw new Error(error);
      const now = standing(item);
      if (now === null) throw new Error(t("erdLayouts.notDrawn"));
      const kept = held();
      if (kept.length === 0) {
        const added = await keepFavorite(label, now);
        if (now.kind === "diagram") diagrams.keep(added.id, now.state);
        notifications.show({ message: t("favorites.added", { label: added.label }) });
      }
      for (const favorite of kept) await removeFavorite(favorite.id);
    } catch (e) {
      notifications.show({ color: "red", message: e instanceof Error ? e.message : String(e) });
    } finally {
      setSaving(false);
    }
  };

  const reading = target !== null && states === null && error === "";
  const act = filled ? t("graphFrame.removeFromFavorites") : t("favorites.add");
  return (
    <Tip text={act} named>
      <ActionIcon
        data-changes="true"
        variant="subtle"
        size="sm"
        aria-label={act}
        disabled={disabled || reading}
        loading={saving}
        onClick={(e) => {
          // Inside a clickable row or panel head, the press is the button's alone.
          e.stopPropagation();
          // A null target always comes with its onMissing (FavoriteButtonProps).
          if (target === null) onMissing?.();
          else void press(target);
        }}
        data-testid={testId}
        data-filled={filled}
      >
        <Star size={14} fill={filled ? "currentColor" : "none"} aria-hidden />
      </ActionIcon>
    </Tip>
  );
}
