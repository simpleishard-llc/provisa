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

/** Files none of whose writes is to the model, and what theirs are to. */
const NO_TABLE_FILES: Readonly<Record<string, string>> = {
  "api/accessRequests.ts": "a request for access, which others decide",
  "api/accessReview.ts": "the access reviews",
  "api/aiModels.ts": "the AI models' settings",
  "api/approvalHook.ts": "the approval hook's setting",
  "api/billing.ts": "the plan and its payment",
  "api/branding.ts": "the org's branding",
  "api/breakglass.ts": "the operator's password",
  "api/codeUploads.ts": "a file held for a source not saved yet",
  "api/containerRegistries.ts": "the container registries",
  "api/dataProductOffers.ts": "a product's offers and bids",
  "api/debugTrace.ts": "debug windows",
  "api/demoSandbox.ts": "opens a live demo",
  "api/entitlements.ts": "entitlement lists",
  "api/entityInstances.ts": "reads of an entity's rows",
  "api/erdLayouts.ts": "saved diagram layouts",
  "api/fakes.ts": "proposed and checked fakes, kept by nothing",
  "api/favorites.ts": "a person's favorites",
  "api/lifecycle.ts": "stops the services",
  "api/lineage.ts": "a read of lineage",
  "api/mail.ts": "the mail setting",
  "api/mailPlatforms.ts": "the mail platforms",
  "api/maintenance.ts": "the maintenance notice",
  "api/metaGraph.ts": "GraphQL reads",
  "api/packageRegistries.ts": "the package registries",
  "api/productSuggestions.ts": "product suggestions and a product's members",
  "api/regions.ts": "the platform's regions and an org's grant of them",
  "api/requestDelivery.ts": "where requests are delivered",
  "api/searchText.ts": "a search",
  "api/secrets.ts": "secrets",
  "api/security.ts": "the security setting",
  "api/sparkCluster.ts": "the Spark cluster",
  "api/syncing.ts": "catalog connections, and descriptions and tags brought from them",
  "api/termEdgeSets.ts": "relationships between terms",
  "api/termFinding.ts": "scans for terms and their drafts",
  "api/wikidata.ts": "queries composed for a table not registered yet",
  "components/graph/SessionPills.tsx": "a graph session",
  "components/graph/frame/use-auto-impute.ts": "a read of related rows",
  "components/graph/frame/use-overlay-navigation.ts": "a query",
  "components/graph/graph-export.ts": "an export",
  "components/graph/sparqlExport.ts": "an export",
  "components/graph/useSparqlExplorer.ts": "a query",
  "components/graph3d/ontologyCypher.ts": "a translated query",
  "hooks/useMcpChat.ts": "a chat turn; what its tools change is read again by pollyWrites.ts",
  "lib/engineWake.ts": "wakes the engine",
  "lib/sandboxClosing.ts": "closes a sandbox",
  "lib/sourceSignIn.ts": "a sign-in for a source not saved yet",
  "mcp/clientTools.ts":
    "a change Polly proposes; ChatPanel's readAgain reads the tables again after each",
  "pages/GraphPage.tsx": "queries",
  "pages/GrpcPage.tsx": "queries",
  "pages/JsonApiPage.tsx": "queries",
  "pages/LoginPage.tsx": "sign-in",
  "pages/McpExplorePage.tsx": "a chat turn",
  "pages/QueryPage.tsx": "queries",
  "pages/commands/types.ts": "a webhook's own method, in the form",
  "pages/jsonapi/useCommandCall.ts": "a command's call",
  "pages/sources/dbt.ts": "a preview of a manifest",
  "pages/sources/googleWorkspace.ts": "a check of mailboxes",
  "pages/sources/logs.ts": "a preview of a log",
  "pages/sources/microsoft365.ts": "a check of mailboxes",
  "pages/sources/sourceUpload.ts": "a file held for its source",
  "plugins/table-view.tsx": "queries",
};

/** In a file that also writes to the model, the writes that change no served table. */
const NO_TABLE_WRITES: Readonly<Record<string, readonly string[]>> = {
  "api/actions.ts": ["testAction"],
  "api/admin.ts": [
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
    "nlToSql",
    "executeQuery",
    "submitNlQuery",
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
    "setGlossaryEdgeAlias",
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
    return declared(inner)
      .filter(([, n]) => writes(n))
      .map(([n, d]) => ({ name: n, node: d }));
  });
}

function unrefreshed(source: Source): string[] {
  if (source.path in NO_TABLE_FILES) return [];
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
  });

  it("names no write that is gone, or that refreshes", () => {
    const held = new Map(FILES.map((f) => [f.path, f]));
    const stale = [
      ...Object.keys(NO_TABLE_FILES).filter((p) => !held.has(p)),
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

/** The functions of `source` that send the mutation `name`, by whatever name the file imports it. */
function sendersOf({ tree }: Source, name: string): [string, ts.Node][] {
  const local = tree.statements
    .filter(ts.isImportDeclaration)
    .flatMap((i) => {
      const bindings = i.importClause?.namedBindings;
      return bindings && ts.isNamedImports(bindings) ? [...bindings.elements] : [];
    })
    .find((e) => (e.propertyName ?? e.name).text === name)?.name.text;
  if (local === undefined) return [];
  return declared(tree.statements).filter(([, node]) =>
    some(node, (n) => ts.isIdentifier(n) && n.text === local),
  );
}

const giveRefetch = (node: ts.Node) =>
  some(node, (n) => calls(n, "useShownTableQueries")) && /\brefetchTables\b/.test(node.getText());

describe("a mutation that changes a served table reads the tables and their links again", () => {
  const names = mutationNames();

  it("every mutation's hook refetches through useShownTableQueries or stands above", () => {
    expect(names.length).toBeGreaterThan(80);
    const missing = names
      .filter((n) => !NO_TABLE_MUTATIONS.has(n))
      .flatMap((n) =>
        FILES.flatMap((f) =>
          sendersOf(f, n)
            .filter(([, node]) => !giveRefetch(node))
            .map(([hook]) => `${f.path}: ${hook} (${n})`),
        ),
      );
    expect(missing).toEqual([]);
  });

  it("names no mutation that is gone", () => {
    expect([...NO_TABLE_MUTATIONS].filter((n) => !names.includes(n))).toEqual([]);
  });
});
