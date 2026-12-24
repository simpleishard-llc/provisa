// Copyright (c) 2026 Kenneth Stott
// Canary: 2c7e9a14-5b38-4f60-8d21-e6a3b9f4c705
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-10-28, ONE ONTOLOGY GRAPH; EVERY OTHER GRAPH IS A SNIPPET OF IT): the one
// graph -- the model's ontology in lanes: terms, the columns they bind, their tables, the products
// those tables belong to -- drawn by one component. Every other graph is a snippet of it, named by
// a focus and a depth: a term's page opens it focused on the term, a product's panel on the
// product, and the Ontology View (REQ-2130) shows it whole. (Amended 2026-11-11, A TERM OPENS ON
// ITSELF:) expanding a snippet opens on its focus alone -- a term's on the term, a product's on the
// product -- with a control showing the rest of the model, read only once asked for; only the
// Ontology page's graph opens whole. Its data is read from the ontology schema as the
// user (ontologyData.ts) once the graph is in view; three.js loads then too.

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Alert, Loader } from "@mantine/core";
import { Network } from "lucide-react";
import { FitModal } from "../../pages/tables/profile3d/Expandable3D";
import { ONTOLOGY_SETTINGS, type GraphKey } from "../../pages/tables/profile3d/graphSettings";
import { useViewDomains } from "../../lib/viewDomains";
import { GraphExplorer } from "./GraphExplorer";
import type { LayerId } from "./graphModel";
import { entityLinks } from "./laneDiagram";
import { fetchStatingRelationships, type StatingRelationship } from "../../api/entityGraph";
import {
  PRODUCT_GRAPH_LAYERS,
  PRODUCT_MAP,
  PRODUCT_MAP_LAYERS,
  TERM_GRAPH_DEPTH,
  WHOLE,
  productGraph,
  scopeOf,
  snippetLayers,
  termGraph,
  type OntologyPreset,
  type SnippetPreset,
} from "./ontologyPresets";
import { useOntology, type Read } from "./useOntology";
import { useFocusCatalog } from "./useFocusCatalog";
import { useInView } from "./useInView";
import "../../pages/tables/profile3d/profile3d.css";
import "./graph3d.css";

const PRODUCT_MAP_SETTINGS: GraphKey = { kind: "product-map", subject: null };

/** A read not yet answered, failed, or the role's to make: said in place of the graph. */
function ReadState({ read, testId }: { read: Read; testId: string }) {
  const { t } = useTranslation();
  if (read.error)
    return (
      <Alert color="red" data-testid={`${testId}-error`}>
        {t("graph3d.loadError", { error: read.error })}
      </Alert>
    );
  if (!read.done) return <Loader size="sm" data-testid={`${testId}-loading`} />;
  return (
    <Alert color="yellow" data-testid={`${testId}-unreadable`}>
      {t("graph3d.glossaryUnreadable")}
    </Alert>
  );
}

/** The ontology at 95% of the viewport, read when it opens, with ``selected`` selected.
 * ``search`` and ``within`` are the page's, as GraphExplorer takes them. ``preset`` is the whole
 * graph whose rules it draws by: the Ontology page's, or the Product map's. With ``home`` (an
 * expanded snippet: a term's graph or a product's) it opens on that focus alone, read for it, and
 * reads and shows the rest of ``preset`` only on asking. */
export function OntologyModal({
  opened,
  onClose,
  title,
  selected,
  search,
  within,
  preset = WHOLE,
  home,
  layers,
  settingsKey = ONTOLOGY_SETTINGS,
}: {
  opened: boolean;
  onClose: () => void;
  title: string;
  selected: string | null;
  search?: string;
  within?: ReadonlySet<string> | null;
  preset?: OntologyPreset;
  home?: SnippetPreset;
  /** The layers it opens with, where they are not its preset's (the Product map's products). */
  layers?: LayerId[];
  /** Its remembered settings: the whole ontology's, unless it is a view of its own. */
  settingsKey?: GraphKey;
}) {
  return (
    <FitModal opened={opened} onClose={onClose} title={title} testId="graph3d-modal">
      {opened && (
        <WholeOntology
          preset={preset}
          home={home}
          selected={selected}
          search={search}
          within={within}
          layers={layers}
          settingsKey={settingsKey}
        />
      )}
    </FitModal>
  );
}

function WholeOntology({
  preset,
  home,
  selected,
  search,
  within,
  layers,
  settingsKey,
}: {
  preset: OntologyPreset;
  home?: SnippetPreset;
  selected: string | null;
  search?: string;
  within?: ReadonlySet<string> | null;
  layers?: LayerId[];
  settingsKey: GraphKey;
}) {
  // A term's or a product's graph reads its focus until the reader asks for the rest of the model.
  const [rest, setRest] = useState(false);
  const { read, drawn, query } = useOntology(home && !rest ? home : preset, true);
  // The Focus filter is offered where the page's search does not focus the graph.
  const catalog = useFocusCatalog(search === undefined);
  if (catalog.error)
    return <ReadState read={{ all: null, error: catalog.error, done: true }} testId="graph3d" />;
  if (read.error || read.all === null) return <ReadState read={read} testId="graph3d" />;
  return (
    <GraphExplorer
      data={drawn}
      query={{ ...query(read.all), catalog: catalog.options }}
      scope={scopeOf(home ?? preset)}
      preset="ontology"
      focus={home?.focus ?? null}
      home={home?.focus}
      onRest={setRest}
      selected={selected}
      depth={home?.depth ?? preset.depth}
      opensFlat={home?.flat}
      layers={layers}
      search={search}
      settingsKey={settingsKey}
      exportName="ontology"
      within={within}
      testId="graph3d"
    />
  );
}

/** The Glossary page's control opening the Ontology View in place of the term list. */
export function OntologyToggle({
  open,
  onChange,
}: {
  open: boolean;
  onChange: (open: boolean) => void;
}) {
  const { t } = useTranslation();
  // An icon in the page's header, filled while the view is on. Its words are the page header
  // command's card (PageCommand), so the icon carries only its label, no card of its own.
  return (
    <ActionIcon
      size="input-sm"
      variant={open ? "light" : "subtle"}
      onClick={() => onChange(!open)}
      aria-label={t("graph3d.ontologyView")}
      aria-pressed={open}
      data-testid="glossary-ontology-toggle"
    >
      <Network size={16} aria-hidden />
    </ActionIcon>
  );
}

/** The Ontology page's graph: the whole ontology in place of the term list, focused by the page's
 * ``search`` (searchItems' rule), expanding to 95% of the viewport. */
export function OntologyView({ search }: { search: string }) {
  const { t } = useTranslation();
  // REQ-1723: the navbar's checked domains bound the graph, as they do the term list.
  const within = useViewDomains();
  const { read, drawn, query } = useOntology(WHOLE, true);
  const [open, setOpen] = useState(false);
  if (read.error || read.all === null) return <ReadState read={read} testId="ontology-view" />;
  return (
    // In place of the term list it takes the list's space: the stage fills down to the page's foot.
    <div
      data-testid="ontology-view"
      style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column" }}
    >
      <GraphExplorer
        data={drawn}
        query={query(read.all)}
        scope={scopeOf(WHOLE)}
        preset="ontology"
        depth={WHOLE.depth}
        search={search}
        onExpand={() => setOpen(true)}
        settingsKey={ONTOLOGY_SETTINGS}
        exportName="ontology"
        within={within}
        testId="ontology"
      />
      <OntologyModal
        opened={open}
        onClose={() => setOpen(false)}
        title={t("graph3d.ontologyTitle")}
        selected={null}
        search={search}
        within={within}
      />
    </div>
  );
}

/** A snippet of the ontology -- a term's page's (focused on the term), a product's panel's
 * (focused on the product) -- read and drawn once it scrolls into view. Its expand button opens
 * on its focus alone, the rest of the model on asking. ``name`` names its exports and its expanded
 * view. */
export function OntologySnippet({
  preset,
  name,
  testId,
}: {
  preset: SnippetPreset;
  name: string;
  testId: string;
}) {
  const { t } = useTranslation();
  const { ref, seen } = useInView<HTMLDivElement>();
  const { read, drawn, query } = useOntology(preset, seen);
  // REQ-1723, REQ-2143 (amended 2026-12-07): the navbar's checked domains bound a term's graph
  // expanded, the rest of the model included, as they do the Ontology page's.
  const within = useViewDomains();
  const [open, setOpen] = useState(false);
  // Each snippet remembers its own settings, apart from the whole ontology's; its options (hops,
  // Include parameterized tables, Include views, 2D/3D) are its expanded graph's. Both are kept
  // for the one term or product the graph is of (REQ-2174, amended 2026-12-21).
  const settingsKey = useMemo(
    () => ({ kind: "ontology-snippet", subject: preset.focus }),
    [preset.focus],
  );
  const expandedKey = useMemo(
    () => ({ kind: preset.products ? "product-graph" : "term-graph", subject: preset.focus }),
    [preset.products, preset.focus],
  );
  return (
    <div ref={ref} data-testid={`${testId}-snippet`}>
      {seen && !read.error && read.all !== null ? (
        <GraphExplorer
          // Another term's or product's graph is a new opening, with its own options.
          key={`inline-${preset.focus}`}
          data={drawn}
          query={query(read.all)}
          scope={scopeOf(preset)}
          preset="ontology"
          layers={snippetLayers(preset)}
          focus={preset.focus}
          depth={preset.depth}
          opensFlat={preset.flat}
          snippet
          onExpand={() => setOpen(true)}
          settingsKey={settingsKey}
          optionsKey={expandedKey}
          exportName={name}
          testId={testId}
        />
      ) : (
        // Until it is read and drawn it holds the panel's place under the panel's test id: the
        // card is not empty, the reader (or a test) can scroll to it, and drawing does not move
        // the page (REQ-2128: what loads in view is the panel's content, not the panel).
        <div className="g3d-panel" data-testid={testId}>
          <div className="g3d-panel-bar" />
          <div className="p3d g3d-panel-view g3d-panel-wait">
            {seen && <ReadState read={read} testId={testId} />}
          </div>
        </div>
      )}
      {/* Expanded, its focus alone at a product graph's depth, the rest on asking: a term's, the
          rest of the ontology; a product's, the Product map. */}
      <OntologyModal
        key={`expanded-${preset.focus}`}
        opened={open}
        onClose={() => setOpen(false)}
        title={t("graph3d.expandTitle", { product: name })}
        selected={preset.focus}
        {...(preset.products
          ? {
              preset: PRODUCT_MAP,
              home: productGraph(preset),
              layers: PRODUCT_GRAPH_LAYERS,
              settingsKey: expandedKey,
            }
          : {
              preset: WHOLE,
              home: termGraph(preset),
              within,
              layers: snippetLayers(preset),
              settingsKey: expandedKey,
            })}
      />
    </div>
  );
}

/** The Data Products page's entry point: the Product map, opened on every product, its member
 * tables and the links between products (REQ-2174, amended 2026-11-12, THE PRODUCT MAP OPENS ON
 * PRODUCTS); columns and terms are layers the reader turns on, unless their saved settings say
 * otherwise. */
export function ProductMapButton() {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <>
      {/* Icon only (maintainer 2026-11-28): its words are the page header command's card
          (PageCommand), so the icon carries no label or card of its own. */}
      <ActionIcon
        variant="subtle"
        aria-label={t("graph3d.productMap")}
        onClick={() => setOpen(true)}
        data-testid="product-map-open"
      >
        <Network size={14} />
      </ActionIcon>
      <OntologyModal
        opened={open}
        onClose={() => setOpen(false)}
        title={t("graph3d.productMap")}
        selected={null}
        preset={PRODUCT_MAP}
        layers={PRODUCT_MAP_LAYERS}
        settingsKey={PRODUCT_MAP_SETTINGS}
      />
    </>
  );
}

/** The Entities map's remembered settings, apart from the whole ontology's. */
const ENTITY_MAP_SETTINGS: GraphKey = { kind: "entity-map", subject: null };

/** The table relationships that are entity edges (REQ-2281, amended 2026-12-23), as the user reads
 * them; null until they are read. */
function useEntityRelationships() {
  const [relationships, setRelationships] = useState<StatingRelationship[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    fetchStatingRelationships().then(
      (r) => {
        if (live) setRelationships(r.relationships);
      },
      (e: unknown) => {
        if (live) setError(e instanceof Error ? e.message : String(e));
      },
    );
    return () => {
      live = false;
    };
  }, []);
  return { relationships, error };
}

/** REQ-2281 (amended 2026-12-03, THE ENTITY MAP IS THE ONTOLOGY GRAPH FLIPPED): the Entities page's
 * map -- the one ontology graph, read as the Ontology page's is, drawn with its lanes reversed and
 * filtered (GraphExplorer's ``entityMap``): the terms that have an entity block first, joined by the
 * table relationships between them, each by its name (amended 2026-12-23); focusing one, with the same hop control, draws its grounded
 * and related terms, then their columns, then their tables. ``focus`` names the entity it opens
 * on (its term's name), none for every entity. It is the entity model, not its records:
 * ``onEntity`` is told each entity picked on it, whose records the instance graph shows. */
export function EntityMap({
  focus,
  entity,
  asked,
  onEntity,
  recordsOf,
}: {
  focus: string | null;
  /** The entity whose detail it opens with (REQ-2450), by its term's name; none for no detail. */
  entity: string | null;
  /** Counts the entities chosen outside the map, each opening it afresh. */
  asked: number;
  onEntity: (name: string) => void;
  /** The search for a record of the entity picked, drawn in its detail (REQ-2450). */
  recordsOf: (name: string) => ReactNode;
}) {
  // REQ-1723: the navbar's checked domains bound the map, as they do the ontology's.
  const within = useViewDomains();
  const { read, drawn, query } = useOntology(WHOLE, true);
  const catalog = useFocusCatalog(true);
  const { relationships, error } = useEntityRelationships();
  const all = read.all;
  const links = useMemo(
    () => (all === null || relationships === null ? null : entityLinks(all, relationships)),
    [all, relationships],
  );
  const problem = catalog.error ?? error;
  if (problem)
    return <ReadState read={{ all: null, error: problem, done: true }} testId="entity-map" />;
  if (read.error || all === null) return <ReadState read={read} testId="entity-map" />;
  if (links === null) return <ReadState read={{ ...read, done: false }} testId="entity-map" />;
  const nodeOf = (name: string | null) =>
    name === null
      ? null
      : (all.nodes.find((n) => n.type === "term" && n.entity && n.label === name)?.id ?? null);
  const focused = nodeOf(focus);
  return (
    <div
      data-testid="entity-map-view"
      style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column" }}
    >
      <GraphExplorer
        // A new focus is a new opening: the graph opens on it.
        key={`${asked}:${focused ?? ""}`}
        data={drawn}
        query={{ ...query(all), catalog: catalog.options }}
        scope={scopeOf(WHOLE)}
        preset="ontology"
        focus={focused}
        selected={nodeOf(entity)}
        depth={focused === null ? WHOLE.depth : TERM_GRAPH_DEPTH}
        settingsKey={ENTITY_MAP_SETTINGS}
        exportName="entities"
        within={within}
        entityMap={links}
        onPick={(n) => {
          if (n.type === "term" && n.entity) onEntity(n.label);
        }}
        actionsOf={(n) => (n.type === "term" && n.entity ? recordsOf(n.label) : null)}
        testId="entity-map"
      />
    </div>
  );
}
