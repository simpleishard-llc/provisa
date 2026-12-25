// Copyright (c) 2026 Kenneth Stott
// Canary: 2b9d4e71-5a08-4c63-9f1e-8d37c0a6b512
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: the one star every authoring surface and object page uses. A press keeps the current
// item -- a query with its language, a view, metric or report, or a diagram as it stands -- in the person's favorites on
// the server, under `label`; it is renamed and removed from Favorites in the user menu. With
// sign-in off it shows too: the server keeps those favorites under the dev identity (amended
// 2026-12-21).

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { Star } from "lucide-react";
import type { FavoriteTarget } from "../api/favorites";
import { keepFavorite } from "../hooks/useFavorites";
import { Tip } from "./Tip";

interface FavoriteButtonProps {
  /** The label the favorite is kept under. */
  label: string;
  /** What is kept; null while there is nothing to keep (an empty editor). A diagram's is read off
   * the canvas at the press; one that cannot be read throws why, and nothing is kept. */
  target: FavoriteTarget | null | (() => FavoriteTarget);
  "data-testid": string;
}

export function FavoriteButton({ label, target, "data-testid": testId }: FavoriteButtonProps) {
  const { t } = useTranslation();
  const [saving, setSaving] = useState(false);

  const keep = async () => {
    if (target === null) return;
    setSaving(true);
    try {
      const kept = await keepFavorite(label, typeof target === "function" ? target() : target);
      notifications.show({ message: t("favorites.added", { label: kept.label }) });
    } catch (e) {
      notifications.show({ color: "red", message: e instanceof Error ? e.message : String(e) });
    } finally {
      setSaving(false);
    }
  };

  return (
    <Tip text={t("favorites.add")} named>
      <ActionIcon
        variant="subtle"
        size="sm"
        aria-label={t("favorites.add")}
        disabled={target === null}
        loading={saving}
        onClick={(e) => {
          // Inside a clickable row or panel head, the press is the button's alone.
          e.stopPropagation();
          void keep();
        }}
        data-testid={testId}
      >
        <Star size={14} aria-hidden />
      </ActionIcon>
    </Tip>
  );
}
