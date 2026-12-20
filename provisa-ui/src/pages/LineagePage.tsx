// Copyright (c) 2026 Kenneth Stott
// Canary: 8f1c0a37-4b62-4d09-9e18-2a6d7f3c5b04
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1160/REQ-1161: data lineage explorer (column-level under the hood). Enter a SQL statement to see its full DAG
// (command boundaries spliced continuous to source columns, transforms named), or load the
// federation-wide provenance graph over every view/MV with cycles characterized.

import { WorkSurfaceHeader, type WorkSurfaceStatus } from "../components/WorkSurfaceHeader";
import {
  LINEAGE_EDITOR_PANEL_STYLE,
  LINEAGE_CONTROLS_PANEL_STYLE,
  LINEAGE_ROLE_PILLS_MAX_HEIGHT,
} from "./lineageLayout";
import { Trans, useTranslation } from "react-i18next";
import { useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Group,
  Input,
  Paper,
  Stack,
  Text,
  useMantineColorScheme,
} from "@mantine/core";
import { DataMultiSelect as MultiSelect } from "../components/Select";
import { ModalLayout } from "../components/modal/ModalLayout";
import { CollapsibleItem, Collapsibles } from "../components/collapsible/Collapsible";
import { Copy, Check, GitBranch } from "lucide-react";
import CodeMirror from "@uiw/react-codemirror";
import { oneDark } from "@codemirror/theme-one-dark";
import { sql as sqlLang, PostgreSQL } from "@codemirror/lang-sql";
import { EditorView } from "@codemirror/view";
import { LineageDag } from "../components/lineage/LineageDag";
import { filterLineage } from "../components/lineage/lineage-filter";
import { useUrlFilter } from "../components/list/useUrlFilter";
import { columnDescriber } from "../components/lineage/column-descriptions";
import { lineageLinks } from "../components/lineage/lineage-links";
import { meetsRequirement } from "../lib/capabilities";
import { useTables } from "../hooks/useAdminQueries";
import { fetchLineageGraph, fetchFederationGraph } from "../api/lineage";
import type { LineageGraphData } from "../api/lineage";
import { useDomainFilter } from "../context/DomainFilterContext";
import { useAuth } from "../context/AuthContext";
import { CapabilityGate } from "../components/CapabilityGate";
import { fetchOrgRoles } from "../api/admin";
import { Tip } from "../components/Tip";
import { LINEAGE_DEMO_SQL } from "../tour/tourSteps";
import { getStored, getStoredJson, removeStored, setStored } from "../lib/browserStorage";

// REQ-1161 (amended 2026-12-20): the page opens with a statement that traces in the default demo --
// the product tour's own, over the demo's pet-store tables -- never one Statement Lineage refuses.
// tests/unit/test_lineage_demo_queries.py runs it through Statement Lineage over that demo.
const DEFAULT_SQL = LINEAGE_DEMO_SQL;
// Persist the last query + rendered graph so leaving and returning to the page restores the view.
const SQL_KEY = "provisa.lineage.sql";
const GRAPH_KEY = "provisa.lineage.graph";
// Collapse state is part of what the reader was looking at, so it is restored with the graph —
// otherwise a return to the page re-explodes a federation they had narrowed down.
const COLLAPSED_KEY = "provisa.lineage.collapsed";

function loadStoredGraph(): LineageGraphData | null {
  return getStoredJson<LineageGraphData>(GRAPH_KEY, { session: true });
}

function loadStoredCollapsed(): Set<string> {
  return new Set(getStoredJson<string[]>(COLLAPSED_KEY, { session: true }) ?? []);
}

export function LineagePage(): React.ReactElement {
  const { t } = useTranslation();
  const [params] = useSearchParams();
  const [sql, setSql] = useState(
    params.get("sql") || getStored(SQL_KEY, { session: true }) || DEFAULT_SQL,
  );
  // Restore the previously rendered graph unless a deep-link is driving a fresh build.
  const [graph, setGraph] = useState<LineageGraphData | null>(() =>
    params.get("sql") || params.get("focus") ? null : loadStoredGraph(),
  );
  const [error, setError] = useState<string | null>(null);
  // A deep-link starts fetching on mount, so the page is already loading at first paint —
  // initializing here rather than setting it inside the mount effect keeps that first render truthful.
  const [loading, setLoading] = useState(() => Boolean(params.get("sql") || params.get("focus")));
  const [sqlHovered, setSqlHovered] = useState(false);
  const [sqlCopied, setSqlCopied] = useState(false);
  const { checkedDomains } = useDomainFilter();
  // REQ-1625/REQ-1628: Complete Lineage is read from a role's vantage point, and the role is picked
  // HERE rather than taken from the NavBar. The NavBar picker chooses which of the user's own roles
  // they act as; this one chooses whose lineage is being analysed, and a governance analyst must be
  // able to name ANY role in the org — including ones they do not hold — to see what that role's data
  // is derived from. The right to do that is view_governance, the same right the visible_to columns
  // carry, enforced on the endpoint and gated here so the control is absent without it.
  const { selectedRoles, activeOrgId, capabilities } = useAuth();
  const navigate = useNavigate();
  const [orgRoles, setOrgRoles] = useState<string[]>([]);
  // The user's current roles are the natural opening perspective; empty means "every role".
  const [lineageRoles, setLineageRoles] = useState<string[]>(() => selectedRoles.map((r) => r.id));
  // REQ-1627: which relations are drawn as a single node. Complete Lineage arrives collapsed — a
  // federation is unreadable column-by-column — and statement lineage arrives expanded, being small.
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => loadStoredCollapsed());
  const [modalOpen, setModalOpen] = useState(false);
  // Which variant the graph came from. Complete Lineage is a role's whole visible surface, so every
  // column it lists is in use and is drawn; statement lineage draws what the statement touches.
  const [complete, setComplete] = useState(false);

  const relationsOf = (g: LineageGraphData): string[] => [
    ...new Set(g.nodes.map((n) => n.relation).filter((r): r is string => !!r)),
  ];
  const toggleRelation = (relation: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (!next.delete(relation)) next.add(relation);
      return next;
    });

  useEffect(() => {
    if (!activeOrgId) return;
    let cancelled = false;
    void (async () => {
      const rows = await fetchOrgRoles(activeOrgId);
      if (!cancelled) setOrgRoles(rows.map((r) => r.id));
    })();
    return () => {
      cancelled = true;
    };
  }, [activeOrgId]);

  // Persist query + graph on every change so a later remount restores exactly what was here.
  useEffect(() => {
    setStored(SQL_KEY, sql, { session: true });
  }, [sql]);
  useEffect(() => {
    if (graph) setStored(GRAPH_KEY, JSON.stringify(graph), { session: true });
    else removeStored(GRAPH_KEY, { session: true });
  }, [graph]);
  useEffect(() => {
    setStored(COLLAPSED_KEY, JSON.stringify([...collapsed]), { session: true });
  }, [collapsed]);

  const run = async (fn: () => Promise<LineageGraphData>, collapseAll = false) => {
    setLoading(true);
    setError(null);
    try {
      const built = await fn();
      setCollapsed(collapseAll ? new Set(relationsOf(built)) : new Set());
      setComplete(collapseAll);
      setGraph(built);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setGraph(null);
    } finally {
      setLoading(false);
    }
  };

  // Deep-link: /lineage?sql=... auto-builds the statement graph; ?focus=<node> loads the federation
  // graph scoped to that relation/column (the "show lineage" entry point from other pages).
  useEffect(() => {
    const focus = params.get("focus");
    const sqlParam = params.get("sql");
    if (!focus && !sqlParam) return;
    let cancelled = false;
    // Every setState here lands after the await, so mounting does not immediately re-render.
    void (async () => {
      try {
        const built = focus
          ? await fetchFederationGraph({ focus })
          : await fetchLineageGraph(sqlParam as string);
        if (!cancelled) {
          setComplete(!!focus);
          setGraph(built);
        }
      } catch (e) {
        if (cancelled) return;
        setError(e instanceof Error ? e.message : String(e));
        setGraph(null);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- deep-link params are read once, at mount
  }, []);

  // REQ-2368: the lineage filter, in the URL as a list page's is; it narrows what is drawn.
  const [lineageFilter, setLineageFilter] = useUrlFilter("lineageFilter");
  const filtered = useMemo(
    () => (graph ? filterLineage(graph, lineageFilter) : null),
    [graph, lineageFilter],
  );
  const cycles = graph?.cycles ?? [];
  const { colorScheme } = useMantineColorScheme();
  // Registered column descriptions, shown at the cursor over a field.
  const { tables: registeredTables } = useTables();
  const describeColumn = useMemo(() => columnDescriber(registeredTables), [registeredTables]);
  // REQ-2116: each element opens where it is defined, as far as the user's rights reach.
  const links = useMemo(
    () =>
      graph
        ? lineageLinks(graph, registeredTables, (req) => meetsRequirement(capabilities, req))
        : undefined,
    [graph, registeredTables, capabilities],
  );

  const sqlExtensions = useMemo(
    () => [sqlLang({ dialect: PostgreSQL }), EditorView.lineWrapping],
    [],
  );

  // What the surface shows now: nothing yet, a trace under way, a failure, or which lineage.
  const status: WorkSurfaceStatus = loading
    ? { label: t("lineagePage.statusTracing"), color: "blue" }
    : error
      ? { label: t("lineagePage.error"), color: "red" }
      : graph
        ? { label: t(complete ? "lineagePage.complete" : "lineagePage.statement"), color: "green" }
        : { label: t("lineagePage.statusNone"), color: "gray" };

  return (
    // The graph panel grows to the bottom of the page rather than ending at a fixed height, so the
    // canvas is as tall as the window allows and the DAG is not read through a letterbox. Its
    // padding is the page gutter every page has, so its head stands where theirs do.
    <Stack gap="md" style={{ flex: 1, minHeight: 0, padding: "var(--page-gutter)" }}>
      {/* REQ-2277 rule 15: the work surface's one header, its primary action the statement trace. */}
      <WorkSurfaceHeader
        icon={GitBranch}
        title={t("lineagePage.title")}
        status={status}
        action={
          <>
            {/* REQ-2277 (maintainer 2026-12-20): Complete Lineage is a page action, beside the
                statement trace, read through the roles picked below. */}
            <CapabilityGate capability="view_governance">
              <Button
                variant="light"
                onClick={() =>
                  run(
                    () =>
                      fetchFederationGraph({
                        domains: Array.from(checkedDomains),
                        roles: lineageRoles,
                      }),
                    true,
                  )
                }
                loading={loading}
                data-testid="lineage-federation"
              >
                {t("lineagePage.complete")}
              </Button>
            </CapabilityGate>
            <Button
              onClick={() => run(() => fetchLineageGraph(sql))}
              loading={loading}
              data-testid="lineage-build"
            >
              {t("lineagePage.statement")}
            </Button>
          </>
        }
      />
      {/* REQ-2277 (maintainer 2026-12-20): the intro folds away, closed until this viewer opens it. */}
      <Collapsibles id="lineage.intro" testId="lineage-intro">
        <CollapsibleItem
          value="intro"
          title={t("lineagePage.introTitle")}
          defaultOpen={false}
          controlTestId="lineage-intro-toggle"
        >
          <Text c="dimmed" size="sm">
            <Trans i18nKey="lineagePage.intro" components={{ b: <b /> }} />
          </Text>
        </CollapsibleItem>
      </Collapsibles>
      {/* The editor stretches to the height of the control column beside it, so the two read as
          one row whatever the query's length. */}
      <Group align="stretch" wrap="wrap">
        <Input.Wrapper
          label={
            <Group gap={4} component="span">
              {t("lineagePage.queryLabel")}
              <Tip text={t("lineagePage.queryHelp")}>
                <Text
                  span
                  size="xs"
                  c="dimmed"
                  style={{ cursor: "help" }}
                  data-testid="lineage-sql-help"
                >
                  ⓘ
                </Text>
              </Tip>
            </Group>
          }
          data-testid="lineage-editor-panel"
          style={LINEAGE_EDITOR_PANEL_STYLE}
        >
          <div
            data-testid="lineage-sql"
            style={{
              position: "relative",
              flex: 1,
              minWidth: 0,
              overflow: "hidden",
              display: "flex",
              flexDirection: "column",
              border: "1px solid var(--mantine-color-default-border)",
              borderRadius: 4,
              marginTop: 4,
            }}
            onMouseEnter={() => setSqlHovered(true)}
            onMouseLeave={() => setSqlHovered(false)}
          >
            <CodeMirror
              value={sql}
              onChange={setSql}
              extensions={sqlExtensions}
              // Same scheme-aware pairing as GrpcCodeView/SqlEditorPanel: CodeMirror's built-in
              // theme is light, so without this the panel stays white on the dark app chrome.
              // The toggle only ever writes "light"/"dark" (theme/ColorSchemeToggle.tsx:27), so
              // there is no "auto" case to resolve here.
              theme={colorScheme === "light" ? undefined : oneDark}
              height="100%"
              minHeight="72px"
              basicSetup={{ lineNumbers: true, highlightActiveLine: true, foldGutter: false }}
              style={{ fontSize: "0.85rem", flex: 1 }}
            />
            <Tip text={sqlCopied ? t("lineagePage.copied") : t("lineagePage.copy")}>
              <ActionIcon
                variant="subtle"
                size="sm"
                aria-label={t("lineagePage.copy")}
                data-testid="lineage-copy"
                onClick={() => {
                  navigator.clipboard.writeText(sql);
                  setSqlCopied(true);
                  window.setTimeout(() => setSqlCopied(false), 1500);
                }}
                style={{
                  position: "absolute",
                  top: 4,
                  insetInlineEnd: 4,
                  zIndex: 1,
                  opacity: sqlHovered ? 1 : 0,
                  transition: "opacity 150ms ease",
                  pointerEvents: sqlHovered ? "auto" : "none",
                }}
              >
                {sqlCopied ? <Check size={14} /> : <Copy size={14} />}
              </ActionIcon>
            </Tip>
          </div>
        </Input.Wrapper>
        <Stack gap="xs" data-testid="lineage-controls-panel" style={LINEAGE_CONTROLS_PANEL_STYLE}>
          <CapabilityGate capability="view_governance">
            <MultiSelect
              size="xs"
              label={t("lineagePage.roleLabel")}
              placeholder={lineageRoles.length ? undefined : t("lineagePage.allRoles")}
              data={orgRoles}
              value={lineageRoles}
              onChange={setLineageRoles}
              searchable
              clearable
              // REQ-2277 (maintainer 2026-12-20): every role picked shows at most three lines of
              // pills; beyond that the pills scroll inside, as the shared MultiSelect does.
              styles={{
                pillsList: {
                  maxHeight: LINEAGE_ROLE_PILLS_MAX_HEIGHT,
                  overflowY: "auto",
                  flexWrap: "wrap",
                },
              }}
              data-testid="lineage-roles"
            />
          </CapabilityGate>
        </Stack>
      </Group>

      {error && (
        <Alert color="red" title={t("lineagePage.error")} data-testid="lineage-error">
          {error}
        </Alert>
      )}

      {cycles.length > 0 && (
        <Alert
          color={cycles.some((c) => c.classification === "error") ? "red" : "yellow"}
          title={t("lineagePage.cyclesTitle")}
        >
          <Stack gap={4}>
            {cycles.map((c, i) => (
              <Text key={i} size="sm">
                <Badge color={c.classification === "error" ? "red" : "yellow"} mr="xs">
                  {c.classification}
                </Badge>
                {c.nodes.join(" → ")}
                {c.classification === "feedback"
                  ? ` ${t("lineagePage.cycleFeedback")}`
                  : ` ${t("lineagePage.cycleError")}`}
              </Text>
            ))}
          </Stack>
        </Alert>
      )}

      {graph && graph.nodes.length === 0 && (
        <Alert color="gray" title={t("lineagePage.emptyTitle")} data-testid="lineage-empty">
          {t("lineagePage.emptyBody")}
        </Alert>
      )}

      {graph && filtered && graph.nodes.length > 0 && (
        <Paper
          withBorder
          p="xs"
          data-testid="lineage-graph"
          style={{ flex: 1, minHeight: 0, minWidth: 0, display: "flex", flexDirection: "column" }}
        >
          <div style={{ flex: 1, minHeight: 0, minWidth: 0 }}>
            <LineageDag
              graph={filtered}
              filter={lineageFilter}
              onFilter={setLineageFilter}
              height="100%"
              stats
              describeColumn={describeColumn}
              links={links}
              onOpenLink={navigate}
              collapsedRelations={collapsed}
              allColumns={complete}
              onToggleRelation={toggleRelation}
              onCollapseAll={() => setCollapsed(new Set(relationsOf(graph)))}
              onExpandAll={() => setCollapsed(new Set())}
              onOpenModal={() => setModalOpen(true)}
            />
          </div>
        </Paper>
      )}

      {/* REQ-1627: the same graph at near-fullscreen. A federation carries far more than the inline
          panel can show, and the collapse state is shared, so opening the modal continues the trace
          rather than restarting it. */}
      <ModalLayout
        opened={modalOpen && !!graph}
        onClose={() => setModalOpen(false)}
        size="90%"
        title={t("lineagePage.title")}
        data-testid="lineage-modal"
        flush
      >
        {graph && filtered && (
          <div style={{ padding: "var(--mantine-spacing-xs)" }}>
            <LineageDag
              graph={filtered}
              filter={lineageFilter}
              onFilter={setLineageFilter}
              height="calc(90vh - 120px)"
              stats
              describeColumn={describeColumn}
              links={links}
              onOpenLink={navigate}
              collapsedRelations={collapsed}
              allColumns={complete}
              onToggleRelation={toggleRelation}
              onCollapseAll={() => setCollapsed(new Set(relationsOf(graph)))}
              onExpandAll={() => setCollapsed(new Set())}
            />
          </div>
        )}
      </ModalLayout>
    </Stack>
  );
}
