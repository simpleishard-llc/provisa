// Copyright (c) 2026 Kenneth Stott
// Canary: 0e9a4c73-6d52-4f1b-b8e4-27c5a1d9f360
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2252 (amended 2026-11-22): a table's query links appear as soon as it is registered, without
// a reload. Each write that registers, changes or removes a served table ends in the one refresh
// (api/servedTables.ts), so the lists of tables and the links are both current. This guard reads
// every write in the source and fails one that neither ends there nor stands below as a write that
// changes no served table:
//   - a REST write (a POST, PUT, PATCH or DELETE) calls changesTables;
//   - a mutation's hook gives useShownTableQueries' queries to refetchQueries.
// A new write is refused until it does one or the other.

import { describe, expect, it } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import ts from "typescript";

const SRC = resolve(__dirname, "..");
const NOT_SOURCE = new Set(["__tests__", "__mocks__", "__fixtures__", "test-utils", "generated"]);

/** The writes that change no served table, by file, and what they are to. */
const NO_TABLE_WRITES: Readonly<Record<string, readonly string[]>> = {
  // A request for access, which others decide.
  "api/accessRequests.ts": ["requestAccess"],
  // A request for a fix (REQ-2467), which changes nothing itself.
  "api/improvementRequests.ts": ["sendDraft", "referRequest", "setRequestKind", "acceptRequest"],
  // An agent, which holds no table: its definition, its page, a person's settings (REQ-2465).
  "api/agents.ts": [
    "saveAgentSettings",
    "saveAgentDefinition",
    "previewAgentPage",
    "deleteAgentDefinition",
    // A data widget's rows, read (REQ-2465); an answer put on an agent's page.
    "fetchWidgetRows",
    "addAnswerToPage",
  ],
  // The access reviews.
  "api/accessReview.ts": ["startAccessReview", "decideAccessReviewRow", "saveAccessReviewSchedule"],
  // The AI models' settings.
  "api/aiModels.ts": ["setAiModels"],
  // The approval hook's setting.
  "api/approvalHook.ts": ["setApprovalHook"],
  // The plan and its payment.
  "api/billing.ts": [
    "startTrial",
    "reconcileCheckout",
    "cancelTrial",
    "startPlanCheckout",
    "changePlan",
  ],
  // The org's branding.
  "api/branding.ts": ["saveOrgBranding", "previewInviteMessage", "uploadOrgLogo", "deleteOrgLogo"],
  // The operator's password.
  "api/breakglass.ts": ["changeBreakglassPassword"],
  // A file held for a source not saved yet.
  "api/codeUploads.ts": ["uploadCodeArchive", "uploadLockfile"],
  // The container registries.
  "api/containerRegistries.ts": [
    "addContainerRegistry",
    "replaceContainerRegistry",
    "deleteContainerRegistry",
  ],
  // A product's offers and bids.
  "api/dataProductOffers.ts": ["addOffer", "removeOffer", "bidForOffer", "acceptBid", "declineBid"],
  // The questions a product's owner writes on it (REQ-2180).
  "api/dataProductQuestions.ts": ["saveQuestions"],
  // Debug windows.
  "api/debugTrace.ts": ["startDebugWindow", "stopDebugWindow", "setDebugHintRole"],
  // Opens a live demo.
  "api/demoSandbox.ts": ["openDemoSandbox"],
  // Entitlement lists.
  "api/entitlements.ts": ["setList", "endList"],
  // Reads of an entity's rows.
  "api/entityInstances.ts": ["fetchHubRow", "fetchNeighbours", "fetchEdges"],
  // Saved diagram layouts.
  "api/erdLayouts.ts": ["saveErdLayout", "deleteErdLayout"],
  // Proposed and checked fakes, kept by nothing.
  "api/fakes.ts": ["checkColumnFake", "proposeFakes"],
  // A person's favorites.
  "api/favorites.ts": ["createFavorite", "renameFavorite", "deleteFavorite"],
  // Stops the services.
  "api/lifecycle.ts": ["shutdownAllServices"],
  // A read of lineage.
  "api/lineage.ts": ["fetchLineageGraph"],
  // The mail setting.
  "api/mail.ts": ["setMail", "sendTestMail"],
  // The mail platforms.
  "api/mailPlatforms.ts": ["putMailPlatform", "deleteMailPlatform"],
  // The maintenance notice.
  "api/maintenance.ts": ["setMaintenanceNotice"],
  // GraphQL reads.
  "api/metaGraph.ts": ["dataGraphql"],
  // The package registries.
  "api/packageRegistries.ts": [
    "addPackageRegistry",
    "replacePackageRegistry",
    "deletePackageRegistry",
  ],
  // Product suggestions and a product's members.
  "api/productSuggestions.ts": ["suggestProduct", "recordOutcome"],
  // The platform's regions and an org's grant of them.
  "api/regions.ts": ["savePlatformRegions", "saveOrgGrant"],
  // Where requests are delivered.
  "api/requestDelivery.ts": ["saveRequestDelivery"],
  // A search.
  "api/searchText.ts": ["streamSearch"],
  // Secrets.
  "api/secrets.ts": ["putSecret", "deleteSecret", "setSecretsService"],
  // The security setting.
  "api/security.ts": ["setSecurity"],
  // The Spark cluster.
  "api/sparkCluster.ts": ["saveSparkCluster", "deleteSparkCluster", "testSparkCluster"],
  // Catalog connections, and descriptions and tags brought from them.
  "api/syncing.ts": [
    "setSyncing",
    "checkEntry",
    "publishEntry",
    "runImport",
    "applyReview",
    "setStandingChoice",
  ],
  // Relationships between terms.
  "api/termEdgeSets.ts": [
    "previewTermEdges",
    "acceptTermEdges",
    "fetchLatestTermEdgeSet",
    "undoTermEdgeSet",
  ],
  // Scans for terms and their drafts.
  "api/termFinding.ts": [
    "startScan",
    "cancelScan",
    "editDraft",
    "acceptDraft",
    "mergeDraft",
    "rejectDraft",
    "bulkAccept",
  ],
  // Queries composed for a table not registered yet.
  "api/wikidata.ts": ["fetchSparqlColumns", "buildWikidataClassTable"],
  // A graph session.
  "components/graph/SessionPills.tsx": ["clear"],
  // A read of related rows.
  "components/graph/frame/use-auto-impute.ts": ["useEffect"],
  // A query.
  "components/graph/frame/use-overlay-navigation.ts": ["fetchNeighbourRows"],
  // Sends the drawn graph to the person's own Neo4j, or reads it as a Cypher script (REQ-713).
  "components/graph/graph-export.ts": ["_post"],
  // An export.
  "components/graph/sparqlExport.ts": ["fetchSparqlExport"],
  // A query.
  "components/graph/useSparqlExplorer.ts": ["askTriples"],
  // A translated query.
  "components/graph3d/ontologyCypher.ts": ["cypherAsSparql"],
  // Counts that a demo visit ran a query (REQ-2006).
  "lib/demoVisit.ts": ["noteQueryRun"],
  // Wakes the engine.
  "lib/engineWake.ts": ["prewarmEngine"],
  // Closes a sandbox.
  "lib/sandboxClosing.ts": ["installSandboxClosing"],
  // Tells a read from a write by its method, and sends nothing itself.
  "lib/serverStarting.ts": ["isRead"],
  // A sign-in for a source not saved yet.
  "lib/sourceSignIn.ts": ["call"],
  // Queries.
  "pages/GraphPage.tsx": ["answer"],
  // Queries.
  "pages/GrpcPage.tsx": ["handleRun"],
  // Queries.
  "pages/JsonApiPage.tsx": ["useScreenInputs"],
  // Sign-in.
  "pages/LoginPage.tsx": ["handleBasicLogin", "handleOperatorLogin"],
  // A chat turn.
  "pages/McpExplorePage.tsx": ["send"],
  // Queries.
  "pages/QueryPage.tsx": ["fetcher"],
  // A webhook's own method, in the form.
  "pages/commands/types.ts": ["EMPTY_FORM"],
  // A command's call.
  "pages/jsonapi/useCommandCall.ts": ["run"],
  // A preview of a manifest.
  "pages/sources/dbt.ts": ["runPreview"],
  // A check of mailboxes.
  "pages/sources/googleWorkspace.ts": ["gwCheckMailboxes"],
  // A preview of a log.
  "pages/sources/logs.ts": ["previewLogs"],
  // A check of mailboxes.
  "pages/sources/microsoft365.ts": ["m365CheckMailboxes"],
  // A file held for its source.
  "pages/sources/sourceUpload.ts": ["uploadSourceFile"],
  // Queries.
  "plugins/table-view.tsx": ["fetchPage"],
  "api/actions.ts": ["testAction"],
  "api/admin.ts": [
    // The SQL of a suggested view and its counts: read, not saved.
    "chooseMdmReadings",
    "previewMdmMapping",
    // People, their accounts and roles, and the orgs.
    "updateProfile",
    "deleteSandboxAccount",
    "claimBootstrap",
    "registerAccount",
    "setOrgTier",
    "createOrg",
    "updateOrgSettings",
    "deleteOrg",
    "grantOrgAdmin",
    "revokeOrgAdmin",
    "leaveOrg",
    "acknowledgeJoin",
    "deleteAccount",
    "issuePersonalAccessToken",
    "revokePersonalAccessToken",
    "addOrgMember",
    "liftOrgSuspension",
    "removeOrgMember",
    "createOrgRole",
    "deleteOrgRole",
    "createLocalUser",
    "deleteLocalUser",
    "grantMemberAccess",
    "removeUserAssignment",
    "saveDerivedRole",
    "deleteDerivedRole",
    "setMemberAttribute",
    "deleteMemberAttribute",
    "setGitId",
    "createInvite",
    "revokeInvite",
    "redeemInvite",
    "acceptAutoJoin",
    "declineAutoJoin",
    // Reads sent as a POST.
    "previewTable",
    "profileTable",
    "discoverSourceSchema",
    "downloadConfigPatch",
    "searchCatalog",
    "runSql",
    "splitSql",
    "runSqlEach",
    "explainSql",
    "convertSql",
    // The SQL page's Canvas (REQ-2429): a statement read and rewritten, nothing run.
    "fetchSqlCanvas",
    "editSqlCanvas",
    "nlToSql",
    "executeQuery",
    "fetchNlExamples",
    "importOssie", // proposals; each accepted one is registered by its own mutation
    "checkMasks",
    "generateEncryptionKey",
    "generateOrgFilesKey",
    // Discovery's runs and settings: a decision applied (applyRunDecisions) is what changes a table.
    "countDiscoveryRun",
    "startDiscoveryRun",
    "stopDiscoveryRun",
    "saveDiscoveryScoreFilter",
    "saveDiscoveryThreshold",
    "clearRejectedCandidates",
    // A table defined in its source's mapping (REQ-2234), refused once registered: registering it
    // afterwards is what changes a table.
    "defineSourceTable",
    // The deployment's settings.
    "setFederationEngine",
    "setOrgEngine",
    "setPlatformOrgEngine",
    "setOrgEncryption",
    "saveRedactionRules",
    "setCacheStorage",
    "setEncryption",
    "setAuthConfig",
    "updateSettingsCatalog",
    "setOrgFiles",
    "reloadQueryEngineCatalog",
    "restartQueryEngine",
    "recomputeSchemaClusters",
  ],
  "api/codeHosts.ts": ["startBuild", "connectHost"],
  "api/entities.ts": [
    // Names of an entity's rows, not its tables.
    "addEntityAlias",
    "removeEntityAlias",
    "acceptAliases",
    "declineAliases",
    "reverseEntityExclusion",
    // What a steward decided of a held hub row (REQ-2375): kept here, acted on at the next refresh.
    "decideHeldHubRow",
  ],
  "api/environments.ts": [
    // Another environment than the one shown, or its repository.
    "createEnvironment",
    "deleteEnvironment",
    "patchEnvironment",
    "pushEnvironment",
    "requestReview",
    "saveRepoIntegration",
    "probeRepoRemote",
    "createRepoRemote",
    "fetchRemoteBranches",
  ],
  "api/glossary.ts": [
    // A term's own words, standing, relationships and people.
    "createGlossaryTerm",
    "updateGlossaryTerm",
    "generateAllGlossaryDefinitions",
    "suggestResolvingTerms",
    "generateGlossaryRelationships",
    "generateGlossaryDefinition",
    "addGlossaryEdge",
    "confirmGlossaryEdge",
    "rejectGlossaryEdge",
    "restoreGlossaryEdge",
    "retypeGlossaryEdge",
    "removeGlossaryEdge",
    "addGlossaryExpert",
    "removeGlossaryExpert",
    "bindGlossaryTermValue",
    "unbindGlossaryTermValue",
    "deprecateGlossaryTerm",
    "approveGlossaryTerm",
    "bulkApproveTerms",
  ],
  "api/importer.ts": ["previewImport"],
  "api/ontologyImport.ts": [
    // An import under review: applying it is what changes the model.
    "importOntology",
    "discardOntologyImport",
    "editImportItem",
    "addAlignment",
    "approveAlignment",
    "rejectAlignment",
    "bulkApprove",
  ],
  "api/profiler.ts": [
    "runProfiler",
    "runProfileNow",
    "decideConstraint",
    "forgetConstraint",
    "setEnabledClassificationKinds",
    "createClassificationKind",
    "changeClassificationKind",
    "deleteClassificationKind",
    "startSensitiveScan",
  ],
  "api/referenceLibrary.ts": [
    "requestLibraryDomains",
    "renameLibraryDocument",
    "keepLibraryDocument",
    "citeForTerm",
    "unciteForTerm",
  ],
  "api/synthetic.ts": ["defineDataset"],
  // The methods a webhook may have, offered in the form.
  "pages/commands/CommandFormFields.tsx": ["CommandFormFields"],
  "pages/CommandsPage.tsx": ["formFor"], // a webhook's own method, in the form
  "pages/RequestsPage.tsx": ["apiReject"],
  "pages/SourcesPage.tsx": ["useEffect", "handleOpenapiPreview"],
};

/** Mutations that change no served table. */
const NO_TABLE_MUTATIONS: ReadonlySet<string> = new Set([
  "AssignTag",
  "CiteTagAssignment",
  "CiteTagDefinition",
  "CompileQuery",
  "CreateCalendar",
  "CreateDataProduct",
  "CreateRole",
  "CreateScheduledTask",
  "CreateTag",
  "DeleteCalendar",
  "DeleteDataProduct",
  "DeleteDataProducts",
  "DeleteRlsRule",
  "DeleteRole",
  "DeleteRoles",
  "DeleteScheduledTask",
  "DeleteScheduledTasks",
  "DeleteTag",
  "DeleteTagParamValue",
  "DeleteTags",
  "DeprecateDataProduct",
  "DetectJdbcSource",
  "DetectODataSource",
  "DryRunDqContract",
  "ForceRegen",
  "ListSapServices",
  "PauseTextEmbedding",
  "PublishDataProduct",
  "PurgeCache",
  "PurgeCacheByTable",
  "RefreshMv",
  "RestoreDataProduct",
  "ResumeTextEmbedding",
  "RetireDataProduct",
  "RevokeRoleFromObject",
  "RevokeRoleFromTable",
  "RunDqCheckNow",
  "RunTextEmbedding",
  "SetDataProductMembers",
  "SetDomainStewards",
  "SetSourceRegion",
  "SetSourceSetupOutcomes",
  "SetTableRegion",
  "StageKaggleDataset",
  "ToggleMv",
  "ToggleScheduledTask",
  "UnassignTag",
  "UnciteTagAssignment",
  "UnciteTagDefinition",
  "UpdateDataProduct",
  "UpdateRole",
  "UpdateScheduledTask",
  "UpdateSourceCache",
  "UpdateSourceLoadProtection",
  "UpdateSourceReplicate",
  "UpdateTableCache",
  "UpdateTableLoadProtection",
  "UpdateTablePaging",
  "UpdateTableReplicate",
  "UpdateTableRoleTtl",
  "UpdateTag",
  "UpsertRlsRule",
  "UpsertTagParamValue",
]);

const WRITE = /^(POST|PUT|PATCH|DELETE)$/;

interface Source {
  path: string;
  tree: ts.SourceFile;
}

function parse(path: string, text: string): Source {
  const kind = path.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
  return { path, tree: ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true, kind) };
}

function sources(dir: string): Source[] {
  return readdirSync(dir).flatMap((name) => {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) return NOT_SOURCE.has(name) ? [] : sources(p);
    if (!/\.tsx?$/.test(name) || name.endsWith(".d.ts")) return [];
    return [parse(relative(SRC, p), readFileSync(p, "utf8"))];
  });
}

function some(node: ts.Node, test: (n: ts.Node) => boolean): boolean {
  return test(node) || (ts.forEachChild(node, (c) => some(c, test) || undefined) ?? false);
}

/** The functions and values declared by `statements`, by name; an effect, which has none, by its
 * hook's. */
function declared(statements: readonly ts.Statement[]): [string, ts.Node][] {
  return statements.flatMap((s): [string, ts.Node][] => {
    if (ts.isFunctionDeclaration(s) && s.name) return [[s.name.text, s]];
    if (ts.isVariableStatement(s))
      return s.declarationList.declarations.map((d) => [d.name.getText(), d]);
    if (ts.isExpressionStatement(s) && ts.isCallExpression(s.expression))
      return [[s.expression.expression.getText(), s]];
    return [];
  });
}

const namesMethod = (n: ts.Node) =>
  ts.isStringLiteral(n) && WRITE.test(n.text) && !ts.isLiteralTypeNode(n.parent);
const calls = (n: ts.Node, name: string) =>
  ts.isCallExpression(n) && n.expression.getText() === name;
const refreshes = (n: ts.Node) => some(n, (c) => calls(c, "changesTables"));

const isExported = (n: ts.Node) => {
  const statement = ts.isVariableDeclaration(n) ? n.parent.parent : n;
  return (
    ts.canHaveModifiers(statement) &&
    (ts.getModifiers(statement) ?? []).some((m) => m.kind === ts.SyntaxKind.ExportKeyword)
  );
};

/** The body of a component or hook, whose own functions each send their writes. */
function bodyOf(name: string, node: ts.Node): readonly ts.Statement[] | null {
  if (!/^(use)?[A-Z]/.test(name)) return null;
  if (ts.isFunctionDeclaration(node) && node.body) return node.body.statements;
  return null;
}

/** Each write a file sends: the function naming the method, or, through a helper of the file's own
 * that names it (`json(body)`), the function calling the helper. */
function writesOf({ path, tree }: Source): { name: string; node: ts.Node }[] {
  const all = new Map(declared(tree.statements));
  // A module of api/ is its exported functions: what it keeps to itself only makes a request or
  // sends it for them. Elsewhere such a helper is one that sends nothing itself (`json(body)`).
  const helpers = new Set(
    [...all]
      .filter(([, node]) => !isExported(node) && some(node, namesMethod))
      .filter(([, node]) => path.startsWith("api/") || !some(node, (n) => calls(n, "fetch")))
      .filter(([, node]) => path.startsWith("api/") || !some(node, (n) => calls(n, "apiFetch")))
      .map(([name]) => name),
  );
  const writes = (node: ts.Node) =>
    some(node, namesMethod) ||
    some(node, (n) => ts.isCallExpression(n) && helpers.has(n.expression.getText()));
  return [...all].flatMap(([name, node]) => {
    if (helpers.has(name) || !writes(node)) return [];
    const inner = bodyOf(name, node);
    if (inner === null) return [{ name, node }];
    const units = declared(inner).filter(([, n]) => writes(n));
    const inlined = inner.filter((s) => writes(s) && declared([s]).length === 0);
    return [
      ...units.map(([n, d]) => ({ name: n, node: d })),
      // An inline handler, in what the component returns, is the component's own write.
      ...inlined.map((s) => ({ name, node: s })),
    ];
  });
}

function unrefreshed(source: Source): string[] {
  const allowed = NO_TABLE_WRITES[source.path] ?? [];
  return writesOf(source)
    .filter((w) => !allowed.includes(w.name) && !refreshes(w.node))
    .map((w) => `${source.path}: ${w.name}`);
}

const FILES = sources(SRC);

describe("a REST write that changes a served table reads the tables and their links again", () => {
  it("every write calls changesTables or stands above as changing none", () => {
    expect(FILES.flatMap(unrefreshed)).toEqual([]);
  });

  it("fails a new write that does neither, sent directly or through a helper", () => {
    const direct = parse(
      "api/entities.ts",
      'export async function makeTable() { await fetch("/admin/x", { method: "POST" }); }',
    );
    expect(unrefreshed(direct)).toEqual(["api/entities.ts: makeTable"]);
    const helped = parse(
      "api/entities.ts",
      'const json = (b: unknown) => ({ method: "POST", body: JSON.stringify(b) });\n' +
        'export const makeTable = (b: unknown) => call("makeTable", "/admin/x", json(b));\n' +
        'export const wrapped = (b: unknown) => changesTables(call("w", "/admin/x", json(b)));\n',
    );
    expect(unrefreshed(helped)).toEqual(["api/entities.ts: makeTable"]);
    const page = parse(
      "pages/NewPage.tsx",
      'export function NewPage() { const save = async () => { await fetch("/admin/x", { method: "PUT" }); }; return null; }',
    );
    expect(unrefreshed(page)).toEqual(["pages/NewPage.tsx: save"]);
    const inline = parse(
      "pages/NewPage.tsx",
      'export function NewPage() { return <a onClick={() => fetch("/admin/x", { method: "POST" })} />; }',
    );
    expect(unrefreshed(inline)).toEqual(["pages/NewPage.tsx: NewPage"]);
  });

  it("names no write that is gone, or that refreshes", () => {
    const held = new Map(FILES.map((f) => [f.path, f]));
    const stale = [
      ...Object.entries(NO_TABLE_WRITES).flatMap(([p, names]) => {
        const file = held.get(p);
        const writes = file ? writesOf(file).filter((w) => !refreshes(w.node)) : [];
        return names.filter((n) => !writes.some((w) => w.name === n)).map((n) => `${p}: ${n}`);
      }),
    ];
    expect(stale).toEqual([]);
  });
});

/** Every mutation document's name: admin.graphql's, and those written in a file with gql. */
function mutationNames(): string[] {
  const graphql = readFileSync(join(SRC, "hooks/admin.graphql"), "utf8");
  const written = FILES.flatMap(({ tree }) => {
    const found: string[] = [];
    some(tree, (n) => {
      if (ts.isTaggedTemplateExpression(n) && n.tag.getText() === "gql")
        found.push(n.template.getText());
      return false;
    });
    return found;
  });
  return [graphql, ...written].flatMap((text) =>
    [...text.matchAll(/^\s*`?\s*mutation (\w+)/gm)].map((m) => m[1]),
  );
}

/** The functions of `source` that send the mutation `name`, by whatever name the file imports it
 * or, written there with gql, gives it. */
function sendersOf({ tree }: Source, name: string): [string, ts.Node][] {
  const local = tree.statements
    .filter(ts.isImportDeclaration)
    .flatMap((i) => {
      const bindings = i.importClause?.namedBindings;
      return bindings && ts.isNamedImports(bindings) ? [...bindings.elements] : [];
    })
    .find((e) => (e.propertyName ?? e.name).text === name)?.name.text;
  const all = declared(tree.statements);
  const written = all.find(([, node]) =>
    some(
      node,
      (n) =>
        ts.isTaggedTemplateExpression(n) &&
        new RegExp(`\\bmutation ${name}\\b`).test(n.template.getText()),
    ),
  );
  const sent = local ?? written?.[0];
  if (sent === undefined) return [];
  return all.filter(
    ([, node]) => node !== written?.[1] && some(node, (n) => ts.isIdentifier(n) && n.text === sent),
  );
}

const giveRefetch = (node: ts.Node) =>
  some(node, (n) => calls(n, "useShownTableQueries")) && /\brefetchTables\b/.test(node.getText());

/** The hooks of `files` that send a mutation of `names` and refresh nothing; a mutation nothing is
 * found to send is itself named, so that none passes unread. */
function unrefreshedMutations(names: string[], files: Source[]): string[] {
  return names
    .filter((n) => !NO_TABLE_MUTATIONS.has(n))
    .flatMap((n) => {
      const senders = files.flatMap((f) =>
        sendersOf(f, n).map(([hook, node]) => ({ at: `${f.path}: ${hook} (${n})`, node })),
      );
      if (senders.length === 0) return [`${n}: no function is found to send it`];
      return senders.filter(({ node }) => !giveRefetch(node)).map(({ at }) => at);
    });
}

describe("a mutation that changes a served table reads the tables and their links again", () => {
  const names = mutationNames();

  it("every mutation's hook refetches through useShownTableQueries or stands above", () => {
    expect(names.length).toBeGreaterThan(80);
    expect(unrefreshedMutations(names, FILES)).toEqual([]);
  });

  it("fails a new mutation that does neither, imported, written in place or sent by none", () => {
    const imported = parse(
      "hooks/useNew.ts",
      'import { MakeTable as MAKE } from "./admin.graphql";\n' +
        "export function useMakeTable() { return useMutation(MAKE); }",
    );
    expect(unrefreshedMutations(["MakeTable"], [imported])).toEqual([
      "hooks/useNew.ts: useMakeTable (MakeTable)",
    ]);
    const written = parse(
      "hooks/useNew.ts",
      "const MAKE = gql`mutation MakeTable { makeTable }`;\n" +
        "export function useMakeTable() { return useMutation(MAKE); }",
    );
    expect(unrefreshedMutations(["MakeTable"], [written])).toEqual([
      "hooks/useNew.ts: useMakeTable (MakeTable)",
    ]);
    expect(unrefreshedMutations(["MakeTable"], [])).toEqual([
      "MakeTable: no function is found to send it",
    ]);
  });

  it("names no mutation that is gone", () => {
    expect([...NO_TABLE_MUTATIONS].filter((n) => !names.includes(n))).toEqual([]);
  });
});
