// Copyright (c) 2026 Kenneth Stott
// Canary: 6a33afbc-6f67-436e-9558-d94064ab6711
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: a graph's favorite opened on its page, named by the link's ?favorite=. Its state is read
// as the person may read it now. Pressed in Favorites, the settings it holds -- the graph's and the
// ticked domains -- replace the current ones and stay so; a reload, Back or the bare link opens it on
// its focus, with the settings as the reader left them since. The Ontology page's graph is drawn in
// the page; any other opens expanded, whatever the page's list shows, and closing it drops the link.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Alert } from "@mantine/core";
import { isGraphState, type GraphDiagramId, type OpenedFavorite } from "../../api/favorites";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { useFavoriteOpening, useOpenedFavorite } from "../../hooks/useOpenedFavorite";
import { useViewDomains } from "../../lib/viewDomains";
import { ONTOLOGY_SETTINGS, writeGraphSettings } from "../../pages/tables/profile3d/graphSettings";
import { useDetailParam } from "../list/useDetailParam";
import { OntologyModal } from "./OntologyGraph";
import { favoriteGraph } from "./expandedGraph";

/** Mounted once by the page of a graph; draws nothing until a link names a favorite. */
export function GraphFavorite({
  page,
  onOntology,
}: {
  page: "ontology" | "products";
  /** Shows the page's own graph, on ``search``: the Ontology page's. */
  onOntology?: (search: string) => void;
}) {
  const opening = useFavoriteOpening();
  return opening === null ? null : <Opened page={page} opening={opening} onOntology={onOntology} />;
}

function Opened({
  page,
  opening,
  onOntology,
}: {
  page: "ontology" | "products";
  opening: NonNullable<ReturnType<typeof useFavoriteOpening>>;
  onOntology?: (search: string) => void;
}) {
  const { t } = useTranslation();
  const { favorite, error } = useOpenedFavorite(opening);
  const { selectDomains, domainsPending } = useDomainFilter();
  const within = useViewDomains();
  const { setParam } = useDetailParam(page);
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const held = favorite?.state ?? null;
  const state = held !== null && isGraphState(held) ? held : null;
  const id = favorite?.objectId as GraphDiagramId;
  const graph = state === null ? null : favoriteGraph(id, within);

  // The favorite whose settings are the graph's now.
  const [standing, setStanding] = useState<OpenedFavorite | null>(null);
  useEffect(() => {
    // The ticked domains are restored for the roles first: a selection made before that is lost.
    if (state === null || favorite === standing || domainsPending) return;
    if (opening.pressed !== null) {
      selectDomains(state.tickedDomains);
      writeGraphSettings(graph?.settingsKey ?? ONTOLOGY_SETTINGS, state.settings);
    }
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the settings above are now its own
    setStanding(favorite);
    if (graph === null) {
      onOntology?.(state.search);
      setParam("favorite", null, { replace: true });
    } else if (opening.pressed !== null) {
      // The page's own link: reloaded, it is no press.
      navigate({ search: params.toString() }, { replace: true });
    }
  }, [
    state,
    favorite,
    standing,
    domainsPending,
    opening,
    selectDomains,
    graph,
    onOntology,
    setParam,
    navigate,
    params,
  ]);

  // A favorite of anything else is of no graph: its link names another page.
  const problem = held !== null && state === null ? t("favorites.unavailableHint") : error;
  if (problem !== null)
    return (
      <Alert color="red" mb="sm" data-testid="graph-favorite-error">
        {problem}
      </Alert>
    );
  if (favorite === null || state === null || graph === null || favorite !== standing) return null;
  return (
    <OntologyModal
      key={`${opening.id}-${opening.pressed}`}
      opened
      onClose={() => setParam("favorite", null, { replace: true })}
      title={favorite.label}
      selected={graph.home?.focus ?? null}
      foci={state.focus}
      {...graph}
    />
  );
}
