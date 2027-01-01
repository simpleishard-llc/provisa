// Copyright (c) 2026 Kenneth Stott
// Canary: 9c4a7f20-1e58-4b39-a6d2-3f80b5e1c947
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: Favorites, opened from the user menu (`?favorites=open`, on any page). The person's
// favorites (the signed-in person's, or with sign-in off the dev's, amended 2026-12-21), read from
// the server, grouped by kind. Opening a query returns to its surface with the query loaded;
// opening a view, metric or report opens its page; opening a diagram, its page as it was left. A favorite grants nothing: one the person can no
// longer open is shown as unavailable. Favorites are renamed and removed here.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { ActionIcon, Badge, Button, Group, Stack, Text, TextInput } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { Pencil, Trash2 } from "lucide-react";
import type {
  ErdPage,
  Favorite,
  FavoriteKind,
  FavoriteLanguage,
  GraphDiagramId,
} from "../api/favorites";
import { relabelFavorite, removeFavorite, useFavorites } from "../hooks/useFavorites";
import { FAVORITE_OPENED } from "../hooks/useOpenedFavorite";
import { useAuth } from "../context/AuthContext";
import { explorerHandoff } from "../lib/explorerHandoff";
import { diagramHref, metricFavoriteHref } from "../lib/entityHref";
import { ModalLayout } from "./modal/ModalLayout";
import { FormField, FormFooter, FormLayout } from "./form/FormLayout";
import { useRequiredFields } from "./form/useRequiredFields";
import { EmptyState } from "./list/EmptyState";
import { detailHref } from "./list/useDetailParam";
import { Tip } from "./Tip";

/** The kinds, in the order their groups are shown. */
const KINDS: readonly FavoriteKind[] = ["query", "view", "metric", "report", "diagram"];

/** Where a query opens, by its language, and the state that loads it there without running it. Each
 *  authoring surface that keeps a query is added here with its star. */
const QUERY_SURFACES: Partial<
  Record<FavoriteLanguage, (text: string) => { to: string; state: Record<string, unknown> }>
> = {
  sql: (sql) => ({ to: "/sql", state: { sql } }),
  cypher: (query) => ({
    to: "/graph",
    state: explorerHandoff("/graph", { query }, "favorite"),
  }),
  sparql: (query) => ({
    to: "/sparql",
    state: explorerHandoff("/sparql", { query }, "favorite"),
  }),
};

/** What loads `favorite`'s query in its surface; undefined for an object, or with no surface. */
function querySurface(favorite: Favorite) {
  return favorite.language === null ? undefined : QUERY_SURFACES[favorite.language];
}

/** Marks this opening of a diagram: the same one opened again is put back again. */
const openedNow = () => ({ [FAVORITE_OPENED]: Date.now() });

/** Whether `favorite` can be opened here: it is available and its surface takes it. */
function opensHere(favorite: Favorite): boolean {
  if (!favorite.available) return false;
  return favorite.kind !== "query" || querySurface(favorite) !== undefined;
}

function RenameDialog({ favorite, onClose }: { favorite: Favorite; onClose: () => void }) {
  const { t } = useTranslation();
  const [label, setLabel] = useState(favorite.label);
  // REQ-1968: an empty label never disables Save; Save marks the field and refuses.
  const required = useRequiredFields({ label: label.trim() });
  const save = async () => {
    if (!required.validate()) return;
    try {
      await relabelFavorite(favorite.id, label.trim());
      onClose();
    } catch (e) {
      notifications.show({ color: "red", message: e instanceof Error ? e.message : String(e) });
    }
  };
  return (
    <ModalLayout opened onClose={onClose} title={t("favorites.renameTitle")} size="sm">
      <FormLayout>
        <FormField size="medium">
          <TextInput
            {...required.field("label")}
            label={t("favorites.label")}
            value={label}
            onChange={(e) => setLabel(e.currentTarget.value)}
            data-autofocus
            data-testid="favorite-rename-input"
          />
        </FormField>
        <FormFooter
          onSave={save}
          onCancel={onClose}
          saveProps={{ "data-testid": "favorite-rename-save" }}
        />
      </FormLayout>
    </ModalLayout>
  );
}

export function FavoritesModal({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { capabilities } = useAuth();
  const { favorites, error } = useFavorites();
  const [renaming, setRenaming] = useState<Favorite | null>(null);

  const open = (favorite: Favorite) => {
    // Each address names a page without `favorites`, so the dialog closes as the page opens.
    const surface = querySurface(favorite);
    if (surface !== undefined) {
      const { to, state } = surface(favorite.text as string);
      navigate(to, { state });
    } else if (favorite.kind === "view") {
      navigate(detailHref("views", favorite.objectId as string));
    } else if (favorite.kind === "diagram") {
      navigate(diagramHref(favorite.objectId as ErdPage | GraphDiagramId, favorite.id), {
        state: openedNow(),
      });
    } else if (favorite.kind === "metric") {
      navigate(metricFavoriteHref(capabilities, favorite.objectId as string));
    } else {
      navigate(detailHref("reports", favorite.target as string));
    }
  };

  const remove = async (favorite: Favorite) => {
    try {
      await removeFavorite(favorite.id);
    } catch (e) {
      notifications.show({ color: "red", message: e instanceof Error ? e.message : String(e) });
    }
  };

  const groups = KINDS.map((kind) => ({
    kind,
    favorites: (favorites ?? []).filter((p) => p.kind === kind),
  })).filter((g) => g.favorites.length > 0);

  return (
    <>
      <ModalLayout opened onClose={onClose} title={t("favorites.title")} size="lg">
        <Stack gap="md" data-testid="favorites">
          {error && (
            <Text size="sm" c="red" role="alert">
              {error}
            </Text>
          )}
          {favorites !== null && favorites.length === 0 && (
            // REQ-2277 rule 16 (amended 2026-12-30): a star can be pressed in several places, so
            // the text names each and there is no button.
            <EmptyState testId="favorites-empty" message={t("favorites.empty")} actedOnElsewhere />
          )}
          {groups.map((group) => (
            <Stack gap={4} key={group.kind} data-testid={`favorites-group-${group.kind}`}>
              <Text size="xs" fw={600} c="dimmed" tt="uppercase">
                {t(`favorites.kind.${group.kind}`)}
              </Text>
              {group.favorites.map((favorite) => (
                <Group
                  key={favorite.id}
                  gap="xs"
                  wrap="nowrap"
                  justify="space-between"
                  data-testid={`favorite-${favorite.id}`}
                >
                  <Group gap="xs" wrap="nowrap" style={{ minWidth: 0 }}>
                    {opensHere(favorite) ? (
                      <Button
                        variant="subtle"
                        size="compact-sm"
                        style={{ minWidth: 0 }}
                        styles={{
                          label: {
                            display: "block",
                            height: "auto",
                            lineHeight: 1.5,
                            textOverflow: "ellipsis",
                          },
                        }}
                        onClick={() => open(favorite)}
                        data-testid={`favorite-open-${favorite.id}`}
                      >
                        {favorite.label}
                      </Button>
                    ) : (
                      <Text size="sm" c="dimmed" truncate>
                        {favorite.label}
                      </Text>
                    )}
                    {favorite.language && (
                      <Badge
                        size="xs"
                        variant="light"
                        style={{ textTransform: "none", flexShrink: 0 }}
                      >
                        {favorite.language.toUpperCase()}
                      </Badge>
                    )}
                    {!favorite.available && (
                      <Tip text={t("favorites.unavailableHint")}>
                        <Badge
                          size="xs"
                          color="gray"
                          variant="outline"
                          data-testid={`favorite-unavailable-${favorite.id}`}
                        >
                          {t("favorites.unavailable")}
                        </Badge>
                      </Tip>
                    )}
                  </Group>
                  <Group gap={2} wrap="nowrap">
                    <Tip text={t("favorites.rename")} named>
                      <ActionIcon
                        variant="subtle"
                        size="sm"
                        aria-label={t("favorites.rename")}
                        onClick={() => setRenaming(favorite)}
                        data-testid={`favorite-rename-${favorite.id}`}
                      >
                        <Pencil size={14} aria-hidden />
                      </ActionIcon>
                    </Tip>
                    <Tip text={t("favorites.remove")} named>
                      <ActionIcon
                        data-changes="true"
                        variant="subtle"
                        size="sm"
                        color="red"
                        aria-label={t("favorites.remove")}
                        onClick={() => void remove(favorite)}
                        data-testid={`favorite-remove-${favorite.id}`}
                      >
                        <Trash2 size={14} aria-hidden />
                      </ActionIcon>
                    </Tip>
                  </Group>
                </Group>
              ))}
            </Stack>
          ))}
        </Stack>
      </ModalLayout>
      {renaming !== null && <RenameDialog favorite={renaming} onClose={() => setRenaming(null)} />}
    </>
  );
}
