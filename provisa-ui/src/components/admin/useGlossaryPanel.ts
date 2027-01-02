// Copyright (c) 2026 Kenneth Stott
// Canary: b87093c2-d66c-4a50-83ea-3295269f4447
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Glossary page's per-viewer preferences, and its main panel: it reopens as it was left -- the
// graph, a term read or in its form, or with no term the stewardship summary. A link's query
// decides that visit instead and is not saved over; only the reader's own changes are.

import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigationType, useSearchParams } from "react-router-dom";
import { PANEL_PARAM, clearGraphState, clearGraphView, showsOntology } from "../graph3d/graphLink";
import {
  namedIn,
  rememberedDetail,
  usePageParams,
  useRememberedDetail,
  type DetailList,
} from "../list/useDetailParam";
import { getStored, setStored } from "../../lib/browserStorage";
import { linkedTermFilters } from "./termListFilters";
import { listGlossaryTerms, type ListedGlossaryTerm } from "../../api/glossary";
import { useNavPayload } from "../../hooks/useNavPayload";
import { useScreenInputsReader } from "../../mcp/screenState";
import {
  ONTOLOGY_SETTINGS,
  savedGraphSettings,
  writeGraphSettings,
} from "../../pages/tables/profile3d/graphSettings";

// Per-viewer list-filter preferences; never reachable from other viewers or the server.
export function readStoredBool(key: string, fallback: boolean): boolean {
  try {
    const raw = getStored(key);
    return raw === null ? fallback : raw === "true";
  } catch {
    return fallback;
  }
}

export function writeStoredBool(key: string, value: boolean): void {
  writeStored(key, String(value));
}

export function readStoredString(key: string): string | null {
  try {
    return getStored(key);
  } catch {
    return null;
  }
}

export function writeStored(key: string, value: string): void {
  try {
    setStored(key, value);
  } catch {
    // Private mode / storage disabled: the preference just doesn't persist this session.
  }
}

/**
 * REQ-2260, REQ-2277 rule 9: every term the viewer can read, not narrowed by the domains in view:
 * what a term named in the address is found in, to say why the list leaves it out (or, where it is
 * not there, that it is gone); null until read. `read` reads the list (every status) for the
 * domains in view; the unnarrowed list is that list while it is unnarrowed, and is read once per
 * domains in view otherwise.
 */
export function useReadableTerms() {
  const [readable, setReadable] = useState<ListedGlossaryTerm[] | null>(null);
  const scope = useRef<string | null>(null);
  const read = useCallback(async (domains: string[] | null): Promise<ListedGlossaryTerm[]> => {
    const listed = await listGlossaryTerms("", true, domains);
    const at = JSON.stringify(domains);
    if (domains === null || scope.current !== at) {
      const all = domains === null ? listed : await listGlossaryTerms("", true, null);
      scope.current = at;
      setReadable(all);
    }
    return listed;
  }, []);
  return [readable, read] as const;
}

/** Whether an address says nothing of the list: none but the graph it shows in its place. */
function saysNothing(params: URLSearchParams): boolean {
  const rest = new URLSearchParams(params);
  clearGraphView(rest);
  return rest.toString() === "";
}

/**
 * `list`: the terms the list shows, and why it leaves one out (REQ-2277 rule 9): a term is open
 * only while it is a row of the list.
 */
export function useGlossaryPanel(
  canEdit: boolean,
  list: DetailList,
  terms: readonly ListedGlossaryTerm[],
) {
  // REQ-1387, REQ-2241: the selected term is the URL's ?term= (the shared detail parameter), so a
  // relationship link, a shared URL, or Back and Forward all show the term it names.
  const [searchParams, setSearchParams] = useSearchParams();
  const { write } = usePageParams();
  const arrivedBy = useNavigationType();
  // REQ-2130: the Ontology View, in place of the term list while it is open. A ?term= link opens
  // the term, so it opens the list.
  const [ontology, setOntologyState] = useState(
    () =>
      showsOntology(searchParams) ||
      (namedIn("ontology", searchParams.toString()) === null &&
        readStoredString("glossary.view") === "ontology"),
  );
  // REQ-2260: a visit naming no term reopens the term left open (the shared memory of list pages),
  // once the terms are read; under the graph it waits, as the graph holds the page's place. A link
  // naming list filters (a Context Health count) decides the visit instead (maintainer
  // 2026-12-21): it opens with no term, and the term stays remembered for a plain visit.
  const [filterLink] = useState(() => linkedTermFilters(searchParams) !== null);
  const detail = useRememberedDetail(
    "ontology",
    ontology ? { shown: null, leftOut: list.leftOut } : list,
    { reopen: !filterLink },
  );
  const { open: openTerm, close: closeTerm, resolve } = detail;
  // The term the address names on arrival, whether or not the list shows it yet (useRememberedDetail
  // opens it once the list does).
  const [linked] = useState(() => namedIn("ontology", searchParams.toString()));
  // The term the page reopens: it is the page's term once the terms read hold it, while the URL is
  // given it.
  const [reopened] = useState(() =>
    saysNothing(searchParams) && !ontology ? rememberedDetail("ontology") : null,
  );
  // The term last open: under the graph a term is not in the URL (the graph is, REQ-2136), and back to the list it is open again.
  const [held, setHeld] = useState<string | null>(
    () => detail.id ?? (saysNothing(searchParams) ? rememberedDetail("ontology") : null),
  );
  if (detail.id !== null && detail.id !== held) setHeld(detail.id);
  // The list's term: open only while it is a row of the list (useRememberedDetail).
  const named = ontology ? held : detail.id;
  const parsed = named === null ? NaN : Number(named);
  const selectedId = Number.isFinite(parsed) ? parsed : null;
  const setSelectedId = useCallback(
    (id: number | null) => {
      setHeld(id === null ? null : String(id));
      if (id === null) closeTerm();
      else openTerm(String(id));
    },
    [openTerm, closeTerm],
  );
  const setOntology = (open: boolean) => {
    setOntologyState(open);
    writeStored("glossary.view", open ? "ontology" : "list");
    // REQ-2136: the graph and the list are each an address, so Back returns to the one left.
    write((p) => {
      if (open) {
        clearGraphState(p);
        p.set(PANEL_PARAM, "graph");
      } else clearGraphView(p);
    });
    if (open) closeTerm({ replace: true, keep: true });
    else if (held !== null) openTerm(held, { replace: true });
  };
  // The term open as one form (TermEditForm), or read. A URL's ?term= naming the remembered term
  // is that term reloaded, so its form reopens too.
  const [editing, setEditingState] = useState(() => {
    const opening = linked ?? reopened;
    return (
      canEdit &&
      opening !== null &&
      rememberedDetail("ontology") === opening &&
      readStoredBool("glossary.editing", false)
    );
  });
  const setEditing = useCallback((on: boolean) => {
    setEditingState(on);
    writeStoredBool("glossary.editing", on);
  }, []);

  // A link (?panel=graph, ?panel=terms, ?term=) decides the page again whenever it changes while
  // the page stays open, as it does when the page opens on it.
  const panelParam = showsOntology(searchParams) ? "graph" : searchParams.get(PANEL_PARAM);
  const [seededPanel, setSeededPanel] = useState<string | null>(null);
  if (panelParam !== seededPanel) {
    setSeededPanel(panelParam);
    if (panelParam !== null) setOntologyState(panelParam === "graph");
    // Back to the list the graph was opened from; a plain link to the page leaves it as it is.
    else if (arrivedBy === "POP") setOntologyState(false);
  }
  // The address naming a term, shown or not yet: the list is what opens, not the graph.
  const termParam = namedIn("ontology", searchParams.toString());
  const [seededTerm, setSeededTerm] = useState(termParam);
  if (termParam !== seededTerm) {
    setSeededTerm(termParam);
    if (termParam !== null) setOntologyState(false);
  }
  // ?panel=terms is read once: the page's own state holds it from there. The graph's stays, as its
  // address (REQ-2136).
  useEffect(() => {
    if (panelParam === null || panelParam === "graph") return;
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete(PANEL_PARAM);
        return next;
      },
      { replace: true },
    );
  }, [panelParam, setSearchParams]);

  // Polly's navigate: which panel, which term, and the graph's own controls.
  useNavPayload<{ panel?: "graph" | "terms"; term?: number; graph?: Record<string, unknown> }>(
    (payload) => {
      if (payload.graph) writeGraphSettings(ONTOLOGY_SETTINGS, payload.graph);
      if (payload.panel) setOntologyState(payload.panel === "graph");
      if (payload.term !== undefined) {
        setSelectedId(payload.term);
        setOntologyState(false);
      }
    },
  );

  // REQ-2115: Polly's read_screen reads the page's main panel, and the graph's controls as they
  // are remembered, from here.
  const readInputs = useCallback(() => {
    const { flat, layout, preset, layers, domains, edgeTypes } =
      savedGraphSettings(ONTOLOGY_SETTINGS);
    return {
      panel: ontology ? "graph" : "terms",
      term: selectedId,
      editing,
      graph: { flat, layout, preset, layers, domains, edgeTypes },
    };
  }, [ontology, selectedId, editing]);
  useScreenInputsReader("/context/ontology", readInputs);

  // REQ-2010: `?open=<name>` names the term to open by its name -- a demo tour's step names a term
  // so, whatever id the org gave it, and wherever the list pages it. It resolves to `?term=<id>`,
  // the open term's deep link, replacing the entry. A name two read terms share (REQ-1591) names
  // neither, and opens nothing.
  const openParam = searchParams.get("open");
  const openNamed = openParam === null ? [] : terms.filter((term) => term.name === openParam);
  const openedId =
    detail.id === null && detail.outOfList === null && openNamed.length === 1
      ? String(openNamed[0].id)
      : null;
  useEffect(() => {
    if (openedId !== null) resolve(openedId);
  }, [openedId, resolve]);

  // Each term opens read, not in the form the previous term was left in; the term the page opened
  // on keeps its remembered form. Deferred for the same set-state-in-effect rule as the list
  // refresh in GlossaryTab.
  const termOpened = useRef(
    linked !== null ? Number(linked) : reopened === null ? null : Number(reopened),
  );
  useEffect(() => {
    // Waiting for the terms read to reopen the remembered term is no change of term; closing is.
    if (selectedId === null) {
      if (held !== reopened) termOpened.current = null;
      return;
    }
    if (termOpened.current === selectedId) return;
    termOpened.current = selectedId;
    const timer = window.setTimeout(() => setEditing(false), 0);
    return () => window.clearTimeout(timer);
  }, [selectedId, setEditing, held, reopened]);

  return {
    ontology,
    setOntology,
    selectedId,
    setSelectedId,
    editing,
    setEditing,
    outOfList: ontology ? null : detail.outOfList,
  };
}
