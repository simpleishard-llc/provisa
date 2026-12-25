// Copyright (c) 2026 Kenneth Stott
// Canary: 0d0f5e22-e54b-4c15-a023-20edbe311131
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Nav structure + entry resolution, split from NavBar.tsx so that component
// file exports only components (react-refresh) — this is the single source the
// nav, the router capability table test, and App's group-entry navigation read.

import {
  Activity,
  BookA,
  BookOpen,
  Braces,
  Building2,
  Cable,
  ChartColumn,
  Code2,
  Combine,
  Container,
  Database,
  DatabaseZap,
  Eye,
  FileBarChart,
  FileInput,
  FileJson,
  Fingerprint,
  FolderTree,
  Gauge,
  GitBranch,
  Globe,
  HeartPulse,
  KeyRound,
  Layers,
  Library,
  Link2,
  ListOrdered,
  Lock,
  Mail,
  MessageCircle,
  Network,
  Notebook,
  Package,
  RefreshCw,
  ScanSearch,
  Search,
  Server,
  Share2,
  Sheet,
  Shield,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Table2,
  Table as TableIcon,
  Tag as TagIcon,
  Terminal,
  Timer,
  Users,
  Waypoints,
  Wrench,
  Zap,
  type LucideIcon,
} from "lucide-react";
import {
  HIDING_RIGHTS,
  IMPORT_RIGHTS,
  meetsRequirement,
  type CapabilityRequirement,
} from "../lib/capabilities";
import { LAST_SUBNAV_KEY } from "../lib/session";
import type { Capability } from "../types/auth";
import { getStoredJson, setStored } from "../lib/browserStorage";

export interface DropdownItem {
  to: string;
  labelKey: string;
  // `null`: the entry asks no right, so every member of the org is shown it (EVERY_MEMBER).
  capability: Capability | null;
  // The page's icon in its section's list: the one its page title or query links draw.
  icon: LucideIcon;
  // Its name under the icon where the list is narrow (REQ-2277), for a name too long to fit there
  // in some language; without one the name itself fits.
  shortLabelKey?: string;
  // i18n key of the cluster the page stands in, beside the pages next to it with the same one.
  cluster?: string;
  // REQ-1559: a divider above the entry in its section's list, which starts a new run of pages there.
  divider?: boolean;
  comingSoon?: boolean;
  // REQ-1412: the surface exists only where the commercial plugin is installed — its router is
  // mounted by that plugin, so an installed Provisa would link to a 404. Resolved from the same
  // `billing` flag /auth/me reports for the billing tab.
  commercial?: boolean;
  // REQ-1512: the inverse of `commercial` — a surface an INSTALLED Provisa has and a hosted one
  // does not. The deployment-wide engine kind is fixed by the cluster the platform runs, so on
  // hosted this entry could only report a setting nobody may change or accept one the next deploy
  // overwrites. Resolved from the same `billing` flag, which is what says a deployment is hosted.
  installedOnly?: boolean;
  // A second right that also opens the entry, for a surface that carries two things gated
  // differently.
  orCapability?: Capability;
  // Further rights, any one of which also opens the entry (CapabilityRequirement.anyOf).
  anyOf?: Capability[];
  // REQ-1327: a right needed besides whichever of the above opened the entry. A platform page asks
  // the deployment check, `platform_settings` and `cross_org`, as its routes on the server do.
  andCapability?: Capability;
  // REQ-1327: rights that, held together, also open the entry (CapabilityRequirement.orAllOf).
  orAllOf?: Capability[];
  // REQ-1922: the surface exists only where the platform declares regions (useRegionChoices).
  regionsOnly?: boolean;
  // REQ-1922: a demo sandbox's visitor may open it to read, though its capability is not theirs.
  sandboxReadable?: boolean;
  // REQ-1327: where the org has regions, the right that opens the entry to read them, a demo
  // sandbox's visitor reading them too (RegionReadableGate).
  regionsCapability?: Capability;
  // The tour's anchor on the entry in the list (data-tour), for a step that points at it.
  tour?: string;
}

/** REQ-1327: the gate of a page every member of the org opens: it asks no right. */
export const EVERY_MEMBER = null;

export interface NavGroup {
  id: string;
  labelKey: string;
  // REQ-2277: how wide the section's list is until a person widens or narrows it.
  list: "full" | "narrow";
  items: DropdownItem[];
}

/** The group a route belongs to — the bar and the section's list both key off this. */
export function activeGroupId(pathname: string): string | null {
  for (const group of NAV_GROUPS) {
    if (
      group.items.some(
        (i) => !i.comingSoon && (pathname === i.to || pathname.startsWith(i.to + "/")),
      )
    ) {
      return group.id;
    }
  }
  return null;
}

/** Explore's pages by what they are for, as its list groups them (REQ-2277). */
const ASK = "navBar.clusterAsk";
const LANGUAGES = "navBar.clusterLanguages";
const APIS = "navBar.clusterApis";
const NOTEBOOKS = "navBar.clusterNotebooks";

export const NAV_GROUPS: NavGroup[] = [
  {
    // REQ-2259 (amended 2026-12-05, FIVE COMPONENTS IN THE TOP BAR): Data is one group like
    // Context, its pages in this order. Derived is no longer a group: its pages are
    // lifted into Data, so no page sits two levels deep. Page addresses do not change.
    id: "data",
    labelKey: "navBar.groupData",
    list: "full",
    items: [
      {
        to: "/sources",
        labelKey: "navBar.sources",
        icon: Database,
        tour: "nav-sources",
        capability: "source_registration",
      },
      {
        to: "/tables",
        labelKey: "navBar.tables",
        icon: Table2,
        tour: "nav-tables",
        capability: "table_registration",
        anyOf: HIDING_RIGHTS,
      },
      // Same capability the /relationships route gates on -- an ungated entry led an analyst
      // straight to "You do not have permission to view this page."
      {
        to: "/relationships",
        labelKey: "navBar.relationships",
        shortLabelKey: "navBar.shortRelationships",
        icon: Link2,
        tour: "nav-relationships",
        capability: "create_relationship",
      },
      {
        to: "/views",
        divider: true, // REQ-1559: Sources, Tables and Relations above; Views, Metrics and Commands
        labelKey: "navBar.itemViews",
        shortLabelKey: "navBar.shortViews",
        icon: Layers,
        capability: "create_view",
      },
      { to: "/metrics", labelKey: "navBar.itemMetrics", icon: Gauge, capability: "create_view" }, // REQ-1317
      // Gated with the rest of the derived pages: the endpoints behind Commands require no capability
      // of their own, and `admin` is the platform wildcard, so naming it here hid the entry from
      // every org role.
      {
        to: "/commands",
        labelKey: "navBar.itemCommands",
        icon: Terminal,
        capability: "table_registration",
        orCapability: "command_execution",
        anyOf: ["agent_rw"], // REQ-2478: an agent is defined there.
      },
      // REQ-1160/1161: gated with the rest of the derived pages. `admin` is the platform wildcard, so
      // naming it here hid Lineage from every org role while the endpoint required nothing.
      {
        to: "/lineage",
        divider: true, // REQ-1559: Lineage stands on its own below Commands.
        labelKey: "navBar.itemLineage",
        shortLabelKey: "navBar.shortLineage",
        icon: GitBranch,
        capability: "view_governance",
      },
    ],
  },
  {
    id: "security",
    labelKey: "navBar.groupSecurity",
    list: "full",
    items: [
      {
        to: "/security/roles",
        labelKey: "navBar.itemRoles",
        icon: Shield,
        capability: "access_config",
        orCapability: "user_management",
      },
      {
        to: "/security/rls",
        labelKey: "navBar.itemRlsRules",
        icon: ShieldCheck,
        capability: "access_config",
      },
    ],
  },
  {
    id: "explore",
    labelKey: "navBar.groupExplore",
    list: "narrow",
    items: [
      {
        to: "/schema",
        labelKey: "navBar.itemSchema",
        icon: Network,
        capability: "query_development",
      },
      {
        to: "/nl",
        labelKey: "navBar.itemNl",
        shortLabelKey: "navBar.shortNl",
        icon: MessageCircle,
        cluster: ASK,
        capability: "query_development",
      },
      {
        to: "/query",
        labelKey: "navBar.itemGraphql",
        icon: Braces,
        cluster: LANGUAGES,
        capability: "query_development",
      },
      {
        to: "/graph",
        labelKey: "navBar.itemCypher",
        icon: Share2,
        cluster: LANGUAGES,
        capability: "query_development",
      },
      {
        to: "/sparql",
        labelKey: "navBar.itemSparql",
        icon: Waypoints,
        cluster: LANGUAGES,
        capability: "query_development",
      },
      {
        to: "/sql",
        labelKey: "navBar.itemSql",
        icon: TableIcon,
        cluster: LANGUAGES,
        capability: "query_development",
      },
      {
        to: "/grpc",
        labelKey: "navBar.itemGrpc",
        icon: Cable,
        cluster: APIS,
        capability: "query_development",
      },
      {
        to: "/jsonapi",
        labelKey: "navBar.itemJsonApi",
        icon: FileJson,
        cluster: APIS,
        capability: "query_development",
      },
      {
        to: "/odata",
        labelKey: "navBar.itemOData",
        icon: Sheet,
        cluster: APIS,
        capability: "query_development",
      }, // REQ-2193
      {
        to: "/openapi",
        labelKey: "navBar.itemOpenApi",
        icon: Globe,
        cluster: APIS,
        capability: "query_development",
      },
      // REQ-2071: Python over the role's governed data, as a script and as a Jupyter notebook.
      {
        to: "/python",
        labelKey: "navBar.itemPython",
        icon: Code2,
        cluster: NOTEBOOKS,
        capability: "query_development",
      },
      {
        to: "/notebook",
        labelKey: "navBar.itemNotebook",
        icon: Notebook,
        cluster: NOTEBOOKS,
        capability: "query_development",
      },
    ],
  },
  {
    // REQ-2259: the context layer in one group. REQ-1559 (amended 2026-12-19, CONTEXT RAIL GROUPS):
    // four runs -- Context Health; Glossary, Ontology, Metrics, Entities; Tags, Classification;
    // Documents, Search, Context Sync. Context Health holds the steward summary and the health
    // cards. Metrics, Tags and Classification are read-only views; editing stays in Data and
    // Admin.
    id: "context",
    labelKey: "navBar.groupContext",
    list: "full",
    items: [
      {
        to: "/context/health",
        labelKey: "navBar.itemContextHealth",
        shortLabelKey: "navBar.shortContextHealth",
        icon: HeartPulse,
        capability: "glossary_read",
      },
      {
        to: "/context/glossary",
        divider: true, // REQ-1559: Glossary, Ontology, Metrics and Entities below Context Health.
        labelKey: "navBar.itemGlossary",
        shortLabelKey: "navBar.shortGlossary",
        icon: BookA,
        capability: "glossary_read",
      },
      // REQ-1590: gated on the glossary's own read right, not org_settings -- every seeded role
      // reads the vocabulary the model is described in.
      {
        to: "/context/ontology",
        labelKey: "navBar.itemOntology",
        icon: BookOpen,
        capability: "glossary_read",
      },
      {
        to: "/context/metrics",
        labelKey: "navBar.itemMetrics",
        icon: Gauge,
        capability: "glossary_read",
      },
      // REQ-2281: the entities built from tags, a shared map of which records are the same thing.
      {
        to: "/context/entities",
        labelKey: "navBar.itemEntities",
        icon: Fingerprint,
        capability: "glossary_read",
      },
      {
        to: "/context/tags",
        divider: true, // REQ-1559: Tags and Classification.
        labelKey: "navBar.itemTags",
        icon: TagIcon,
        capability: "glossary_read",
      },
      {
        to: "/context/classification",
        labelKey: "navBar.itemClassificationKinds",
        shortLabelKey: "navBar.shortClassificationKinds",
        icon: ScanSearch,
        capability: "glossary_read",
      },
      // REQ-2185: the reference library; everyone browses what they may read.
      {
        to: "/context/documents",
        divider: true, // REQ-1559: Documents, Search and Context Sync.
        labelKey: "navBar.itemDocuments",
        icon: Library,
        capability: "glossary_read",
      },
      // REQ-2282: one question of every text the reader may read, for whoever may call
      // provisa.search_text: a command of the meta domain, which catalog_read reaches.
      {
        to: "/context/search",
        labelKey: "navBar.itemSearch",
        icon: Search,
        capability: "catalog_read",
      },
      // REQ-2247: every outside system kept in step with Provisa, moved out of Admin with its
      // rights unchanged.
      {
        to: "/context/sync",
        labelKey: "navBar.itemContextSync",
        shortLabelKey: "navBar.shortContextSync",
        icon: RefreshCw,
        capability: "org_settings",
      },
    ],
  },
  {
    id: "admin",
    labelKey: "navBar.groupAdmin",
    list: "full",
    items: [
      // REQ-1337: administering orgs other than the one being acted in is `cross_org`.
      {
        to: "/admin/orgs",
        labelKey: "navBar.itemOrgs",
        shortLabelKey: "navBar.shortOrgs",
        icon: Building2,
        capability: "cross_org",
      },
      // Team management is org administration, so it lives in this group; its route stays /team.
      { to: "/team", labelKey: "navBar.team", icon: Users, capability: "user_management" },
      // REQ-1349: the org-scoped rights. `observability` is read-only performance and health;
      // `org_settings` covers the surfaces whose subject is the acting org itself. org_admin holds
      // both in either tenancy mode, so an org administrator gets a useful Admin tab without any
      // reach into deployment-wide settings or into another org.
      // The dashboard: the catalog counts and the component health table, which were two nav
      // entries showing one page's worth of read-only status between them.
      {
        to: "/admin/overview",
        labelKey: "navBar.itemDashboard",
        icon: ChartColumn,
        capability: "observability",
      },
      {
        to: "/admin/domains",
        labelKey: "navBar.itemDomains",
        icon: FolderTree,
        capability: "org_settings",
      },
      {
        // REQ-1573: environments have their own right rather than riding on org_settings. REQ-2155:
        // org_admin manages any; a developer manages the ones it owns; an analyst neither.
        to: "/admin/environments",
        labelKey: "navBar.itemEnvironments",
        icon: GitBranch,
        capability: "environment_management",
        orCapability: "environment_owned_management",
      },
      // REQ-1337, REQ-1327: the federation engine and the encryption/auth providers are
      // DEPLOYMENT-WIDE settings, so each asks the deployment check, `platform_settings` and
      // `cross_org`: a single-tenant org_admin holds the first (apply_tenancy_role_grants) and never
      // the second, so it is not shown a page whose every call it would be refused.
      {
        // REQ-1327: the org's cache settings and the operations on its materialized views, each
        // tab to the right that holds it. The deployment's stores are on the Platform page.
        to: "/admin/cache",
        divider: true, // REQ-1559: engines and runtime, below the organization.
        labelKey: "navBar.itemCache",
        icon: DatabaseZap,
        capability: "org_settings",
        orCapability: "table_registration",
      },
      {
        to: "/admin/scheduled-tasks",
        labelKey: "navBar.itemScheduler",
        shortLabelKey: "navBar.shortScheduler",
        icon: Timer,
        capability: "query_development", // REQ-1327: a trigger runs a statement
      },
      {
        to: "/admin/federation-engine",
        labelKey: "navBar.itemFederation",
        icon: Combine,
        capability: "platform_settings",
        andCapability: "cross_org",
        installedOnly: true, // REQ-1512
        // REQ-1922, REQ-1327: where the org has regions the page is the engine the platform assigned
        // it in each, which the org reads.
        regionsCapability: "org_settings",
        sandboxReadable: true,
      },
      // REQ-1412: which engine lane THIS org runs on (shared / isolated / external) is the org's
      // own setting, not the deployment's — org_settings, so a multitenant org_admin has it. Hosted
      // deployments only: choosing among coordinators the PLATFORM offers is not a question an
      // installed Provisa has, and its router ships in the commercial plugin.
      {
        to: "/admin/org-engine",
        // Labelled "Federation" like the deployment-wide tab: on a hosted deployment, the only
        // place this one shows, that one is not offered, and to a tenant administrator the lane
        // their queries run on IS the federation setting they have.
        labelKey: "navBar.itemFederation",
        icon: Combine,
        capability: "org_settings",
        commercial: true,
      },
      // REQ-1559 (ADMIN RAIL GROUPS): with the engines and runtime. REQ-2225: the cluster a Spark source connects to when it names no cluster.
      {
        to: "/admin/spark-cluster",
        labelKey: "navBar.itemSparkCluster",
        icon: Zap,
        capability: "org_settings",
      },
      {
        to: "/admin/security",
        divider: true, // REQ-1559: security.
        labelKey: "navBar.itemSecurity",
        shortLabelKey: "navBar.shortSecurity",
        icon: Shield,
        capability: "platform_settings",
        andCapability: "cross_org",
      },
      // REQ-1560: two surfaces, named for whose they are. They are separate entries rather than one
      // Secrets page with a filter because the question "may I see this" is answered differently for
      // each: the org vault is an administrator's list of what the org connects to (org_settings),
      // and a person's own vault is nobody's to grant -- every member has one, and the server's
      // personal vault consults no capability (secrets_router._personal_owner), so the entry asks
      // none (REQ-1327). This supersedes REQ-1558's single sub-tab under Security.
      // REQ-1361, REQ-1327: an org's secrets answer to the administrator of that org and to nobody
      // above it. The deployment's choice of secrets SERVICE is a platform setting, under Security.
      {
        to: "/admin/secrets",
        labelKey: "navBar.itemOrgSecrets",
        shortLabelKey: "navBar.shortOrgSecrets",
        icon: KeyRound,
        capability: "org_settings",
      },
      {
        to: "/admin/my-secrets",
        labelKey: "navBar.itemMySecrets",
        icon: Lock,
        capability: EVERY_MEMBER,
      },
      // REQ-1576: the mail transport platform communications go out through. Deployment-wide, and
      // an invitation is the platform's message rather than any org's, so the deployment check.
      // REQ-1923: the page also holds the organisation's mail platforms (the client its sources
      // sign in to Google or Microsoft with), which are the organisation's: org_settings opens it
      // too, and each half of the page shows only to a holder of its own right.
      {
        to: "/admin/email",
        divider: true, // REQ-1559: platform and deployment.
        labelKey: "navBar.itemEmail",
        icon: Mail,
        capability: "org_settings",
        orAllOf: ["platform_settings", "cross_org"],
      },
      // REQ-1466: the scheduled-downtime banner is turned on and off for the whole deployment, so
      // the deployment check — the same one that gates the engine topology switch it announces.
      {
        to: "/admin/maintenance",
        labelKey: "navBar.itemMaintenance",
        shortLabelKey: "navBar.shortMaintenance",
        icon: Wrench,
        capability: "platform_settings",
        andCapability: "cross_org",
      },
      // REQ-1913: every operator setting, editable, on the deployment check its routes ask.
      {
        to: "/admin/deployment-settings",
        labelKey: "navBar.itemDeploymentSettings",
        shortLabelKey: "navBar.shortDeploymentSettings",
        icon: SlidersHorizontal,
        capability: "platform_settings",
        andCapability: "cross_org",
      },
      // REQ-1922: the platform's regions, the default grant and each org's grant. A node reads them
      // before it opens any store, so they are the platform administrator's, applied on restart. A
      // demo sandbox shows the regions read-only, to explain them.
      {
        to: "/admin/platform",
        labelKey: "navBar.itemPlatform",
        icon: Server,
        capability: "platform_settings",
        andCapability: "cross_org",
        sandboxReadable: true,
      },
      // REQ-1922: the regions the platform granted the org and their stores, read-only. Shown only
      // where the platform declares regions: with none, region is not a concept anywhere a user sees.
      {
        to: "/admin/regions",
        labelKey: "navBar.itemRegions",
        icon: Globe,
        capability: "org_settings",
        regionsOnly: true,
      },
      {
        to: "/admin/ai-models",
        labelKey: "navBar.itemAiModels",
        icon: Sparkles,
        capability: "org_settings",
      },
      // REQ-1984: the registries every Node install of the organisation goes through.
      {
        to: "/admin/package-registries",
        labelKey: "navBar.itemPackageRegistries",
        shortLabelKey: "navBar.shortPackageRegistries",
        icon: Package,
        capability: "org_settings",
      },
      // REQ-2098: the registries a code source's built image is pushed to.
      {
        to: "/admin/container-registries",
        labelKey: "navBar.itemContainerRegistries",
        shortLabelKey: "navBar.shortContainerRegistries",
        icon: Container,
        capability: "org_settings",
      },
      // REQ-1483, REQ-1327: an import writes objects of several layers; any one of their rights
      // opens the page, and applying checks each declared object's own right.
      {
        to: "/admin/import",
        divider: true, // REQ-1559: model setup.
        labelKey: "navBar.itemImport",
        icon: FileInput,
        capability: "table_registration",
        anyOf: IMPORT_RIGHTS,
      },
      // REQ-1374, REQ-1944: tags are edited by a table editor or a holder of sensitive_data, the
      // rights the tag mutations ask.
      {
        to: "/admin/tags",
        labelKey: "navBar.itemTags",
        icon: TagIcon,
        capability: "table_registration",
        orCapability: "sensitive_data",
      },
      // REQ-2147, REQ-1327: classification is the steward's; the kinds are switched by the right
      // a classification decision asks.
      {
        to: "/admin/classification-kinds",
        labelKey: "navBar.itemClassificationKinds",
        shortLabelKey: "navBar.shortClassificationKinds",
        icon: ScanSearch,
        capability: "sensitive_data",
      },
      {
        to: "/admin/reports",
        divider: true, // REQ-1559: monitoring.
        labelKey: "navBar.itemReports",
        icon: FileBarChart,
        capability: "observability",
      }, // REQ-1386
      {
        to: "/admin/observability",
        labelKey: "navBar.itemObservability",
        shortLabelKey: "navBar.shortObservability",
        icon: Eye,
        capability: "observability",
      },
      // REQ-1327: the exporter, the query engine's lifecycle and org-wide debug tracing act on the
      // deployment; the page above is the org's own traces and tracing.
      {
        to: "/admin/platform-observability",
        labelKey: "navBar.itemPlatformObservability",
        shortLabelKey: "navBar.shortPlatformObservability",
        icon: Activity,
        capability: "platform_settings",
        andCapability: "cross_org",
      },
      // REQ-1327: every member sees the requests it made and decides those whose own right it
      // holds; the server's list asks no capability (creation_requests_router.list_requests), so
      // neither does the entry.
      {
        to: "/admin/requests",
        labelKey: "navBar.itemRequests",
        shortLabelKey: "navBar.shortRequests",
        icon: ListOrdered,
        capability: EVERY_MEMBER,
      },
    ],
  },
];

// Remembers the last submenu item visited within each group so returning to a
// group restores that item instead of always landing on the first one.
// The key itself lives in lib/session so clearSessionState drops it at sign-in.
function readLastSubnav(): Record<string, string> {
  const parsed = getStoredJson<unknown>(LAST_SUBNAV_KEY);
  return parsed && typeof parsed === "object" ? (parsed as Record<string, string>) : {};
}

export function writeLastSubnav(groupId: string, to: string) {
  setStored(LAST_SUBNAV_KEY, JSON.stringify({ ...readLastSubnav(), [groupId]: to }));
}

/** REQ-1922: whether a demo sandbox's visitor may open the page at ``path`` (its query string
 * aside) to read, though its capability is not theirs: an entry marked `sandboxReadable`. */
export function sandboxReadable(path: string): boolean {
  const page = path.split("?")[0];
  return NAV_GROUPS.some((g) => g.items.some((i) => i.to === page && i.sandboxReadable === true));
}

// The submenu item within a group to navigate to on entry: the remembered one (if still valid,
// available AND permitted) or the first non-comingSoon item the caller's rights admit.
//
// REQ-1349: the remembered item is a browser preference, not an entitlement. Rights change under
// it — a deployment flips to multitenant and org_admin loses `platform_settings`, an org grant is
// withdrawn — and the item it names then leaves the list while the entry navigation still aimed
// at it. Entering the group landed on the denied route, whose NotAuthorized fallback replaces the
// whole page, so there was nothing left to click to reach a permitted tab.
// A preference that no longer resolves is dropped in favour of the first tab that does.
export function entryItem(
  group: NavGroup,
  capabilities: string[],
  commercial = true,
): DropdownItem | undefined {
  const reachable = reachableItems(group, capabilities, commercial);
  const remembered = readLastSubnav()[group.id];
  return reachable.find((i) => i.to === remembered) ?? reachable[0];
}

/** The group's items the caller's rights and the deployment open, in the group's order. */
function reachableItems(
  group: NavGroup,
  capabilities: string[],
  commercial: boolean,
): DropdownItem[] {
  return group.items.filter(
    (i) =>
      !i.comingSoon &&
      meetsRequirement(capabilities, i) &&
      !(i.commercial && !commercial) &&
      !(i.installedOnly && commercial),
  );
}

/** A top-level link of the navigation bar, gated as its route is. */
export interface NavBarLink extends CapabilityRequirement {
  kind: "link";
  to: string;
  labelKey: string;
  tour: string;
  // REQ-2259 (amended 2026-12-19): drawn after a vertical divider, shown and hidden with the link.
  apart?: boolean;
  /** Pages the link's page opens, each at its own address and gated as its route is. */
  pages?: readonly NavBarPage[];
  /** The right with which the app may open on this page, where the page itself asks for less. */
  landing?: CapabilityRequirement;
}

/** A page opened from a link's own page. */
export interface NavBarPage extends CapabilityRequirement {
  to: string;
  labelKey: string;
}

/** A group of the navigation bar. `apart`: drawn set apart at the bar's far right, after a
 * divider (REQ-2259: Security). */
export interface NavBarGroup {
  kind: "group";
  group: NavGroup;
  apart?: boolean;
}

export type NavBarEntry = NavBarLink | NavBarGroup;

function group(id: string): NavGroup {
  const found = NAV_GROUPS.find((g) => g.id === id);
  if (found === undefined) throw new Error(`no nav group ${id}`);
  return found;
}

/**
 * The navigation bar's entries in the order it draws them. The bar renders this list and the
 * landing page (`landingPath`) walks it, so the page the app opens on is always the first entry
 * the bar shows.
 */
export const NAV_BAR: NavBarEntry[] = [
  // REQ-2259 (amended 2026-12-05, TOP BAR ORDER): Data and Context are the providers' workbenches,
  // Explore is the consumers', and Products sits between them because a product has both sides.
  // Security is set apart at the far right. (Amended 2026-12-19) A divider also stands between
  // Context and Products.
  { kind: "group", group: group("data") },
  { kind: "group", group: group("context") },
  // REQ-1634: Data Products is a top-level list/detail page. It is its own entry, gated on the data
  // product read right every standard role but platform_admin holds.
  // REQ-2259 (amended 2026-12-19): a divider before it parts the producers' Data and Context from
  // Products and Explore.
  {
    kind: "link",
    to: "/data-products",
    labelKey: "navBar.itemDataProducts",
    tour: "nav-data-products",
    capability: "data_product_read",
    apart: true,
  },
  { kind: "group", group: group("explore") },
  // REQ-2465: Agents, a peer of Products and Explore. The page asks no right: an agent is reached at
  // its MCP address by whoever may use it, chat or not. Without the chat right it may hold nothing,
  // so the app opens on it only with it. The general chat is its first entry.
  {
    kind: "link",
    to: "/agents",
    labelKey: "navBar.itemAgents",
    tour: "nav-agents",
    capability: EVERY_MEMBER,
    landing: { capability: "chat" },
    pages: [{ to: "/explore", labelKey: "agents.generalTitle", capability: "chat" }], // REQ-2469
  },
  { kind: "group", group: group("security"), apart: true },
];

/** The bar's link to the page at `path`, or the page it opens there. */
export function barPage(path: string): NavBarLink | NavBarPage | undefined {
  return NAV_BAR.flatMap((e) => (e.kind === "link" ? [e, ...(e.pages ?? [])] : [])).find(
    (e) => e.to === path,
  );
}

/** REQ-2469: the right the page at ``path`` (its query string aside) asks, as the navigation's
 * entry for it states; `undefined` for a page no entry names. */
export function pageRequirement(path: string): CapabilityRequirement | undefined {
  const trimmed = `/${path.split(/[?#]/)[0].replace(/^\/+|\/+$/g, "")}`;
  const page = trimmed === "/science" ? "/python" : trimmed; // its old address, redirected (App.tsx)
  const link = barPage(page);
  if (link !== undefined) return link;
  return NAV_GROUPS.flatMap((g) => g.items).find((i) => i.to === page);
}

/** Where a bar entry goes for this caller, or `undefined` when the bar does not show it. */
export function barEntryTarget(
  entry: NavBarEntry,
  capabilities: string[],
  commercial = true,
): string | undefined {
  if (entry.kind === "link") return meetsRequirement(capabilities, entry) ? entry.to : undefined;
  return entryItem(entry.group, capabilities, commercial)?.to;
}

/**
 * REQ-1327: the page the app opens on — Sources for a role the bar shows it to, else the
 * first navigation page, in the order the bar and then
 * the user menu draw them, the caller holds the right for, chosen as the Admin entry is
 * (`entryItem`). The user menu's entries follow the bar: Billing where the deployment bills, then
 * Admin, then Docs, which every member opens. No caller lands on a refusal.
 */
export function landingPath(capabilities: string[], commercial = true): string {
  // REQ-1327 (amended 2026-11-29): Sources is the bar's first page, so every role the bar shows
  // Sources to opens on it; any other role opens on its first page in bar order. The first page
  // the rights open, never a remembered page, so Sources is always the page opened on.
  for (const entry of NAV_BAR) {
    if (entry.kind === "link" && entry.landing && !meetsRequirement(capabilities, entry.landing))
      continue;
    const target =
      entry.kind === "link"
        ? barEntryTarget(entry, capabilities, commercial)
        : reachableItems(entry.group, capabilities, commercial)[0]?.to;
    if (target !== undefined) return target;
  }
  // REQ-1469: Billing, shown only where the deployment mounts it, on the org right that owns it.
  if (commercial && meetsRequirement(capabilities, { capability: "org_settings" })) {
    return "/admin/billing";
  }
  const admin = entryItem(group("admin"), capabilities, commercial);
  if (admin !== undefined) return admin.to;
  return "/docs";
}
