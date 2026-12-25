// Copyright (c) 2026 Kenneth Stott
// Canary: 8f14c3a6-2d75-4e09-a6b3-1c9e7d02f4b8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2187: the one ERD view, hosted in place of the list on the Tables and the Relationships page.
// The pages differ only in the panel: a click on the page's own kind of item opens its panel there,
// and a click on the other kind goes to the other page's ERD with that item's panel open.

import { useCallback, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useScreenInputs } from "../../mcp/screenState";
import { useTranslation } from "react-i18next";
import { Button, Group, Loader, Text } from "@mantine/core";
import { FilterInput } from "../admin/FilterInput";
import { OverCapHint } from "../provisa-graph/OverCapHint";
import { useUrlFilter } from "../list/useUrlFilter";
import { useTagAssignments } from "../../hooks/useTagQueries";
import { useLeaveGuard } from "../list/panelLeave";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { useAllRelationships, useDomains, useTables } from "../../hooks/useAdminQueries";
import { ERD_FILTER_PARAM, erdViewHref } from "../../lib/entityHref";
import type { ListedTable } from "../../types/admin";
import { ErdFavoriteStar } from "./ErdFavoriteStar";
import { ErdPanel } from "./ErdPanel";
import { ErdLayoutMenu, ErdProblem } from "./ErdLayoutMenu";
import { ErdNewTray } from "./ErdNewTray";
import { focusIsOn, resolveErdFocus, type ResolvedErdFocus } from "./erd-focus";
import { erdFilterTables, tagsByTable } from "./erd-filter";
import { useErdFavorite } from "./useErdFavorite";
import { useErdOpens } from "./useErdOpens";
import { useErdView } from "./useErdView";
import { useErdSavedLayouts } from "./useErdSavedLayouts";
import { useShowWithdrawn } from "./useShowWithdrawn";

/** Names the focus, says what of it does not exist, and clears it. */
function ErdFocusBar({ resolved, onClear }: { resolved: ResolvedErdFocus; onClear: () => void }) {
  const { t } = useTranslation();
  return (
    <Group gap="md" className="erd-view__bar" wrap="wrap" data-testid="erd-focus-bar">
      {resolved.domains.length > 0 && (
        <Text size="sm">{t("erdModal.focusDomains", { names: resolved.domains.join(", ") })}</Text>
      )}
      {resolved.tables.length > 0 && (
        <Text size="sm">{t("erdModal.focusTables", { names: resolved.tables.join(", ") })}</Text>
      )}
      {resolved.missing.length > 0 && (
        <Text size="sm" c="red" data-testid="erd-focus-missing">
          {t("erdModal.focusMissing", { names: resolved.missing.join(", ") })}
        </Text>
      )}
      <Button size="compact-sm" variant="default" onClick={onClear} data-testid="erd-show-all">
        {t("erdModal.showAll")}
      </Button>
    </Group>
  );
}

const NONE: string[] = [];

/** REQ-2368: the canvas of an ERD over the graph's node cap -- how many tables the selection holds
 * against the cap, and both ways down: fewer domains, or the ERD's filter. */
function ErdOverCap({
  count,
  cap,
  onDomains,
  onFilter,
}: {
  count: number;
  cap: number;
  /** Opens the domain filter; absent where the page offers none. */
  onDomains: (() => void) | null;
  onFilter: () => void;
}) {
  const { t } = useTranslation();
  return (
    <OverCapHint
      testId="erd"
      message={t("erdModal.overCap", { tables: count, cap })}
      domainsLabel={t("erdModal.overCapDomains")}
      filterLabel={t("erdModal.overCapFilter")}
      onDomains={onDomains}
      onFilter={onFilter}
    />
  );
}

export function ErdView({
  page,
  search = "",
  selected = null,
  viewsOnly = false,
  onOpen,
}: {
  page: "tables" | "relationships";
  /** The Views page's ERD (REQ-1327): its panel opens only views; any other table opens on Tables. */
  viewsOnly?: boolean;
  /** The page's own item whose detail panel is open -- a table's id on Tables, a relationship's
   * on Relationships -- highlighted as a focus's tables are, however the ERD was opened. */
  selected?: string | null;
  /** The page's filter box: highlights what matches and dims the rest; not part of the link. */
  search?: string;
  /** Opens the panel of the page's own kind of item: a table's id on Tables, a relationship's on
   * Relationships. */
  onOpen: (id: string) => void;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  // A click leaves the form open in the panel, as a list row's does.
  const guard = useLeaveGuard();
  const { focus, setFocus, collapsed } = useErdView();
  const opens = useErdOpens({ viewsPage: viewsOnly });
  const [collapsedDomains, setCollapsedDomains] = useState<string[] | "all">([]);
  const {
    checkedDomains,
    domains: filterDomains,
    domainsEnabled,
    setDomainMenuOpen,
  } = useDomainFilter();
  // REQ-2368: the ERD's own filter, in the URL as a list page's is; it narrows what is drawn.
  const [erdFilter, setErdFilter] = useUrlFilter(ERD_FILTER_PARAM);
  const filterRef = useRef<HTMLInputElement | null>(null);
  const { tagAssignments } = useTagAssignments();
  const tableTags = useMemo(() => tagsByTable(tagAssignments), [tagAssignments]);
  const withdrawn = useShowWithdrawn();
  const { tables, loading: tablesLoading } = useTables({ includeWithdrawn: withdrawn.include });
  const { relationships, loading: relationshipsLoading } = useAllRelationships({
    includeWithdrawn: withdrawn.include,
  });
  const { domains, loading: domainsLoading } = useDomains();
  const resolved = useMemo(
    () =>
      resolveErdFocus(
        focus,
        tables,
        domains.map((d) => d.id),
      ),
    [focus, tables, domains],
  );
  // The filter hides only the domains it offers and the reader unticked: a domain it does not offer
  // (a system domain the acting roles' domain list leaves out, ops among them) cannot be ticked
  // again from the page, so it stays drawn.
  const narrowed = useMemo(
    () =>
      checkedDomains.size > 0 && checkedDomains.size < filterDomains.length
        ? new Set(
            tables
              .map((t) => t.domainId)
              .filter((d) => checkedDomains.has(d) || !filterDomains.includes(d)),
          )
        : null,
    [checkedDomains, filterDomains, tables],
  );
  const shownDomains = resolved.shownDomains ?? narrowed;
  const filterDrawn = useCallback(
    (placed: ListedTable[]) => erdFilterTables(placed, erdFilter, tableTags),
    [erdFilter, tableTags],
  );
  // REQ-2189: the saved layouts, the one shown (null for Automatic), and what is edited since it
  // was loaded or saved.
  const favorite = useErdFavorite(withdrawn.set);
  const saved = useErdSavedLayouts({
    tables,
    tablesLoading,
    shownDomains,
    filter: filterDrawn,
    opened: favorite.opened,
    pressed: favorite.pressed,
  });
  const { layout, drawn, waiting } = saved;
  // Polly's read_screen reads the collapsed domains (the panel's own state) and the saved layout
  // shown, with whether it is edited since it was loaded or saved, from here.
  useScreenInputs(`/${page}`, {
    collapsed: collapsedDomains,
    layout,
    layoutUnsaved: saved.unsaved,
  });
  const highlightTableIds = useMemo(
    () =>
      page === "tables" && selected !== null
        ? [...new Set([...resolved.highlighted, Number(selected)])]
        : resolved.highlighted,
    [page, selected, resolved.highlighted],
  );
  const highlightRelationshipIds = useMemo(
    () => (page === "relationships" && selected !== null ? [selected] : NONE),
    [page, selected],
  );
  if (tablesLoading || relationshipsLoading || domainsLoading) {
    return <Loader size="sm" aria-label={t("erdModal.title")} />;
  }
  // A focus is what is shown; the page's filter stands underneath it, unchanged.
  return (
    <div className="erd-view" data-testid="erd-view">
      {focusIsOn(focus) && (
        <ErdFocusBar resolved={resolved} onClear={() => setFocus({ domains: [], objects: [] })} />
      )}
      <div className="erd-view__diagram">
        <ErdPanel
          tables={drawn}
          relationships={relationships}
          domains={domains}
          checkedDomains={shownDomains}
          savedLayout={saved.shown}
          onArrange={saved.arrange}
          placesRef={saved.placesRef}
          layoutMenu={
            <>
              <FilterInput
                value={erdFilter}
                onChange={setErdFilter}
                placeholder={t("erdModal.filterPlaceholder")}
                testId="erd-filter"
                remember={false}
                inputRef={filterRef}
              />
              <ErdLayoutMenu
                {...saved.menu}
                star={
                  <ErdFavoriteStar
                    page={viewsOnly ? "views" : page}
                    filter={erdFilter}
                    panel={
                      selected === null
                        ? null
                        : { kind: page === "tables" ? "table" : "relationship", id: selected }
                    }
                    showWithdrawn={withdrawn.include}
                    empty={drawn.length === 0}
                    diagramState={saved.diagramState}
                  />
                }
              />
              <ErdProblem message={saved.layoutError ?? favorite.error} />
            </>
          }
          overlay={waiting.length > 0 && <ErdNewTray tables={waiting} onPlace={saved.place} />}
          withdrawn={withdrawn.control}
          overCap={(count, cap) => (
            <ErdOverCap
              count={count}
              cap={cap}
              onDomains={
                domainsEnabled && filterDomains.length > 0 ? () => setDomainMenuOpen(true) : null
              }
              onFilter={() => filterRef.current?.focus()}
            />
          )}
          highlightTableIds={highlightTableIds}
          highlightRelationshipIds={highlightRelationshipIds}
          search={search}
          page={page}
          collapsed={collapsed}
          onCollapsed={setCollapsedDomains}
          opens={opens}
          onTableClick={(id) =>
            guard(() =>
              page === "tables" && (!viewsOnly || tables.some((tb) => tb.id === id && tb.viewSql))
                ? onOpen(String(id))
                : navigate(
                    erdViewHref("tables", { ...focus, table: id, layout, filter: erdFilter }),
                  ),
            )
          }
          onRelationshipClick={(id) =>
            guard(() =>
              page === "relationships"
                ? onOpen(id)
                : navigate(
                    erdViewHref("relationships", {
                      ...focus,
                      relationship: id,
                      layout,
                      filter: erdFilter,
                    }),
                  ),
            )
          }
        />
      </div>
    </div>
  );
}
