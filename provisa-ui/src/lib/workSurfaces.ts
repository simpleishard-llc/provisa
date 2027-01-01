// Copyright (c) 2026 Kenneth Stott
// Canary: 5152179e-d42c-4b97-8376-48a16dad2066
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277: the work surfaces, each by the name the requirement gives it, with the components (paths
// under src/) that draw it. A work surface lays itself out for its purpose; every other page is an
// object management page and is held to the standard page anatomy (pageHeaderGuard). The names are
// exactly the requirement's list (workSurfaces.test.ts); adding a page here is an amendment of
// REQ-2277.

export const WORK_SURFACES: Readonly<Record<string, readonly string[]>> = {
  // The general chat, and the page of an agent, which is a chat too (REQ-2465).
  Explore: ["pages/McpExplorePage.tsx", "pages/AgentPage.tsx"],
  // The Ontology page (its term list, Ontology View and imports), the lineage graph and the schema
  // explorer's graph of the query schema.
  "the ontology and graph views": [
    "pages/context/OntologyPage.tsx",
    "components/admin/GlossaryTab.tsx",
    "pages/LineagePage.tsx",
    "pages/SchemaExplorer.tsx",
  ],
  "data products": ["pages/DataProductsPage.tsx"],
  "dashboard-like pages": ["pages/context/ContextHealthPage.tsx"],
  "the query editors": [
    "pages/QueryPage.tsx",
    "pages/GraphPage.tsx",
    "pages/SqlPage.tsx",
    "pages/GrpcPage.tsx",
    "pages/JsonApiPage.tsx",
    "pages/ODataPage.tsx",
    "pages/OpenApiPage.tsx",
    // The Python and notebook editors.
    "pages/DataSciencePage.tsx",
  ],
};

/**
 * A work surface drawn inside an object management page: the page keeps the standard anatomy, and
 * this one component of it is the surface, which alone may carry the bespoke control it is for
 * (REQ-2277 rule 1). Each names the work surface of the list it is one of, and its control.
 */
export const EMBEDDED_WORK_SURFACES: Readonly<
  Record<string, { surface: keyof typeof WORK_SURFACES; control: string }>
> = {
  "components/erd/ErdView.tsx": {
    surface: "the ontology and graph views",
    control:
      "the ERD: the tables, relationships and entities of /tables, /relationships, /schema and /context/entities as a graph",
  },
  "pages/security/RoleCapabilities.tsx": {
    surface: "the ontology and graph views",
    control: "a role's graph of what it holds and inherits",
  },
  "pages/tables/profile3d/terrain/ProfileTerrain.tsx": {
    surface: "the ontology and graph views",
    control: "the terrain plot of a table's latest profile run",
  },
  "pages/tables/ProfileRunsModal.tsx": {
    surface: "the ontology and graph views",
    control: "a profile run's plots: terrain, relations map, joint cloud and drift strata",
  },
  "components/agent-widgets/EntityWidgets.tsx": {
    surface: "the ontology and graph views",
    control:
      "an agent page's record and graph widgets: one record, and its related records (REQ-2465)",
  },
  "pages/context/RecordView.tsx": {
    surface: "the ontology and graph views",
    control: "one record's lineage and its related records, as graphs (REQ-2450)",
  },
  "components/SqlModelingModal.tsx": {
    surface: "the query editors",
    control: "the SQL modeling workbench's join canvas",
  },
};

/** Every component file that draws a work surface, under src/. */
export const WORK_SURFACE_FILES: ReadonlySet<string> = new Set(Object.values(WORK_SURFACES).flat());
