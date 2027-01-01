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
// REQ-2459 (amended 2026-12-24, ONE ERD SHOWN IN MANY PLACES): so do the Schema and the Entities page.
// A page sets what the ERD opens on, and nothing of what it does: every option is here on each.

import { useCallback, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useScreenInputs } from "../../mcp/screenState";
import { useTranslation } from "react-i18next";
import { Alert, Button, Group, SegmentedControl, Stack, Text } from "@mantine/core";
import { FilterInput } from "../admin/FilterInput";
import { PageLoading } from "../PageLoading";
import { OverCapHint } from "../provisa-graph/OverCapHint";
import { useUrlFilter } from "../list/useUrlFilter";
import { useTagAssignments } from "../../hooks/useTagQueries";
import { useLeaveGuard } from "../list/panelLeave";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { useDomains } from "../../hooks/useAdminQueries";
import { ERD_FILTER_PARAM, erdViewHref } from "../../lib/entityHref";
import { SYSTEM_DOMAIN_IDS } from "../../lib/internalDomains";
import type { ListedTable } from "../../types/admin";
import { ErdFavoriteStar } from "./ErdFavoriteStar";
import { ErdPanel } from "./ErdPanel";
import { ErdLayoutMenu, ErdProblem } from "./ErdLayoutMenu";
import { ErdNewTray } from "./ErdNewTray";
import { focusIsOn, NO_FOCUS, resolveErdFocus, type ResolvedErdFocus } from "./erd-focus";
import { erdFilterTables, tagsByTable } from "./erd-filter";
import type { StandingLayout } from "./erd-saved-layout";
import { useErdFavorite } from "./useErdFavorite";
import { useErdOpens } from "./useErdOpens";
import { useErdRows } from "./useErdRows";
import { useErdView } from "./useErdView";
import { useEntityTables } from "./useEntityTables";
import { erdOpensIn, useErdOptions, type ErdMode, type ErdPlace } from "./useErdOptions";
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
      {resolved.entities.length > 0 && (
        <Text size="sm">
          {t("erdModal.focusEntities", { names: resolved.entities.join(", ") })}
        </Text>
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
/** The kind of item each page's own panel shows. The Schema page has none. */
const PANEL_KINDS = {
  tables: "table",
  relationships: "relationship",
  entities: "entity",
  schema: null,
} as const;

/** The route each place publishes what it shows under (mcp/screenState). */
const SCREEN: Record<ErdPlace, string> = {
  tables: "/tables",
  views: "/views",
  relationships: "/relationships",
  schema: "/schema",
  entities: "/context/entities",
};

/** REQ-2459: Tables or Entities. */
function ErdViewSwitch({ view, onView }: { view: ErdMode; onView: (view: ErdMode) => void }) {
  const { t } = useTranslation();
  return (
    <SegmentedControl
      size="xs"
      aria-label={t("erdModal.viewLabel")}
      value={view}
      onChange={(next) => onView(next as ErdMode)}
      data={[
        { value: "tables", label: t("erdModal.viewTables") },
        { value: "entities", label: t("erdModal.viewEntities") },
      ]}
      data-testid="erd-view-switch"
    />
  );
}

/** REQ-2368: the canvas of an ERD over the graph's node cap -- how many tables the selection holds
 * against the cap, and both ways down: fewer domains, or the ERD's filter. */
function ErdOverCap({
  count,
  cap,
  view,
  onDomains,
  onFilter,
}: {
  count: number;
  cap: number;
  view: ErdMode;
  /** Opens the domain filter; absent where the page offers none. */
  onDomains: (() => void) | null;
  onFilter: () => void;
}) {
  const { t } = useTranslation();
  return (
    <OverCapHint
      testId="erd"
      message={
        view === "entities"
          ? t("erdModal.overCapEntities", { boxes: count, cap })
          : t("erdModal.overCap", { tables: count, cap })
      }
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
  page: "tables" | "relationships" | "schema" | "entities";
  /** The Views page's ERD (REQ-1327): its panel opens only views; any other table opens on Tables. */
  viewsOnly?: boolean;
  /** The page's own item whose detail panel is open -- a table's id on Tables, a relationship's
   * on Relationships, an entity's name on Entities -- highlighted as a focus's tables are, however the ERD was opened. */
  selected?: string | null;
  /** The page's filter box: highlights what matches and dims the rest; not part of the link. */
  search?: string;
  /** Opens the panel of the page's own kind of item: a table's id on Tables, a relationship's on
   * Relationships, an entity's name on Entities. The Schema page has no panel of its own. */
  onOpen?: (id: string) => void;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  // A click leaves the form open in the panel, as a list row's does.
  const guard = useLeaveGuard();
  const place: ErdPlace = viewsOnly ? "views" : page;
  const { focus, setFocus, collapsed, expanded, mode, clearMode } = useErdView();
  const [kept, changeOptions] = useErdOptions(place);
  // REQ-2459: a link that names a view opens in it, and the place's own stands otherwise.
  const asked = mode ?? kept.view;
  const needed = asked === "entities" || focus.entities.length > 0;
  const { entities: sets, error: setsError } = useEntityTables(needed);
  // The view drawn follows the one asked for once what it needs is read: switching keeps the
  // diagram, and what is collapsed in it, until then.
  const ready = !needed || sets !== null;
  const [drawnView, setDrawnView] = useState<ErdMode | null>(null);
  if (ready && drawnView !== asked) setDrawnView(asked);
  const view = ready ? asked : drawnView;
  const options = useMemo(() => ({ ...kept, view: view ?? kept.view }), [kept, view]);
  const opens = useErdOpens({ viewsPage: viewsOnly });
  const [collapsedDomains, setCollapsedDomains] = useState<string[] | "all">([]);
  const [expandedEntities, setExpandedEntities] = useState<string[] | "all">([]);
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
  const { tables, relationships, tablesLoading, relationshipsLoading } = useErdRows({
    page,
    selected,
    allowed: withdrawn.control !== undefined,
    shown: withdrawn.include,
  });
  const { domains, loading: domainsLoading } = useDomains();
  const resolved = useMemo(
    () =>
      resolveErdFocus(
        focus,
        tables,
        domains.map((d) => d.id),
        sets,
      ),
    [focus, tables, domains, sets],
  );
  // The filter hides only the domains it offers and the reader unticked: a domain it does not offer
  // (a system domain the acting roles' domain list leaves out, ops among them) cannot be ticked
  // again from the page, so it stays drawn. REQ-2459: but on the Entities page, whose diagram is of
  // the business, a system domain is drawn only while it is ticked.
  const narrowed = useMemo(() => {
    const some = checkedDomains.size > 0 && checkedDomains.size < filterDomains.length;
    if (!some && page !== "entities") return null;
    const drawnIn = (d: string) =>
      checkedDomains.has(d) ||
      ((!some || !filterDomains.includes(d)) &&
        (page !== "entities" || !SYSTEM_DOMAIN_IDS.includes(d)));
    return new Set(tables.map((t) => t.domainId).filter(drawnIn));
  }, [checkedDomains, filterDomains, page, tables]);
  const shownDomains = resolved.shownDomains ?? narrowed;
  const filterDrawn = useCallback(
    (placed: ListedTable[]) =>
      erdFilterTables(placed, erdFilter, tableTags, view === "entities" ? sets : null),
    [erdFilter, tableTags, view, sets],
  );
  // REQ-2189: the saved layouts, the one shown (null for Automatic), and what is edited since it
  // was loaded or saved.
  const favorite = useErdFavorite(place, withdrawn.set);
  const saved = useErdSavedLayouts({
    tables,
    tablesLoading,
    shownDomains,
    filter: filterDrawn,
    entities: view === "entities" ? sets : null,
    opened: favorite.opened,
    pressed: favorite.pressed,
  });
  // REQ-2189: a saved layout chosen, or a favorite opened (REQ-2425), brings its options, the view
  // among them.
  const [applied, setApplied] = useState<StandingLayout | null>(null);
  if (saved.shown !== applied) {
    setApplied(saved.shown);
    if (saved.shown !== null) changeOptions(saved.shown.options);
  }
  const { layout, drawn, waiting } = saved;
  // Polly's read_screen reads the collapsed domains (the panel's own state) and the saved layout
  // shown, with whether it is edited since it was loaded or saved, from here.
  useScreenInputs(SCREEN[place], {
    erdView: view,
    collapsed: collapsedDomains,
    expanded: expandedEntities,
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
  const highlightEntities = useMemo(
    () => (page === "entities" && selected !== null ? [selected] : NONE),
    [page, selected],
  );
  const panelKind = PANEL_KINDS[page];
  const chooseView = (next: ErdMode) => {
    changeOptions({ view: next });
    if (mode !== null) clearMode();
    saved.arrange();
  };
  const viewSwitch = <ErdViewSwitch view={asked} onView={chooseView} />;
  if (setsError !== null && needed) {
    return (
      <Stack p="md" gap="sm" align="flex-start" data-testid="erd-entities-problem">
        {viewSwitch}
        <Alert color="red">{setsError}</Alert>
      </Stack>
    );
  }
  if (tablesLoading || relationshipsLoading || domainsLoading || view === null) {
    return <PageLoading />;
  }
  /** What goes with the reader to another page's ERD: what is drawn. The Schema page's links open the
   * item alone: a focus carried along could hide it. */
  const carried = (to: "tables" | "relationships" | "entities") => ({
    ...(page === "schema" ? {} : { ...focus, layout, filter: erdFilter }),
    ...(view === erdOpensIn(to) ? {} : { view }),
  });
  // A focus is what is shown; the page's filter stands underneath it, unchanged.
  return (
    <div className="erd-view" data-testid="erd-view">
      {focusIsOn(focus) && <ErdFocusBar resolved={resolved} onClear={() => setFocus(NO_FOCUS)} />}
      <div className="erd-view__diagram">
        <ErdPanel
          place={place}
          options={options}
          onOptions={changeOptions}
          entities={sets}
          narrowing={resolved.narrowing}
          expanded={expanded}
          onExpanded={setExpandedEntities}
          highlightEntities={highlightEntities}
          tables={drawn}
          relationships={relationships}
          domains={domains}
          checkedDomains={shownDomains}
          savedLayout={saved.shown}
          onArrange={saved.arrange}
          placesRef={saved.placesRef}
          onPlaces={saved.onPlaces}
          layoutMenu={
            <>
              {viewSwitch}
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
                    page={place}
                    filter={erdFilter}
                    panel={
                      selected === null || panelKind === null
                        ? null
                        : { kind: panelKind, id: selected }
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
              view={view}
              onDomains={
                domainsEnabled && filterDomains.length > 0 ? () => setDomainMenuOpen(true) : null
              }
              onFilter={() => filterRef.current?.focus()}
            />
          )}
          highlightTableIds={highlightTableIds}
          highlightRelationshipIds={highlightRelationshipIds}
          search={search}
          collapsed={collapsed}
          onCollapsed={setCollapsedDomains}
          opens={opens}
          onTableClick={(id) =>
            guard(() =>
              onOpen &&
              page === "tables" &&
              (!viewsOnly || tables.some((tb) => tb.id === id && tb.viewSql))
                ? onOpen(String(id))
                : navigate(erdViewHref("tables", { ...carried("tables"), table: id })),
            )
          }
          onRelationshipClick={(id) =>
            guard(() =>
              onOpen && page === "relationships"
                ? onOpen(id)
                : navigate(
                    erdViewHref("relationships", { ...carried("relationships"), relationship: id }),
                  ),
            )
          }
          onEntityClick={(name) =>
            guard(() =>
              onOpen && page === "entities"
                ? onOpen(name)
                : navigate(erdViewHref("entities", { ...carried("entities"), entity: name })),
            )
          }
        />
      </div>
    </div>
  );
}
