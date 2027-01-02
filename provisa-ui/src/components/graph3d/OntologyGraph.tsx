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

import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Alert, Loader } from "@mantine/core";
import { Network } from "lucide-react";
import { FitModal } from "../../pages/tables/profile3d/Expandable3D";
import { ONTOLOGY_SETTINGS, type GraphKey } from "../../pages/tables/profile3d/graphSettings";
import { useViewDomains } from "../../lib/viewDomains";
import { GraphExplorer } from "./GraphExplorer";
import { expandedGraph, graphDiagramId } from "./expandedGraph";
import { GRAPH_PARAM, PANEL_PARAM, openGraph } from "./graphLink";
import { LinkRefused } from "./LinkRefused";
import { useGraphLink, type ArrivedLink } from "./useGraphLink";
import { usePageParams } from "../list/useDetailParam";
import type { LayerId } from "./graphModel";
import {
  WHOLE,
  scopeOf,
  snippetLayers,
  type OntologyPreset,
  type SnippetPreset,
} from "./ontologyPresets";
import { useOntology, type Read } from "./useOntology";
import { useFocusCatalog } from "./useFocusCatalog";
import { useInView } from "./useInView";
import "../../pages/tables/profile3d/profile3d.css";
import "./graph3d.css";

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
  onSearch,
  onNamed,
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
  /** Takes the search its link names, with ``search``. */
  onSearch?: (search: string) => void;
  /** Told the name of the term or product it is of (``home``), once read. */
  onNamed?: (name: string) => void;
}) {
  return (
    <FitModal opened={opened} onClose={onClose} title={title} testId="graph3d-modal">
      {opened && (
        <LinkedOntology
          preset={preset}
          home={home}
          selected={selected}
          search={search}
          within={within}
          layers={layers}
          settingsKey={settingsKey}
          onSearch={onSearch}
          onNamed={onNamed}
        />
      )}
    </FitModal>
  );
}

interface WholeProps {
  preset: OntologyPreset;
  home?: SnippetPreset;
  selected: string | null;
  search?: string;
  within?: ReadonlySet<string> | null;
  layers?: LayerId[];
  settingsKey: GraphKey;
  onNamed?: (name: string) => void;
}

/** REQ-2136: the ontology in a dialog, which the address names with what it shows (useGraphLink):
 * read once the address is. */
function LinkedOntology({
  onSearch,
  ...whole
}: WholeProps & { onSearch?: (search: string) => void }) {
  const { arrived, refused } = useGraphLink({
    settingsKey: whole.settingsKey,
    scope: scopeOf(whole.home ?? whole.preset),
    onSearch,
  });
  if (refused.length > 0) return <LinkRefused refused={refused} testId="graph3d" />;
  if (arrived === null) return <Loader size="sm" data-testid="graph3d-loading" />;
  return <WholeOntology {...whole} link={arrived} />;
}

function WholeOntology({
  preset,
  home,
  selected,
  search,
  within,
  layers,
  settingsKey,
  onNamed,
  link,
}: WholeProps & { link: ArrivedLink }) {
  // A term's or a product's graph reads its focus until the reader asks for the rest of the model.
  const [rest, setRest] = useState(() => {
    const foci = link.link.focus;
    return foci !== null && !(foci.length === 1 && foci[0] === home?.focus);
  });
  const { read, drawn, query } = useOntology(home && !rest ? home : preset, true);
  // The Focus filter is offered where the page's search does not focus the graph.
  const catalog = useFocusCatalog(search === undefined);
  const name = read.all?.nodes.find((n) => n.id === home?.focus)?.label;
  useEffect(() => {
    if (name !== undefined) onNamed?.(name);
  }, [name, onNamed]);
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
      link={link}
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
export function OntologyView({
  search,
  onSearch,
}: {
  search: string;
  /** Takes the search a link to the graph names, for that visit. */
  onSearch: (search: string) => void;
}) {
  const { t } = useTranslation();
  // REQ-1723: the navbar's checked domains bound the graph, as they do the term list.
  const within = useViewDomains();
  const { read, drawn, query } = useOntology(WHOLE, true);
  // REQ-2136: the address is the page's graph's, or, expanded, its dialog's.
  const { params, write } = usePageParams();
  const open = params.get(GRAPH_PARAM) === "ontology";
  const { arrived, refused } = useGraphLink({
    settingsKey: ONTOLOGY_SETTINGS,
    scope: scopeOf(WHOLE),
    active: !params.has(GRAPH_PARAM),
    own: true,
    onSearch,
  });
  if (refused.length > 0) return <LinkRefused refused={refused} testId="ontology" />;
  if (read.error || read.all === null) return <ReadState read={read} testId="ontology-view" />;
  return (
    // In place of the term list it takes the list's space: the stage fills down to the page's foot.
    <div
      data-testid="ontology-view"
      style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column" }}
    >
      {arrived !== null && (
        <GraphExplorer
          data={drawn}
          query={query(read.all)}
          scope={scopeOf(WHOLE)}
          preset="ontology"
          depth={WHOLE.depth}
          search={search}
          onExpand={() => write((p) => p.set(GRAPH_PARAM, "ontology"))}
          settingsKey={ONTOLOGY_SETTINGS}
          exportName="ontology"
          within={within}
          link={arrived}
          testId="ontology"
          remember="ontology"
        />
      )}
      <OntologyModal
        opened={open}
        onClose={() =>
          write((p) => {
            // What it shows is the page's graph's too.
            p.delete(GRAPH_PARAM);
            p.set(PANEL_PARAM, "graph");
          })
        }
        title={t("graph3d.ontologyTitle")}
        selected={null}
        search={search}
        onSearch={onSearch}
        within={within}
      />
    </div>
  );
}

/** A snippet of the ontology -- a term's page's (focused on the term), a product's panel's
 * (focused on the product) -- read and drawn once it scrolls into view. Its expand button opens
 * on its focus alone, the rest of the model on asking, in the page's dialog (LinkedGraph). ``name``
 * names its exports. */
export function OntologySnippet({
  preset,
  name,
  testId,
}: {
  preset: SnippetPreset;
  name: string;
  testId: string;
}) {
  const { ref, seen } = useInView<HTMLDivElement>();
  const { read, drawn, query } = useOntology(preset, seen);
  // REQ-1723, REQ-2143 (amended 2026-12-07): the navbar's checked domains bound a term's graph
  // expanded, the rest of the model included, as they do the Ontology page's.
  const within = useViewDomains();
  const { write } = usePageParams();
  // Each snippet remembers its own settings, apart from the whole ontology's; its options (hops,
  // Include parameterized tables, Include views, Related tables, 2D/3D) are its expanded graph's.
  // Both are kept for the one term or product the graph is of (REQ-2174, amended 2026-12-21).
  const settingsKey = useMemo(
    () => ({ kind: "ontology-snippet", subject: preset.focus }),
    [preset.focus],
  );
  const expanded = useMemo(() => expandedGraph(preset, within), [preset, within]);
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
          onExpand={() => write((p) => openGraph(p, graphDiagramId(expanded.settingsKey)))}
          settingsKey={settingsKey}
          optionsKey={expanded.settingsKey}
          optionsLayers={expanded.layers}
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
    </div>
  );
}

/** The Data Products page's entry point: the Product map, opened on every product, its member
 * tables and the links between products (REQ-2174, amended 2026-11-12, THE PRODUCT MAP OPENS ON
 * PRODUCTS); columns and terms are layers the reader turns on, unless their saved settings say
 * otherwise. */
export function ProductMapButton() {
  const { t } = useTranslation();
  const { write } = usePageParams();
  // Icon only (maintainer 2026-11-28): its words are the page header command's card (PageCommand),
  // so the icon carries no label or card of its own.
  return (
    <ActionIcon
      variant="subtle"
      aria-label={t("graph3d.productMap")}
      onClick={() => write((p) => openGraph(p, "product-map"))}
      data-testid="product-map-open"
    >
      <Network size={14} />
    </ActionIcon>
  );
}
