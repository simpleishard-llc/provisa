// Copyright (c) 2026 Kenneth Stott
// Canary: 153bb4e6-5c29-4534-8de3-672359888375
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Alert, Box, Group, Loader, SegmentedControl, Stack, Text } from "@mantine/core";
import { AlertCircle } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { useDomainFilter } from "../context/DomainFilterContext";
import { useTables, useAllRelationships, useDomains } from "../hooks/useAdminQueries";
import { ErdPanel } from "../components/erd/ErdPanel";
import { useShowWithdrawn } from "../components/erd/useShowWithdrawn";
import { ErdFavoriteStar } from "../components/erd/ErdFavoriteStar";
import { ErdLayoutMenu, ErdProblem } from "../components/erd/ErdLayoutMenu";
import { ErdNewTray } from "../components/erd/ErdNewTray";
import { useErdFavorite } from "../components/erd/useErdFavorite";
import { useErdSavedLayouts } from "../components/erd/useErdSavedLayouts";
import { useErdOpens } from "../components/erd/useErdOpens";
import { useErdView } from "../components/erd/useErdView";
import { useRememberedChoice } from "../hooks/useRememberedChoice";
import { resolveErdFocus } from "../components/erd/erd-focus";
import { erdViewHref } from "../lib/entityHref";
import type { ListedTable } from "../types/admin";
import { VOYAGER_THEME_CSS, VOYAGER_VARS_ID, voyagerThemeVars } from "./schemaExplorerTheme";

/**
 * Schema Explorer — SDL sub-tab renders GraphQL Voyager in an iframe.
 * Pre-fetches introspection from the parent window, then passes it
 * as static data to Voyager inside the iframe, avoiding CDN/CORS issues.
 * When a domain is selected, filters to that domain + relationship-reachable tables.
 * ERD sub-tab embeds the same ErdPanel component the Tables and Relationships
 * pages host in their ERD view — one diagram implementation — with the same Layout menu.
 */
/** The schema ERD has no filter of its own: every table placed is drawn. */
const ALL_PLACED = (placed: ListedTable[]) => placed;
/** REQ-1976 (amended 2026-12-22): the page opens on the ERD; the viewer's last choice is kept. */
const VIEWS = ["sdl", "erd"] as const;
type SchemaView = (typeof VIEWS)[number];

export function SchemaExplorer() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { role, actingRoles } = useAuth();
  // REQ-1620: under "Role: All" the schema shown is the active set's (their meta-role's).
  const roleHeader = actingRoles;
  const { domains, checkedDomains } = useDomainFilter();
  const [view, setView] = useRememberedChoice<SchemaView>(
    "graph.schema-explorer.view",
    VIEWS,
    "erd",
  );
  const [srcDoc, setSrcDoc] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  // Voyager's document takes the app's fonts and colours. When the app's colour scheme changes
  // the values are rewritten in place: the document is not rebuilt, so the graph keeps its
  // position and its selection.
  const frame = useRef<HTMLIFrameElement>(null);
  const applyTheme = useCallback(() => {
    const vars = frame.current?.contentDocument?.getElementById(VOYAGER_VARS_ID);
    if (vars) vars.textContent = voyagerThemeVars(document.documentElement);
  }, []);
  useEffect(() => {
    const watch = new MutationObserver(applyTheme);
    watch.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-mantine-color-scheme"],
    });
    return () => watch.disconnect();
  }, [applyTheme]);

  const withdrawn = useShowWithdrawn();
  const { tables, loading: tablesLoading } = useTables({ includeWithdrawn: withdrawn.include });
  const { relationships } = useAllRelationships({ includeWithdrawn: withdrawn.include });
  const { domains: allDomains } = useDomains();

  const domainFiltered = checkedDomains.size > 0 && checkedDomains.size < domains.length;
  const domainParam = domainFiltered
    ? `?domain=${encodeURIComponent([...checkedDomains].sort().join(","))}`
    : "";
  const erdCheckedDomains = domainFiltered ? checkedDomains : null;
  // REQ-2189: the saved layouts, as the Tables and Relationships ERDs offer them; a layout's
  // selection is highlighted.
  const favorite = useErdFavorite(withdrawn.set);
  // REQ-2425: a favorite opened is a diagram: the page turns to its ERD.
  useEffect(() => {
    if (favorite.opening !== null) setView("erd");
  }, [favorite.opening, setView]);
  const saved = useErdSavedLayouts({
    tables,
    tablesLoading,
    shownDomains: erdCheckedDomains,
    filter: ALL_PLACED,
    opened: favorite.opened,
    pressed: favorite.pressed,
  });
  const { focus } = useErdView();
  const opens = useErdOpens();
  const highlightTableIds = useMemo(
    () =>
      resolveErdFocus(
        focus,
        tables,
        allDomains.map((d) => d.id),
      ).highlighted,
    [focus, tables, allDomains],
  );

  useEffect(() => {
    if (!role || roleHeader === null) return;
    /* eslint-disable-next-line react-hooks/set-state-in-effect --
       data-fetch effect: resets loading/error state before fetching introspection by design */
    setError(null);
    setSrcDoc(null);
    setLoading(true);

    fetch(`/data/introspection${domainParam}`, {
      headers: { "X-Provisa-Role": roleHeader },
    })
      .then((r) => r.json())
      .then((json) => {
        if (!json.data) throw new Error("No data in introspection response");
        const escaped = JSON.stringify(json.data);

        setSrcDoc(`<!DOCTYPE html>
<html><head>
<meta charset="utf-8">
<style>body{margin:0;overflow:hidden}#voyager{height:100vh;width:100vw}</style>
<link rel="stylesheet" href="/voyager/voyager.css">
<style id="${VOYAGER_VARS_ID}">${voyagerThemeVars(document.documentElement)}</style>
<style>${VOYAGER_THEME_CSS}</style>
<script src="/voyager/react.production.min.js"></script>
<script src="/voyager/react-dom.production.min.js"></script>
<script src="/voyager/voyager.standalone.js"></script>
</head><body>
<div id="voyager"></div>
<script>
GraphQLVoyager.renderVoyager(document.getElementById('voyager'), {
  introspection: { data: ${escaped} },
  displayOptions: { skipRelay: false, sortByAlphabet: true }
});
setTimeout(function() {
  var link = document.querySelector('a[href*="graphql-voyager"]');
  if (link) link.parentElement.style.display = 'none';
}, 500);
</script></body></html>`);
      })
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
    /* eslint-disable-next-line react-hooks/exhaustive-deps --
       depend on the acting role set's ids only; the role objects' identity changes on unrelated auth refreshes and would refetch needlessly */
  }, [roleHeader, domainParam]);

  if (!role)
    return (
      <Box className="page" p="md">
        <Text>{t("schemaExplorer.selectRole")}</Text>
      </Box>
    );

  let sdlContent;
  if (error) {
    sdlContent = (
      <Box p="md">
        <Alert
          color="red"
          icon={<AlertCircle size={16} />}
          title={t("schemaExplorer.loadFailed", { error })}
        />
      </Box>
    );
  } else if (loading || !srcDoc) {
    sdlContent = (
      <Stack align="center" justify="center" h="100%" p="md">
        <Loader size="sm" aria-label={t("schemaExplorer.loading")} />
        <Text>{t("schemaExplorer.loading")}</Text>
      </Stack>
    );
  } else {
    sdlContent = (
      <iframe
        ref={frame}
        onLoad={applyTheme}
        title="GraphQL Voyager"
        style={{ width: "100%", height: "100%", border: "none" }}
        srcDoc={srcDoc}
      />
    );
  }

  return (
    <Stack className="page" gap={0} h="100%">
      <Group pb="xs">
        <SegmentedControl
          size="xs"
          value={view}
          onChange={(v) => setView(v as SchemaView)}
          data={[
            { label: t("schemaExplorer.sdlTab"), value: "sdl" },
            { label: t("schemaExplorer.erdTab"), value: "erd" },
          ]}
        />
      </Group>
      <div className="schema-explorer-page">
        {view === "sdl" ? (
          sdlContent
        ) : (
          <ErdPanel
            tables={saved.drawn}
            relationships={relationships}
            domains={allDomains}
            checkedDomains={erdCheckedDomains}
            highlightTableIds={highlightTableIds}
            savedLayout={saved.shown}
            onArrange={saved.arrange}
            placesRef={saved.placesRef}
            layoutMenu={
              <>
                <ErdLayoutMenu
                  {...saved.menu}
                  star={
                    <ErdFavoriteStar
                      page="schema"
                      showWithdrawn={withdrawn.include}
                      empty={saved.drawn.length === 0}
                      diagramState={saved.diagramState}
                    />
                  }
                />
                <ErdProblem message={saved.layoutError ?? favorite.error} />
              </>
            }
            overlay={
              saved.waiting.length > 0 && (
                <ErdNewTray tables={saved.waiting} onPlace={saved.place} />
              )
            }
            withdrawn={withdrawn.control}
            opens={opens}
            // The item's panel, over the target page's ERD: its list's search and filters could
            // leave the item out, and a focus carried along could hide it.
            onTableClick={(id) => navigate(erdViewHref("tables", { table: id }))}
            onRelationshipClick={(id) =>
              navigate(erdViewHref("relationships", { relationship: id }))
            }
          />
        )}
      </div>
    </Stack>
  );
}
