// Copyright (c) 2026 Kenneth Stott
// Canary: 4f6c2a83-9d15-4b7e-8a3c-e1d7b0f5c926
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-10-28, ONE ONTOLOGY GRAPH; EVERY OTHER GRAPH IS A SNIPPET OF IT): the one
// graph's view -- the ontology as a 3D network or a 2D lane diagram, whose contents are layers the
// user turns on and off, filtered by domain, tag and a focus with its depth, under named presets
// that set the layers and the layout. A layer the data has nothing in is not offered. A snippet
// (a term's page, a product's panel) is the same view with only its 2D/3D and depth controls.
// (Amended 2026-11-07, WHAT THE GRAPH DRAWS:) the depth control is "Hops from <focus>", counted
// from the focus alone (amended 2026-11-12: each hop a step between terms, then All); Related tables draws the tables related to those drawn, one step, in 3D;
// a table's columns tied to no term drawn fold into one node; Reset view folds every table back.

import { useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Chip, Group, Loader, SegmentedControl, Stack, Text } from "@mantine/core";
import { useNavigate } from "react-router-dom";
import { SummaryMultiSelect } from "./SummaryMultiSelect";
import { GRAPH_NODE_CAPS } from "../provisa-graph/cap";
import { OverCapHint } from "../provisa-graph/OverCapHint";
import { useWithoutParameterized } from "./useWithoutParameterized";
import { useWithoutViews } from "./useWithoutViews";
import { useGraphOptions } from "./useGraphOptions";
import { useEntitySources } from "./useEntitySources";
import { HopsControl } from "./HopsControl";
import { depthOf, depthValue } from "./hops";
import { useDomainFilter } from "../../context/DomainFilterContext";
import { AttractionSlider } from "../../pages/tables/profile3d/Attraction";
import { ATTRACTION_MAX, ATTRACTION_MIN } from "../../pages/tables/profile3d/attractionState";
import { Tip } from "../Tip";
import { ResetSettingsButton } from "../../pages/tables/profile3d/ResetSettingsButton";
import {
  chosenNow,
  selectionToSave,
  useGraphSettings,
  type GraphKey,
} from "../../pages/tables/profile3d/graphSettings";
import { matchesSearch, searchItems, type SearchGroups } from "../../lib/searchItems";
import type { CameraCommand } from "../../pages/tables/profile3d/Stage3D";
import { ExpandButton } from "../../pages/tables/profile3d/Expandable3D";
import {
  NO_FILTERS,
  availableLayers,
  edgeClass,
  filterChoices,
  foldUnbound,
  kindsHeld,
  chosenLayout,
  layoutGraph,
  openingLayout,
  savedLayout,
  visibleGraph,
  type GraphData,
  type GraphFilters,
  type GraphEdge,
  type GraphScope,
  type LayerId,
  type Preset,
  type PresetId,
  type QueryScope,
  TERM_STATUSES,
  type TermStatus,
} from "./graphModel";
import type { GraphHover } from "./graphScene";
import { GraphDetail } from "./GraphDetail";
import { GraphStage, type StageState } from "./GraphStage";
import { LaneStage } from "./LaneStage";
import { laneDiagram, type Feeding } from "./laneDiagram";
import { DimensionToggle } from "./DimensionToggle";
import { GraphFavoriteStar } from "./GraphFavoriteStar";
import { LayoutToggle } from "./LayoutToggle";
import { OpenAsQuery, type CypherOf } from "./OpenAsQuery";
import type { QueryLanguage, ViewCypher } from "./useOntology";
import { focusOptions, type FocusOption } from "./useFocusCatalog";
import { termNode } from "./ontologyData";
import type { ArrivedLink, ShownState } from "./useGraphLink";
import { useLinkAnswer } from "./useLinkAnswer";
import { LinkRefused } from "./LinkRefused";
import type { Included } from "./included";
import { nodeHref } from "./nodeHref";
import { LayersMenu, TermsMenu } from "./OntologyMenus";
import { SidePanel } from "../collapsible/SidePanel";
import { TourRunningContext } from "../../tour/tourRunning";
import "../../pages/tables/profile3d/profile3d.css";
import "./graph3d.css";

/** The statuses a term can be filtered by (REQ-2130); a live term is always drawn. */
const STATUSES: TermStatus[] = ["draft", "deprecated", "retired"];

/** Layers toggled beside the filters rather than in the Layers row: the Ontology View's Columns,
 * and Related tables (REQ-2174, amended 2026-11-07). */
const BESIDE_FILTERS: ReadonlySet<LayerId> = new Set(["columns", "related"]);

/** Layers the 2D view never draws: it is products, tables, columns and terms alone (REQ-2174,
 * amended 2026-11-07), so neither is read for it. */
const NOT_IN_2D: ReadonlySet<LayerId> = new Set(["related", "lineage"]);

/** The layers a term drawn brings with it, whatever the hop (REQ-2174, amended 2026-11-12): read
 * while chosen though the opening read, nearer the focus, found nothing in them. */
const GROUNDING: ReadonlySet<LayerId> = new Set(["columns", "data"]);

/** A term's node id's prefix (ontologyData.termNode). */
const TERM_NODE = termNode(0).slice(0, -1);

export function GraphExplorer({
  data,
  scope,
  preset: initialPreset,
  focus: initialFocus = null,
  home = null,
  onRest,
  selected: initialSelected = initialFocus,
  depth: initialDepth,
  layers: openingLayers,
  snippet = false,
  opensFlat = false,
  remember,
  onExpand,
  search,
  settingsKey,
  optionsKey,
  optionsLayers,
  exportName,
  query,
  within = null,
  link,
  testId = "graph3d",
}: {
  data: GraphData;
  scope: GraphScope;
  preset: PresetId;
  focus?: string | null;
  /** The product this view is the graph of: focused on it by the Focus filter, it offers the
   * rest of the model on asking, and Set Defaults comes back to it. */
  home?: string | null;
  /** Told whether the rest of the model is being shown, the page reading it then. */
  onRest?: (rest: boolean) => void;
  /** The node selected when the view opens, the focus by default: the whole ontology a snippet
   * expands to opens with the snippet's focus selected (REQ-2174), drawing everything. */
  selected?: string | null;
  /** How many hops from a focus or a search's matches are drawn (and read). */
  depth: number;
  /** The layers it opens with where they are not its preset's (a product's snippet draws the
   * Data layer's product). */
  layers?: LayerId[];
  /** A glance (a term's page, a product's panel): its 2D/3D and depth controls and its expand
   * button, no filters or detail panel. */
  snippet?: boolean;
  /** Drawn in 2D until the reader has chosen otherwise (a term's graph). */
  opensFlat?: boolean;
  /** REQ-2239: what the graph's view is remembered as, in 2D and in 3D: a page's own graph. Not
   * given, a graph opens afresh. */
  remember?: string;
  /** Drawn in place: its expand button opens it at 95% of the viewport. */
  onExpand?: () => void;
  /** The page's search, focusing the graph in place of its own focus field: the terms and
   * products it matches (searchItems' rule) and their neighbourhoods; empty, the whole graph. */
  search?: string;
  /** Which graph's settings these are (graphSettings.ts): kept across reloads, per graph. */
  settingsKey: GraphKey;
  /** Where its options -- hops, Include parameterized tables, Include views, Related tables,
   * 2D/3D -- are kept, ``settingsKey`` unless named: an inline graph names its expanded graph's, so
   * the two open with the same options and a change in either shows in the other (maintainer
   * 2026-12-21), while the expanded graph's other settings stay its own. */
  optionsKey?: GraphKey;
  /** The layers the graph kept under ``optionsKey`` opens with, where its Related tables is kept
   * (an inline graph's expanded graph's layers); this graph's own unless named. */
  optionsLayers?: LayerId[];
  /** What the graph's exports are named after; the preset drawn is added ("ontology-taxonomy"). */
  exportName: string;
  /** REQ-2136: the layers and the domain, edge type and status filters run in the view's query.
   * The page reads ``data`` for the scope ``onScope`` reports; ``all`` (every layer, no filter)
   * is what the controls choose from, since ``data`` holds only what the filters keep. */
  query?: {
    all: GraphData;
    onScope: (s: QueryScope) => void;
    /** The query the view opens as, by its Include options; null while there is none. */
    text: ((include: Included) => string) | null;
    /** The language ``text`` is written in: GraphQL, or Cypher for All hops (REQ-2174, amended
     * 2026-11-26); null while there is no text. */
    language: QueryLanguage | null;
    /** REQ-2136, REQ-2174: the view's terms as one Cypher query, in every state; null for none. */
    cypher?: ViewCypher | null;
    /** The focus the query itself states (a product's graph, read for that product): no
     * neighbourhood beyond the query's own. */
    own?: string;
    /** REQ-2143: said in place of the graph when the query would read more than the budget. */
    notice?: string | null;
    /** REQ-2143: ``data`` is the overview -- the domains with their counts -- and picking a domain
     * narrows the graph to it. */
    overview?: boolean;
    /** Told the tables expanded: the page reads a table's columns beyond those it read. */
    onExpanded?: (tables: ReadonlySet<string>) => void;
    /** Every term and product the role may read within the navbar's domains (useFocusCatalog):
     * the Focus filter offers them, not only those read for the neighbourhood drawn; null while
     * it is being read. */
    catalog?: FocusOption[] | null;
    /** What the controls choose from, or what is drawn, is still being read for the view's scope. */
    pending?: boolean;
    /** ``all`` is past the budget: its domains alone, no edge type, tag or sensitivity. */
    domainsOnly?: boolean;
  };
  /** REQ-1723: the navbar's checked domains (useViewDomains), null for no narrowing. The graph
   * holds only what is in them; its own domain filter chooses among them, narrowing further and
   * never past them. */
  within?: ReadonlySet<string> | null;
  /** REQ-2136: the address the graph is open at (useGraphLink), whose settings stand over the
   * remembered ones already: its focus is taken from it, what it names is judged by what the graph
   * holds, and it is told what the graph shows. None for a snippet, which is no view of its own. */
  link?: ArrivedLink;
  testId?: string;
}) {
  const { t } = useTranslation();
  const presetOf = (p: PresetId): Preset => {
    const found = scope.presets[p];
    if (!found) throw new Error(`No ${p} preset in this graph`);
    return found;
  };
  const every = query?.all ?? data;
  const offered = useMemo(() => availableLayers(every, scope), [every, scope]);
  // The domain filter offers the navbar's domains alone (REQ-1723).
  const choices = useMemo(() => {
    const c = filterChoices(every);
    return within ? { ...c, domains: c.domains.filter((d) => within.has(d)) } : c;
  }, [every, within]);
  const edgeTypes = useMemo(
    () =>
      [
        ...new Set(
          every.edges.filter((e) => scope.typedKinds.includes(e.kind)).map((e) => e.label ?? ""),
        ),
      ]
        .filter(Boolean)
        .sort(),
    [every, scope],
  );
  const hasStatus = useMemo(() => every.nodes.some((n) => n.status !== undefined), [every]);
  const hasTerms = useMemo(() => every.nodes.some((n) => n.type === "term"), [every]);
  // Everything the reader sets here is remembered for this graph (graphSettings.ts): the preset,
  // layers, toggles and filters. The focus is the page's (its search, or the product it opened on)
  // and is not kept. Where the reader left the camera is, for a page's graph (``remember``).
  const [saved, save, resetSettings] = useGraphSettings(settingsKey, {
    preset: initialPreset as string,
    layers: (openingLayers ?? presetOf(initialPreset).layers) as string[],
    // Terms left with no relationship under the chosen edge types and domains: drawn until unchecked.
    orphans: true as boolean,
    rotate: false as boolean,
    attraction: 1 as number,
    // The floor grid is not drawn until the reader turns Grid on (REQ-2239, amended 2026-11-13).
    grid: false as boolean,
    // REQ-2174: auto opens in the preset's own layout, else Force; else the reader's Force or Layered.
    layout: "auto" as string,
    // REQ-2174 (ONE ONTOLOGY GRAPH): whether lateral term edges (related to, synonym of...) are drawn.
    lateral: true as boolean,
    // null: every domain, every edge type (or the preset's own), so a new one is drawn too.
    domains: null as string[] | null,
    edgeTypes: null as string[] | null,
    hiddenStatuses: scope.hiddenStatuses as string[],
    tags: [] as string[],
    sensitivities: [] as string[],
  });
  // Its options (hops, Include parameterized tables, Include views, Related tables, 2D/3D), per
  // graph.
  const options = useGraphOptions(
    optionsKey ?? settingsKey,
    opensFlat,
    initialDepth,
    optionsLayers ?? openingLayers ?? presetOf(initialPreset).layers,
  );
  const [relatedOn, setRelated] = options.related;
  const preset: PresetId = scope.presetOrder.includes(saved.preset as PresetId)
    ? (saved.preset as PresetId)
    : initialPreset;
  const presetOwn = scope.presets[preset]?.edgeTypes;
  const presetTypes = useMemo(() => presetOwn ?? edgeTypes, [presetOwn, edgeTypes]);
  const savedLayers = saved.layers as string[];
  // A tour shows the 2D graph, whatever the reader keeps for this graph, and leaves that choice
  // as it was: a change made during a tour holds for the tour alone.
  const touring = useContext(TourRunningContext);
  const [tourFlat, setTourFlat] = useState(true);
  const flat = touring ? tourFlat : options.flat;
  // A layer the graph always draws is on whatever was remembered (an old "ontology off" too).
  // REQ-2174 (2D SHOWS ONLY 2D CONTROLS): in 2D the lane diagram is the only layout and the
  // Layers control is not shown, so the preset's own layers are drawn.
  const presetLayers = openingLayers ?? presetOf(preset).layers;
  // In 3D Related tables is the options' (kept with the expanded graph's), not the saved layers'.
  const layers = useMemo(
    () =>
      new Set([
        ...scope.implicitLayers,
        ...(flat
          ? presetLayers
          : [
              ...savedLayers.filter(
                (l): l is LayerId => l !== "related" && scope.layerOrder.includes(l as LayerId),
              ),
              ...(relatedOn && scope.layerOrder.includes("related") ? (["related"] as const) : []),
            ]),
      ]),
    [savedLayers, scope, flat, presetLayers, relatedOn],
  );
  const orphans = saved.orphans as boolean;
  const rotate = saved.rotate as boolean;
  const attraction = Math.min(ATTRACTION_MAX, Math.max(ATTRACTION_MIN, saved.attraction as number));
  const grid = saved.grid as boolean;
  const [focus, setFocus] = useState<string[]>(
    link?.link.focus ?? (initialFocus ? [initialFocus] : []),
  );
  // Another link arrived (Back): the focus it names is the graph's.
  const [linkSeq, setLinkSeq] = useState(link?.seq);
  if (link !== undefined && link.seq !== linkSeq) {
    setLinkSeq(link.seq);
    if (link.link.focus !== null) setFocus(link.link.focus);
  }
  const { depth, setDepth } = options;
  const lateral = saved.lateral as boolean;
  // The neighbourhood a focus draws, to the depth chosen.
  const reachScope = useMemo(
    () => ({ ...scope, neighbourhood: { ...scope.neighbourhood, depth } }),
    [scope, depth],
  );
  const savedDomains = saved.domains as string[] | null;
  const savedTypes = saved.edgeTypes as string[] | null;
  const savedStatuses = saved.hiddenStatuses as string[];
  const savedTags = saved.tags as string[];
  const savedSensitivities = saved.sensitivities as string[];
  const filters: GraphFilters = useMemo(
    () => ({
      ...NO_FILTERS,
      focus,
      domains: chosenNow(savedDomains, choices.domains),
      edgeTypes: savedTypes === null ? presetTypes : chosenNow(savedTypes, edgeTypes),
      hiddenStatuses: savedStatuses.filter((st): st is TermStatus =>
        TERM_STATUSES.includes(st as TermStatus),
      ),
      tags: chosenNow(savedTags, choices.tags),
      sensitivities: chosenNow(savedSensitivities, choices.sensitivities),
    }),
    [
      focus,
      savedDomains,
      savedTypes,
      savedStatuses,
      savedTags,
      savedSensitivities,
      choices,
      presetTypes,
      edgeTypes,
    ],
  );
  const setFilters = (change: (f: GraphFilters) => GraphFilters) => {
    const next = change(filters);
    if (next.focus !== filters.focus) setFocus(next.focus);
    if (next.domains !== filters.domains)
      save("domains", selectionToSave(next.domains, choices.domains));
    if (next.edgeTypes !== filters.edgeTypes)
      save(
        "edgeTypes",
        presetTypes.length === next.edgeTypes.length &&
          presetTypes.every((x) => next.edgeTypes.includes(x))
          ? null
          : [...next.edgeTypes],
      );
    if (next.hiddenStatuses !== filters.hiddenStatuses)
      save("hiddenStatuses", [...next.hiddenStatuses]);
    if (next.tags !== filters.tags) save("tags", [...next.tags]);
    if (next.sensitivities !== filters.sensitivities)
      save("sensitivities", [...next.sensitivities]);
  };
  const setOrphans = (on: boolean) => save("orphans", on);
  const setRotate = (on: boolean) => save("rotate", on);
  const setAttraction = (v: number) => save("attraction", v);
  const setGrid = (on: boolean) => save("grid", on);
  const setFlat = (on: boolean) => (touring ? setTourFlat(on) : options.setFlat(on));
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const toggleExpanded = (id: string) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  const onExpanded = query?.onExpanded;
  useEffect(() => onExpanded?.(expanded), [onExpanded, expanded]);
  const [frame, setFrame] = useState(0);
  // A product's graph shows the rest of the model whenever its focus is anything but the product.
  const showsRest = home !== null && !(focus.length === 1 && focus[0] === home);
  useEffect(() => onRest?.(showsRest), [onRest, showsRest]);
  // What the control brings in is read after it flips: the camera fits a product's graph whenever
  // what it read has changed (a column opened in place changes no read, and leaves the camera be).
  const stageFrame = home === null ? frame : `${frame}:${data.nodes.map((n) => n.id).join()}`;
  const [picked, setSelected] = useState<string | null>(initialSelected);
  const [hover, setHover] = useState<GraphHover | null>(null);
  const [command, setCommand] = useState<CameraCommand | null>(null);
  // REQ-2239: counts the side panel's hides and shows, each fitting the graph to its canvas again.
  const [refit, setRefit] = useState(0);
  // Counts the nodes picked, each showing the detail panel if it was hidden.
  const [picks, setPicks] = useState(0);
  const move = (kind: CameraCommand["kind"], target: string | null) =>
    setCommand((c) => ({ kind, target, seq: c == null ? 1 : c.seq + 1 }));

  // The Product map's Tables are the tables of the columns drawn: without Columns, there are none
  // to draw.
  const on = useMemo(
    () =>
      new Set(
        [...layers].filter(
          (l) =>
            (offered.has(l) || GROUNDING.has(l)) &&
            (l !== "ownerTables" || layers.has("columns")) &&
            !(flat && NOT_IN_2D.has(l)),
        ),
      ),
    [layers, offered, flat],
  );
  // Every choice chosen is no narrowing at all: the graph is drawn as if unfiltered, nodes that
  // carry no domain included.
  const narrowed = useMemo(() => {
    const all = (chosen: string[], among: string[]) =>
      among.length > 0 && among.every((v) => chosen.includes(v)) ? [] : chosen;
    // Inside the navbar's domains: the filter's choice among them, or all of them.
    const chosen = all(filters.domains, choices.domains);
    return {
      domains: within && chosen.length === 0 ? [...within].sort() : chosen,
      edgeTypes: all(filters.edgeTypes, edgeTypes),
      tags: all(filters.tags, choices.tags),
      sensitivities: all(filters.sensitivities, choices.sensitivities),
    };
  }, [filters, choices, edgeTypes, within]);
  // The scope the query reads, reported whenever it changes (a key, so an equal one is not news).
  const onScope = query?.onScope;
  // REQ-2136, REQ-2174 (amended 2026-11-26, A DRAWN GRAPH OPENS AS THE QUERY THAT DREW IT): the
  // query states the focus the view draws -- the Focus filter's, one node or several -- so the
  // query read is the neighbourhood drawn, and opens as it; with none focused, the query's own
  // (a product's graph's product). Under the page's search the search is the focus.
  const own = query?.own ?? null;
  const focusKey = search === undefined ? [...filters.focus].sort().join("\n") : "";
  const scopeKey = JSON.stringify([
    [...on].sort(),
    narrowed.domains,
    narrowed.edgeTypes,
    filters.hiddenStatuses,
    orphans,
    narrowed.tags,
    narrowed.sensitivities,
    searchItems(search ?? ""),
    flat,
    depthValue(depth),
    focusKey,
  ]);
  useEffect(() => {
    if (!onScope) return;
    const [l, domains, types, statuses, kept, tags, sensitivities, items, lanes, hops, focused] =
      JSON.parse(scopeKey) as [
        LayerId[],
        string[],
        string[],
        TermStatus[],
        boolean,
        string[],
        string[],
        SearchGroups,
        boolean,
        string,
        string,
      ];
    const chosen = focused === "" ? [] : focused.split("\n");
    onScope({
      layers: new Set(l),
      domains,
      edgeTypes: types,
      hiddenStatuses: statuses,
      orphans: kept,
      tags,
      sensitivities,
      search: items,
      lanes,
      focus: chosen.length === 0 ? own : chosen.length === 1 ? chosen[0] : chosen,
      depth: depthOf(hops),
    });
  }, [onScope, scopeKey, own]);

  // REQ-2143: the page's search is the query's own (its root filter and its neighbourhood), and so
  // is a node focused by the Focus filter (above). Under a search the Focus filter is not offered,
  // and a focus it holds is a neighbourhood the query does not state.
  const focused = search !== undefined && filters.focus.some((f) => f !== query?.own);
  // The one node the graph is focused on (not a search): what its hops are counted from.
  const focusNode = useMemo(() => {
    const id = search === undefined && filters.focus.length === 1 ? filters.focus[0] : null;
    return id === null ? null : (data.nodes.find((n) => n.id === id) ?? null);
  }, [search, filters.focus, data]);
  // What the drawing reads of ``query``: the page rebuilds the object on each render, and a drawing
  // redrawn on every render of the page loses its layout (the 2D lanes are laid out anew).
  const queried = query !== undefined;
  // The foci the query states (above): their neighbourhood is what it read.
  const queryOwnFocus = query?.own;
  const stated = useMemo(
    () =>
      new Set(
        focusKey !== "" ? focusKey.split("\n") : queryOwnFocus === undefined ? [] : [queryOwnFocus],
      ),
    [focusKey, queryOwnFocus],
  );
  // REQ-2174 (amended 2026-12-05): parameterized tables are drawn on asking, a centre always.
  const centres = [...filters.focus, ...stated];
  const params = useWithoutParameterized(data, centres, testId, options.parameterized);
  // REQ-2174 (amended 2026-12-17): views are drawn where they compute a value, all on asking.
  const views = useWithoutViews(params.graph, centres, testId, options.views);
  // ``data``, or what the Include options leave of it, as the layers, the filters and the hops
  // draw it.
  const drawOf = useCallback(
    (from: GraphData): GraphData => {
      // The page's search, when it drives the focus: what it matches, by title or definition.
      const items = search === undefined ? null : searchItems(search);
      const matched =
        items === null || items.length === 0
          ? null
          : data.nodes
              .filter((n) => n.type === "term" || n.type === "product")
              .filter((n) => matchesSearch([n.label, n.definition], items))
              .map((n) => n.id);
      // A search that matches nothing draws nothing.
      if (items !== null && items.length > 0 && matched?.length === 0)
        return { nodes: [], edges: [] };
      // Under a query the domains, edge types and statuses are its own: ``data`` is what they keep.
      // Tags are judged here: a column or a table carries its own.
      // The focus the query itself states (a term's snippet's) is read as its neighbourhood: it
      // prunes nothing more here. A product's hops are counted here too (REQ-2174, amended
      // 2026-11-07), in 2D as in 3D, a step between terms (amended 2026-11-12).
      const own = (f: string) => queried && stated.has(f) && !f.startsWith("p:");
      const narrowing = {
        ...filters,
        focus: matched ?? filters.focus.filter((f) => !own(f)),
        ...(queried
          ? {
              domains: [],
              edgeTypes: [],
              hiddenStatuses: [],
              tags: narrowed.tags,
              sensitivities: [],
            }
          : narrowed),
      };
      const all = visibleGraph(from, on, narrowing, expanded, reachScope);
      // Lateral term edges are drawn on asking; they never place a node.
      const g = lateral
        ? all
        : {
            ...all,
            edges: all.edges.filter((e) => e.kind !== "term_edge" || edgeClass(e) !== "lateral"),
          };
      // Under a query its Orphans is its own too.
      if (orphans || queried) return g;
      // An orphan has no term relationship drawn, and no column it IS while Columns is on; its
      // domain does not count.
      const related = (e: GraphEdge) => e.kind === "term_edge" || e.kind === "term_binding";
      const joined = new Set(g.edges.filter(related).flatMap((e) => [e.a, e.b]));
      const nodes = g.nodes.filter((n) => n.type !== "term" || joined.has(n.id));
      const kept = new Set(nodes.map((n) => n.id));
      // With an orphan go the edges that only placed it (its domain).
      return { nodes, edges: g.edges.filter((e) => kept.has(e.a) && kept.has(e.b)) };
    },
    [data, on, filters, narrowed, queried, stated, expanded, reachScope, orphans, search, lateral],
  );
  const whole = useMemo(() => drawOf(data), [drawOf, data]);
  const shown = useMemo(
    () => (views.graph === data ? whole : drawOf(views.graph)),
    [drawOf, views.graph, data, whole],
  );
  // REQ-2174 (amended 2026-12-24, AN OPTION WITH NOTHING TO SHOW IS NOT DRAWN): read off the graph
  // with nothing left out, so an option turned on or off never takes itself away.
  const held = useMemo(() => kindsHeld(data, whole), [data, whole]);
  // REQ-2136, REQ-2174: the view opens as its own Cypher in every state: the walk its read states,
  // or -- a focus drawing a neighbourhood the read does not state -- the terms drawn.
  const viewCypher = query?.cypher ?? null;
  // REQ-2174: it answers what the graph draws, so its Include options are in it.
  const centresKey = [...new Set(centres)].sort().join("\n");
  const [includeParameterized] = options.parameterized;
  const [includeViews] = options.views;
  const include = useMemo(
    (): Included => ({
      parameterized: includeParameterized,
      views: includeViews,
      centres: centresKey === "" ? [] : centresKey.split("\n"),
    }),
    [includeParameterized, includeViews, centresKey],
  );
  const drawnTerms = focused
    ? shown.nodes
        .filter((n) => n.type === "term" && n.id.startsWith(TERM_NODE))
        .map((n) => Number(n.id.slice(TERM_NODE.length)))
        .sort((a, b) => a - b)
        .join(",")
    : null;
  const cypherOf = useMemo((): CypherOf | null => {
    if (viewCypher === null) return null;
    const key = `${viewCypher.key}|${JSON.stringify(include)}`;
    if (drawnTerms === null) return { key, build: () => viewCypher.walk(include) };
    const terms = drawnTerms === "" ? [] : drawnTerms.split(",").map(Number);
    return { key: `${key}|${drawnTerms}`, build: () => viewCypher.drawn(terms, include) };
  }, [viewCypher, drawnTerms, include]);
  // REQ-2174 (amended 2026-11-07): in 3D a table's columns tied to no term drawn are one node.
  const folded = useMemo(
    () => foldUnbound(shown, expanded, (count) => t("graph3d.moreColumns", { count })),
    [shown, expanded, t],
  );
  const layout = chosenLayout(
    folded,
    savedLayout(saved.layout as string) ?? presetOf(preset).layout ?? null,
  );
  const layeredPossible = useMemo(() => openingLayout(folded).layeredPossible, [folded]);
  // REQ-2174: in 2D the graph is a lane diagram (laneDiagram.ts), laid out by ELK as it is drawn.
  // REQ-2368: each of 2D and 3D draws at most its own cap of nodes; over it no lane diagram is built
  // and no layout is run, and the canvas says so (the stage below).
  const cap = GRAPH_NODE_CAPS[flat ? "ontology2d" : "ontology3d"];
  const foldedOver = folded.nodes.length > cap;
  const queryAll = query?.all;
  // REQ-2459 (amended 2026-12-24): a graph holding an entity tells the tables that feed it from
  // those that refer to it, by the entity's own confirmed sources.
  const holdsEntity = useMemo(() => data.nodes.some((n) => n.entity !== undefined), [data]);
  const { sources, error: sourcesError } = useEntitySources(holdsEntity);
  const sourcesPending = holdsEntity && sources === null && sourcesError === null;
  const feeding = useMemo(
    (): Feeding | null => (sources === null ? null : { sources, focus: filters.focus }),
    [sources, filters.focus],
  );
  const lanes = useMemo(
    () => (!flat || foldedOver ? null : laneDiagram(shown, data, expanded, feeding)),
    [flat, foldedOver, shown, data, expanded, feeding],
  );
  const drawn = lanes?.graph ?? folded;
  const over = foldedOver || drawn.nodes.length > cap;
  const at = useMemo(
    () =>
      flat || over
        ? new Map<string, [number, number, number]>()
        : layoutGraph(folded, layout, attraction),
    [folded, layout, attraction, flat, over],
  );
  // What can be focused: every term and product the role may read (query.catalog), with the terms
  // and products read -- the focus being the query's own, so what is read narrows to its
  // neighbourhood -- and those the controls choose from (query.all).
  const catalog = query?.catalog;
  const focusable = useMemo(
    () =>
      focusOptions(
        catalog,
        queryAll === undefined ? data.nodes : [...queryAll.nodes, ...data.nodes],
      ),
    [data, queryAll, catalog],
  );

  // REQ-2425: what a favorite of the graph is called: the search, what it is focused on, or -- the
  // rest of the model shown -- the term or product it is of.
  const named = filters.focus.length === 0 && home !== null ? [home] : filters.focus;
  const focusedNames =
    (search ?? "").trim() ||
    focusable
      .filter((o) => named.includes(o.value))
      .map((o) => o.label)
      .join(", ");

  // REQ-2136: the graph as it stands, kept as a favorite and named in its link, which may name what
  // the graph does not hold (useLinkAnswer).
  const shownState: ShownState = {
    settings: {
      ...saved,
      preset,
      attraction,
      flat,
      depth: depthValue(depth),
      includeParameterized,
      includeViews,
    },
    focus: filters.focus,
    search: search ?? "",
  };
  const read = query?.domainsOnly === true ? null : choices;
  const missing = useLinkAnswer(
    link,
    query?.pending !== true && catalog !== null,
    {
      ...shownState,
      settings: {
        ...shownState.settings,
        // Those this graph has: a graph's remembered layers may name one since taken away.
        layers: scope.layerOrder.filter((l) =>
          l === "related" ? relatedOn : savedLayers.includes(l),
        ),
        hiddenStatuses: filters.hiddenStatuses,
        // A tour's 2D is the tour's alone.
        flat: options.flat,
        layout: savedLayout(saved.layout as string) ?? "auto",
      },
    },
    {
      domains: choices.domains,
      edgeTypes: read && edgeTypes,
      tags: read && read.tags,
      sensitivities: read && read.sensitivities,
      focus: focusable.map((o) => o.value),
      home,
      homeRead: focusable.some((o) => o.value === home),
      noLayers: !flat && saved.layout === "layered" && !layeredPossible,
    },
  );

  // Layers chosen as a set (a preset's, the Layers menu's) leave Related tables as its own
  // control has it.
  const saveLayers = (chosen: readonly LayerId[]) =>
    save("layers", [...chosen.filter((l) => l !== "related"), ...(relatedOn ? ["related"] : [])]);
  // A preset chooses its layers and its edge types afresh.
  const choosePreset = (p: PresetId) => {
    save("preset", p);
    saveLayers(presetOf(p).layers);
    save("edgeTypes", null);
    save("layout", "auto");
    setFrame((f) => f + 1);
  };
  const toggleLayer = (l: LayerId, on: boolean) =>
    save("layers", on ? [...layers, l] : [...layers].filter((x) => x !== l));

  const selected = drawn.nodes.some((n) => n.id === picked) ? picked : null;
  const navigate = useNavigate();
  const { domainsEnabled, domains: filterDomains, setDomainMenuOpen } = useDomainFilter();
  const filtersRef = useRef<HTMLDivElement | null>(null);
  // In the overview a domain picked is the domain the graph is narrowed to. A snippet has no
  // detail panel: a node clicked in it opens on its own page.
  const select = (id: string | null) => {
    // A table's folded columns open in place, as a lane's fold node does.
    const fold = id === null ? undefined : drawn.nodes.find((n) => n.id === id && n.folded);
    if (fold?.parent) {
      toggleExpanded(fold.parent);
      return;
    }
    const node = snippet && id !== null ? drawn.nodes.find((n) => n.id === id) : undefined;
    if (node) {
      navigate(nodeHref(node));
      return;
    }
    if (query?.overview && id !== null && id.startsWith("d:")) {
      setFilters((f) => ({ ...f, domains: [id.slice(2)] }));
      return;
    }
    if (id !== null) setPicks((n) => n + 1);
    setSelected(id);
  };
  // A snippet is a glance: it turns and draws no grid, whatever the saved settings say; a drag
  // stops the turning, as it does anywhere.
  const [glanceTurn, setGlanceTurn] = useState(true);
  const s: StageState = {
    graph: folded,
    at,
    frame: stageFrame,
    flat,
    layout,
    selected,
    setSelected: select,
    hover,
    setHover,
    rotate: snippet ? glanceTurn : rotate,
    setRotate: snippet ? setGlanceTurn : setRotate,
    grid: snippet ? false : grid,
    sources,
  };

  // A focus or a search draws a neighbourhood, to the depth chosen: "Hops from <focus>".
  const hasFocus = filters.focus.length > 0 || searchItems(search ?? "").length > 0;
  const hopsLabel = focusNode
    ? t("graph3d.hopsFrom", { focus: focusNode.label })
    : t("graph3d.hopsFromMatches");
  const depthControl = hasFocus && (
    <HopsControl testId={testId} label={hopsLabel} depth={depth} onChange={setDepth} />
  );
  // REQ-2174 (amended 2026-11-07): the tables related to those drawn, one step; the 3D view's.
  const relatedControl = !flat && offered.has("related") && (
    <Chip
      size="xs"
      checked={layers.has("related")}
      onChange={setRelated}
      data-testid={`${testId}-related`}
    >
      {t("graph3d.relatedTables")}
    </Chip>
  );
  const restControl = home !== null && (
    <Chip
      size="xs"
      checked={showsRest}
      onChange={(on) => setFocus(on ? [] : [home])}
      data-testid={`${testId}-rest`}
    >
      {t("graph3d.restOfModel")}
    </Chip>
  );
  // Reset view: the camera back to its resting view, and every table folded back.
  const resetView = () => {
    move("reset", null);
    setExpanded(new Set());
  };
  // A download is named after the view (REQ-2239): the graph, and its preset where that differs.
  const viewName = preset === exportName ? exportName : `${exportName}-${preset}`;
  const stage =
    missing.length > 0 ? (
      <LinkRefused refused={missing} testId={testId} />
    ) : query?.notice ? (
      <div className="p3d-stage g3d-empty" data-testid={`${testId}-over-budget`}>
        <Text size="sm" c="dimmed">
          {query.notice}
        </Text>
      </div>
    ) : over ? (
      <div
        className="p3d-stage g3d-empty"
        role="status"
        data-testid={`${testId}-over-cap`}
        data-count={drawn.nodes.length}
      >
        <Stack gap="sm" maw={480}>
          <OverCapHint
            testId={testId}
            message={t("provisaGraph.overCap", { count: drawn.nodes.length, cap })}
            domainsLabel={t("provisaGraph.overCapDomains")}
            filterLabel={t("provisaGraph.overCapFilter")}
            onDomains={
              domainsEnabled && filterDomains.length > 0 ? () => setDomainMenuOpen(true) : null
            }
            onFilter={
              snippet
                ? null
                : () => filtersRef.current?.querySelector<HTMLElement>("input, button")?.focus()
            }
          />
        </Stack>
      </div>
    ) : drawn.nodes.length === 0 ? (
      <div className="p3d-stage g3d-empty" data-testid={`${testId}-empty`}>
        <Text size="sm" c="dimmed">
          {t("graph3d.empty")}
        </Text>
      </div>
    ) : lanes && sourcesPending ? (
      // Drawn once the sources are read: the lanes are ordered by them.
      <div className="p3d-stage g3d-empty">
        <Loader size="sm" data-testid={`${testId}-sources-loading`} />
      </div>
    ) : lanes ? (
      <LaneStage
        diagram={lanes}
        sources={sources}
        selected={selected}
        setSelected={select}
        hover={hover}
        setHover={setHover}
        onMore={toggleExpanded}
        command={command}
        opensOn={focusNode?.id ?? null}
        remember={remember && `${remember}.2d`}
        exportName={viewName}
        testId={`${testId}-lanes`}
        bare={snippet}
      />
    ) : (
      <GraphStage
        s={s}
        command={command}
        exportName={viewName}
        testId={`${testId}-stage`}
        controls={{
          testId,
          onReset: resetView,
          rotate: { value: rotate, onChange: setRotate },
          grid: { value: grid, onChange: setGrid },
        }}
        bare={snippet}
        refit={refit}
        remember={remember && `${remember}.3d`}
      />
    );

  const sourcesHidden = drawn.nodes.some((n) => (sources?.get(n.id)?.hidden ?? 0) > 0);
  const sourcesNote = (sourcesError !== null || sourcesHidden) && (
    <Text size="xs" c="orange" role="status" data-testid={`${testId}-sources-note`}>
      {sourcesError !== null
        ? t("graph3d.sourcesUnread", { error: sourcesError })
        : t("graph3d.sourcesHidden")}
    </Text>
  );

  if (snippet)
    return (
      <div className="g3d-panel" data-testid={testId}>
        <Group justify="flex-end" gap="xs" className="g3d-panel-bar">
          {depthControl}
          {params.control(held.parameterized)}
          {views.control(held.views)}
          {relatedControl}
          <DimensionToggle flat={flat} onChange={setFlat} testId={testId} />
          {onExpand && <ExpandButton onClick={onExpand} testId={`${testId}-expand`} />}
        </Group>
        {sourcesNote}
        <div className="p3d g3d-panel-view">{stage}</div>
      </div>
    );

  return (
    <div className={`p3d g3d${onExpand ? " g3d-inline" : " is-expanded"}`} data-testid={testId}>
      <Group className="p3d-toolbar" gap="xs" wrap="wrap">
        <SegmentedControl
          size="xs"
          value={preset}
          onChange={(v) => choosePreset(v as PresetId)}
          data={scope.presetOrder.map((p) => ({ value: p, label: t(`graph3d.preset_${p}`) }))}
          aria-label={t("graph3d.preset")}
          data-testid={`${testId}-preset`}
        />
        {/* One group: the star stays beside the switch however the bar wraps. */}
        <Group gap={4} wrap="nowrap">
          <DimensionToggle flat={flat} onChange={setFlat} testId={testId} />
          <GraphFavoriteStar
            graph={settingsKey}
            focused={focusedNames}
            empty={drawn.nodes.length === 0}
            state={shownState}
            testId={testId}
          />
        </Group>
        {depthControl}
        {params.control(held.parameterized)}
        {views.control(held.views)}
        {restControl}
        {relatedControl}
        {/* A 2D graph is a lane diagram: it has one layout, no floor, never turns, and draws no
            lateral edge. */}
        {!flat && (
          <>
            <LayoutToggle
              layout={layout}
              layeredPossible={layeredPossible}
              onChange={(l) => save("layout", l)}
              testId={testId}
            />
            {/* REQ-2174 (THE TOGGLE IS CALLED ASSOCIATIONS): the term links that rank nothing.
                The hint is on a span round the chip: the chip's own input is hidden, so the
                pointer never enters it. */}
            <Tip text={t("graph3d.lateralHelp")}>
              <span>
                <Chip
                  size="xs"
                  checked={lateral}
                  onChange={(on) => save("lateral", on)}
                  data-testid={`${testId}-lateral`}
                >
                  {t("graph3d.lateral")}
                </Chip>
              </span>
            </Tip>
          </>
        )}
        {/* REQ-2239 (amended 2026-11-27): fitting is one control in the canvas's bar, Fit all in
            2D (GraphControls) and Reset view in 3D (Stage3D); no toolbar button repeats it. */}
        {!flat && layout === "force" && (
          <AttractionSlider value={attraction} onChange={setAttraction} testId={testId} />
        )}
        <ResetSettingsButton
          onReset={() => {
            resetSettings();
            // Options kept under another graph's key are set back there, its other settings left.
            if (optionsKey !== undefined) options.reset();
            if (home !== null) setFocus([home]);
          }}
          testId={testId}
        />
        {query && (
          <OpenAsQuery
            query={query.text === null ? null : query.text(include)}
            language={query.language}
            focused={focused}
            cypher={cypherOf}
            testId={testId}
          />
        )}
        {onExpand && <ExpandButton onClick={onExpand} testId={`${testId}-expand`} />}
      </Group>
      {!scope.menus && !flat && (
        <Group className="p3d-toolbar" gap="xs" wrap="wrap" data-testid={`${testId}-layers`}>
          <Text size="xs" c="dimmed">
            {t("graph3d.layers")}
          </Text>
          {scope.layerOrder
            .filter((l) => offered.has(l) && !BESIDE_FILTERS.has(l))
            .map((l) => (
              <Chip
                key={l}
                size="xs"
                checked={layers.has(l)}
                onChange={(on) => toggleLayer(l, on)}
                data-testid={`${testId}-layer-${l}`}
              >
                {t(`graph3d.layer_${l}`)}
              </Chip>
            ))}
        </Group>
      )}
      <Group ref={filtersRef} className="p3d-toolbar g3d-filters" gap="xs" wrap="wrap">
        {scope.menus && !flat && (
          <LayersMenu
            offered={scope.layerOrder.filter(
              (l) => offered.has(l) && !scope.implicitLayers.includes(l) && l !== "related",
            )}
            layers={layers}
            onChange={(chosen) => saveLayers([...scope.implicitLayers, ...chosen])}
            testId={testId}
          />
        )}
        {scope.menus && hasStatus && (
          <TermsMenu
            hidden={filters.hiddenStatuses}
            unconnected={scope.orphans && hasTerms ? orphans : null}
            onChange={(hidden, unconnected) => {
              setFilters((f) => ({ ...f, hiddenStatuses: hidden }));
              setOrphans(unconnected);
            }}
            testId={testId}
          />
        )}
        {!scope.menus && hasStatus && (
          <Group gap={4} data-testid={`${testId}-statuses`}>
            <Text size="xs" c="dimmed">
              {t("graph3d.show")}
            </Text>
            {STATUSES.map((st) => (
              <Chip
                key={st}
                size="xs"
                checked={!filters.hiddenStatuses.includes(st)}
                onChange={(on) =>
                  setFilters((f) => ({
                    ...f,
                    hiddenStatuses: on
                      ? f.hiddenStatuses.filter((x) => x !== st)
                      : [...f.hiddenStatuses, st],
                  }))
                }
                data-testid={`${testId}-status-${st}`}
              >
                {t(`graph3d.status_${st}`)}
              </Chip>
            ))}
          </Group>
        )}
        {edgeTypes.length > 0 && (
          <SummaryMultiSelect
            label={t("graph3d.filterEdgeType")}
            data={edgeTypes}
            value={filters.edgeTypes}
            onChange={(types) => setFilters((f) => ({ ...f, edgeTypes: types }))}
            allText={t("graph3d.allEdgeTypes")}
            someText={(count, total) => t("graph3d.someEdgeTypes", { count, total })}
            testId={`${testId}-filter-edge-type`}
          />
        )}
        <SummaryMultiSelect
          label={t("graph3d.filterDomain")}
          data={choices.domains}
          value={filters.domains}
          onChange={(domains) => setFilters((f) => ({ ...f, domains }))}
          allText={t("graph3d.allDomains")}
          someText={(count, total) => t("graph3d.someDomains", { count, total })}
          testId={`${testId}-filter-domain`}
        />
        {!scope.menus && !flat && offered.has("columns") && (
          <Chip
            size="xs"
            checked={layers.has("columns")}
            onChange={(on) => toggleLayer("columns", on)}
            data-testid={`${testId}-columns`}
          >
            {t("graph3d.columnsToggle")}
          </Chip>
        )}
        {!scope.menus && scope.orphans && hasTerms && (
          <Chip size="xs" checked={orphans} onChange={setOrphans} data-testid={`${testId}-orphans`}>
            {t("graph3d.orphans")}
          </Chip>
        )}
        {/* A filter with nothing to choose from is not offered. */}
        {choices.tags.length > 0 && (
          <SummaryMultiSelect
            label={t("graph3d.filterTag")}
            data={choices.tags}
            value={filters.tags}
            onChange={(tags) => setFilters((f) => ({ ...f, tags }))}
            allText={t("graph3d.allTags")}
            someText={(count, total) => t("graph3d.someTags", { count, total })}
            testId={`${testId}-filter-tag`}
          />
        )}
        {choices.sensitivities.length > 0 && (
          <SummaryMultiSelect
            label={t("graph3d.filterSensitivity")}
            data={choices.sensitivities}
            value={filters.sensitivities}
            onChange={(sensitivities) => setFilters((f) => ({ ...f, sensitivities }))}
            allText={t("graph3d.allSensitivities")}
            someText={(count, total) => t("graph3d.someSensitivities", { count, total })}
            testId={`${testId}-filter-sensitivity`}
          />
        )}
        {search === undefined && (
          <SummaryMultiSelect
            label={t("graph3d.filterFocus")}
            data={focusable}
            value={filters.focus}
            onChange={(focus) => setFilters((f) => ({ ...f, focus }))}
            allText={t("graph3d.allFocus")}
            someText={(count, total) => t("graph3d.someFocus", { count, total })}
            searchable
            testId={`${testId}-filter-focus`}
          />
        )}
      </Group>
      {sourcesNote}
      <div className="p3d-body">
        {stage}
        {/* REQ-2239: hidden, the canvas takes the full width and the graph is fitted to it again
         * (the lanes' graph follows its canvas's width itself). */}
        {/* A refused link's graph is not told of either (REQ-2136). */}
        {missing.length === 0 && (
          <SidePanel
            view={settingsKey.kind}
            onToggle={() => setRefit((n) => n + 1)}
            reveal={picks}
            testId={`${testId}-side-panel`}
          >
            <GraphDetail
              graph={drawn}
              data={data}
              sources={sources}
              selected={selected}
              setHover={setHover}
              expanded={expanded}
              // In 2D a table's unbound columns fold into one node, whatever the scope.
              folds={scope.foldColumns || flat}
              flat={flat}
              toggleExpanded={toggleExpanded}
              onFocus={(id) => {
                setRotate(false);
                move("focus", id);
              }}
              testId={testId}
            />
          </SidePanel>
        )}
      </div>
    </div>
  );
}
