// Copyright (c) 2026 Kenneth Stott
// Canary: 3532577d-ead2-4eea-b618-d00827c54331
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * REQ-2010: a named demo's own tour, the demo's track. Its steps are written with the demo
 * (demo/named/<name>/tour.yaml) and reach the UI on /setup/status; each names a page and one object
 * of the demo, and is turned here into a step of the tour runner. Their words are
 * tour.steps.<key>, like every other step's.
 */
import type { Capability } from "../types/auth";
import type { ExampleQuery } from "../api/setup";
import type { TourStep } from "./tourSteps";
import type { UiAction } from "../mcp/uiActions";
import { runSql } from "../api/admin";
import { documentMark } from "../lib/documentMark";
import type { TourPrerequisites } from "./tourPrerequisites";

/** REQ-2013: a demo's track needs the sources and tables its steps show. */
export function demoTourPrerequisites(defs: readonly DemoTourStepDef[]): TourPrerequisites {
  return {
    sources: defs.flatMap((d) => (d.source !== undefined ? [d.source] : [])),
    tables: defs.flatMap((d) => (d.table !== undefined ? [d.table] : [])),
  };
}

/** REQ-2012: a step asking Polly is shown only with the answer stored for it when the demo's
 * template was built; nothing is asked live, so a demo not built from a template leaves it out. */
export function demoStepShown(def: DemoTourStepDef): boolean {
  return def.polly === undefined || def.answer !== undefined;
}

/**
 * What marks a demo's track walked: the demo and a hash of its steps' keys and routes. A revised
 * track hashes differently, so a control plane that walked the old one offers the new one again.
 */
export function demoTrackStamp(name: string, defs: readonly DemoTourStepDef[]): string {
  const text = JSON.stringify(defs.map((d) => [d.key, d.route ?? null]));
  // FNV-1a, 32 bits: a short, stable fingerprint, not a secret.
  let hash = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return `${name}:${hash.toString(16).padStart(8, "0")}`;
}

/** The page a demo's tour leaves the visitor on, from "Look around on my own": tour.yaml's
 * ``landing``, its route and the capability its gate needs. */
export interface DemoLanding {
  route: string;
  capability: Capability;
}

/** A graph of View Profile Runs (ProfileRunsModal's 3D views), and its stage's test id. */
export const PROFILE_GRAPH_STAGES = {
  terrain: "terrain-stage",
  relationsMap: "relations-stage",
  jointCloud: "joint-stage",
  driftStrata: "strata-stage",
} as const;
export type ProfileGraph = keyof typeof PROFILE_GRAPH_STAGES;

/** One step of tour.yaml, as the server sends it: its page, and exactly one target. */
export interface DemoTourStepDef {
  key: string;
  route?: string;
  capability?: Capability;
  /** A source, by id: its row on the Sources page. */
  source?: string;
  /** A registered table, as `<source id>.<table name>`: its row on the Tables page. */
  table?: string;
  /** With `table`: its detail panel opened on a section, and in Columns on a tab, as
   *  `<section>[.<tab>]` (`columns.testing`: each column's fake); in Identity, on one field
   *  (`identity.region`: the table's home region). With `entity`: its panel opened on a tab
   *  (`sources`, `matching`, `references`). */
  open?: string;
  /** REQ-2281: an entity of the demo, by name (its term's): its panel opened on the Entities page
   *  from its deep link, its term, groundings and their roles, and what it resolved shown. */
  entity?: string;
  /** With `table` and `open: quality`: one graph of the table's latest profile run, drawn in its
   *  View Profile Runs window (`terrain`, `relationsMap`, `jointCloud`, `driftStrata`). The tour
   *  opens the window and picks the graph itself, then explains the graph once it is drawn. */
  graph?: ProfileGraph;
  /** A relationship, by alias: its row on the Relationships page. */
  relationship?: string;
  /** REQ-1922: a region of the platform, by id: its row on the Platform page, its row (its engine
   *  and stores) on Admin > Regions, or its tab on Admin > Federation (picked, its engine shown). */
  region?: string;
  /** REQ-1922: the legend of region purposes, on the Platform page or Admin > Regions. */
  purposes?: true;
  /** A scheduled trigger, by id: its row on the Triggers page. */
  trigger?: string;
  /** An example query of the demo, by name: opened in a new GraphiQL tab and run. */
  example?: string;
  /** A statement: opened in a new SQL explorer tab and run. */
  sql?: string;
  /** A REST call, as "<METHOD> <path>[?<params>]": driven in the OpenAPI page and run. */
  api?: string;
  /** A JSON:API request, its path and query: opened on the JSON:API page and run. */
  jsonapi?: string;
  /** A gRPC call, as the gRPC page takes one ("<Method>(by=[...], funcs=[...])"): sent. */
  grpc?: string;
  /** A Cypher query: run in a new frame of the Graph page. */
  cypher?: string;
  /** A property the Graph page's frame on screen is grouped by (`degTotal`): the frame the step
   *  before ran, kept, and grouped. */
  group_by?: string;
  /** A statement: its lineage built on the Lineage page, each column it reads traced back through
   *  the views it reads to the source fields. */
  lineage?: string;
  /** A glossary term, by name: opened on the Glossary page, its definition and links shown. */
  term?: string;
  /** A data product, by id: opened on the Data Products page, its members and lineage shown. */
  product?: string;
  /** REQ-2201: a document's public address, given to the glossary's Find terms: the tour opens
   *  the dialog, types the address, starts a scan and cancels it, then explains the stopped scan.
   *  A scan reads for minutes; the one done ahead is opened by a `scan` step. With `domains`, the
   *  domains the scan's terms are curated in, chosen before it starts: a demo in domains names
   *  them, as Find terms refuses a scan in none. */
  find_terms?: string | { url: string; domains: string[] };
  /** REQ-2201: the scan of the document at this address done ahead (the demo's setup.yaml scans it
   *  when its bundle is built): opened from Find terms' list, its candidate terms shown. */
  scan?: string;
  /** REQ-2201: a reference library document, by the address it was read from: its row on the
   *  Reference library page. */
  library?: string;
  /** A report, by its table name: opened on the Reports page, its rows shown. */
  report?: string;
  /** A role (or "all"): shown in its picker (the SQL explorer's run-as on /sql, else the header's)
   *  and picked on Next. Beside `example`, `sql` or `mcp`, picked as the step opens, and what the
   *  step names runs as it. */
  role?: string;
  /** REQ-2083: a time taken from the answer of an earlier `sql` step of the tour, row `row`
   *  (0-based) and column `column`, when this step runs -- a recording time Provisa stamped, which
   *  no tour can know in advance -- and bound to the next statement's $1, which names it as a
   *  relation's argument (`(as_recorded => $1)`, REQ-1163). The earlier step's statement is run
   *  again as it ran then (its role). */
  as_recorded_from?: { step: string; row: number; column: string };
  /** An environment of the model (REQ-2053): shown in the header's environment switcher, picked
   *  on Next, so the steps after it read that environment. */
  env?: string;
  /** REQ-2084: the demo's notebook (notebook.ipynb): its cells added to the Notebook tab's open
   *  notebook and run there, in the visitor's browser. */
  notebook?: true;
  /** REQ-2172: a question handed to the MCP explorer: its agent answers it live, as the role the
   *  header acts as, its tool calls shown as they run. */
  mcp?: string;
  /** REQ-2172: the explain of the last run_sql call the explorer's agent made: the statement it
   *  sent and the one that ran, governed for the role. */
  mcp_explain?: true;
  /** REQ-2172: the explorer's Connect Claude Desktop panel, opened: the same server, for the
   *  visitor's own agent. */
  mcp_connect?: true;
  /** A question for Polly: the panel opens on it and its stored `answer`, as an exchange. */
  polly?: string;
  /** REQ-2012: Polly's answer to `polly`, stored when the demo's template was built. */
  answer?: string;
  /** A picture beside the demo's tour.yaml (a PNG), shown in the step's popover on the page the
   *  step before it is on; the server sends it as `image_src`, a data URL. */
  image?: string;
  image_src?: string;
  /** Beside any target: another named demo, by name, its popover's "Open the <title> demo" button
   *  going to `/demos/<name>` (a demo that builds on another links back to it, and on to it). */
  demo?: string;
}

/** The graph a term's page or a product's panel draws: a step there keeps its text off it. */
const GRAPH_ON_THE_PAGE = ".g3d-panel-view";

/** View Profile Runs' close button: a graph step leaves the window as it found it. */
const PROFILE_RUNS_CLOSE = '[data-testid="profile-runs-modal"] .mantine-Modal-close';
/** View Profile Runs on a table with no run: a graph step has nothing to draw (REQ-2052). */
const PROFILE_RUNS_NONE = '[data-testid="profile-runs-none"]';

/** A Mantine modal's close button: an explain step leaves the explorer as it found it. */
const MODAL_CLOSE = ".mantine-Modal-close";

/** The glossary's Find terms (REQ-2179): its window, the scan open in it, and its close button,
 *  which a find_terms or scan step presses on leaving, so each step opens the window afresh. */
const FIND_TERMS_DIALOG = '[data-testid="find-terms-dialog"]';
const FIND_TERMS_QUEUE = '[data-testid="find-terms-queue"]';
const FIND_TERMS_CLOSE = `${FIND_TERMS_DIALOG} .mantine-Modal-close`;
/** What Find terms shows when the server refuses the scan its Start asked for. */
const FIND_TERMS_PROBLEM = '[data-testid="find-terms-problem"]';
/** Find terms' deep link (REQ-2277 rule 4) on its scan form and the scans made so far. */
const FIND_TERMS_LIST = new URLSearchParams({ findTerms: "open" }).toString();
/** The glossary's menu that offers Find terms, and its item. */
const GLOSSARY_GENERATE_MENU = "glossary-generate-menu";
const GLOSSARY_FIND_TERMS = "glossary-find-terms-btn";

/** Find terms opened from the glossary's menu, each click waiting for what it opens. */
const OPEN_FIND_TERMS = [
  {
    click: `[data-testid="${GLOSSARY_GENERATE_MENU}"]`,
    unlessPresent: `${FIND_TERMS_DIALOG}, [data-testid="${GLOSSARY_FIND_TERMS}"]`,
  },
  { click: `[data-testid="${GLOSSARY_FIND_TERMS}"]`, unlessPresent: FIND_TERMS_DIALOG },
];

/** A scan of the document at `url` that has ended `status`: its row in Find terms' list and the
 *  scan open in the window both carry these. */
function scanOf(url: string, status: "done" | "failed"): string {
  return `[data-scan-source="${documentMark(url)}"][data-scan-status="${status}"]`;
}

/** Answers that come from the server are slow on a loaded demo; a run's result waits this long. */
const RESULT_WAIT_MS = 60000;
/** A notebook's cells wait for the browser's Python to start and load its packages first. */
const NOTEBOOK_WAIT_MS = 240000;
// The SQL explorer's own run-as picker (REQ-1013), not the app-wide role: it is what the explorer's
// statements run as.
const RUN_AS = '[data-testid="sql-role"]';
// The header's role picker: what every other page's requests run as (the GraphQL page among them).
const APP_ROLE = '[data-testid="role-selector-trigger"]';
// The header's environment switcher: what every request after it is served from.
const ENV_SWITCHER = '[data-testid="env-switcher-trigger"]';
const SQL_RESULT_ROW = '.sql-results-table tbody tr:not([data-testid="results-grid-empty"])';
// A statement refused, as the explorer shows it: the provisioning close read outside its view's
// load window is refused by design, and its step shows the refusal rather than ending the tour.
const SQL_RESULT_ERROR = '[data-testid="sql-results-error"]';
// A statement run and answered with no rows: the page's "No results." of a tab not yet run is not
// this. A demo's statements answer rows, so the step stops, saying so (REQ-2052).
const SQL_RESULT_EMPTY = '[data-testid="sql-results-empty"][data-answered]';

const RELATIONSHIPS_PAGE = "/relationships";

/** REQ-1922: a region's anchor on each page that lists regions: the platform's, the org's (its
 *  engine and stores) and Federation's tab per region, which the org's engine page shares. */
const REGION_ANCHORS: Record<string, (id: string) => string> = {
  "/admin/platform": (id) => `[data-testid="platform-region-row-${id}"]`,
  "/admin/regions": (id) => `[data-testid="org-region-row-${id}"]`,
  "/admin/federation-engine": (id) => `[data-testid="federation-region-tab-${id}"]`,
  "/admin/org-engine": (id) => `[data-testid="federation-region-tab-${id}"]`,
};
/** The pages that show the legend of region purposes under their list of regions. */
const PURPOSES_PAGES = ["/admin/platform", "/admin/regions"];
const FEDERATION_PAGES = ["/admin/federation-engine", "/admin/org-engine"];

export function demoTourSteps(
  defs: readonly DemoTourStepDef[],
  examples: readonly ExampleQuery[],
  notebook: readonly string[] = [],
): TourStep[] {
  const steps: TourStep[] = [];
  let onPage: string | undefined;
  let pageCapability: Capability | undefined;
  // What each `sql` step ran as: the SQL explorer's role and time travel set by the steps before
  // it (REQ-2083), so a later step can run its statement again as it ran then.
  const ran = new Map<string, StatementRun>();
  const context: Omit<StatementRun, "sql"> = {};
  for (const def of defs) {
    onPage = def.route ?? onPage;
    pageCapability = def.route !== undefined ? def.capability : pageCapability;
    if (def.role !== undefined && onPage === "/sql") context.role = def.role;
    if (def.sql !== undefined) ran.set(def.key, { sql: def.sql, ...context });
    // A relationship step continuing on the Relationships page opens it again with its own search:
    // the route it would inherit searches for the step before's alias, which filters its row away.
    // A term step continuing on its page opens it again naming its own term (`?open=`), under the
    // page's capability: a route with none is refused by the itinerary.
    // A scan step continuing on the glossary opens Find terms by its deep link, on that page.
    const reopens =
      def.route === undefined &&
      onPage !== undefined &&
      (def.term !== undefined ||
        def.scan !== undefined ||
        (def.relationship !== undefined && onPage === RELATIONSHIPS_PAGE));
    const own = reopens ? { ...def, route: onPage, capability: pageCapability } : def;
    const shown = demoTourStep(own, examples, notebook, steps[steps.length - 1], onPage, ran);
    const step = runsAsItsRole(def) ? { ...shown, chooseFirst: rolePicker(def, onPage) } : shown;
    steps.push(def.demo !== undefined ? { ...step, demo: def.demo } : step);
  }
  return steps;
}

/** The step names a role and something to run: the role is picked as the step opens. */
function runsAsItsRole(def: DemoTourStepDef): boolean {
  return (
    def.role !== undefined &&
    (def.example !== undefined || def.sql !== undefined || def.mcp !== undefined)
  );
}

/** The picker `def.role` is chosen in: the SQL explorer's own run-as on its page, the header's
 *  role picker (what every other page's requests run as) anywhere else. */
function rolePicker(
  def: DemoTourStepDef,
  onPage: string | undefined,
): NonNullable<TourStep["chooseOnNext"]> {
  return onPage === "/sql"
    ? { open: RUN_AS, option: `[data-sql-role-option="${def.role}"]` }
    : { open: APP_ROLE, option: `[data-role-option="${def.role}"]` };
}

/** A tour statement as the SQL explorer ran it: its text and run-as role. */
export interface StatementRun {
  sql: string;
  role?: string;
}

function demoTourStep(
  def: DemoTourStepDef,
  examples: readonly ExampleQuery[],
  notebook: readonly string[],
  before: TourStep | undefined,
  onPage: string | undefined,
  ran: ReadonlyMap<string, StatementRun>,
): TourStep {
  const page = {
    key: def.key,
    ...(def.route !== undefined ? { route: def.route, capability: def.capability } : {}),
  };
  if (def.source !== undefined) {
    return { ...page, element: `[data-testid="sources-row-${def.source}"]` };
  }
  if (def.entity !== undefined) {
    // The page opens the entity its deep link names (`?entity=<name>`), on the panel's tab the
    // step names (`&section=<tab>`), read when it opens.
    const query = new URLSearchParams({
      entity: def.entity,
      ...(def.open !== undefined ? { section: def.open } : {}),
    });
    return {
      ...page,
      route: `${def.route ?? ""}?${query.toString()}`,
      element: `[data-testid="entity-detail-${def.entity}"]`,
      waitMs: RESULT_WAIT_MS,
    };
  }
  if (def.table !== undefined && def.open !== undefined) {
    // The table's detail panel, open on the section (and Columns tab) the step is about: what it
    // describes is shown only there.
    const [section, tab] = def.open.split(".");
    // In Identity the part after the dot is a field of the section, not a tab: the field is shown.
    const field = section === "identity" ? tab : undefined;
    const query = new URLSearchParams({
      open: def.table,
      section,
      ...(tab && field === undefined ? { tab } : {}),
    });
    if (def.graph !== undefined) {
      // Act, then explain (REQ-2115): the tour opens the table's View Profile Runs, which selects
      // the latest run, and picks the graph's tab; the popover then explains the graph, once its
      // scene is drawn (three.js loads on first use). Leaving the step closes the window.
      const stage = `[data-testid="${PROFILE_GRAPH_STAGES[def.graph]}"][data-ready]`;
      return {
        ...page,
        route: `${def.route ?? "/tables"}?${query.toString()}`,
        actions: [
          { do: "press", target: { testId: "table-read-view-profile-runs" } },
          { do: "press", target: { testId: `profile-tab-${def.graph}` } },
        ],
        readySelector: stage,
        element: stage,
        waitMs: RESULT_WAIT_MS,
        absent: PROFILE_RUNS_NONE,
        clickAfterNext: PROFILE_RUNS_CLOSE,
      };
    }
    return {
      ...page,
      route: `${def.route ?? "/tables"}?${query.toString()}`,
      element:
        field !== undefined
          ? `[data-testid="table-identity-${field}"]`
          : `[data-testid="table-section-${section}-panel"]`,
    };
  }
  if (def.table !== undefined) {
    return { ...page, element: `[data-table-row="${def.table}"]` };
  }
  if (def.relationship !== undefined) {
    const element = `[data-tour-relationship="${def.relationship}"]`;
    if (def.route === undefined) return { ...page, element };
    // The step that opens the page searches it by the alias, so the row is on its first page
    // whatever else the org holds: a relationship listed past the first fifty mounts no anchor.
    const query = new URLSearchParams({ search: def.relationship });
    return { ...page, route: `${def.route}?${query.toString()}`, element };
  }
  if (def.region !== undefined) {
    const anchor = onPage !== undefined ? REGION_ANCHORS[onPage] : undefined;
    // The tour test holds each region step to a page that lists regions.
    if (anchor === undefined) {
      throw new Error(`Tour: step ${def.key} shows region "${def.region}" off a regions page`);
    }
    const element = anchor(def.region);
    // Federation's tab is picked, so its engine is what the page shows beside it.
    return FEDERATION_PAGES.includes(onPage!)
      ? { ...page, clickBefore: element, element }
      : { ...page, element };
  }
  if (def.purposes === true) {
    if (onPage === undefined || !PURPOSES_PAGES.includes(onPage)) {
      throw new Error(`Tour: step ${def.key} shows the region purposes off a regions page`);
    }
    return { ...page, element: '[data-testid="region-purposes-legend"]' };
  }
  if (def.trigger !== undefined) {
    return { ...page, element: `[data-testid="scheduled-task-row-${def.trigger}"]` };
  }
  if (def.example !== undefined) {
    const example = examples.find((e) => e.name === def.example);
    // The server sends the demo's tour and its examples together; a step naming an example the
    // demo does not ship is a defect of the demo, which tests/unit/test_named_demo_tour.py holds.
    if (example === undefined) {
      throw new Error(`Tour: step ${def.key} names example "${def.example}", not shipped`);
    }
    return {
      ...page,
      openQuery: { stateKey: "query", text: example.query },
      // Its answer, not the response pane, which is there while the query still runs.
      readySelector: "[data-graphql-answered]",
      element: ".graphiql-response",
      waitMs: RESULT_WAIT_MS,
    };
  }
  if (def.sql !== undefined) {
    return {
      ...page,
      openQuery: { stateKey: "sql", text: def.sql },
      // Its rows, not the table: the grid of an unrun tab is a table that says it has none. Or
      // its refusal, which is the answer the page shows then.
      readySelector: `${SQL_RESULT_ROW}, ${SQL_RESULT_ERROR}`,
      element: `.sql-results-table, ${SQL_RESULT_ERROR}`,
      waitMs: RESULT_WAIT_MS,
      absent: SQL_RESULT_EMPTY,
    };
  }
  // Each runs on its page and is awaited as the SQL statement is: by a mark the page shows only
  // once this hand-off's answer is in.
  if (def.api !== undefined) {
    return {
      ...page,
      openQuery: { stateKey: "openApiUrl", text: def.api },
      readySelector: ".openapi-page[data-answered]",
      element: ".openapi-frame",
      waitMs: RESULT_WAIT_MS,
    };
  }
  if (def.jsonapi !== undefined) {
    return {
      ...page,
      openQuery: { stateKey: "jsonapiUrl", text: def.jsonapi },
      readySelector: '[data-testid="jsonapi-summary-tab"]',
      element: '[data-testid="jsonapi-response"]',
      waitMs: RESULT_WAIT_MS,
    };
  }
  if (def.grpc !== undefined) {
    return {
      ...page,
      openQuery: { stateKey: "grpcMethod", text: def.grpc },
      readySelector: ".grpc-panel-right[data-answered]",
      element: ".grpc-panel-right",
      waitMs: RESULT_WAIT_MS,
    };
  }
  if (def.cypher !== undefined) {
    return {
      ...page,
      openQuery: { stateKey: "query", text: def.cypher },
      readySelector: '.graph-stream[data-handoff-status="done"]',
      element: ".graph-stream .gf-frame",
      waitMs: RESULT_WAIT_MS,
    };
  }
  if (def.notebook === true) {
    // REQ-2084: the demo's notebook, its cells added to the Notebook tab's open notebook and run;
    // the step is shown once the last has answered, on the last cell's outputs (its figure), which
    // the notebook has scrolled into view.
    if (notebook.length === 0) {
      throw new Error(`Tour: step ${def.key} opens the demo's notebook, and it ships none`);
    }
    return {
      ...page,
      navState: { cells: [...notebook], autoRun: true },
      readySelector: '[data-testid="notebook-answer"]',
      element: '[data-testid="notebook-answer"]',
      waitMs: NOTEBOOK_WAIT_MS,
    };
  }
  if (def.mcp !== undefined) {
    // Handed to the explorer, which sends it once and marks the page when the answer is in.
    return {
      ...page,
      openQuery: { stateKey: "mcpQuestion", text: def.mcp },
      readySelector: '[data-testid="mcp-explore"][data-answered]',
      element: ".mcp-chat-wrap",
      waitMs: RESULT_WAIT_MS,
    };
  }
  if (def.mcp_explain === true) {
    // Act, then explain: the tour opens the last run_sql call's explain; Next closes it.
    return {
      ...page,
      requires: "query_development", // REQ-2469: the explain is a query developer's
      clickBefore: "[data-mcp-explain-last]",
      readySelector: '[data-testid="mcp-explain-ran"]',
      element: '[data-testid="mcp-explain-panel"]',
      waitMs: RESULT_WAIT_MS,
      clickAfterNext: MODAL_CLOSE,
    };
  }
  if (def.mcp_connect === true) {
    return {
      ...page,
      navState: { mcpConnect: true },
      element: '[data-testid="mcp-connect-config"], [data-testid="mcp-connect-off"]',
    };
  }
  if (def.group_by !== undefined) {
    return {
      ...page,
      navState: { view: { groupBy: def.group_by } },
      element: ".graph-stream .gf-frame",
    };
  }
  if (def.lineage !== undefined) {
    // The page builds a statement's graph from its deep link, read when the page opens.
    return {
      ...page,
      route: `${def.route ?? ""}?sql=${encodeURIComponent(def.lineage)}`,
      element: '[data-testid="lineage-graph"]',
      waitMs: RESULT_WAIT_MS,
    };
  }
  if (def.term !== undefined) {
    // The page opens the term its deep link names by name (`?open=<name>`), read when it opens:
    // the term list pages at fifty, so a row to click is not there for every term. The anchor is
    // the detail once it shows that term, not the panel, which is there with any term or none.
    const query = new URLSearchParams({ open: def.term });
    return {
      ...page,
      route: `${def.route ?? ""}?${query.toString()}`,
      element: `[data-testid="glossary-detail"][data-glossary-open="${def.term}"]`,
      clearOf: { selector: GRAPH_ON_THE_PAGE, reveal: true },
    };
  }
  if (def.find_terms !== undefined) {
    // Act, then explain (REQ-2115): the visitor sees the address typed and the scan started, and
    // the tour cancels it at once -- a scan reads for minutes -- then explains the stopped scan.
    const { url, domains } =
      typeof def.find_terms === "string" ? { url: def.find_terms, domains: [] } : def.find_terms;
    return {
      ...page,
      // Find terms opened from the glossary's menu; the window's own steps are acted.
      ensureOpen: OPEN_FIND_TERMS,
      actions: [
        { do: "press", target: { testId: "find-terms-mode-url" } },
        { do: "fill", target: { testId: "find-terms-url" }, value: url },
        ...domains.map(
          (domain): UiAction => ({
            do: "choose",
            target: { testId: "find-terms-domains" },
            option: domain,
          }),
        ),
        { do: "press", target: { testId: "find-terms-start" } },
        { do: "press", target: { testId: "find-terms-cancel" } },
      ],
      element: `${FIND_TERMS_QUEUE}${scanOf(url, "failed")}`,
      // A Start the server refuses (no model for finding terms, a domain outside the selection)
      // opens no scan, so no Stop is drawn: the step stops at once on Find terms' own refusal.
      absent: FIND_TERMS_PROBLEM,
      waitMs: RESULT_WAIT_MS,
      clickAfterNext: FIND_TERMS_CLOSE,
    };
  }
  if (def.scan !== undefined) {
    // The scan done ahead, opened from the list of Find terms. The list is opened by the window's
    // deep link (`?findTerms=open`), not by the window drawn on the page: the step before closes
    // the window as it is left, and the router commits that close as a transition, so the window
    // is still drawn -- on the step before's scan -- as this step starts, and then goes.
    const done = scanOf(def.scan, "done");
    return {
      ...page,
      route: `${def.route ?? ""}?${FIND_TERMS_LIST}`,
      clickBefore: `[data-testid="find-terms-scans"] ${done} [data-find-terms-open]`,
      readySelector: `${FIND_TERMS_QUEUE}${done} [data-testid^="find-terms-draft-"]`,
      element: `${FIND_TERMS_QUEUE}${done}`,
      waitMs: RESULT_WAIT_MS,
      clickAfterNext: FIND_TERMS_CLOSE,
    };
  }
  if (def.library !== undefined) {
    return { ...page, element: `[data-reflib-source="${documentMark(def.library)}"]` };
  }
  if (def.product !== undefined) {
    // The page opens the product its deep link names (`?product=<id>`), read when it opens.
    return {
      ...page,
      route: `${def.route ?? ""}?product=${encodeURIComponent(def.product)}`,
      element: '[data-testid="data-product-detail"]',
      clearOf: { selector: GRAPH_ON_THE_PAGE, reveal: false },
    };
  }
  if (def.report !== undefined) {
    // The page opens the report its deep link names (`?report=<table name>`).
    return {
      ...page,
      route: `${def.route ?? ""}?report=${encodeURIComponent(def.report)}`,
      element: `[data-testid="report-pane"][data-report="${def.report}"]`,
    };
  }
  if (def.role !== undefined && def.role.includes(",")) {
    // A set of roles, a derived role among them (reviewer,region__eu, REQ-2057): handed to the
    // SQL explorer, which offers it as its own run-as entry and picks it.
    return {
      ...page,
      openQuery: { stateKey: "role", text: def.role },
      element: RUN_AS,
    };
  }
  if (def.role !== undefined) {
    // Anywhere but the SQL explorer, the role every request of the app runs as: the header's.
    const picker = rolePicker(def, onPage);
    return { ...page, element: picker.open, chooseOnNext: picker };
  }
  if (def.as_recorded_from !== undefined) {
    const { step, row, column } = def.as_recorded_from;
    const source = ran.get(step);
    // Only a `sql` step before this one has an answer to take the time from; the tour test holds it.
    if (source === undefined) {
      throw new Error(`Tour: step ${def.key} takes its time from "${step}", no sql step before it`);
    }
    return {
      ...page,
      // Handed to the SQL explorer as the next statement's $1; shown where it says so.
      openQuery: { stateKey: "params", text: "", from: { ...source, row, column } },
      element: '[data-testid="sql-bound-params"]',
    };
  }
  if (def.env !== undefined) {
    return {
      ...page,
      element: ENV_SWITCHER,
      chooseOnNext: { open: ENV_SWITCHER, option: `[data-env-option="${def.env}"]` },
    };
  }
  if (def.polly !== undefined) {
    if (def.answer === undefined) {
      throw new Error(`Tour: step ${def.key} asks Polly with no stored answer`);
    }
    return {
      ...page,
      pollyOpen: true,
      pollyExchange: { question: def.polly, answer: def.answer },
      element: '[data-testid="chat-panel"]',
    };
  }
  if (def.image !== undefined) {
    // On the page of the step before, beside what that step showed: a picture of what the demo
    // looks like outside Provisa (an app, a BI tool) that reads it.
    if (before === undefined) {
      throw new Error(`Tour: step ${def.key} shows image "${def.image}" with no step before it`);
    }
    // The server sends the picture with the step (core/demo.py demo_tour).
    if (def.image_src === undefined) {
      throw new Error(`Tour: step ${def.key} shows image "${def.image}" the server did not send`);
    }
    return { ...page, element: before.element, image: def.image_src };
  }
  throw new Error(`Tour: step ${def.key} names no target`);
}

/**
 * REQ-2083: the value an `as_recorded_from` step takes, read when it runs: the earlier statement
 * run again as it ran (its role, else the role the app acts as), and row
 * `row`'s `column`. A refused statement, or an answer without that row or column, fails the step
 * by name: there is no time to stand in for it.
 */
export async function answerValue(
  from: NonNullable<NonNullable<TourStep["openQuery"]>["from"]>,
  actingRoles: string | null,
): Promise<string> {
  const role = from.role ?? actingRoles;
  if (role === null) throw new Error("Tour: no role to run the earlier statement as");
  const answer = await runSql(from.sql, role, false);
  if (answer.error) throw new Error(`Tour: the earlier statement was refused: ${answer.error}`);
  const row = answer.rows[from.row];
  if (row === undefined || !(from.column in row) || row[from.column] === null) {
    throw new Error(`Tour: the earlier statement has no ${from.column} in row ${from.row}`);
  }
  return String(row[from.column]);
}
