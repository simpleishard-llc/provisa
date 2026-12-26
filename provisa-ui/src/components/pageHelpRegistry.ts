// Copyright (c) 2026 Kenneth Stott
// Canary: 8b453f94-977f-4b2a-ad61-4974c7e7b7a9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { DocsTarget } from "./docsTarget";

// REQ-2277 rule 8: every page has the page help (?) in its header. This registry holds each page's
// help, keyed by its route: the purpose line, any further paragraphs, and the documentation page it
// links. pageHelpGuard.test.ts fails a route of the app's route table without an entry here, an
// entry for no route, a key with no English string, and a docs link to no page or section.

/** Where a page draws its (?): in its PageTitle, at the foot of the section's list beside a work
 *  surface that has no PageTitle, or in a header of its own (RoutePageHelp placed by the page). */
export type PageHelpPlacement = "title" | "list" | "own";

export interface PageHelpEntry {
  /** i18n key of the page's purpose: one plain sentence. */
  purpose: string;
  /** i18n keys of further paragraphs: the rules a reader cannot see on the screen. */
  more?: readonly string[];
  /** The page's documentation (docsTargets.test.ts checks it is a published page and section). */
  docs: DocsTarget;
  placement: PageHelpPlacement;
}

const p = (id: string) => `pageHelp.purpose.${id}`;

export const PAGE_HELP: Readonly<Record<string, PageHelpEntry>> = {
  // Data and Context pages (maintainer 2026-12-15, and 2026-12-24 for Lineage, Context Health and
  // the Ontology): laid out as Explore, with no page title; their (?) is at the foot of the
  // section's list.
  "/sources": {
    purpose: p("sources"),
    more: ["sourcesPage.purposeBody", "sourcesPage.purposeAdd"],
    docs: "sources/",
    placement: "list",
  },
  "/tables": {
    purpose: p("tables"),
    more: ["tablesPage.purposeBody", "tablesPage.purposeAdd", "tablesPage.purposeModel"],
    docs: "configuration/#tables",
    placement: "list",
  },
  "/views": {
    purpose: p("views"),
    more: ["tablesPage.purposeAdd"],
    docs: "configuration/#views-governed-computed-datasets",
    placement: "list",
  },
  "/relationships": {
    purpose: p("relationships"),
    more: ["relationshipsPage.purposeBody", "relationshipsPage.purposeAdd"],
    docs: "configuration/#relationships",
    placement: "list",
  },
  "/metrics": {
    purpose: p("metrics"),
    more: ["metricsPage.purposeBody", "metricsPage.purposeAdd"],
    docs: "modeling/#metrics",
    placement: "list",
  },
  "/commands": { purpose: p("commands"), docs: "commands/", placement: "list" },
  "/lineage": { purpose: p("lineage"), docs: "lineage/", placement: "list" },
  "/data-products": {
    purpose: p("dataProducts"),
    more: ["dataProductsTab.purposeBody"],
    docs: "data-products/",
    placement: "title",
  },
  "/team": {
    purpose: p("team"),
    docs: "access-model/#read-constraints-and-grants",
    placement: "title",
  },
  "/security/roles": {
    purpose: p("roles"),
    more: ["securityPage.rolePurposeBody", "securityPage.rolePurposeAdd"],
    docs: "security/#roles-granted-derived-and-meta",
    placement: "title",
  },
  "/security/rls": {
    purpose: p("rls"),
    more: ["securityPage.purposeBody", "securityPage.purposeAdd"],
    docs: "security/#row-level-security-rls",
    placement: "title",
  },

  // Explore: the query editors are work surfaces without a PageTitle.
  "/schema": { purpose: p("schema"), docs: "modeling/", placement: "list" },
  "/nl": { purpose: p("nl"), docs: "api-reference/#post-querynl", placement: "list" },
  "/query": { purpose: p("graphql"), docs: "api-reference/#post-datagraphql", placement: "list" },
  "/graph": { purpose: p("cypher"), docs: "cypher/", placement: "list" },
  "/sparql": { purpose: p("sparql"), docs: "conformance/sparql/", placement: "list" },
  "/sql": { purpose: p("sql"), docs: "api-reference/#post-datasql", placement: "list" },
  "/grpc": {
    purpose: p("grpc"),
    docs: "integrations/#protobuf-grpc-port-50051",
    placement: "list",
  },
  "/jsonapi": { purpose: p("jsonapi"), docs: "conformance/jsonapi/", placement: "list" },
  "/odata": {
    purpose: p("odata"),
    more: ["odataPage.description"],
    docs: "odata/",
    placement: "list",
  },
  "/openapi": { purpose: p("openapi"), docs: "conformance/rest/", placement: "list" },
  "/explore": {
    purpose: p("explore"),
    more: ["mcpExplore.intro"],
    docs: "conformance/mcp/",
    placement: "own",
  },
  "/agents": {
    purpose: p("agents"),
    more: ["agents.helpUse"],
    docs: "commands/",
    placement: "title",
  },
  "/agents/:name": {
    purpose: p("agent"),
    more: ["agents.helpViews", "agents.helpUpdates"],
    docs: "commands/",
    placement: "own",
  },
  "/python": { purpose: p("python"), docs: "python-client/", placement: "list" },
  "/notebook": {
    purpose: p("notebook"),
    docs: "python-client/#using-provisa-in-jupyter",
    placement: "list",
  },

  // Context.
  "/context/health": {
    purpose: p("contextHealth"),
    docs: "ontology/#to-review",
    placement: "list",
  },
  "/context/glossary": {
    purpose: p("glossary"),
    docs: "ontology/#building-a-glossary-that-grounds",
    placement: "list",
  },
  "/context/ontology": {
    purpose: p("ontology"),
    more: ["glossaryTab.purposeBody", "glossaryTab.purposeAdd"],
    docs: "ontology/",
    placement: "list",
  },
  "/context/metrics": {
    purpose: p("contextMetrics"),
    docs: "modeling/#metrics",
    placement: "list",
  },
  "/context/tags": {
    purpose: p("contextTags"),
    docs: "admin/#tags-library-sections-and-objects",
    placement: "list",
  },
  "/context/classification": {
    purpose: p("contextClassification"),
    docs: "test-data/#profile-a-table",
    placement: "list",
  },
  "/context/search": {
    purpose: p("contextSearch"),
    more: ["searchPage.helpFound", "searchPage.helpTag"],
    docs: "ontology/#text-scanning",
    placement: "list",
  },
  "/context/entities": {
    purpose: p("contextEntities"),
    // Maintainer 2026-12-09 (REQ-2281): the page's lead line is help, not prose on the page.
    more: ["entitiesPage.intro"],
    docs: "ontology/",
    placement: "list",
  },
  "/context/documents": {
    purpose: "referenceLibrary.intro",
    more: [
      "referenceLibrary.helpWhat",
      "referenceLibrary.helpWho",
      "referenceLibrary.helpSees",
      "referenceLibrary.helpEmbedding",
    ],
    docs: "ontology/#finding-terms-in-documents-and-tables",
    placement: "list",
  },
  "/context/sync": { purpose: p("contextSync"), docs: "metadata-export/", placement: "list" },

  // Pages outside the navigation groups.
  "/admin/requests": {
    purpose: p("requests"),
    docs: "admin-graphql/#creation-requests",
    placement: "title",
  },
  "/welcome": { purpose: p("welcome"), docs: "quickstart/", placement: "own" },
  "/docs": { purpose: p("docs"), docs: "quickstart/", placement: "own" },

  // Admin: every route draws AdminPage, whose header (or the tab's own) is a PageTitle.
  "/admin/overview": { purpose: p("dashboard"), docs: "admin/", placement: "title" },
  "/admin/system-health": { purpose: p("dashboard"), docs: "admin/", placement: "title" },
  "/admin/mcp-server": { purpose: p("dashboard"), docs: "admin/", placement: "title" },
  "/admin/domains": {
    purpose: p("domains"),
    docs: "access-model/#domain-hierarchy",
    placement: "title",
  },
  "/admin/environments": { purpose: p("environments"), docs: "environments/", placement: "title" },
  "/admin/cache": { purpose: p("cache"), docs: "configuration/#cache", placement: "title" },
  "/admin/scheduled-tasks": {
    purpose: p("triggers"),
    docs: "architecture/#scheduled-triggers",
    placement: "title",
  },
  "/admin/federation-engine": { purpose: p("federation"), docs: "engines/", placement: "title" },
  "/admin/org-engine": {
    purpose: p("orgEngine"),
    docs: "engines/#engine-lifecycle-hosted-deployment-only",
    placement: "title",
  },
  "/admin/email": { purpose: p("email"), docs: "deployment/", placement: "title" },
  "/admin/maintenance": {
    purpose: p("maintenance"),
    docs: "cli/#provisa-maintenance-on",
    placement: "title",
  },
  "/admin/deployment-settings": {
    purpose: p("deploymentSettings"),
    docs: "configuration/",
    placement: "title",
  },
  "/admin/platform": {
    purpose: p("platform"),
    docs: "regions/#declaring-and-assigning-regions",
    placement: "title",
  },
  "/admin/regions": { purpose: p("regions"), docs: "regions/", placement: "title" },
  "/admin/billing": { purpose: p("billing"), docs: "hosted-sandbox/", placement: "title" },
  "/admin/observability": {
    purpose: p("observability"),
    docs: "integrations/#observability-otel",
    placement: "title",
  },
  "/admin/platform-observability": {
    purpose: p("platformObservability"),
    docs: "configuration/#telemetry-filters",
    placement: "title",
  },
  "/admin/orgs": {
    purpose: p("orgs"),
    docs: "access-model/#three-layers-of-administration",
    placement: "title",
  },
  "/admin/ai-models": {
    purpose: p("aiModels"),
    docs: "secrets/#org-ai-vendor-keys-as-secret-references",
    placement: "title",
  },
  "/admin/package-registries": {
    purpose: p("packageRegistries"),
    docs: "package-registries/",
    placement: "title",
  },
  "/admin/container-registries": {
    purpose: p("containerRegistries"),
    docs: "code-sources/#deployment",
    placement: "title",
  },
  "/admin/spark-cluster": {
    purpose: p("sparkCluster"),
    docs: "spark-connector/",
    placement: "title",
  },
  "/admin/classification-kinds": {
    purpose: p("classificationKinds"),
    docs: "test-data/#profile-a-table",
    placement: "title",
  },
  "/admin/reports": { purpose: p("reports"), docs: "admin/#reports-viewer", placement: "title" },
  "/admin/security": {
    purpose: p("security"),
    docs: "configuration/#authentication",
    placement: "title",
  },
  "/admin/encryption": {
    purpose: p("security"),
    docs: "configuration/#authentication",
    placement: "title",
  },
  "/admin/auth": {
    purpose: p("security"),
    docs: "configuration/#authentication",
    placement: "title",
  },
  "/admin/secrets": { purpose: p("orgSecrets"), docs: "secrets/", placement: "title" },
  "/admin/my-secrets": {
    purpose: p("mySecrets"),
    docs: "secrets/#two-vaults-one-service",
    placement: "title",
  },
  "/admin/import": { purpose: p("import"), docs: "import/", placement: "title" },
  "/admin/tags": {
    purpose: p("tags"),
    more: ["tagsTab.purposeBody", "tagsTab.purposeAdd"],
    docs: "admin/#tags-library-sections-and-objects",
    placement: "title",
  },
};
