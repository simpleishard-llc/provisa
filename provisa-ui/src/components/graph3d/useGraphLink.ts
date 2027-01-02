// Copyright (c) 2026 Kenneth Stott
// Canary: 2d09fc50-68a2-42ab-be49-b08f53c2500a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2136 (amended 2026-11-28): a graph view and its address, kept the same. A link arriving -- the
// page opened on it, Back, another link followed -- stands over what the reader keeps for the graph
// (linkGraphSettings) and sets its focus; the graph then says what it shows, which is written back,
// whole. A choice made on the graph is a step Back undoes; a slider, the search and the navbar's
// domains move the link without one. A link refused is left as it is, and nothing is written.

import { useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { GraphDiagramState } from "../../api/favorites";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { isInternalDomain } from "../../lib/internalDomains";
import { linkGraphSettings, type GraphKey } from "../../pages/tables/profile3d/graphSettings";
import { TourRunningContext } from "../../tour/tourRunning";
import { usePageParams } from "../list/useDetailParam";
import type { GraphScope } from "./graphModel";
import {
  FILTER_PARAMS,
  PANEL_PARAM,
  SEARCH_PARAM,
  isStep,
  linkText,
  readGraphState,
  statesGraph,
  writeGraphState,
  type GraphLink,
  type Refused,
} from "./graphLink";

/** What a graph shows, as it says it. */
export type ShownState = Pick<GraphDiagramState, "settings" | "focus" | "search">;

/** A link as its graph takes it. */
export interface ArrivedLink {
  /** Counts the links that arrived: the graph answers each with what it shows. */
  seq: number;
  link: GraphLink;
  /** Told what the graph shows once it stands as the link says, and at each change after. */
  onShown: (seq: number, state: ShownState) => void;
}

export interface GraphLinkView {
  /** Null until the link is read. */
  arrived: ArrivedLink | null;
  /** The values no graph can have, in which case nothing of the link is taken. */
  refused: Refused[];
}

export function useGraphLink({
  settingsKey,
  scope,
  active = true,
  own = false,
  onSearch,
}: {
  settingsKey: GraphKey;
  scope: GraphScope;
  /** Whether the address is this view's now: not while a dialog over it has it. */
  active?: boolean;
  /** The page's own graph, named by `panel`, not one in a dialog. */
  own?: boolean;
  /** Takes the search the link names: of a graph the page's search focuses. */
  onSearch?: (search: string) => void;
}): GraphLinkView {
  const { params, write } = usePageParams();
  const { domains, checkedDomains, domainsEnabled, domainsPending, selectDomains } =
    useDomainFilter();
  const touring = useContext(TourRunningContext);
  const searched = onSearch !== undefined;
  const text = linkText(params, searched);
  const [read, setRead] = useState<{ seq: number; link: GraphLink; refused: Refused[] } | null>(
    null,
  );
  const [shown, setShown] = useState<{ seq: number; state: ShownState } | null>(null);
  // The address last taken or written: any other is a link arriving.
  const handled = useRef<string | null>(null);
  // The link whose graph has said what it shows.
  const answered = useRef(0);

  // The navbar's domains: "every" is each one but the system's, as it opens (REQ-2277).
  const ticks = useMemo(() => {
    const every = domains.filter((d) => !isInternalDomain(d));
    const same = (ids: readonly string[]) =>
      ids.length === checkedDomains.size && ids.every((d) => checkedDomains.has(d));
    return {
      every,
      same,
      now: !domainsEnabled || same(every) ? ("every" as const) : [...checkedDomains],
    };
  }, [domains, checkedDomains, domainsEnabled]);

  useEffect(() => {
    if (!active) {
      handled.current = null;
      return;
    }
    // The ticked domains are restored for the roles first: a selection made before that is lost.
    if (domainsPending) return;
    if (text !== handled.current) {
      handled.current = text;
      const { link, refused } = readGraphState(params, scope);
      if (domainsEnabled && Array.isArray(link.ticked))
        for (const value of link.ticked)
          if (!domains.includes(value)) refused.push({ param: FILTER_PARAMS.ticked, value });
      const seq = (read?.seq ?? 0) + 1;
      setRead({ seq, link, refused });
      if (refused.length > 0) return;
      linkGraphSettings(settingsKey, statesGraph(params) ? link.settings : null);
      if (statesGraph(params) || params.has(SEARCH_PARAM))
        onSearch?.(params.get(SEARCH_PARAM) ?? "");
      const asked = link.ticked === "every" ? ticks.every : link.ticked;
      if (domainsEnabled && asked !== null && !ticks.same(asked)) selectDomains(asked);
      return;
    }
    if (touring || read === null || shown === null || shown.seq !== read.seq) return;
    const next = new URLSearchParams(params);
    writeGraphState(next, shown.state, ticks.now, searched);
    if (own) next.set(PANEL_PARAM, "graph");
    const now = linkText(next, searched);
    const first = answered.current !== read.seq;
    answered.current = read.seq;
    if (now === text && (!own || params.get(PANEL_PARAM) === "graph")) return;
    handled.current = now;
    write(
      (p) => {
        writeGraphState(p, shown.state, ticks.now, searched);
        if (own) p.set(PANEL_PARAM, "graph");
      },
      first || !isStep(text, now),
    );
  }, [
    active,
    domainsPending,
    text,
    params,
    scope,
    domainsEnabled,
    domains,
    settingsKey,
    onSearch,
    ticks,
    selectDomains,
    touring,
    read,
    shown,
    searched,
    own,
    write,
  ]);

  // The view closed: the graph is as the reader keeps it again.
  const { kind, subject } = settingsKey;
  useEffect(() => () => linkGraphSettings({ kind, subject }, null), [kind, subject]);

  const onShown = useCallback((seq: number, state: ShownState) => setShown({ seq, state }), []);
  return {
    arrived:
      read === null || read.refused.length > 0 ? null : { seq: read.seq, link: read.link, onShown },
    refused: read?.refused ?? [],
  };
}
