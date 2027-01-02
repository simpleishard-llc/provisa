// Copyright (c) 2026 Kenneth Stott
// Canary: 1e6b4d29-7f0a-4c83-a5d2-9b3c8e0f6a71
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rules 4 and 5: every dialog of the app, and whether it is significant. A significant
// dialog -- one that shows an object's detail, holds a multi-step task, or is worth sharing -- has a
// deep link: a query parameter that opens it, read back on a reload or in a new tab. Confirmations,
// pickers and one-field prompts have none; nor have a single form, a notice, an enlarged view of
// what its page already shows, or a view of a result that exists only in the page's memory.
// dialogGuard.test.ts reads every dialog of the source (dialogIds.ts names them) and fails one
// missing here, an entry naming no dialog, a significant dialog whose link is not read from the
// URL, and one Polly is not told the link of (polly_pages.py).

/** Why a dialog has no deep link. */
export type PlainKind =
  | "confirm" // asks before an action, or reports why it could not be done
  | "picker" // chooses one of a list
  | "prompt" // asks for one value
  | "form" // one form that creates or changes an object, in one step
  | "notice" // tells the viewer something
  | "enlarge" // what its page already shows, larger
  | "transient"; // a result held only in the page's memory, which no address can name

/** What makes a dialog significant. */
export type SignificantKind = "detail" | "task" | "share";

export interface DeepLink {
  /** The query parameter that opens the dialog. */
  param: string;
  /** The routes whose pages draw the dialog, or "every page" for one the shell draws. */
  routes: readonly string[] | "every page";
  /** The source files (under src/) that read the parameter from the URL: one names it, and one
   *  reads it with useSearchParams or useDialogParam. */
  files: readonly string[];
}

export type DialogEntry =
  { kind: PlainKind; what: string } | { kind: SignificantKind; what: string; link: DeepLink };

const TABLE_PAGES = ["/tables", "/views", "/data-products"] as const;

/** Every dialog, by `<file under src/>::<its title's i18n key, or test id>`. */
export const DIALOGS: Readonly<Record<string, DialogEntry>> = {
  // ── Significant: each has a deep link ──────────────────────────────────────────────────────────
  "pages/tables/ProfileRunsModal.tsx::profileRunsModal.title": {
    kind: "detail",
    what: "a table's profile runs and a run's results",
    link: { param: "profile", routes: TABLE_PAGES, files: ["pages/tables/useProfileRunsParam.ts"] },
  },
  "pages/tables/ProfileConstraintsModal.tsx::profileConstraintsModal.title": {
    kind: "task",
    what: "the review of the constraints a table's latest run proposes",
    link: {
      param: "review",
      routes: TABLE_PAGES,
      files: ["pages/tables/useProfileReviewParam.ts"],
    },
  },
  "pages/tables/ProfileClassificationsModal.tsx::profileClassificationsModal.title": {
    kind: "task",
    what: "the review of the classifications a table's latest run suggests",
    link: {
      param: "review",
      routes: TABLE_PAGES,
      files: ["pages/tables/useProfileReviewParam.ts"],
    },
  },
  "pages/tables/TableSuggestions.tsx::suggestProduct.listTitle": {
    kind: "detail",
    what: "the product suggestions naming a table",
    link: {
      param: "suggestions",
      routes: ["/tables", "/views"],
      files: ["pages/tables/suggestionCounts.ts", "pages/TablesPage.tsx"],
    },
  },
  // REQ-2136: with what it shows, as `g.` parameters beside it.
  "components/graph3d/OntologyGraph.tsx::graph3d-modal": {
    kind: "share",
    what: "a term's or a product's graph, the Product map, or the ontology's, expanded",
    link: {
      param: "graph",
      routes: ["/context/ontology", "/data-products"],
      files: ["components/graph3d/graphLink.ts", "components/graph3d/LinkedGraph.tsx"],
    },
  },
  "components/relationships/DiscoverDialog.tsx::discoverDialog.title": {
    kind: "task",
    what: "relationship discovery: a run's scope, then its proposals",
    link: {
      param: "discover",
      routes: ["/relationships"],
      files: ["components/relationships/useDiscoverParam.ts"],
    },
  },
  "components/SqlModelingModal.tsx::#1": {
    kind: "task",
    what: "the SQL modeling workbench: a query, its run, the joins it proposes",
    link: {
      param: "sqlModeling",
      routes: ["/relationships"],
      files: ["pages/RelationshipsPage.tsx"],
    },
  },
  "components/admin/FindTermsDialog.tsx::findTerms.title": {
    kind: "task",
    what: "Find terms: a scan of a document or table, then the review of its drafts",
    link: {
      param: "findTerms",
      routes: ["/context/ontology"],
      files: ["components/admin/GlossaryTab.tsx"],
    },
  },
  "pages/data-products/DqRulesModal.tsx::dataProductsTab.detail.dqRulesTitle": {
    kind: "share",
    what: "a checker table's contract, as the rules it enforces",
    link: {
      param: "rules",
      routes: ["/data-products"],
      files: ["pages/data-products/tabs/QualityTab.tsx"],
    },
  },
  "pages/data-products/dataProductDq.tsx::#1": {
    kind: "detail",
    what: "a product's promises or expectations, each check with its latest run",
    link: {
      param: "dq",
      routes: ["/data-products"],
      files: ["pages/data-products/dataProductDq.tsx"],
    },
  },
  "components/telemetry/TraceDetailsModal.tsx::traceDetails.traceTitle": {
    kind: "detail",
    what: "a trace's or a span's details, from any results grid",
    link: {
      param: "telemetry",
      routes: "every page",
      files: ["components/telemetry/traceDetails.ts", "components/telemetry/TraceDetailsHost.tsx"],
    },
  },
  "components/FavoritesModal.tsx::favorites.title": {
    kind: "detail",
    what: "the viewer's own favorites, by kind, each opened, renamed or removed (REQ-2425)",
    link: { param: "favorites", routes: "every page", files: ["components/NavBar.tsx"] },
  },
  "components/UserProfileModal.tsx::userProfileModal.title": {
    kind: "detail",
    what: "the viewer's own profile: name, tokens, account",
    link: { param: "account", routes: "every page", files: ["components/NavBar.tsx"] },
  },

  // ── Confirmations ──────────────────────────────────────────────────────────────────────────────
  "components/ConfirmDialog.tsx::#1": { kind: "confirm", what: "the shared confirmation" },
  "components/ChatRequests.tsx::#1": { kind: "confirm", what: "asks before Polly acts" },
  "components/DependentsDialog.tsx::dependentsDialog.title": {
    kind: "confirm",
    what: "why an object cannot be deleted yet: what still refers to it",
  },
  "components/NavBar.tsx::navBar.sandboxExitTitle": {
    kind: "confirm",
    what: "asks before a demo sandbox's sign-out deletes it",
  },
  "components/admin/BillingTab.tsx::billingTab.changeTo": {
    kind: "confirm",
    what: "asks before the plan changes",
  },
  "components/admin/EnvironmentsTab.tsx::environmentsTab.deleteTitle": {
    kind: "confirm",
    what: "asks before an environment is deleted",
  },
  "components/admin/GlossaryTab.tsx::glossaryTab.impactTitle_approve": {
    kind: "confirm",
    what: "what approving a term changes, before it is approved",
  },
  "components/admin/LocalUsersTab.tsx::localUsers.confirmDeleteTitle": {
    kind: "confirm",
    what: "asks before a local user is removed",
  },
  "components/admin/SettingField.tsx::adminPage.setting.confirmTitle": {
    kind: "confirm",
    what: "asks before a setting changes",
  },
  "components/admin/StewardshipSummary.tsx::glossaryTab.bulkApproveTitle": {
    kind: "confirm",
    what: "asks before the drafts listed are approved together",
  },
  "components/admin/TermEditForm.tsx::#1": {
    kind: "confirm",
    what: "the tags a term change would take off columns, before it is saved",
  },
  "components/admin/ontologyImport/ApplyImportDialog.tsx::ontologyImport.applyTitle": {
    kind: "confirm",
    what: "what applying an ontology import does, before it is applied",
  },
  "components/admin/relTypeGuide.tsx::glossaryTab.reviewTitle": {
    kind: "confirm",
    what: "the relationships a type change would alter, before it is made",
  },
  "components/relationships/RelationshipModals.tsx::relationshipModals.conflictTitle": {
    kind: "confirm",
    what: "a relationship that already joins the two columns",
  },
  "pages/RelationshipsPage.tsx::#1": {
    kind: "confirm",
    what: "the tags a relationship change would take off columns, before it is saved",
  },
  "pages/TablesPage.tsx::tablesPage.runNowModalTitle": {
    kind: "confirm",
    what: "asks before a table's refresh runs now",
  },
  "pages/TablesPage.tsx::tablesPage.dependentsTitle": {
    kind: "confirm",
    what: "what depends on a table, before it changes",
  },
  "components/admin/OrgsTab.tsx::orgsTab.deleteOrg": {
    kind: "confirm",
    what: "asks for an organisation's id before it is deleted",
  },
  "pages/TeamPage.tsx::teamPage.deleteModalTitle": {
    kind: "confirm",
    what: "asks before the organisation is deleted",
  },
  "pages/sources/SourceDetailPanel.tsx::sourceDetailPanel.refreshKaggleTitle": {
    kind: "confirm",
    what: "asks before a Kaggle source is read again",
  },
  "components/lifecycle/DeprecateDialog.tsx::#1": {
    kind: "confirm",
    what: "asks before an object is deprecated, with its reason",
  },
  "components/lifecycle/RetireDialog.tsx::#1": {
    kind: "confirm",
    what: "asks before an object is retired, with its reason and successor",
  },
  "components/list/PanelWithdraw.tsx::list.putBackTitle": {
    kind: "confirm",
    what: "asks before a withdrawn object is put back",
  },

  // ── Pickers ───────────────────────────────────────────────────────────────────────────────────
  "components/OrgSelectionPrompt.tsx::orgSelectionPrompt.title": {
    kind: "picker",
    what: "the organisation to act in",
  },
  "components/OrgSelector.tsx::orgSelector.title": {
    kind: "picker",
    what: "the organisation to act in",
  },
  "components/SourceTypePicker.tsx::sourceTypePicker.title": {
    kind: "picker",
    what: "the type of a new source",
  },
  "components/admin/RelatedToDialog.tsx::glossaryTab.relatedToDialogTitle": {
    kind: "picker",
    what: "how two terms relate",
  },
  "tour/TourMenu.tsx::tour.menu.title": { kind: "picker", what: "the tour to take" },

  // ── Prompts ───────────────────────────────────────────────────────────────────────────────────
  "components/ChatRequests.tsx::#2": { kind: "prompt", what: "a file Polly asks for" },
  "components/erd/ErdLayoutMenu.tsx::erdLayouts.saveAsTitle": {
    kind: "prompt",
    what: "the name to save an ERD layout under",
  },
  "components/FavoritesModal.tsx::favorites.renameTitle": {
    kind: "prompt",
    what: "the new label of one of the viewer's favorites",
  },
  "components/spark/SparkClusterFields.tsx::sparkCluster.pasteTitle": {
    kind: "prompt",
    what: "a cluster's settings, pasted",
  },
  "pages/RequestsPage.tsx::requestsPage.rejectTitle": {
    kind: "prompt",
    what: "the reason a request is rejected",
  },

  // ── Forms ─────────────────────────────────────────────────────────────────────────────────────
  "pages/agents/AgentApproval.tsx::agents.approvalTitle": {
    kind: "form",
    what: "what an agent may do by itself for the person, with what it did and asks of them",
  },
  "components/CheckoutModal.tsx::billingTab.checkoutTitle": {
    kind: "form",
    what: "the payment of a plan change",
  },
  "pages/library/LibraryDetail.tsx::referenceLibrary.requestReaders": {
    kind: "form",
    what: "a request to the org admins for a document's new readers",
  },
  "pages/library/LibraryReading.tsx::referenceLibrary.readingCorrect": {
    kind: "form",
    what: "the reading profile a PDF or plain-text document is read by, corrected",
  },
  "pages/tables/ComputedColumnRows.tsx::computedColumns.editTitle": {
    kind: "form",
    what: "a table's computed column, added or edited",
  },
  "components/NativeParamsModal.tsx::nativeParams.title": {
    kind: "form",
    what: "a native table's parameters",
  },
  "components/OrgAddressModal.tsx::orgAddress.title": {
    kind: "form",
    what: "the organisation's address",
  },
  "components/admin/EnvironmentsTab.tsx::environmentsTab.mergeTitle": {
    kind: "form",
    what: "where an environment's changes merge to",
  },
  "components/admin/NewTermDialog.tsx::glossaryTab.newTermTitle": {
    kind: "form",
    what: "a new term",
  },
  "components/admin/TermEntityAction.tsx::termEntity.makeTitle": {
    kind: "form",
    what: "a new entity made from a term, its groundings' roles confirmed as its sources",
  },
  "components/admin/RelatedToDialog.tsx::glossaryTab.shapeFormTitle": {
    kind: "form",
    what: "the relationship chosen between two terms",
  },
  "components/admin/ontologyImport/ImportOntologyDialog.tsx::ontologyImport.importTitle": {
    kind: "form",
    what: "the ontology file to import and its domains",
  },
  "components/admin/ontologyImport/ItemDialogs.tsx::ontologyImport.editTitle": {
    kind: "form",
    what: "an imported item, edited before it is applied",
  },
  "components/admin/ontologyImport/ItemDialogs.tsx::ontologyImport.addAlignmentTitle": {
    kind: "form",
    what: "an imported item's alignment to a term",
  },
  "components/commands/CommandArgumentsModal.tsx::commandQuery.title": {
    kind: "form",
    what: "the arguments of a command's call",
  },
  "components/graph/Neo4jExportModal.tsx::neo4jExportModal.title": {
    kind: "form",
    what: "where a graph is exported to Neo4j",
  },
  "components/graph/SparqlExportModal.tsx::sparqlExportModal.title": {
    kind: "form",
    what: "how a graph is exported as RDF",
  },
  "components/graph/graph-context-menus.tsx::graphContextMenus.filterParametersTitle": {
    kind: "form",
    what: "a node's filter parameters",
  },
  "components/relationships/JoinThroughAction.tsx::joinThrough.title": {
    kind: "form",
    what: "the relationship joined through a middle table",
  },
  "components/relationships/MdmMapping.tsx::mdmMapping.title": {
    kind: "form",
    what: "the suggested view into the canonical MDM crosswalk table, edited before it is created",
  },
  "components/relationships/ProposalEditDialog.tsx::proposalEdit.title": {
    kind: "form",
    what: "a proposed relationship, edited before it is accepted",
  },
  "pages/sql/ViewModal.tsx::sqlViewModal.titleCreate": {
    kind: "form",
    what: "a view saved from the statement in the editor",
  },
  "pages/tables/CalendarCreateModal.tsx::tableEditForm.calEditTitle": {
    kind: "form",
    what: "a snapshot calendar",
  },
  "components/requests/ImprovementRequest.tsx::improvementRequests.acceptTitle": {
    kind: "form",
    what: "the changes that fixed what a request asked for",
  },
  "components/requests/ImprovementRequest.tsx::improvementRequests.referTitle": {
    kind: "form",
    what: "another domain a request is referred to",
  },
  "components/requests/RequestAccessModal.tsx::accessRequests.title": {
    kind: "form",
    what: "a role or columns asked for",
  },
  "pages/tables/SuggestProductModal.tsx::suggestProduct.title": {
    kind: "form",
    what: "a data product suggested to a domain",
  },
  "pages/tables/testdata/ColumnFakeDialog.tsx::testData.dialogTitle": {
    kind: "form",
    what: "a column's test data",
  },

  // ── Notices ───────────────────────────────────────────────────────────────────────────────────
  "components/ChatPanel.tsx::chatPanel.notSetUpTitle": {
    kind: "notice",
    what: "Polly is not set up, and what sets her up",
  },
  "components/DemonstratedFeature.tsx::demonstrated-purpose-modal": {
    kind: "notice",
    what: "what a demonstrated feature is for",
  },
  "components/JoinNotice.tsx::joinNotice.demoSandboxTitle": {
    kind: "notice",
    what: "the demo sandbox joined",
  },
  "components/OrgBrandingSettings.tsx::orgBranding.previewTitle": {
    kind: "notice",
    what: "the invitation as the branding draws it",
  },
  "components/PlatformAdminWelcomeModal.tsx::platformAdminWelcome.title": {
    kind: "notice",
    what: "a platform administrator's first welcome",
  },
  "components/ServerUnavailableModal.tsx::server-unavailable-modal": {
    kind: "notice",
    what: "the server cannot be reached",
  },
  "components/WhatsNewModal.tsx::whatsNew.title": { kind: "notice", what: "the release's notes" },
  "pages/sql/ViewModal.tsx::sqlViewModal.savedTitle": {
    kind: "notice",
    what: "the view was saved",
  },
  "tour/TourWelcomeModal.tsx::navBar.brand": { kind: "notice", what: "the tour's welcome" },

  // ── Enlarged views ────────────────────────────────────────────────────────────────────────────
  "components/admin/ObservabilityTab.tsx::observabilityTab.traces": {
    kind: "enlarge",
    what: "the traces list, larger",
  },
  "pages/LineagePage.tsx::lineagePage.title": {
    kind: "enlarge",
    what: "the lineage graph, larger",
  },
  "pages/sql/ResultsPanel.tsx::sqlResultsPanel.resultsExpandTitle": {
    kind: "enlarge",
    what: "the results grid, larger",
  },
  "pages/sql/ResultsPanel.tsx::sqlResultsPanel.analyzeExpandTitle": {
    kind: "enlarge",
    what: "the query plan, larger",
  },
  "pages/tables/profile3d/Expandable3D.tsx::#1": {
    kind: "enlarge",
    what: "the frame every enlarged 3D plot is drawn in (FitModal)",
  },
  "pages/tables/profile3d/Expandable3D.tsx::#2": { kind: "enlarge", what: "a 3D plot, larger" },

  // ── Transient results ─────────────────────────────────────────────────────────────────────────
  "pages/McpExplorePage.tsx::mcpExplore.explainTitle": {
    kind: "transient",
    what: "the plan of a statement an MCP explorer answer ran",
  },
  "pages/sql/ConvertToApiModal.tsx::sqlConvert.title": {
    kind: "transient",
    what: "the SQL editor's statement converted to each other API",
  },
  "pages/context/BulkAcceptTermEdges.tsx::contextHealth.bulkAcceptTitle": {
    kind: "confirm",
    what: "the term edges a bulk accept would make, before it makes them",
  },
  "pages/context/GoldenRecordsSection.tsx::entitiesPage.goldenAdoptTitle": {
    kind: "form",
    what: "adopts an entity's records as golden records in a domain",
  },
};

/** Whether an entry is a significant dialog, with its deep link. */
export function isSignificant(
  entry: DialogEntry,
): entry is { kind: SignificantKind; what: string; link: DeepLink } {
  return "link" in entry;
}
