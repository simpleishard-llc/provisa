// Copyright (c) 2026 Kenneth Stott
// Canary: 7b25f9e0-c4d1-4a83-96be-3d0f8a617c52
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-779, REQ-782, REQ-783: the graph page's Favorites tab: each of the page's language, newest
// first, run, loaded, renamed in place (Enter commits, Escape cancels) or removed.

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Text, TextInput, UnstyledButton } from "@mantine/core";
import { Pencil, Play, Trash2 } from "lucide-react";
import type { Favorite } from "../../api/favorites";
import {
  HOVER_BAR_HOST,
  HOVER_BAR_ICON,
  HoverBar,
  HoverBarButton,
  HoverBarDivider,
} from "../HoverBar";
import { TipSurface } from "../Tip";

interface GraphFavoritesProps {
  /** Oldest first; null until they are read. */
  favorites: Favorite[] | null;
  /** Why the favorites were not read; empty when they were. */
  error: string;
  onSelect?: (query: string) => void;
  onRun?: (query: string) => void;
  onRename?: (id: number, name: string) => void;
  onDelete?: (id: number) => void;
}

export function GraphFavorites({
  favorites,
  error,
  onSelect,
  onRun,
  onRename,
  onDelete,
}: GraphFavoritesProps) {
  const { t } = useTranslation();
  const [renamingId, setRenamingId] = useState<number | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const renameInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (renamingId !== null && renameInputRef.current) renameInputRef.current.select();
  }, [renamingId]);

  const commitRename = useCallback(() => {
    if (renamingId !== null && renameValue.trim()) onRename?.(renamingId, renameValue.trim());
    setRenamingId(null);
  }, [renamingId, renameValue, onRename]);

  return (
    <div className="graph-schema-section">
      <div className="graph-schema-heading">{t("graphSidebar.favorites")}</div>
      {error && (
        <Text size="sm" c="red" role="alert">
          {error}
        </Text>
      )}
      {favorites === null ? null : favorites.length === 0 ? (
        <div className="graph-schema-empty">{t("graphSidebar.noFavorites")}</div>
      ) : (
        <div className="graph-history-list">
          {[...favorites].reverse().map((fav) => (
            <div key={fav.id} className={`graph-fav-item ${HOVER_BAR_HOST}`}>
              {renamingId === fav.id ? (
                <TextInput
                  ref={renameInputRef}
                  aria-label={t("graphSidebar.renameFavoriteInput")}
                  // Saved when it is left: Polly asks before she fills it.
                  data-changes="true"
                  classNames={{ input: "graph-fav-rename-input" }}
                  value={renameValue}
                  onChange={(e) => setRenameValue(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") commitRename();
                    if (e.key === "Escape") setRenamingId(null);
                  }}
                  onBlur={commitRename}
                />
              ) : (
                <>
                  <TipSurface
                    content={
                      <>
                        <div>{fav.label}</div>
                        {fav.text !== fav.label && (
                          <Text component="div" size="xs" c="dimmed">
                            {fav.text}
                          </Text>
                        )}
                      </>
                    }
                  >
                    <UnstyledButton
                      className="graph-fav-label"
                      onClick={() => onSelect?.(fav.text as string)}
                    >
                      {fav.label}
                    </UnstyledButton>
                  </TipSurface>
                  <HoverBar className="hover-bar--centred">
                    <HoverBarButton
                      className="graph-fav-run"
                      label={t("graphSidebar.run")}
                      icon={<Play size={HOVER_BAR_ICON} aria-hidden />}
                      onClick={() => onRun?.(fav.text as string)}
                      changes
                    />
                    <HoverBarButton
                      className="graph-fav-rename-btn"
                      label={t("graphSidebar.rename")}
                      icon={<Pencil size={HOVER_BAR_ICON} aria-hidden />}
                      onClick={() => {
                        setRenameValue(fav.label);
                        setRenamingId(fav.id);
                      }}
                    />
                    <HoverBarDivider />
                    <HoverBarButton
                      changes
                      className="graph-fav-del"
                      label={t("graphSidebar.remove")}
                      icon={<Trash2 size={HOVER_BAR_ICON} aria-hidden />}
                      onClick={() => onDelete?.(fav.id)}
                    />
                  </HoverBar>
                </>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
