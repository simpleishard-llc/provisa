// Copyright (c) 2026 Kenneth Stott
// Canary: 6e3b9d52-1f47-4a8c-b2e0-9d4c6a1f7b35
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 14: the command palette. Cmd/Ctrl+K on every screen opens it (Mantine Spotlight);
// typing narrows it to the pages the person may open, the commands of the page on screen, and the
// objects whose names hold the text, found by the server's name search under the acting role.
// Choosing one goes to it, or runs it. The shell mounts exactly one (commandPaletteGuard).

import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Text } from "@mantine/core";
import { Spotlight } from "@mantine/spotlight";
import {
  BookA,
  Database,
  FileText,
  Gauge,
  Layers,
  Package,
  Search,
  Shield,
  Table2,
  Tag,
  type LucideIcon,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { searchNames, type NamedKind, type NamedObject } from "../../api/names";
import { useAuth } from "../../context/AuthContext";
import { useRegionChoices } from "../../hooks/useRegionQueries";
import { commandName, runPageCommand, usePageCommands } from "./pageCommands";
import { holds, objectLink, palettePages } from "./paletteEntries";
import { PALETTE_SHORTCUT, SEARCH_DELAY_MS, paletteStore } from "./paletteStore";

const KIND_ICON: Record<NamedKind, LucideIcon> = {
  source: Database,
  table: Table2,
  view: Layers,
  term: BookA,
  metric: Gauge,
  product: Package,
  document: FileText,
  role: Shield,
  tag: Tag,
};

type Found =
  | { state: "idle" }
  | { state: "searching" }
  | { state: "found"; objects: NamedObject[] }
  | { state: "failed"; message: string };

/** The server's answer for `query` once typing rests; idle while `query` is blank. */
function useNameSearch(query: string): Found {
  const [found, setFound] = useState<Found>({ state: "idle" });
  const blank = query.trim() === "";
  useEffect(() => {
    if (blank) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setFound({ state: "searching" });
      searchNames(query, controller.signal)
        .then((objects) => setFound({ state: "found", objects }))
        .catch((err: unknown) => {
          if (controller.signal.aborted) return;
          setFound({ state: "failed", message: err instanceof Error ? err.message : String(err) });
        });
    }, SEARCH_DELAY_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query, blank]);
  return blank ? { state: "idle" } : found;
}

export function CommandPalette() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { capabilities, billing } = useAuth();
  const regionsDeclared = useRegionChoices().connected !== null;
  const [query, setQuery] = useState("");
  const commands = usePageCommands();
  const found = useNameSearch(query);

  const pages = useMemo(
    () =>
      palettePages(capabilities, billing, regionsDeclared).filter((page) =>
        holds(t(page.labelKey), query),
      ),
    [capabilities, billing, regionsDeclared, query, t],
  );
  const shownCommands = commands
    .map((command) => ({ command, name: commandName(command.element) }))
    .filter(({ command, name }) => holds(name, query) || holds(command.description, query));
  const objects =
    found.state === "found"
      ? found.objects.flatMap((named) => {
          const href = objectLink(capabilities, named);
          return href === undefined ? [] : [{ named, href }];
        })
      : [];
  const nothing =
    pages.length === 0 &&
    shownCommands.length === 0 &&
    objects.length === 0 &&
    found.state !== "searching" &&
    found.state !== "failed";

  return (
    <Spotlight.Root
      store={paletteStore}
      query={query}
      onQueryChange={setQuery}
      shortcut={PALETTE_SHORTCUT}
      scrollable
      maxHeight={480}
      data-testid="command-palette"
    >
      <Spotlight.Search
        placeholder={t("commandPalette.placeholder")}
        aria-label={t("commandPalette.placeholder")}
        leftSection={<Search size={18} aria-hidden />}
      />
      <Spotlight.ActionsList>
        {shownCommands.length > 0 && (
          <Spotlight.ActionsGroup label={t("commandPalette.commands")}>
            {shownCommands.map(({ command, name }) => (
              <Spotlight.Action
                key={`command-${command.id}`}
                label={name}
                description={command.description}
                onClick={() => runPageCommand(command)}
                data-testid="command-palette-command"
              />
            ))}
          </Spotlight.ActionsGroup>
        )}
        {pages.length > 0 && (
          <Spotlight.ActionsGroup label={t("commandPalette.pages")}>
            {pages.map((page) => {
              const Icon = page.icon;
              return (
                <Spotlight.Action
                  key={`page-${page.to}`}
                  label={t(page.labelKey)}
                  description={page.sectionKey ? t(page.sectionKey) : undefined}
                  leftSection={Icon ? <Icon size={18} aria-hidden /> : undefined}
                  onClick={() => navigate(page.to)}
                  data-testid="command-palette-page"
                  data-to={page.to}
                />
              );
            })}
          </Spotlight.ActionsGroup>
        )}
        {objects.length > 0 && (
          <Spotlight.ActionsGroup label={t("commandPalette.objects")}>
            {objects.map(({ named, href }) => {
              const Icon = KIND_ICON[named.kind];
              const kind = t(`commandPalette.kind.${named.kind}`);
              return (
                <Spotlight.Action
                  key={`${named.kind}-${named.id}`}
                  label={named.name}
                  description={named.detail ? `${kind} · ${named.detail}` : kind}
                  leftSection={<Icon size={18} aria-hidden />}
                  onClick={() => navigate(href)}
                  data-testid="command-palette-object"
                  data-to={href}
                />
              );
            })}
          </Spotlight.ActionsGroup>
        )}
        {found.state === "searching" && (
          <Text size="sm" c="dimmed" p="sm" data-testid="command-palette-searching">
            {t("commandPalette.searching")}
          </Text>
        )}
        {found.state === "failed" && (
          <Text size="sm" c="red" p="sm" role="alert" data-testid="command-palette-error">
            {t("commandPalette.failed", { message: found.message })}
          </Text>
        )}
        {nothing && (
          <Spotlight.Empty data-testid="command-palette-empty">
            {t("commandPalette.nothing")}
          </Spotlight.Empty>
        )}
      </Spotlight.ActionsList>
    </Spotlight.Root>
  );
}
