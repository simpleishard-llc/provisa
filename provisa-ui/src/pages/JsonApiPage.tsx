// Copyright (c) 2026 Kenneth Stott
// Canary: f865ebd8-0f9b-4673-8e1e-e635503594ab
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState, useMemo, useEffect, useCallback, useRef } from "react";
import { useNavPayload } from "../hooks/useNavPayload";
import { useScreenInputs } from "../mcp/screenState";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Alert,
  Anchor,
  Badge,
  Button,
  Checkbox,
  Collapse,
  Group,
  NumberInput,
  Pill,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { DataMultiSelect as MultiSelect, Select } from "../components/Select";
import {
  AlertCircle,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
  ChevronUp,
  Copy,
  Download,
} from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { useDomainFilter } from "../context/DomainFilterContext";
import { useBringDomains } from "../hooks/useQueryDomains";
import { domainInPath } from "../lib/queryNames/names";
import { useAllRelationships, useDomains, useTables } from "../hooks/useAdminQueries";
import { requestFailed, serverMessage } from "../i18n/serverMessage";
import { parseHandedUrl } from "./jsonapi/handedUrl";
import { IncludeTree } from "./jsonapi/IncludeTree";
import { SummaryView } from "./jsonapi/SummaryView";
import {
  toApiName,
  type JsonApiDocument,
  type JsonApiRelationshipRef,
  type PaginationLinks,
} from "./jsonapi/document";
import "./JsonApiPage.css";
import { ExploreMain, ExploreShell, ExploreSide } from "../components/explore/ExploreShell";
import { ResultPanel } from "../components/explore/ResultPanel";
import { ShortcutButton } from "../components/shortcut/ShortcutButton";
import { Tip } from "../components/Tip";
import { ParamsSection } from "./jsonapi/ParamsSection";
import { CommandCallPanel } from "./jsonapi/CommandCallPanel";
import { useCommandCall } from "./jsonapi/useCommandCall";
import { dataColumnsOf, useJsonApiParams } from "./jsonapi/useJsonApiParams";
import { getStoredJson, setStored } from "../lib/browserStorage";
import { modelTableName } from "../naming";

const JSONAPI_SETTINGS_KEY = "provisa.jsonapi.settings";
const FILTER_OPS = ["eq", "neq", "gt", "gte", "lt", "lte", "like"];
// Mirrors provisa/grpc/query_ir.py::AGG_FUNCS — the funcs a {field}_aggregate/{field}_group_by
// GraphQL root field accepts (REQ-1359).
const AGG_FUNCS = ["count", "sum", "avg", "stddev", "variance", "min", "max"];

export function JsonApiPage() {
  const { t } = useTranslation();
  const { actingRoles } = useAuth();
  // REQ-1620: the ACTIVE roles — one, or under "Role: All" the set served as their meta-role.
  const roleId = actingRoles ?? "";
  const { checkedDomains, domains: roleDomains } = useDomainFilter();
  // REQ-1159: a command's call handed over by its Query it line replaces the table explorer.
  const command = useCommandCall(roleId, (name) => t("jsonApiPage.commandNotJson", { name }));
  // A JSON:API URL handed to the page (NL "Open in JSON:API", Polly), whether the page was just
  // opened or already open. Each hand-off has its own sequence number: its pickers are seeded once
  // and it is run once.
  const [parsedDoc, setParsedDoc] = useState<JsonApiDocument | null>(null);
  const [activeUrl, setActiveUrl] = useState<string>("");
  const [nav, setNav] = useState<{ url: string; autoRun: boolean; seq: number } | null>(null);
  useNavPayload<{ jsonapiUrl?: string; autoRun?: boolean }>((payload) => {
    if (!payload.jsonapiUrl) return;
    const handed = payload.jsonapiUrl;
    command.close();
    // The answer on screen is the last request's; this one's replaces it once it is in.
    setParsedDoc(null);
    setActiveUrl("");
    setNav((prev) => ({
      url: handed,
      autoRun: payload.autoRun === true,
      seq: (prev?.seq ?? 0) + 1,
    }));
  });
  // REQ-2376: the domain a handed URL names, in its path.
  const handedNames = useMemo(() => {
    if (nav === null) return null;
    const said = parseHandedUrl(nav.url, [])?.domainId;
    return { seq: nav.seq, names: said === undefined ? [] : domainInPath(said, roleDomains) };
  }, [nav, roleDomains]);
  useBringDomains(handedNames);
  const navUrl = nav?.url ?? "";
  const navAutoRun = nav?.autoRun === true;
  const { tables, loading } = useTables();
  const { relationships } = useAllRelationships();
  const { domains } = useDomains();
  const domainDescMap = useMemo(
    () => Object.fromEntries(domains.map((d) => [d.id, d.description])),
    [domains],
  );

  const parsedNav = useMemo(() => (navUrl ? parseHandedUrl(navUrl, FILTER_OPS) : null), [navUrl]);

  // Persisted explorer settings (survive across sessions). Table selection is restored after the
  // table list loads (below); page size is stable so it initializes directly.
  const savedSettings = useMemo<{ selectedTable?: string; pageSize?: string }>(
    () => getStoredJson(JSONAPI_SETTINGS_KEY) ?? {},
    [],
  );

  const [selectedTable, setSelectedTable] = useState<string>("");
  const [checkedFields, setCheckedFields] = useState<Set<string>>(new Set());
  const [checkedIncludes, setCheckedIncludes] = useState<Set<string>>(new Set());
  const [filterField, setFilterField] = useState<string>("");
  const [filterOp, setFilterOp] = useState<string>("eq");
  const [filterValue, setFilterValue] = useState<string>("");
  const [sortField, setSortField] = useState<string>("");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("asc");
  // A handed URL's parameters no picker holds (see handedUrl.ts).
  const [handedParams, setHandedParams] = useState<[string, string][]>([]);
  const [groupByCols, setGroupByCols] = useState<string[]>([]);
  const [selectedFuncs, setSelectedFuncs] = useState<string[]>([]);
  const [includeNodes, setIncludeNodes] = useState(false);
  const [fetchedGroupByColumns, setFetchedGroupByColumns] = useState<string[]>([]);
  const [pageSize, setPageSize] = useState<string>(savedSettings.pageSize ?? "20");
  const [viewTab, setViewTab] = useState<"summary" | "raw">("summary");
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string>("");
  const [copied, setCopied] = useState(false);
  const [fieldsOpen, setFieldsOpen] = useState(false);
  const [includeOpen, setIncludeOpen] = useState(false);

  // Filter tables by checked domains
  const filteredTables = useMemo(() => {
    if (checkedDomains.size === 0) return tables;
    return tables.filter((t) => !t.domainId || checkedDomains.has(t.domainId));
  }, [tables, checkedDomains]);

  // Group filtered tables by domainId
  const domainGroups = useMemo(() => {
    const groups: Record<string, typeof filteredTables> = {};
    for (const t of filteredTables) {
      const key = t.domainId || "(no domain)";
      if (!groups[key]) groups[key] = [];
      groups[key].push(t);
    }
    return groups;
  }, [filteredTables]);

  const tableSelectData = useMemo(
    () =>
      Object.entries(domainGroups).map(([domain, domainTables]) => {
        const domainDesc = domainDescMap[domain];
        return {
          group: domainDesc ? `${domain} — ${domainDesc}` : domain,
          items: domainTables.map((tbl) => ({
            value: `${tbl.domainId}/${tbl.tableName}`,
            label: tbl.alias ?? tbl.tableName,
          })),
        };
      }),
    [domainGroups, domainDescMap],
  );

  // selectedTable is "domainId/tableName"
  const [selectedDomainId, selectedTableName] = selectedTable.includes("/")
    ? selectedTable.split("/", 2)
    : ["", selectedTable];

  const tableObj = useMemo(
    () =>
      filteredTables.find(
        (t) => t.domainId === selectedDomainId && t.tableName === selectedTableName,
      ),
    [filteredTables, selectedDomainId, selectedTableName],
  );

  // REQ-2281: the name the table's requests address it by, its model name (never a stored name).
  const pathTableName = tableObj ? modelTableName(tableObj) : "";

  // Derived: "" when selectedTable is no longer present in filteredTables, avoiding a
  // setState-in-effect to reset it. tableObj encodes the "found in filtered list" check.
  const effectiveSelectedTable = selectedTable && tableObj ? selectedTable : "";

  // A table's data columns; its parameters (REQ-1986) are only in the Parameters section.
  const dataColumns = useMemo(() => (tableObj ? dataColumnsOf(tableObj) : []), [tableObj]);
  const columnNames = useMemo(() => dataColumns.map(toApiName), [dataColumns]);
  // REQ-1986, REQ-1991: the table's parameters, sent as one `params` object by parameter name.
  const { tableParams, paramValues, setParamValues, paramsParam, paramsReady } =
    useJsonApiParams(tableObj);

  const columnSelectData = useMemo(
    () =>
      dataColumns.map((c) => ({
        value: toApiName(c),
        label: c.alias ?? c.columnName,
      })),
    [dataColumns],
  );

  // Relationships of the selected table, each with the related table's columns and, one hop
  // further, that table's own relationships (REQ-1722: the group-by nodes projection resolves a
  // dot-path at any depth, but the picker offers only two levels of relationship — a table's
  // direct relationships plus theirs — past which the checkbox tree would grow without bound for
  // little practical use; a path the picker cannot reach is still typeable by hand). REQ-1417:
  // ?include= names a relationship as the SQL plane spells it, and physicalName is that spelling
  // as the naming authority computed it server-side (RelationshipType.physical_name) — the
  // convention is server configuration, so the client never derives it from graphqlAlias.
  const tableRelationships = useMemo(() => {
    if (!tableObj) return [];
    const relOf = (sourceTableId: number) =>
      relationships
        .filter((r) => r.sourceTableId === sourceTableId && r.physicalName)
        .map((r) => ({
          name: r.physicalName as string,
          targetTableId: r.targetTableId,
          columns: dataColumnsOf(tables.find((tb) => tb.id === r.targetTableId)).map(toApiName),
        }));
    return relOf(tableObj.id).map((rel) => ({
      ...rel,
      subRels: rel.targetTableId === null ? [] : relOf(rel.targetTableId),
    }));
  }, [relationships, tables, tableObj]);

  const relationshipNames = useMemo(
    () => tableRelationships.map((r) => r.name),
    [tableRelationships],
  );

  // Pagination links from parsed response
  const paginationLinks = useMemo((): PaginationLinks | null => {
    if (!parsedDoc?.links) return null;
    const { first, prev, next, last } = parsedDoc.links as Record<string, string | null>;
    if (!first && !prev && !next && !last) return null;
    return { first: first ?? null, prev: prev ?? null, next: next ?? null, last: last ?? null };
  }, [parsedDoc]);

  // Result count + range from parsed response
  const resultMeta = useMemo(() => {
    if (!parsedDoc) return null;
    const total = parsedDoc.meta?.total as number | undefined;
    const count = Array.isArray(parsedDoc.data) ? parsedDoc.data.length : parsedDoc.data ? 1 : 0;
    let rangeStart: number | undefined;
    let rangeEnd: number | undefined;
    if (activeUrl) {
      const qs = activeUrl.includes("?") ? activeUrl.split("?")[1] : "";
      const p = new URLSearchParams(qs);
      const pNum = parseInt(p.get("page[number]") ?? "1", 10);
      const pSize = parseInt(p.get("page[size]") ?? "20", 10);
      rangeStart = (pNum - 1) * pSize + 1;
      rangeEnd = rangeStart + count - 1;
    }
    return { total, count, rangeStart, rangeEnd };
  }, [parsedDoc, activeUrl]);

  // When table changes, reset all dependent state. The pickers are skipped once for the nav-driven
  // table selection (REQ-1361) so it doesn't wipe what the nav-init effect just seeded — that
  // effect's setSelectedTable is what triggers this effect to re-run in the first place.
  const skipNextResetRef = useRef(false);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- cascade reset of per-table interactive state (checked fields, filters, sort, results) when selected table changes; these are user-controlled inputs that cannot be derived from render
    setViewTab("summary");
    if (skipNextResetRef.current) {
      skipNextResetRef.current = false;
    } else {
      setCheckedFields(new Set());
      setFilterField("");
      setSortField("");
      setHandedParams([]);
      setCheckedIncludes(new Set());
      setGroupByCols([]);
      setSelectedFuncs([]);
    }
    setParsedDoc(null);
    setActiveUrl("");
    setError("");
    setFieldsOpen(false);
    setIncludeOpen(false);
  }, [selectedTable]);

  // REQ-1361: group-by column choices must come from the schema's {Type}DistinctOnColumn enum
  // (the server's actual source of truth for valid `by` columns), not the table's full column
  // set — offering every column yields runtime 400s for columns the enum excludes (e.g. RLS-hidden).
  useEffect(() => {
    if (!roleId || !selectedDomainId || !pathTableName) return;
    let cancelled = false;
    fetch(`/data/jsonapi-group-by-columns/${roleId}/${selectedDomainId}/${pathTableName}`)
      .then((res) => (res.ok ? res.json() : []))
      .then((cols) => {
        if (!cancelled) setFetchedGroupByColumns(cols);
      })
      .catch(() => {
        if (!cancelled) setFetchedGroupByColumns([]);
      });
    return () => {
      cancelled = true;
    };
  }, [roleId, selectedDomainId, pathTableName]);

  // With no table selected there is nothing to offer, and the previous table's columns must not
  // linger. Deriving that rather than clearing state in the effect keeps the fetch the only
  // writer, so no render is spent on an intermediate value.
  const groupByColumnOptions = useMemo(
    () => (roleId && selectedDomainId && pathTableName ? fetchedGroupByColumns : []),
    [roleId, selectedDomainId, pathTableName, fetchedGroupByColumns],
  );

  // The hand-off whose pickers have been seeded. State, not a ref: the auto-run below must see the
  // URL those pickers produce, which exists only from the next render.
  const [navInitSeq, setNavInitSeq] = useState<number | null>(null);
  useEffect(() => {
    if (!parsedNav || !nav || tables.length === 0 || navInitSeq === nav.seq) return;
    const match = tables.find(
      (t) => t.domainId === parsedNav.domainId && modelTableName(t) === parsedNav.tableName,
    );
    if (!match) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- seeds the pickers from a handed URL once the tables list has loaded, once per hand-off; cannot synchronize before tables are available
    setNavInitSeq(nav.seq);
    const table = `${match.domainId}/${match.tableName}`;
    // A hand-off of the table already selected changes no table, so no reset is there to skip.
    skipNextResetRef.current = table !== selectedTable;
    setSelectedTable(table);
    setPageSize(parsedNav.pageSize);
    // REQ-1361: seed the pickers from the nav URL so they're the single source of truth for the
    // fetch URL (avoids the gRPC-page race where a second effect corrected the body too late for
    // the auto-run to see it) and so the sidebar reflects the incoming query. Every picker takes
    // the URL's value, empty when it has none: what the last request chose is not this one's.
    setGroupByCols(parsedNav.groupBy ? parsedNav.groupBy.split(",").filter(Boolean) : []);
    setSelectedFuncs(
      !parsedNav.aggregate ? [] : parsedNav.funcs.length > 0 ? parsedNav.funcs : [...AGG_FUNCS],
    );
    setIncludeNodes(parsedNav.includeNodes);
    setCheckedIncludes(new Set(parsedNav.include));
    setCheckedFields(new Set(parsedNav.fields));
    setFilterField(parsedNav.filter?.field ?? "");
    setFilterOp(parsedNav.filter?.op ?? "eq");
    setFilterValue(parsedNav.filter?.value ?? "");
    setSortField(parsedNav.sort?.field ?? "");
    setSortDir(parsedNav.sort?.dir ?? "asc");
    setHandedParams(parsedNav.handedParams);
  }, [tables, parsedNav, nav, navInitSeq, selectedTable]);

  // Restore the persisted table selection once the table list has loaded (nav-from-NL wins). Gating
  // on tables avoids the "reset selected table if not in list" effect wiping it before load.
  const restoreDoneRef = useRef(false);
  useEffect(() => {
    if (restoreDoneRef.current || parsedNav || tables.length === 0) return;
    restoreDoneRef.current = true;
    const saved = savedSettings.selectedTable;
    if (saved && tables.find((t) => `${t.domainId}/${t.tableName}` === saved)) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- restores persisted table selection after async tables list load; cannot initialize synchronously before tables are available
      setSelectedTable(saved);
    }
  }, [tables, parsedNav, savedSettings]);

  // Persist stable explorer settings across sessions.
  useEffect(() => {
    setStored(JSONAPI_SETTINGS_KEY, JSON.stringify({ selectedTable, pageSize }));
  }, [selectedTable, pageSize]);

  function toggleField(col: string) {
    setCheckedFields((prev) => {
      const next = new Set(prev);
      if (next.has(col)) next.delete(col);
      else next.add(col);
      return next;
    });
  }

  // A bare relationship name means every column of the related table, so it and that
  // relationship's dot-paths are alternatives — selecting either clears the other.
  function toggleInclude(rel: string) {
    setCheckedIncludes((prev) => {
      const next = new Set([...prev].filter((e) => !e.startsWith(`${rel}.`)));
      if (prev.has(rel)) next.delete(rel);
      else next.add(rel);
      return next;
    });
  }

  // REQ-1408: a "relationship.column" dot-path selects one column of the related table inside
  // the group-by nodes projection.
  function toggleIncludeColumn(rel: string, column: string) {
    const path = `${rel}.${column}`;
    setCheckedIncludes((prev) => {
      const next = new Set(prev);
      next.delete(rel);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }

  const sparseFieldsParam = useMemo(() => {
    if (checkedFields.size === 0 || checkedFields.size === columnNames.length) return "";
    return [...checkedFields].join(",");
  }, [checkedFields, columnNames.length]);

  const includeParam = useMemo(
    () => (checkedIncludes.size > 0 ? [...checkedIncludes].join(",") : ""),
    [checkedIncludes],
  );

  const domainsParam = useMemo(
    () => (checkedDomains.size > 0 ? [...checkedDomains].join(",") : ""),
    [checkedDomains],
  );

  const url = useMemo(() => {
    if (!effectiveSelectedTable || !selectedDomainId || !pathTableName) return "";
    // REQ-1359/REQ-1361: aggregate/group-by picker (seeded from the nav URL when navigated from
    // an NL "Open in JSON:API" aggregate query, see the navInitSeq effect above) is the
    // single source of truth for the fetch URL — no separate nav-only branch, so there's no
    // stale-vs-corrected race between two sources.
    if (selectedFuncs.length > 0) {
      const aggParams = new URLSearchParams(handedParams);
      if (roleId) aggParams.set("role", roleId);
      if (paramsParam) aggParams.set("params", paramsParam);
      aggParams.set("aggregate", selectedFuncs.join(","));
      if (groupByCols.length > 0) aggParams.set("groupBy", groupByCols.join(","));
      if (groupByCols.length > 0 && includeNodes) {
        aggParams.set("includeNodes", "true");
        // REQ-1401/REQ-1408: include names widen the nodes projection to related columns — a
        // relationship name pulls its whole related row, a "rel.col" dot-path just that column.
        if (includeParam) aggParams.set("include", includeParam);
      }
      return `/data/jsonapi/${selectedDomainId}/${pathTableName}?${aggParams.toString()}`;
    }
    const params = new URLSearchParams(handedParams);
    if (roleId) params.set("role", roleId);
    if (paramsParam) params.set("params", paramsParam);
    if (filterField && filterValue) {
      const key =
        filterOp === "eq" ? `filter[${filterField}]` : `filter[${filterField}][${filterOp}]`;
      params.set(key, filterValue);
    }
    if (sortField) {
      params.set("sort", sortDir === "desc" ? `-${sortField}` : sortField);
    }
    if (pageSize) params.set("page[size]", pageSize);
    // REQ-1197: the server counts the total only when asked; the result count ("N of TOTAL") and
    // the last-page link shown here depend on it.
    params.set("page[total]", "true");
    if (sparseFieldsParam) params.set(`fields[${pathTableName}]`, sparseFieldsParam);
    if (includeParam) params.set("include", includeParam);
    const qs = params.toString();
    return `/data/jsonapi/${selectedDomainId}/${pathTableName}${qs ? "?" + qs : ""}`;
  }, [
    effectiveSelectedTable,
    selectedDomainId,
    pathTableName,
    roleId,
    paramsParam,
    filterField,
    filterOp,
    filterValue,
    sortField,
    sortDir,
    pageSize,
    sparseFieldsParam,
    includeParam,
    selectedFuncs,
    groupByCols,
    includeNodes,
    handedParams,
  ]);

  const specUrl = useMemo(() => {
    const params = new URLSearchParams();
    if (roleId) params.set("role", roleId);
    if (domainsParam) params.set("domains", domainsParam);
    params.set("download", "1");
    return `/data/jsonapi/openapi.json?${params.toString()}`;
  }, [roleId, domainsParam]);

  const fetchUrl = useCallback(
    async (fetchTarget: string) => {
      setRunning(true);
      setError("");
      try {
        const res = await fetch(fetchTarget, {
          headers: {
            Accept: "application/vnd.api+json",
            ...(roleId ? { "x-provisa-role": roleId } : {}),
          },
        });
        const json = await res.json();
        if (!res.ok) {
          setError(serverMessage(json.errors?.[0], JSON.stringify(json)));
          setParsedDoc(null);
        } else {
          setParsedDoc(json);
          setActiveUrl(fetchTarget);
        }
      } catch (e) {
        setError(String(e));
        setParsedDoc(null);
      } finally {
        setRunning(false);
      }
    },
    [roleId],
  );

  // The spec is fetched as the page's other requests are — with the active roles in
  // X-Provisa-Role and, through the app's fetch, the signed-in credential — and handed over as a
  // file. A bare link carried neither, so it was answered as some other role or not at all.
  const downloadSpec = useCallback(async () => {
    setError("");
    try {
      const res = await fetch(specUrl, {
        headers: roleId ? { "x-provisa-role": roleId } : {},
      });
      if (!res.ok) {
        const text = await res.text();
        let body: { detail?: string; code?: string; errors?: { detail?: string }[] } | null;
        try {
          body = JSON.parse(text);
        } catch {
          body = null; // not a JSON error body: the status is what is known
        }
        setError(
          serverMessage(body?.errors?.[0] ?? body, requestFailed("Spec download", res.status)),
        );
        return;
      }
      const objectUrl = URL.createObjectURL(await res.blob());
      const save = document.createElement("a");
      save.href = objectUrl;
      save.download = "jsonapi-openapi.json";
      save.click();
      URL.revokeObjectURL(objectUrl);
    } catch (e) {
      setError(String(e));
    }
  }, [specUrl, roleId]);

  const navAutoRunSeqRef = useRef<number | null>(null);
  useEffect(() => {
    if (!navAutoRun || !parsedNav || !nav || navInitSeq !== nav.seq) return;
    if (navAutoRunSeqRef.current === nav.seq || !url) return;
    navAutoRunSeqRef.current = nav.seq;
    void fetchUrl(url);
  }, [navAutoRun, parsedNav, nav, navInitSeq, url, fetchUrl]);

  async function handleRun() {
    if (!url) return;
    await fetchUrl(url);
  }

  async function handlePaginate(target: string | null) {
    if (!target) return;
    await fetchUrl(target);
  }

  function handleCopy() {
    const copyTarget = activeUrl || url;
    if (!copyTarget) return;
    void navigator.clipboard.writeText(window.location.origin + copyTarget);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  const relationshipTitle = useCallback(
    (rel: string, ref: JsonApiRelationshipRef) =>
      t("jsonApiPage.relationshipTitle", { rel, type: ref.type, id: ref.id }),
    [t],
  );

  const displayUrl = activeUrl || url;

  // REQ-2115: Polly's read_screen reads the request on screen from here, never the rows.
  useScreenInputs("/jsonapi", {
    url,
    table: effectiveSelectedTable || null,
    fields: [...checkedFields],
    include: [...checkedIncludes],
    filter: filterField ? { field: filterField, op: filterOp, value: filterValue } : null,
    sort: sortField ? { field: sortField, dir: sortDir } : null,
    pageSize,
    groupBy: groupByCols,
    aggregate: selectedFuncs,
    status: error ? "failed" : running ? "running" : parsedDoc ? "answered" : "idle",
    error: error || null,
    rows: resultMeta?.count ?? null,
    total: resultMeta?.total ?? null,
    command: command.call && {
      name: command.call.name,
      method: command.call.write ? "POST" : "GET",
      url: command.url,
      arguments: Object.fromEntries(command.fields.map((f) => [f.name, f.text])),
      status: command.error
        ? "failed"
        : command.running
          ? "running"
          : command.doc
            ? "answered"
            : "idle",
      error: command.error || null,
    },
  });

  const fieldsSummary =
    checkedFields.size === 0 || checkedFields.size === columnNames.length
      ? t("jsonApiPage.fieldsAll")
      : t("jsonApiPage.fieldsSelected", { count: checkedFields.size });

  const includeSummary =
    checkedIncludes.size === 0
      ? t("jsonApiPage.includeNone")
      : t("jsonApiPage.includeSelected", { count: checkedIncludes.size });

  const resultCountText = resultMeta
    ? resultMeta.rangeStart !== undefined && resultMeta.rangeEnd !== undefined
      ? resultMeta.total !== undefined
        ? t("jsonApiPage.resultRangeOfTotal", {
            start: resultMeta.rangeStart,
            end: resultMeta.rangeEnd,
            total: resultMeta.total,
          })
        : t("jsonApiPage.resultRange", { start: resultMeta.rangeStart, end: resultMeta.rangeEnd })
      : resultMeta.total !== undefined
        ? t("jsonApiPage.resultCountOfTotal", { count: resultMeta.count, total: resultMeta.total })
        : t("jsonApiPage.resultCount", { count: resultMeta.count })
    : null;

  if (command.call !== null) return <CommandCallPanel state={command} />;

  return (
    <ExploreShell
      testId="jsonapi-page"
      className="jsonapi-page"
      toolbar={
        <div className="jsonapi-sidebar-header">
          <Title order={2} className="jsonapi-section-title">
            {t("jsonApiPage.title")}
          </Title>
          <Anchor
            component="button"
            type="button"
            className="jsonapi-spec-link"
            data-testid="jsonapi-spec-download"
            onClick={() => void downloadSpec()}
            aria-label={t("jsonApiPage.downloadSpecAria")}
          >
            <Group gap={4} wrap="nowrap">
              <Download size={12} />
              {t("jsonApiPage.specLink")}
            </Group>
          </Anchor>
        </div>
      }
    >
      <ExploreSide
        storageKey="provisa.jsonapi.sideWidth"
        initial={300}
        min={240}
        max={640}
        testId="jsonapi-side"
        className="jsonapi-sidebar"
      >
        <p className="jsonapi-desc">{t("jsonApiPage.description")}</p>

        <Select
          label={t("jsonApiPage.tableLabel")}
          size="xs"
          placeholder={
            loading ? t("jsonApiPage.loadingOption") : t("jsonApiPage.selectTablePlaceholder")
          }
          data={tableSelectData}
          value={effectiveSelectedTable || null}
          onChange={(v) => setSelectedTable(v ?? "")}
          disabled={loading}
          searchable
          data-testid="jsonapi-table-select"
        />
        {tableObj?.description && <p className="jsonapi-table-desc">{tableObj.description}</p>}

        {columnNames.length > 0 && (
          <>
            <div className="jsonapi-dropdown-group">
              <Button
                variant="default"
                size="xs"
                justify="space-between"
                onClick={() => setFieldsOpen((o) => !o)}
                aria-expanded={fieldsOpen}
                rightSection={
                  <span className="jsonapi-dropdown-meta">
                    {fieldsSummary}{" "}
                    {fieldsOpen ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                  </span>
                }
                data-testid="jsonapi-fields-trigger"
              >
                {t("jsonApiPage.fieldsLabel")}
              </Button>
              <Collapse in={fieldsOpen}>
                <div className="jsonapi-field-list">
                  {dataColumns.map((col) => {
                    const apiName = toApiName(col);
                    return (
                      <Tip key={col.columnName} text={col.description ?? undefined}>
                        <Checkbox
                          className="jsonapi-field-item"
                          size="xs"
                          checked={checkedFields.has(apiName)}
                          onChange={() => toggleField(apiName)}
                          label={
                            <span className="jsonapi-field-name">
                              {col.alias ?? col.columnName}
                            </span>
                          }
                        />
                      </Tip>
                    );
                  })}
                </div>
              </Collapse>
            </div>

            {relationshipNames.length > 0 && (
              <div className="jsonapi-dropdown-group">
                <Button
                  variant="default"
                  size="xs"
                  justify="space-between"
                  onClick={() => setIncludeOpen((o) => !o)}
                  aria-expanded={includeOpen}
                  rightSection={
                    <span className="jsonapi-dropdown-meta">
                      {includeSummary}{" "}
                      {includeOpen ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                    </span>
                  }
                  data-testid="jsonapi-include-trigger"
                >
                  {t("jsonApiPage.includeLabel")}
                </Button>
                <Collapse in={includeOpen}>
                  <IncludeTree
                    relationships={tableRelationships}
                    checkedIncludes={checkedIncludes}
                    showColumns={includeNodes && groupByCols.length > 0}
                    toggleInclude={toggleInclude}
                    toggleIncludeColumn={toggleIncludeColumn}
                  />
                </Collapse>
              </div>
            )}

            <ParamsSection params={tableParams} values={paramValues} setValues={setParamValues} />

            <div className="jsonapi-section-divider">
              {t("jsonApiPage.filterSectionTitle")}{" "}
              <span className="jsonapi-section-hint">{t("jsonApiPage.optionalHint")}</span>
            </div>
            <div className="jsonapi-row">
              <Select
                className="jsonapi-select-flex"
                size="xs"
                aria-label={t("jsonApiPage.filterSectionTitle")}
                placeholder={t("jsonApiPage.fieldPlaceholder")}
                data={columnSelectData}
                value={filterField || null}
                onChange={(v) => setFilterField(v ?? "")}
                clearable
                data-testid="jsonapi-filter-field-select"
              />
              <Select
                className="jsonapi-select-op"
                size="xs"
                aria-label={t("jsonApiPage.filterSectionTitle")}
                data={FILTER_OPS}
                value={filterOp}
                onChange={(v) => setFilterOp(v ?? "eq")}
                disabled={!filterField}
                allowDeselect={false}
                data-testid="jsonapi-filter-op-select"
              />
            </div>
            <TextInput
              size="xs"
              placeholder={t("jsonApiPage.filterValuePlaceholder")}
              aria-label={t("jsonApiPage.filterValuePlaceholder")}
              value={filterValue}
              onChange={(e) => setFilterValue(e.currentTarget.value)}
              disabled={!filterField}
              data-testid="jsonapi-filter-value-input"
            />
            {handedParams.length > 0 && (
              <Group gap={4} mt={4} data-testid="jsonapi-handed-params">
                {handedParams.map(([key, value]) => (
                  <Pill
                    key={key}
                    withRemoveButton
                    removeButtonProps={{
                      "aria-label": t("jsonApiPage.removeHandedParam", { param: key }),
                    }}
                    onRemove={() =>
                      setHandedParams((prev) => prev.filter(([other]) => other !== key))
                    }
                  >
                    {`${key}=${value}`}
                  </Pill>
                ))}
              </Group>
            )}

            <div className="jsonapi-section-divider">
              {t("jsonApiPage.sortSectionTitle")}{" "}
              <span className="jsonapi-section-hint">{t("jsonApiPage.optionalHint")}</span>
            </div>
            <div className="jsonapi-row">
              <Select
                className="jsonapi-select-flex"
                size="xs"
                aria-label={t("jsonApiPage.sortSectionTitle")}
                placeholder={t("jsonApiPage.fieldPlaceholder")}
                data={columnSelectData}
                value={sortField || null}
                onChange={(v) => setSortField(v ?? "")}
                clearable
                data-testid="jsonapi-sort-field-select"
              />
              <Select
                className="jsonapi-select-op"
                size="xs"
                aria-label={t("jsonApiPage.sortSectionTitle")}
                data={[
                  { value: "asc", label: t("jsonApiPage.sortAsc") },
                  { value: "desc", label: t("jsonApiPage.sortDesc") },
                ]}
                value={sortDir}
                onChange={(v) => setSortDir((v as "asc" | "desc") ?? "asc")}
                disabled={!sortField}
                allowDeselect={false}
                data-testid="jsonapi-sort-dir-select"
              />
            </div>

            <div className="jsonapi-section-divider">
              {t("jsonApiPage.aggregateSectionTitle")}{" "}
              <span className="jsonapi-section-hint">{t("jsonApiPage.optionalHint")}</span>
            </div>
            <MultiSelect
              aria-label={t("jsonApiPage.groupByColumns")}
              size="xs"
              placeholder={t("jsonApiPage.groupByColumns")}
              data={groupByColumnOptions}
              value={groupByCols}
              onChange={setGroupByCols}
              searchable
              clearable
              data-testid="jsonapi-groupby-picker"
            />
            <Checkbox.Group
              data-testid="jsonapi-funcs-picker"
              value={selectedFuncs}
              onChange={setSelectedFuncs}
              label={t("jsonApiPage.aggregateFunctions")}
              mt="sm"
              mb="sm"
            >
              <Group gap="xs" mt={8} mb={4}>
                {AGG_FUNCS.map((fn) => (
                  <Checkbox
                    key={fn}
                    value={fn}
                    label={fn}
                    size="xs"
                    data-testid={`jsonapi-func-${fn}`}
                  />
                ))}
              </Group>
            </Checkbox.Group>
            {groupByCols.length > 0 && (
              <Checkbox
                checked={includeNodes}
                onChange={(e) => setIncludeNodes(e.currentTarget.checked)}
                label={t("jsonApiPage.includeNodes")}
                size="xs"
                mb="sm"
                data-testid="jsonapi-include-nodes-checkbox"
              />
            )}
          </>
        )}

        <div
          className="jsonapi-section-divider"
          style={{ marginTop: columnNames.length ? undefined : "0.5rem" }}
        >
          {t("jsonApiPage.paginationSectionTitle")}
        </div>
        <NumberInput
          label={t("jsonApiPage.pageSizeLabel")}
          size="xs"
          min={1}
          max={1000}
          value={pageSize === "" ? "" : Number(pageSize)}
          onChange={(v) => setPageSize(v === "" ? "" : String(v))}
          data-testid="jsonapi-page-size-input"
        />

        {groupByCols.length > 0 && selectedFuncs.length === 0 && (
          <Text size="xs" c="red" data-testid="jsonapi-funcs-required-hint">
            {t("jsonApiPage.selectAtLeastOneFunc")}
          </Text>
        )}
        <ShortcutButton
          shortcut="run"
          className="jsonapi-run-btn"
          onClick={handleRun}
          disabled={
            !effectiveSelectedTable ||
            !paramsReady ||
            (groupByCols.length > 0 && selectedFuncs.length === 0)
          }
          loading={running}
          mt="sm"
          data-testid="jsonapi-run-button"
        >
          {running ? t("jsonApiPage.runningButton") : t("jsonApiPage.runButton")}
        </ShortcutButton>
      </ExploreSide>

      <ExploreMain className="jsonapi-main">
        <div className="jsonapi-url-bar">
          <Badge className="jsonapi-method" color="green" variant="light" radius="sm">
            {t("jsonApiPage.methodGet")}
          </Badge>
          <span className="jsonapi-url">{displayUrl || "—"}</span>
          {displayUrl && (
            <Tip text={copied ? t("jsonApiPage.copied") : t("jsonApiPage.copyUrlAria")} named>
              <ActionIcon
                className="jsonapi-copy-btn"
                variant="subtle"
                size="sm"
                aria-label={copied ? t("jsonApiPage.copied") : t("jsonApiPage.copyUrlAria")}
                onClick={handleCopy}
                data-testid="jsonapi-copy-button"
              >
                {copied ? <Check size={14} /> : <Copy size={14} />}
              </ActionIcon>
            </Tip>
          )}
        </div>

        <ResultPanel
          testId="jsonapi-response"
          title={t("jsonApiPage.responseLabel")}
          meta={
            resultCountText ? (
              <span className="jsonapi-result-count">{resultCountText}</span>
            ) : undefined
          }
          views={
            parsedDoc
              ? [
                  {
                    value: "summary",
                    label: t("jsonApiPage.summaryTab"),
                    testId: "jsonapi-summary-tab",
                  },
                  { value: "raw", label: t("jsonApiPage.rawTab"), testId: "jsonapi-raw-tab" },
                ]
              : undefined
          }
          view={viewTab}
          onViewChange={(v) => setViewTab(v as "summary" | "raw")}
          notice={
            <>
              {(paginationLinks?.prev || paginationLinks?.next) && (
                <div className="jsonapi-pagination-bar">
                  <ActionIcon
                    className="jsonapi-page-btn"
                    variant="subtle"
                    size="sm"
                    disabled={!paginationLinks.first}
                    onClick={() => handlePaginate(paginationLinks!.first)}
                    aria-label={t("jsonApiPage.firstPage")}
                    data-testid="jsonapi-page-first"
                  >
                    <ChevronsLeft size={14} />
                  </ActionIcon>
                  <Button
                    className="jsonapi-page-btn"
                    variant="default"
                    size="compact-xs"
                    leftSection={<ChevronLeft size={12} />}
                    disabled={!paginationLinks.prev}
                    onClick={() => handlePaginate(paginationLinks!.prev)}
                    data-testid="jsonapi-page-prev"
                  >
                    {t("jsonApiPage.previousPage")}
                  </Button>
                  <Button
                    className="jsonapi-page-btn"
                    variant="default"
                    size="compact-xs"
                    rightSection={<ChevronRight size={12} />}
                    disabled={!paginationLinks.next}
                    onClick={() => handlePaginate(paginationLinks!.next)}
                    data-testid="jsonapi-page-next"
                  >
                    {t("jsonApiPage.nextPage")}
                  </Button>
                  <ActionIcon
                    className="jsonapi-page-btn"
                    variant="subtle"
                    size="sm"
                    disabled={!paginationLinks.last}
                    onClick={() => handlePaginate(paginationLinks!.last)}
                    aria-label={t("jsonApiPage.lastPage")}
                    data-testid="jsonapi-page-last"
                  >
                    <ChevronsRight size={14} />
                  </ActionIcon>
                </div>
              )}

              {error && (
                <Alert
                  className="jsonapi-error"
                  color="red"
                  icon={<AlertCircle size={16} />}
                  variant="light"
                >
                  {error}
                </Alert>
              )}
            </>
          }
        >
          {parsedDoc && viewTab === "summary" ? (
            <SummaryView
              doc={parsedDoc}
              noResultsLabel={t("jsonApiPage.noResults")}
              includedLabel={t("jsonApiPage.includedDivider")}
              relationshipTitle={relationshipTitle}
            />
          ) : (
            <pre className="jsonapi-response-text">
              {parsedDoc
                ? JSON.stringify(parsedDoc, null, 2)
                : running
                  ? t("jsonApiPage.rawPlaceholderRunning")
                  : t("jsonApiPage.rawPlaceholderEmpty")}
            </pre>
          )}
        </ResultPanel>
      </ExploreMain>
    </ExploreShell>
  );
}
