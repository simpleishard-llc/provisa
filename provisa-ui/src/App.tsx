// Copyright (c) 2026 Kenneth Stott
// Canary: 56f95443-fb45-4d9f-94bd-13ad316b8806
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Suspense, useState, useCallback, useEffect } from "react";
import { useTranslation } from "react-i18next";
import { BrowserRouter, Routes, Route, Navigate, matchPath, useLocation } from "react-router-dom";
import { ApolloProvider } from "@apollo/client/react";
import { client } from "./apolloClient";
import { AuthProvider, useAuth } from "./context/AuthContext";
// REQ-2277 (amended 2026-12-16): the domain filter, and whether the route hides the system domains.
import { RouteDomainFilterProvider } from "./components/systemDomainsHidden";
import { StorageScopeGate } from "./components/StorageScopeGate";
import {
  NamedDemoContext,
  NO_NAMED_DEMO,
  namedDemoOf,
  type NamedDemo,
} from "./context/NamedDemoContext";
import { NavBar } from "./components/NavBar";
import { SectionNav } from "./components/SectionNav";
import { CommandPalette } from "./components/palette/CommandPalette";
import {
  EVERY_MEMBER,
  NAV_GROUPS,
  entryItem,
  landingPath,
  sandboxReadable,
} from "./components/navGroups";
import { CapabilityGate } from "./components/CapabilityGate";
import { RegionReadableGate } from "./components/admin/RegionReadableGate";
import { SandboxReadableGate } from "./components/admin/SandboxReadableGate";
import { HIDING_RIGHTS, IMPORT_SURFACE, routeRequirement } from "./lib/capabilities";
import { CredentialCheck } from "./components/CredentialCheck";
import { PageLoading } from "./components/PageLoading";
import { PageErrorBoundary } from "./components/PageErrorBoundary";
import { OnboardGate } from "./components/OnboardGate";
import { ServerUnavailableModal } from "./components/ServerUnavailableModal";
import { OrgSelectionPrompt } from "./components/OrgSelectionPrompt";
import { EngineWakingBanner } from "./components/EngineWakingBanner";
import { ServerStartingBanner } from "./components/ServerStartingBanner";
import { TitleTooltips } from "./components/TitleTooltips";
import { PlatformAdminWelcomeModal } from "./components/PlatformAdminWelcomeModal";
import { MaintenanceBanner } from "./components/MaintenanceBanner"; // REQ-1466
import { LicenseBadge } from "./components/LicenseBadge";
import { ChatPanel } from "./components/ChatPanel";
import { InlinePollyStatus } from "./components/InlinePolly";
import { TraceDetailsHost } from "./components/telemetry/TraceDetailsHost";
import { fetchSetupStatus } from "./api/setup";
import { PollyProvider } from "./context/PollyContext";
import { TourProvider } from "./tour/useTour";
import { TourAutoStart } from "./tour/TourAutoStart";
import { lazyPage, prefetchPageChunksOnIdle } from "./pageChunks";
import { isIdentityPath } from "./lib/identityPaths";
import { storedToken } from "./lib/sessionToken";
import "./App.css";

const SourcesPage = lazyPage(() =>
  import("./pages/SourcesPage").then((m) => ({ default: m.SourcesPage })),
);
const TablesPage = lazyPage(() =>
  import("./pages/TablesPage").then((m) => ({ default: m.TablesPage })),
);
const RelationshipsPage = lazyPage(() =>
  import("./pages/RelationshipsPage").then((m) => ({ default: m.RelationshipsPage })),
);
const SecurityRolesPage = lazyPage(() =>
  import("./pages/SecurityPage").then((m) => ({ default: m.SecurityRolesPage })),
);
const SecurityRlsPage = lazyPage(() =>
  import("./pages/security/SecurityRlsPage").then((m) => ({ default: m.SecurityRlsPage })),
);
const QueryPage = lazyPage(() =>
  import("./pages/QueryPage").then((m) => ({ default: m.QueryPage })),
);
const AdminPage = lazyPage(() =>
  import("./pages/AdminPage").then((m) => ({ default: m.AdminPage })),
);
const CommandsPage = lazyPage(() =>
  import("./pages/CommandsPage").then((m) => ({ default: m.CommandsPage })),
);
const LineagePage = lazyPage(() =>
  import("./pages/LineagePage").then((m) => ({ default: m.LineagePage })),
); // REQ-1160/1161
const ViewsPage = lazyPage(() =>
  import("./pages/ViewsPage").then((m) => ({ default: m.ViewsPage })),
);
const MetricsPage = lazyPage(() =>
  import("./pages/MetricsPage").then((m) => ({ default: m.MetricsPage })),
);
const LibraryPage = lazyPage(() =>
  import("./pages/library/LibraryPage").then((m) => ({ default: m.LibraryPage })),
);
const ContextHealthPage = lazyPage(() =>
  import("./pages/context/ContextHealthPage").then((m) => ({ default: m.ContextHealthPage })),
);
const GlossaryPage = lazyPage(() =>
  import("./pages/context/GlossaryPage").then((m) => ({ default: m.GlossaryPage })),
);
const OntologyPage = lazyPage(() =>
  import("./pages/context/OntologyPage").then((m) => ({ default: m.OntologyPage })),
);
const ContextSyncPage = lazyPage(() =>
  import("./pages/context/ContextSyncPage").then((m) => ({ default: m.ContextSyncPage })),
);
const ContextMetricsPage = lazyPage(() =>
  import("./pages/context/ContextMetricsPage").then((m) => ({ default: m.ContextMetricsPage })),
);
const ContextTagsPage = lazyPage(() =>
  import("./pages/context/ContextTagsPage").then((m) => ({ default: m.ContextTagsPage })),
);
const ContextClassificationPage = lazyPage(() =>
  import("./pages/context/ContextClassificationPage").then((m) => ({
    default: m.ContextClassificationPage,
  })),
);
// REQ-2281: Context > Entities.
const EntitiesPage = lazyPage(() =>
  import("./pages/context/EntitiesPage").then((m) => ({ default: m.EntitiesPage })),
);
const SearchPage = lazyPage(() =>
  import("./pages/context/SearchPage").then((m) => ({ default: m.SearchPage })),
);
const DataProductsPage = lazyPage(() =>
  import("./pages/DataProductsPage").then((m) => ({ default: m.DataProductsPage })),
); // REQ-1634
const RequestsPage = lazyPage(() =>
  import("./pages/RequestsPage").then((m) => ({ default: m.RequestsPage })),
);
const DocsPage = lazyPage(() => import("./pages/DocsPage").then((m) => ({ default: m.DocsPage })));
const OrgWelcomePage = lazyPage(() =>
  import("./pages/OrgWelcomePage").then((m) => ({ default: m.OrgWelcomePage })),
);
// REQ-2006: the live demos page's "Open live demo", served signed in or not.
const DemoOpenPage = lazyPage(() =>
  import("./pages/demos/DemoOpenPage").then((m) => ({ default: m.DemoOpenPage })),
);
const LandingPage = lazyPage(() =>
  import("./pages/LandingPage").then((m) => ({ default: m.LandingPage })),
);
const GraphPage = lazyPage(() =>
  import("./pages/GraphPage").then((m) => ({ default: m.GraphPage })),
);
const SqlPage = lazyPage(() => import("./pages/SqlPage").then((m) => ({ default: m.SqlPage })));
const SetupPage = lazyPage(() =>
  import("./pages/SetupPage").then((m) => ({ default: m.SetupPage })),
);
const TeamPage = lazyPage(() => import("./pages/TeamPage").then((m) => ({ default: m.TeamPage })));
const SchemaExplorer = lazyPage(() =>
  import("./pages/SchemaExplorer").then((m) => ({ default: m.SchemaExplorer })),
);
const NlPage = lazyPage(() => import("./pages/NlPage").then((m) => ({ default: m.NlPage })));
const GrpcPage = lazyPage(() => import("./pages/GrpcPage").then((m) => ({ default: m.GrpcPage })));
const JsonApiPage = lazyPage(() =>
  import("./pages/JsonApiPage").then((m) => ({ default: m.JsonApiPage })),
);
const ODataPage = lazyPage(() =>
  import("./pages/ODataPage").then((m) => ({ default: m.ODataPage })),
);
const OpenApiPage = lazyPage(() =>
  import("./pages/OpenApiPage").then((m) => ({ default: m.OpenApiPage })),
);
const DataScienceHost = lazyPage(() =>
  import("./pages/DataSciencePage").then((m) => ({ default: m.DataScienceHost })),
);
const AgentsPage = lazyPage(() =>
  import("./pages/AgentsPage").then((m) => ({ default: m.AgentsPage })),
);
const AgentPage = lazyPage(() =>
  import("./pages/AgentPage").then((m) => ({ default: m.AgentPage })),
);
const McpExplorePage = lazyPage(() =>
  import("./pages/McpExplorePage").then((m) => ({ default: m.McpExplorePage })),
);

function NotAuthorized() {
  const { t } = useTranslation();
  return <div className="page">{t("app.notAuthorized")}</div>;
}

/**
 * REQ-1349: `/admin` resolves to the first admin section the caller's rights admit (honouring the
 * remembered page when it is still permitted), so typing the bare URL lands exactly where
 * clicking the Admin tab does. A fixed redirect to /admin/overview needed `observability` and sent
 * everyone else to NotAuthorized, which replaces the whole page — leaving no
 * page to open. A caller holding no admin surface at all still gets NotAuthorized.
 */
function AdminEntry() {
  const { capabilities, loading, billing } = useAuth();
  const group = NAV_GROUPS.find((g) => g.id === "admin");
  // REQ-1430: no capabilities yet during bootstrap — resolving the entry now would deny a caller
  // whose rights simply have not arrived.
  if (loading) return <CredentialCheck />;
  const target = group ? entryItem(group, capabilities, billing) : undefined;
  if (!target) return <NotAuthorized />;
  return <Navigate to={target.to} replace />;
}

/**
 * REQ-1327: `/` opens the first navigation page the acting role holds the right for, in the order
 * the bar draws them and chosen as AdminEntry chooses (entryItem). A fixed redirect to /query
 * needed `query_development` and landed every role without it on NotAuthorized.
 */
export function HomeEntry() {
  const { capabilities, loading, billing } = useAuth();
  const { search, hash } = useLocation();
  // REQ-1430: rights still arriving are not a denial; resolving now would pick the wrong page.
  if (loading) return <CredentialCheck />;
  // REQ-2277 rule 4: a deep link opened on `/` (e.g. /?account=open) keeps its query and hash.
  return <Navigate to={{ pathname: landingPath(capabilities, billing), search, hash }} replace />;
}

/** Redirects to /login when auth is enabled and no token is present. */
function RequireAuth({ children }: { children: React.ReactNode }) {
  const location = useLocation();
  const { authEnabled } = useAuth();
  const token = storedToken();
  if (authEnabled && !token && location.pathname !== "/login") {
    return <Navigate to="/login" replace />;
  }
  return <>{children}</>;
}

// REQ-1571: /login and /register are identity routes, not product routes. Someone following an
// invite link arrives with a live session more often than not, and rendering the sign-in form
// inside the app shell put the whole navigation — Sources, Tables, Org, Env, Role — above a form
// that has not established who they are yet. These two paths render the standalone landing card,
// centered, whether or not a token is present.
const DEMO_ROUTE = "/demos/:name";

export function IdentityRoutes({
  onLoginSuccess,
  authDisabled,
  children,
}: {
  onLoginSuccess: (token: string) => void;
  authDisabled: boolean;
  children: React.ReactNode;
}) {
  const { pathname } = useLocation();
  if (isIdentityPath(pathname)) {
    return (
      <Suspense fallback={<PageLoading />}>
        <LandingPage onLoginSuccess={onLoginSuccess} authDisabled={authDisabled} />
      </Suspense>
    );
  }
  return <>{children}</>;
}

// REQ-2006: a live demo's link opens the visitor's sandbox whatever login the browser holds, and
// leaves; it acts as no login. So it stands outside the identity provider: the login is not
// bootstrapped there, and its org-scoped reads never run while the sandbox is composed. A login
// acting in no org (REQ-1935) was refused by them, and the select-an-org prompt covered the page.
export function DemoOpenRoute({ children }: { children: React.ReactNode }) {
  const { pathname } = useLocation();
  if (matchPath(DEMO_ROUTE, pathname) === null) return <>{children}</>;
  return (
    <Suspense fallback={<PageLoading />}>
      <Routes>
        <Route path={DEMO_ROUTE} element={<DemoOpenPage />} />
      </Routes>
    </Suspense>
  );
}

function App() {
  const [authVersion, setAuthVersion] = useState(0);
  const handleLoginSuccess = useCallback(() => {
    setAuthVersion((v) => v + 1);
  }, []);
  const [setupChecked, setSetupChecked] = useState(false);
  const [needsSetup, setNeedsSetup] = useState(false);
  const [demoMode, setDemoMode] = useState(false);
  const [authEnabled, setAuthEnabled] = useState(false);
  const [multitenancy, setMultitenancy] = useState(false);
  const [namedDemo, setNamedDemo] = useState<NamedDemo>(NO_NAMED_DEMO);
  const [setupError, setSetupError] = useState<string | null>(null);

  useEffect(() => {
    fetchSetupStatus()
      .then((status) => {
        const { needs_setup, demo_mode, auth_enabled, multitenancy } = status;
        setNamedDemo(namedDemoOf(status));
        setNeedsSetup(needs_setup);
        setDemoMode(demo_mode);
        setAuthEnabled(auth_enabled);
        setMultitenancy(multitenancy);
        setSetupChecked(true);
      })
      .catch((err: unknown) => {
        setSetupError(err instanceof Error ? err.message : String(err));
      });
  }, []);

  // Prewarm all route chunks (incl. Monaco) once the opened route's page has arrived and the app is
  // idle, so the first navigation to each Explore surface is instant instead of blocking on a lazy
  // chunk load -- and never ahead of the page the visitor opened (pageChunks.ts).
  useEffect(() => prefetchPageChunksOnIdle(), []);

  // Read on every render (handleLoginSuccess bumps authVersion → re-render → re-read) so the
  // public/shell split flips the moment a token is stored. Signed-out visitors get the
  // standalone LandingPage instead of the app chrome (REQ-1266).
  const token = storedToken();

  return (
    <BrowserRouter>
      <NamedDemoContext.Provider value={namedDemo}>
        <ApolloProvider client={client}>
          {/* REQ-1514: outside every gate below — a server that is not answering is what breaks
            setup, sign-in and the app alike, and the notice must not depend on any of them. */}
          <ServerUnavailableModal />
          <ServerStartingBanner />
          <DemoOpenRoute>
            {/* REQ-1291: authVersion also reaches AuthProvider, so a sign-in refetches /auth/me.
            Without it the identity resolved at mount (unauthenticated) stood forever, and
            OnboardGate read the freshly stored token as a rejected credential. */}
            <AuthProvider
              authEnabled={authEnabled}
              authSettled={setupChecked}
              authVersion={authVersion}
              multitenancy={multitenancy}
            >
              {/* REQ-1935: a request naming no org is refused; this asks for one. */}
              <OrgSelectionPrompt />
              {/* REQ-1520: mounted above every route so a native `title` anywhere in the app is
              painted in the app's own styling rather than the browser's. */}
              <TitleTooltips />
              <EngineWakingBanner />
              {setupError ? (
                <div className="page">
                  <p>Could not reach the Provisa API.</p>
                  <p>{setupError}</p>
                </div>
              ) : !setupChecked ? (
                <div className="page">
                  <PageLoading />
                </div>
              ) : needsSetup ? (
                <Suspense fallback={<PageLoading />}>
                  <Routes>
                    <Route
                      path="*"
                      element={
                        <SetupPage
                          onSetupComplete={() => {
                            setNeedsSetup(false);
                          }}
                        />
                      }
                    />
                  </Routes>
                </Suspense>
              ) : authEnabled && !token ? (
                <Suspense fallback={<PageLoading />}>
                  <LandingPage onLoginSuccess={handleLoginSuccess} authDisabled={!authEnabled} />
                </Suspense>
              ) : (
                <IdentityRoutes onLoginSuccess={handleLoginSuccess} authDisabled={!authEnabled}>
                  <OnboardGate onSessionExpired={handleLoginSuccess}>
                    <RequireAuth>
                      <StorageScopeGate>
                        <RouteDomainFilterProvider>
                          <PollyProvider>
                            <TourProvider>
                              <TourAutoStart demoMode={demoMode} />
                              {/* REQ-1294: the sign-in that claims the platform-admin slot lands here; this is
                    where the user is told what they now are and how to invite anyone else. */}
                              <PlatformAdminWelcomeModal />
                              {/* REQ-1466: above the nav, on every route — planned work that replaces the
                    engine cluster (REQ-1465) fails queries everywhere, so the notice cannot be
                    the property of any one page. */}
                              <MaintenanceBanner />
                              <NavBar />
                              {/* REQ-2277 rule 14: Cmd/Ctrl+K on every screen of the shell. */}
                              <CommandPalette />
                              {/* REQ-2277: the section's pages are a list beside the page, so the row is
                    the shell for both. It renders nothing on a page of no section.
                    REQ-1803: the chat assistant panel is a flex sibling of `<main>` here too —
                    docked, not an overlay, so opening it shrinks `<main>` instead of covering it. */}
                              <div className="app-body">
                                <SectionNav />
                                <main>
                                  <PageErrorBoundary>
                                    <Suspense fallback={<PageLoading />}>
                                      <Routes>
                                        <Route path="/" element={<HomeEntry />} />
                                        <Route
                                          path="/setup"
                                          element={<Navigate to="/" replace />}
                                        />
                                        <Route
                                          path="/sources"
                                          element={
                                            <CapabilityGate
                                              capability="source_registration"
                                              fallback={<NotAuthorized />}
                                            >
                                              <SourcesPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/tables"
                                          element={
                                            // REQ-1944: a holder of a hiding right reaches it too.
                                            <CapabilityGate
                                              capability="table_registration"
                                              anyOf={HIDING_RIGHTS}
                                              fallback={<NotAuthorized />}
                                            >
                                              <TablesPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/relationships"
                                          element={
                                            <CapabilityGate
                                              capability="create_relationship"
                                              fallback={<NotAuthorized />}
                                            >
                                              <RelationshipsPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/team"
                                          element={
                                            <CapabilityGate
                                              capability="user_management"
                                              fallback={<NotAuthorized />}
                                            >
                                              <TeamPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/security"
                                          element={<Navigate to="/security/roles" replace />}
                                        />
                                        <Route
                                          path="/security/roles"
                                          element={
                                            <CapabilityGate
                                              capability="access_config"
                                              orCapability="user_management"
                                              fallback={<NotAuthorized />}
                                            >
                                              <SecurityRolesPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/security/rls"
                                          element={
                                            <CapabilityGate
                                              capability="access_config"
                                              fallback={<NotAuthorized />}
                                            >
                                              <SecurityRlsPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/query"
                                          element={
                                            <CapabilityGate
                                              capability="query_development"
                                              fallback={<NotAuthorized />}
                                            >
                                              <QueryPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/schema"
                                          element={
                                            <CapabilityGate
                                              capability="query_development"
                                              fallback={<NotAuthorized />}
                                            >
                                              <Suspense fallback={<PageLoading />}>
                                                <SchemaExplorer />
                                              </Suspense>
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/graph"
                                          element={
                                            <CapabilityGate
                                              capability="query_development"
                                              fallback={<NotAuthorized />}
                                            >
                                              <GraphPage key="cypher" />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-2135: the same visualizer, SPARQL's vocabulary in
                                            its sidebar; keyed apart so each keeps its own state. */}
                                        <Route
                                          path="/sparql"
                                          element={
                                            <CapabilityGate
                                              capability="query_development"
                                              fallback={<NotAuthorized />}
                                            >
                                              <GraphPage key="sparql" language="sparql" />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/sql"
                                          element={
                                            <CapabilityGate
                                              capability="query_development"
                                              fallback={<NotAuthorized />}
                                            >
                                              <SqlPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/nl"
                                          element={
                                            <CapabilityGate
                                              capability="query_development"
                                              fallback={<NotAuthorized />}
                                            >
                                              <NlPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/grpc"
                                          element={
                                            <CapabilityGate
                                              capability="query_development"
                                              fallback={<NotAuthorized />}
                                            >
                                              <GrpcPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/jsonapi"
                                          element={
                                            <CapabilityGate
                                              capability="query_development"
                                              fallback={<NotAuthorized />}
                                            >
                                              <JsonApiPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/odata"
                                          element={
                                            <CapabilityGate
                                              capability="query_development"
                                              fallback={<NotAuthorized />}
                                            >
                                              <ODataPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/openapi"
                                          element={
                                            <CapabilityGate
                                              capability="query_development"
                                              fallback={<NotAuthorized />}
                                            >
                                              <OpenApiPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-2071: the Python and Notebook tabs are shown by
                                          DataScienceHost below, which keeps them alive between
                                          visits; their routes only gate them. */}
                                        {["/python", "/notebook"].map((path) => (
                                          <Route
                                            key={path}
                                            path={path}
                                            element={
                                              <CapabilityGate
                                                capability="query_development"
                                                fallback={<NotAuthorized />}
                                              >
                                                {null}
                                              </CapabilityGate>
                                            }
                                          />
                                        ))}
                                        <Route
                                          path="/science"
                                          element={<Navigate to="/python" replace />}
                                        />
                                        {/* REQ-2465: every member's page; an agent's chat asks for the chat right. */}
                                        <Route path="/agents" element={<AgentsPage />} />
                                        <Route
                                          path="/agents/:name"
                                          element={
                                            <CapabilityGate
                                              capability="chat"
                                              fallback={<NotAuthorized />}
                                            >
                                              <AgentPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/explore"
                                          element={
                                            <CapabilityGate
                                              capability="chat"
                                              fallback={<NotAuthorized />}
                                            >
                                              <McpExplorePage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/views"
                                          element={
                                            <CapabilityGate
                                              capability="create_view"
                                              fallback={<NotAuthorized />}
                                            >
                                              <ViewsPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-2259: Context Health, the steward summary and the health cards. */}
                                        <Route
                                          path="/context/health"
                                          element={
                                            <CapabilityGate
                                              capability="glossary_read"
                                              fallback={<NotAuthorized />}
                                            >
                                              <ContextHealthPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-2259: the read-only Glossary, approved terms only. */}
                                        <Route
                                          path="/context/glossary"
                                          element={
                                            <CapabilityGate
                                              capability="glossary_read"
                                              fallback={<NotAuthorized />}
                                            >
                                              <GlossaryPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-2259, REQ-1590: the glossary has its own read right; curation inside asks glossary_rw. */}
                                        <Route
                                          path="/context/ontology"
                                          element={
                                            <CapabilityGate
                                              capability="glossary_read"
                                              fallback={<NotAuthorized />}
                                            >
                                              <OntologyPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-2259: Metrics, Tags and Classification, read-only; editing stays where it is. */}
                                        <Route
                                          path="/context/metrics"
                                          element={
                                            <CapabilityGate
                                              capability="glossary_read"
                                              fallback={<NotAuthorized />}
                                            >
                                              <ContextMetricsPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/context/tags"
                                          element={
                                            <CapabilityGate
                                              capability="glossary_read"
                                              fallback={<NotAuthorized />}
                                            >
                                              <ContextTagsPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/context/classification"
                                          element={
                                            <CapabilityGate
                                              capability="glossary_read"
                                              fallback={<NotAuthorized />}
                                            >
                                              <ContextClassificationPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-2281: Entities. The page's data is the Entities domain's: the server
                                              answers only a caller reaching it. */}
                                        <Route
                                          path="/context/search"
                                          element={
                                            <CapabilityGate
                                              capability="catalog_read"
                                              fallback={<NotAuthorized />}
                                            >
                                              <SearchPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/context/entities"
                                          element={
                                            <CapabilityGate
                                              capability="glossary_read"
                                              fallback={<NotAuthorized />}
                                            >
                                              <EntitiesPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-2259, REQ-2185: Documents is the reference library. */}
                                        <Route
                                          path="/context/documents"
                                          element={
                                            <CapabilityGate
                                              capability="glossary_read"
                                              fallback={<NotAuthorized />}
                                            >
                                              <LibraryPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-2259, REQ-2247: moved out of Admin, rights unchanged. */}
                                        <Route
                                          path="/context/sync"
                                          element={
                                            <CapabilityGate
                                              capability="org_settings"
                                              fallback={<NotAuthorized />}
                                            >
                                              <ContextSyncPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/metrics"
                                          element={
                                            <CapabilityGate
                                              capability="create_view"
                                              fallback={<NotAuthorized />}
                                            >
                                              <MetricsPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/data-products"
                                          element={
                                            <CapabilityGate
                                              capability="data_product_read"
                                              fallback={<NotAuthorized />}
                                            >
                                              <DataProductsPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/commands"
                                          element={
                                            // Commands are model artifacts authored beside views and
                                            // metrics, and the endpoints behind them require no capability
                                            // of their own — so they are gated with the rest of the Model
                                            // group. `admin` is the platform wildcard, which no org role
                                            // carries (rights.py PLATFORM_BYPASS_CAPABILITIES).
                                            <CapabilityGate
                                              capability="table_registration"
                                              orCapability="command_execution"
                                              anyOf={["agent_rw"]}
                                              fallback={<NotAuthorized />}
                                            >
                                              <CommandsPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        <Route
                                          path="/actions"
                                          element={<Navigate to="/commands" replace />}
                                        />
                                        <Route
                                          path="/lineage"
                                          element={
                                            // REQ-1160, REQ-1628: lineage is governance metadata; the page
                                            // asks what its endpoints ask, view_governance.
                                            <CapabilityGate
                                              capability="view_governance"
                                              fallback={<NotAuthorized />}
                                            >
                                              <LineagePage />
                                            </CapabilityGate>
                                          }
                                        />

                                        {/* REQ-1327: every member sees the requests it made and decides those whose
                                    own right it holds; the server's list asks no capability, so neither does the page. */}
                                        <Route
                                          path="/admin/requests"
                                          element={
                                            <CapabilityGate
                                              capability={EVERY_MEMBER}
                                              fallback={<NotAuthorized />}
                                            >
                                              <RequestsPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* Docs reader — ungated, available to every role (bundled + live fallback) */}
                                        {/* REQ-1276: where an org create lands, on the org's own host. */}
                                        <Route path="/welcome" element={<OrgWelcomePage />} />
                                        <Route path="/docs" element={<DocsPage />} />
                                        <Route path="/admin" element={<AdminEntry />} />
                                        {/* REQ-1337: each admin route names the RIGHT it needs, never a role name. The
                      deployment-wide settings surfaces (encryption/auth providers, maintenance)
                      are the rows naming `platform_settings`, each asking the deployment check
                      with `cross_org` (routeRequirement, REQ-1327); administering other orgs
                      requires `cross_org`. The seed decides which role carries each, so an
                      org_admin cannot reach these even by typing the URL.
                      REQ-1349 adds the two org-scoped rights: `org_settings` for surfaces whose
                      subject is the acting org (its AI/NL provider, domains,
                      approvals) and `observability` for read-only performance and health. */}
                                        {(
                                          [
                                            ["/admin/overview", "observability"],
                                            ["/admin/domains", "org_settings"],
                                            ["/admin/secrets", "org_settings"], // REQ-1560: the org vault
                                            // REQ-1560: a person's own vault is not a grant; the server's
                                            // personal vault asks no capability, so every member reaches it.
                                            ["/admin/my-secrets", EVERY_MEMBER],
                                            // REQ-1327: a trigger runs a statement, so its page asks query_development.
                                            ["/admin/scheduled-tasks", "query_development"],
                                            ["/admin/org-engine", "org_settings"], // REQ-1412
                                            ["/admin/encryption", "platform_settings"],
                                            ["/admin/auth", "platform_settings"],
                                            ["/admin/system-health", "observability"],
                                            ["/admin/observability", "observability"],
                                            ["/admin/platform-observability", "platform_settings"], // REQ-1327
                                            // Deep-links onto the dashboard beside system health
                                            // (REQ-1008), so it opens on the dashboard's own right.
                                            ["/admin/mcp-server", "observability"],
                                            ["/admin/orgs", "cross_org"],
                                            ["/admin/ai-models", "org_settings"],
                                            ["/admin/package-registries", "org_settings"], // REQ-1984
                                            ["/admin/container-registries", "org_settings"], // REQ-2098
                                            ["/admin/spark-cluster", "org_settings"], // REQ-2225
                                            ["/admin/classification-kinds", "sensitive_data"], // REQ-2147, REQ-1327
                                            ["/admin/reports", "observability"], // REQ-1386
                                            ["/admin/security", "platform_settings"],
                                            ["/admin/maintenance", "platform_settings"], // REQ-1466
                                            ["/admin/deployment-settings", "platform_settings"], // REQ-1913
                                            ["/admin/platform", "platform_settings"], // REQ-1922: regions and grants
                                            ["/admin/regions", "org_settings"], // REQ-1922: the org's granted regions, read-only
                                            ["/admin/billing", "org_settings"], // REQ-1469
                                          ] as const
                                        ).map(([path, capability]) => (
                                          <Route
                                            key={path}
                                            path={path}
                                            element={
                                              sandboxReadable(path) && capability !== null ? (
                                                // REQ-1922: a demo sandbox reads it.
                                                <SandboxReadableGate
                                                  capability={capability}
                                                  andCapability={
                                                    routeRequirement(capability).andCapability
                                                  }
                                                  fallback={<NotAuthorized />}
                                                >
                                                  <AdminPage />
                                                </SandboxReadableGate>
                                              ) : (
                                                <CapabilityGate
                                                  {...routeRequirement(capability)}
                                                  fallback={<NotAuthorized />}
                                                >
                                                  <AdminPage />
                                                </CapabilityGate>
                                              )
                                            }
                                          />
                                        ))}
                                        {/* REQ-1327: local users are the org's people, on Team. */}
                                        <Route
                                          path="/admin/local-users"
                                          element={
                                            <Navigate to="/team?section=local-users" replace />
                                          }
                                        />
                                        {/* REQ-1922, REQ-1327: the deployment's engine is the platform's; where the
                                    org has regions, the engines assigned to it are read by the org. */}
                                        <Route
                                          path="/admin/federation-engine"
                                          element={
                                            <RegionReadableGate
                                              requirement={routeRequirement("platform_settings")}
                                              regionsCapability="org_settings"
                                              fallback={<NotAuthorized />}
                                            >
                                              <AdminPage />
                                            </RegionReadableGate>
                                          }
                                        />
                                        {/* REQ-1573, REQ-2155: environments have their own rights --
                                    managing any (org_admin) or the ones the caller owns (a
                                    developer); either opens the page. */}
                                        <Route
                                          path="/admin/environments"
                                          element={
                                            <CapabilityGate
                                              capability="environment_management"
                                              orCapability="environment_owned_management"
                                              fallback={<NotAuthorized />}
                                            >
                                              <AdminPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-1327: an import writes objects of several layers, so any one of
                                    their rights opens the page; applying checks each one's own. */}
                                        <Route
                                          path="/admin/import"
                                          element={
                                            <CapabilityGate
                                              {...IMPORT_SURFACE}
                                              fallback={<NotAuthorized />}
                                            >
                                              <AdminPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-1374, REQ-1944: tags are edited by a table editor or a holder of
                                    sensitive_data, the rights the tag mutations ask. */}
                                        <Route
                                          path="/admin/tags"
                                          element={
                                            <CapabilityGate
                                              capability="table_registration"
                                              orCapability="sensitive_data"
                                              fallback={<NotAuthorized />}
                                            >
                                              <AdminPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-1327: the org's cache settings are org_settings, the
                                    operations on its materialized views table_registration. Each
                                    tab shows only to a holder of its own right. */}
                                        <Route
                                          path="/admin/cache"
                                          element={
                                            <CapabilityGate
                                              capability="org_settings"
                                              orCapability="table_registration"
                                              fallback={<NotAuthorized />}
                                            >
                                              <AdminPage />
                                            </CapabilityGate>
                                          }
                                        />
                                        {/* REQ-1576, REQ-1923: the mail Provisa sends is the platform's
                                    (the deployment check, platform_settings and cross_org); the
                                    mail platforms sources sign in to are the organisation's
                                    (org_settings). Either opens the page; each half shows only to a
                                    holder of its own right. */}
                                        <Route
                                          path="/admin/email"
                                          element={
                                            <CapabilityGate
                                              capability="org_settings"
                                              orAllOf={["platform_settings", "cross_org"]}
                                              fallback={<NotAuthorized />}
                                            >
                                              <AdminPage />
                                            </CapabilityGate>
                                          }
                                        />
                                      </Routes>
                                    </Suspense>
                                  </PageErrorBoundary>
                                  <Suspense fallback={null}>
                                    <DataScienceHost />
                                  </Suspense>
                                </main>
                                {/* REQ-2469: Polly's panel, for who holds the chat right. */}
                                <CapabilityGate capability="chat">
                                  <ChatPanel />
                                </CapabilityGate>
                                {/* REQ-2436: inline Polly, offered to a holder of chat on a configured model. */}
                                <InlinePollyStatus />
                              </div>
                              <TraceDetailsHost />
                              {/* Persistent "Unregistered" indicator, distinct from REQ-1137's post-trial
                    nag: visible from day one whenever unlicensed, never gates anything. A row of
                    the shell below the page, so no page's content can sit under it. */}
                              <LicenseBadge />
                            </TourProvider>
                          </PollyProvider>
                        </RouteDomainFilterProvider>
                      </StorageScopeGate>
                    </RequireAuth>
                  </OnboardGate>
                </IdentityRoutes>
              )}
            </AuthProvider>
          </DemoOpenRoute>
        </ApolloProvider>
      </NamedDemoContext.Provider>
    </BrowserRouter>
  );
}

export default App;
