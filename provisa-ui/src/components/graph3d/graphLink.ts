// Copyright (c) 2026 Kenneth Stott
// Canary: f196f632-59f2-4c02-b73a-6f68dc260ba3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2136 (amended 2026-11-28): every graph view is a deep link. The page's own graph is
// `panel=graph`; one in a dialog is `graph=<id>`, the id a favorite of it has (GraphDiagramId). What
// it shows is a favorite's state (GraphDiagramState) as `g.` parameters, a list as a repeated one,
// every one of them written, so that the link never depends on what the reader it is opened by keeps.
// The Ontology page's search is the page's own `search`. A value no graph can have is refused here,
// by its parameter; one this graph does not hold, by the graph (GraphExplorer).

import type { GraphDiagramId, GraphDiagramState } from "../../api/favorites";
import { ATTRACTION_MAX, ATTRACTION_MIN } from "../../pages/tables/profile3d/attractionState";
import { TERM_STATUSES, type GraphScope } from "./graphModel";
import { DEPTHS, depthValue } from "./hops";

/** The parameter naming the graph open in a dialog. */
export const GRAPH_PARAM = "graph";
/** The Ontology page's parameter naming what it shows in its list's place: `graph`, its graph. */
export const PANEL_PARAM = "panel";
export const SEARCH_PARAM = "search";
const PREFIX = "g.";
/** Names each filter left on every choice, those added later too, which is no list of them. */
const EVERY = "g.every";
const TICKED = "g.ticked";
const FOCUS = "g.focus";

export type LinkSettings = GraphDiagramState["settings"];

/** A parameter and a value of it that is refused. */
export interface Refused {
  param: string;
  value: string;
}

/** What a link states of its graph; what it does not name is as the reader keeps it. */
export interface GraphLink {
  settings: Partial<LinkSettings>;
  /** Null when the link names none; empty, a graph focused on nothing. */
  focus: string[] | null;
  /** The navbar's domains it was drawn under, "every" for no narrowing; null when it names none. */
  ticked: string[] | "every" | null;
}

type Name = keyof LinkSettings;

/** A setting as a parameter: its text, and the setting a text reads as, undefined for none. */
interface One {
  param: string;
  write: (v: never) => string;
  read: (text: string, scope: GraphScope) => unknown;
}
const choice = (param: string, among: (scope: GraphScope) => readonly string[]): One => ({
  param: PREFIX + param,
  write: (v: string) => v,
  read: (text, scope) => (among(scope).includes(text) ? text : undefined),
});
const toggle = (param: string, on = "on", off = "off"): One => ({
  param: PREFIX + param,
  write: (v: boolean) => (v ? on : off),
  read: (text) => (text === on ? true : text === off ? false : undefined),
});

const ONES: Record<
  Exclude<Name, "layers" | "hiddenStatuses" | "domains" | "edgeTypes" | "tags" | "sensitivities">,
  One
> = {
  preset: choice("preset", (scope) => scope.presetOrder),
  flat: toggle("view", "2d", "3d"),
  depth: choice("hops", () => DEPTHS.map(depthValue)),
  layout: choice("layout", () => ["auto", "force", "layered"]),
  orphans: toggle("unconnected"),
  lateral: toggle("associations"),
  includeParameterized: toggle("parameterized"),
  includeViews: toggle("views"),
  rotate: toggle("rotate"),
  grid: toggle("grid"),
  attraction: {
    param: `${PREFIX}attraction`,
    write: (v: number) => String(v),
    read: (text) => {
      const v = text.trim() === "" ? NaN : Number(text);
      return v >= ATTRACTION_MIN && v <= ATTRACTION_MAX ? v : undefined;
    },
  },
};

/** The settings that are lists: their parameter, and the values any graph can have where those are
 * known (the others are the graph's own, which GraphExplorer knows). */
const LISTS: Record<
  Exclude<Name, keyof typeof ONES>,
  { param: string; among?: (scope: GraphScope) => readonly string[] }
> = {
  layers: { param: `${PREFIX}layers`, among: (scope) => scope.layerOrder },
  hiddenStatuses: { param: `${PREFIX}hidden`, among: () => TERM_STATUSES },
  domains: { param: `${PREFIX}domains` },
  edgeTypes: { param: `${PREFIX}edges` },
  tags: { param: `${PREFIX}tags` },
  sensitivities: { param: `${PREFIX}sensitivity` },
};
/** The lists that may be on every choice (null), by their name in `g.every`. */
const OPEN_LISTS = { domains: "domains", edges: "edgeTypes" } as const;
const NODE = /^(term:\d+|p:.+)$/s;

/** The parameter a graph's filter is named by, for a refusal. */
export const FILTER_PARAMS = {
  domains: LISTS.domains.param,
  edgeTypes: LISTS.edgeTypes.param,
  tags: LISTS.tags.param,
  sensitivities: LISTS.sensitivities.param,
  focus: FOCUS,
  layout: ONES.layout.param,
  ticked: TICKED,
} as const;

const ofGraph = (name: string) => name.startsWith(PREFIX);

/** The graph a link's `graph` names, null for an id no graph has. */
export function graphIdOf(named: string): GraphDiagramId | null {
  return named === "ontology" || named === "product-map" || NODE.test(named)
    ? (named as GraphDiagramId)
    : null;
}

/** Whether a link says what its graph shows. */
export const statesGraph = (params: URLSearchParams) => [...params.keys()].some(ofGraph);

/** Whether the Ontology page's graph is what a link shows in place of the list: itself, or expanded. */
export const showsOntology = (params: URLSearchParams) =>
  params.get(PANEL_PARAM) === "graph" || params.get(GRAPH_PARAM) === "ontology";

/** What `params` says of the graph view it is on, as one text: equal for two that show the same. */
export const linkText = (params: URLSearchParams, searched: boolean) =>
  new URLSearchParams(
    [...params].filter(([name]) => ofGraph(name) || (searched && name === SEARCH_PARAM)),
  ).toString();

/** Takes what the graph shows out of `params`. */
export function clearGraphState(params: URLSearchParams): void {
  for (const name of new Set([...params.keys()].filter(ofGraph))) params.delete(name);
}

/** Opens the graph `id` in its dialog, as the reader keeps it. */
export function openGraph(params: URLSearchParams, id: GraphDiagramId): void {
  clearGraphState(params);
  params.set(GRAPH_PARAM, id);
}

/** Takes the graph view out of `params`: the dialog, the page's own graph, and what it shows. */
export function clearGraphView(params: URLSearchParams): void {
  // The Ontology page's graph is focused by the page's search, which is in the link for it.
  if (showsOntology(params)) params.delete(SEARCH_PARAM);
  if (params.get(PANEL_PARAM) === "graph") params.delete(PANEL_PARAM);
  params.delete(GRAPH_PARAM);
  clearGraphState(params);
}

function setList(params: URLSearchParams, name: string, values: readonly string[]): void {
  // An empty list is the parameter with nothing in it: apart from one not named.
  for (const v of values.length === 0 ? [""] : values) params.append(name, v);
}

/** Names `focus` in `params`, in place of any it has. */
export function setGraphFocus(params: URLSearchParams, focus: readonly string[]): void {
  params.delete(FOCUS);
  setList(params, FOCUS, focus);
}

/** Writes what a graph shows into `params`, in place of what they say of it: `ticked` is the
 * navbar's domains, "every" for no narrowing; `searched`, its search is the page's. */
export function writeGraphState(
  params: URLSearchParams,
  state: Pick<GraphDiagramState, "settings" | "focus" | "search">,
  ticked: readonly string[] | "every",
  searched: boolean,
): void {
  clearGraphState(params);
  const { settings } = state;
  for (const [name, { param, write }] of Object.entries(ONES))
    params.set(param, write(settings[name as Name] as never));
  for (const [name, { param }] of Object.entries(LISTS)) {
    const held = settings[name as Name] as string[] | null;
    if (held !== null) setList(params, param, held);
  }
  for (const [said, name] of Object.entries(OPEN_LISTS))
    if (settings[name] === null) params.append(EVERY, said);
  if (ticked === "every") params.append(EVERY, "ticked");
  else setList(params, TICKED, ticked);
  setGraphFocus(params, state.focus);
  if (!searched) return;
  if (state.search === "") params.delete(SEARCH_PARAM);
  else params.set(SEARCH_PARAM, state.search);
}

/** What `params` says of a graph drawn by `scope`, and every value it gives that none can have. */
export function readGraphState(
  params: URLSearchParams,
  scope: GraphScope,
): { link: GraphLink; refused: Refused[] } {
  const link: GraphLink = { settings: {}, focus: null, ticked: null };
  const refused: Refused[] = [];
  const settings = link.settings as Record<string, unknown>;
  const known = new Set<string>([EVERY, TICKED, FOCUS]);
  for (const [name, one] of Object.entries(ONES)) {
    known.add(one.param);
    const [text, ...more] = params.getAll(one.param);
    if (text === undefined) continue;
    const value = one.read(text, scope);
    if (value === undefined) refused.push({ param: one.param, value: text });
    else settings[name] = value;
    // It has one value: a second is as wrong as an unknown one.
    for (const extra of more) refused.push({ param: one.param, value: extra });
  }
  const list = (param: string): string[] | null => {
    const values = params.getAll(param);
    return values.length === 0 ? null : values.filter((v) => v !== "");
  };
  for (const [name, { param, among }] of Object.entries(LISTS)) {
    known.add(param);
    const values = list(param);
    if (values === null) continue;
    for (const value of values)
      if (among !== undefined && !among(scope).includes(value)) refused.push({ param, value });
    settings[name] = values;
  }
  link.ticked = list(TICKED);
  link.focus = list(FOCUS);
  for (const value of link.focus ?? [])
    if (!NODE.test(value)) refused.push({ param: FOCUS, value });
  for (const said of params.getAll(EVERY)) {
    const name = OPEN_LISTS[said as keyof typeof OPEN_LISTS] as string | undefined;
    if (said === "ticked" && link.ticked === null) link.ticked = "every";
    else if (name !== undefined && !(name in settings)) settings[name] = null;
    // A filter both on every choice and on some is neither.
    else refused.push({ param: EVERY, value: said });
  }
  for (const [param, value] of params)
    if (ofGraph(param) && !known.has(param)) refused.push({ param, value });
  return { link, refused };
}

// What changes as the reader looks around or types, no step of its own for Back to undo.
const PASSING = new Set([ONES.attraction.param, ONES.rotate.param, TICKED, SEARCH_PARAM]);

/** Whether going from `was` to `now` (linkText) is a choice Back undoes. */
export function isStep(was: string, now: string): boolean {
  const lasting = (text: string) =>
    new URLSearchParams(
      [...new URLSearchParams(text)].filter(
        ([name, value]) => !PASSING.has(name) && !(name === EVERY && value === "ticked"),
      ),
    ).toString();
  return lasting(was) !== lasting(now);
}
