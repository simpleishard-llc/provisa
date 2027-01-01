// Copyright (c) 2026 Kenneth Stott
// Canary: b12f5409-a0a1-4db6-b8de-245a25bd1768
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { RestrictedToCell } from "../components/RestrictedToCell";
import { FunctionRead, WebhookRead } from "./commands/CommandRead";
import { CommandQueryLinks } from "../components/commands/CommandQueryLinks";
import React, { useState, useEffect, useCallback } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Group,
  Stack,
  Table,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { Select } from "../components/Select";
import { useAuth } from "../context/AuthContext";
import { useCapability } from "../hooks/useCapability";
import { useDomainFilter } from "../context/DomainFilterContext";
import { Pencil } from "lucide-react";
import { FilterInput } from "../components/admin/FilterInput";
import {
  fetchActions,
  saveFunction,
  saveWebhook,
  deleteFunction,
  deleteWebhook,
  setSystemGrant,
  removeSystemGrant,
} from "../api/actions";
import type { TrackedFunction, TrackedWebhook } from "../api/actions";
import {
  useSources,
  useTables,
  useDomains,
  useAvailableFunctionsLazy,
  useDataProducts,
  useCreateSource,
  useUpdateSource,
} from "../hooks/useAdminQueries";
import { refusalError } from "../i18n/serverMessage";
import type { Source } from "../types/admin";
import type { TableMetadata } from "../api/admin";
import { fetchOrgRoles } from "../api/admin";
import type { Role } from "../types/auth";
import { PanelDelete } from "../components/list/PanelDelete";
import { PanelDuplicate } from "../components/list/PanelDuplicate";
import { PanelActions, SplitPane } from "../components/list/SplitPane";
import {
  commandId,
  readCommandId,
  useRememberedDetail,
  type CommandKind,
} from "../components/list/useDetailParam";
import {
  detailListOf,
  domainNarrowing,
  filterNarrowing,
  searchNarrowing,
  shownBy,
} from "../components/list/leftOut";
import { TagControl } from "../components/TagControl";
import { entityName } from "../components/entityName";
import { CommandHintFields } from "./commands/CommandHints";
import { NO_HINTS } from "./commands/hints";
import { FreshnessContractFields } from "./commands/FreshnessContractFields";
import { contractOf, mayDeclareContract } from "./commands/freshnessContract";
import {
  fetchAgentDefinition,
  fetchAgentDefinitions,
  hasPage,
  type AgentDefinition,
} from "../api/agents";
import { AgentCommandList, AgentCreate, AgentPanel } from "./agents/AgentCommands";
import { EMPTY_AGENT, copyOf, draftOf, type AgentSection } from "./agents/agentDraft";
import { agentArguments } from "./agents/stepDraft";
import { CountStrip } from "../components/list/CountStrip";
import { FilterLine } from "../components/list/FilterLine";
import { useUrlFilter } from "../components/list/useUrlFilter";
import type { ActionType, FormState } from "./commands/types";
import {
  EMPTY_FORM,
  OPERATION_SCHEMA,
  CODE_SCHEMA,
  declaredOutput,
  deriveReturnSchema,
  columnsFromReturnSchema,
  CODE_ENTERED,
  returnShapeOf,
  returnShapeText,
  returnedColumns,
  isSourceRead,
} from "./commands/types";
import { enteredCommandInput, enteredFieldsOf, enteredSourceInput } from "./commands/enteredCode";
import { CommandFormFields } from "./commands/CommandFormFields";
import {
  CommandBindingsFields,
  CommandBindingsRead,
  CommandSectionTabs,
} from "./commands/CommandBindings";
import { CommandColumnsFields, CommandColumnsRead } from "./commands/CommandColumns";
import type { CommandSection } from "./commands/bindingLanguages";
import { PageLoading } from "../components/PageLoading";
import {
  ListTable,
  ListHead,
  ListRow,
  ListEmpty,
  ListItems,
  ListPager,
} from "../components/list/ListTable";
import { useListSortGroup, type ListColumn } from "../components/list/useListSortGroup";
import { FormField, FormFooter, FormIdentifiers, FormLayout } from "../components/form/FormLayout";
import { MultiSelect } from "../components/MultiSelect";
import { PageActions } from "../components/PageActions";
import { PageCommand } from "../components/PageCommand";
import { notifySuccess } from "../lib/notifySuccess";
import { CreateButton } from "../components/CreateButton";

/** A function's or a webhook's row, as the list's narrowings read it. */
/** REQ-1159 (amended 2026-11-28): a function's Returns as its row shows it: the registered table
 *  or its own column names; a dash only for a command that declares no columns. */
const returnsCell = (fn: TrackedFunction, dash: string) => {
  const shape = returnShapeOf(fn);
  return shape === null ? dash : returnShapeText(shape, false);
};

/** Its Returns on hover: the table, or each column with its type. */
const returnsTitle = (fn: TrackedFunction) => {
  const shape = returnShapeOf(fn);
  return shape === null ? undefined : returnShapeText(shape, true);
};

interface CommandRow {
  kind: CommandKind;
  /** Its `commands` id (commandId). */
  id: string;
  name: string;
  domainId: string | null | undefined;
  /** Every text its row shows. */
  texts: (string | null | undefined)[];
}

export function CommandsPage() {
  const { t } = useTranslation();
  const { sources, refetch: refetchSources } = useSources();
  const { createSource } = useCreateSource();
  const { updateSource } = useUpdateSource();
  const { tables } = useTables();
  const { domains } = useDomains();
  const { dataProducts } = useDataProducts(); // REQ-1634: command <-> data product picker
  const { checkedDomains, ensureDomainChecked } = useDomainFilter();
  const getAvailableFunctions = useAvailableFunctionsLazy();
  const { activeOrgId, actingRoles } = useAuth();
  // REQ-1327: authoring a command asks table_registration; a role holding only command_execution
  // is shown the read-only list of the commands assigned to it.
  const mayAuthor = useCapability("table_registration");
  // REQ-2465, REQ-2478: an agent is a command too, defined by a right of its own.
  const mayDefineAgents = useCapability("agent_rw");
  const mayChat = useCapability("chat");
  const [agents, setAgents] = useState<AgentDefinition[]>([]);
  // The Agents page's links here open an agent to be edited, or the form of a new one.
  const [error, setError] = useState("");
  const arrived = useLocation();
  const navigate = useNavigate();
  const arrival = arrived.state as {
    editAgent?: string;
    newAgent?: boolean;
    copyAgent?: string;
  } | null;
  const [editingAgent, setEditingAgent] = useState<string | null>(arrival?.editAgent ?? null);
  const [newAgent, setNewAgent] = useState<AgentDefinition | null>(
    arrival?.newAgent ? EMPTY_AGENT : null,
  );
  // The agent a new one starts as a copy of: the form opens once its definition is read.
  const copied = arrival?.copyAgent;
  useEffect(() => {
    if (copied === undefined) return;
    fetchAgentDefinition(copied).then(
      (agent) => setNewAgent(copyOf(agent)),
      (e) => setError(e instanceof Error ? e.message : String(e)),
    );
  }, [copied]);
  // Taken once: a reload shows the page, not the form again.
  useEffect(() => {
    if (arrival?.editAgent === undefined && !arrival?.newAgent && copied === undefined) return;
    navigate(`${arrived.pathname}${arrived.search}`, { replace: true, state: null });
  }, [arrival, copied, arrived.pathname, arrived.search, navigate]);
  const [typeShown, setTypeShown] = useUrlFilter("type");
  const orgId = activeOrgId ?? "root";
  const domainHints = domains.map((d) => d.id);
  const [functions, setFunctions] = useState<TrackedFunction[]>([]);
  const [webhooks, setWebhooks] = useState<TrackedWebhook[]>([]);
  const [roles, setRoles] = useState<Role[]>([]);
  const [loading, setLoading] = useState(true);
  const [cmdSearch, setCmdSearch] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState<FormState>({ ...EMPTY_FORM });
  const [editingName, setEditingName] = useState<string | null>(null);
  // REQ-1008 (amended 2026-12-02): the system command whose grant is being edited, and the roles
  // held in its picker. Only the grant is edited: the definition stays Provisa's.
  const [grantEdit, setGrantEdit] = useState<{ name: string; roles: string[] } | null>(null);
  const [saving, setSaving] = useState(false);
  // REQ-2241: `?command=` is the open command's panel -- a lineage edge links to the command it
  // names: a function by its name, a webhook as `webhook:<name>` (a function and a webhook may
  // share a name; commandId).
  // REQ-2168: `?section=` is the open function's section, the same tab in its read view and form.
  // REQ-2260: and the one left open is open again on coming back.
  // Hide rows whose domain is unchecked in the NavBar domain filter (an empty set = show all),
  // matching the TablesPage/SqlPage convention. Rows with no domain are always shown.
  // REQ-2277 rule 9: a command is open only while the list -- the domains in view, the search --
  // shows its row.
  // Every text a command's row shows, which the filter searches; the rows below draw the same.
  const functionRowTexts = (fn: TrackedFunction) => [
    fn.name,
    fn.sourceId,
    fn.domainId,
    `${fn.schemaName}.${fn.functionName}`,
    returnsCell(fn, ""),
    String(fn.arguments.length),
    fn.visibleTo.join(", ") || t("restrictedToCell.noRole"),
  ];
  const webhookRowTexts = (wh: TrackedWebhook) => [
    wh.name,
    wh.approved === false ? t("commandsPage.statusPending") : t("commandsPage.statusApproved"),
    wh.domainId,
    wh.url,
    wh.method,
    `${wh.timeoutMs}ms`,
    wh.returns || t("commandsPage.inlineReturns", { count: wh.inlineReturnType.length }),
    String(wh.arguments.length),
    wh.visibleTo.join(", ") || t("restrictedToCell.noRole"),
  ];
  const commandRows: CommandRow[] = [
    ...functions.map((f) => ({
      kind: "function" as const,
      id: commandId("function", f.name),
      name: f.name,
      domainId: f.domainId,
      texts: functionRowTexts(f),
    })),
    ...webhooks.map((w) => ({
      kind: "webhook" as const,
      id: commandId("webhook", w.name),
      name: w.name,
      domainId: w.domainId,
      texts: webhookRowTexts(w),
    })),
    ...agents.map((a) => ({
      kind: "agent" as const,
      id: commandId("agent", a.name),
      name: a.name,
      // The shipped agent is of no domain of the organization's: the filter never hides it.
      domainId: a.shipped ? null : a.domainId,
      texts: [
        a.name,
        a.shipped ? t("nlPage.title") : null,
        a.domainId,
        a.shipped ? t("nlPage.subtitle") : a.purpose,
        hasPage(a) ? t("agents.hasChatPage") : t("agents.headless"),
        a.roles.join(", ") || t("restrictedToCell.noRole"),
      ],
    })),
  ];
  const untyped = [
    domainNarrowing<CommandRow>(
      t,
      checkedDomains.size > 0 ? checkedDomains : null,
      ensureDomainChecked,
      (c) => (c.domainId ? [c.domainId] : []),
    ),
    searchNarrowing<CommandRow>(
      t,
      cmdSearch,
      () => setCmdSearch(""),
      (c) => c.texts,
    ),
  ];
  // REQ-2478: the type of command, shown and filtered.
  const commandNarrowings = [
    ...untyped,
    filterNarrowing<CommandRow>(
      t,
      typeShown !== "",
      t("commandsPage.typeLabel"),
      (c) => c.kind === typeShown,
      () => setTypeShown(""),
    ),
  ];
  const typesHeld: { value: CommandKind; label: string }[] = [
    { value: "function", label: t("commandsPage.typeFunction") },
    { value: "webhook", label: t("commandsPage.typeWebhook") },
    { value: "agent", label: t("commandsPage.typeAgent") },
  ];
  const showsType = (kind: CommandKind) => typeShown === "" || typeShown === kind;
  const shownCommands = new Set(shownBy(commandRows, commandNarrowings).map((c) => c.id));
  const detail = useRememberedDetail(
    "commands",
    detailListOf(
      t,
      loading ? null : commandRows,
      (c) => c.id,
      (c) => c.name,
      commandNarrowings,
    ),
  );
  const fnSection = (detail.tab ?? "command") as CommandSection;
  // `?column=<name>` with `?command=`: that output column's row on Columns is marked and brought
  // into view, as a column's is on the Tables page (a Cited by link names it).
  const [searchParams] = useSearchParams();
  const columnParam = searchParams.get("column") ?? undefined;
  const setFnSection = detail.setTab;
  const openCommand = (kind: CommandKind, name: string | null) =>
    name === null ? detail.close() : detail.open(commandId(kind, name));
  const opened = detail.id === null ? null : readCommandId(detail.id);
  const [availableFunctions, setAvailableFunctions] = useState<TableMetadata[]>([]);
  const [loadingFunctions, setLoadingFunctions] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [actions, defined] = await Promise.all([
        fetchActions(),
        mayDefineAgents ? fetchAgentDefinitions() : [],
      ]);
      setAgents(defined);
      setFunctions(actions.functions);
      setWebhooks(actions.webhooks);
      return actions;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return null;
    } finally {
      setLoading(false);
    }
  }, [mayDefineAgents]);

  /* eslint-disable react-hooks/set-state-in-effect -- mount data-fetch: load() sets loading state synchronously by design */
  useEffect(() => {
    load();
  }, [load]);
  /* eslint-enable react-hooks/set-state-in-effect */

  useEffect(() => {
    fetchOrgRoles(orgId)
      .then(setRoles)
      .catch(() => {});
  }, [orgId]);

  useEffect(() => {
    /* eslint-disable-next-line react-hooks/set-state-in-effect --
       resets the available-functions list synchronously when the selected source changes, before refetching */
    setAvailableFunctions([]);
    const src = sources.find((s) => s.id === form.sourceId);
    if (!src) return;
    // A remote source offers its write operations; a database source offers the routines of
    // the schema named (REQ-887). Either list only proposes: nothing is registered until saved.
    const schema = OPERATION_SCHEMA[src.type] ?? CODE_SCHEMA[src.type] ?? form.schemaName;
    if (!schema) return;
    setLoadingFunctions(true);
    getAvailableFunctions(form.sourceId, schema)
      .then(setAvailableFunctions)
      .catch(() => setAvailableFunctions([]))
      .finally(() => setLoadingFunctions(false));
  }, [form.sourceId, form.schemaName, sources, getAvailableFunctions]);

  // The form's values for a command, as its edit form holds them.
  const formFor = (
    actionType: ActionType,
    name: string,
    held: { functions: TrackedFunction[]; webhooks: TrackedWebhook[]; sources: Source[] },
  ): FormState | null => {
    if (actionType === "function") {
      const fn = held.functions.find((f) => f.name === name);
      if (!fn) return null;
      // REQ-1159 (amended 2026-11-27): a code command whose source holds entered code is edited
      // as the code it was written as.
      const entered = enteredFieldsOf(
        fn.implKind ?? "",
        held.sources.find((s) => s.id === fn.sourceId),
      );
      // REQ-1159: output is a dataset. A registered table → "table" mode; anything else is an
      // IR-typed column list. Legacy commands carry only return_schema → reverse-project it.
      const outputColumns = fn.outputColumns ?? columnsFromReturnSchema(fn.returnSchema);
      return {
        actionType: "function",
        name: fn.name,
        sourceId: fn.sourceId,
        schemaName: fn.schemaName,
        functionName: fn.functionName,
        returns: fn.returns,
        visibleTo: fn.visibleTo,
        domainId: fn.domainId,
        description: fn.description ?? "",
        arguments: fn.arguments.length > 0 ? fn.arguments : [],
        url: "",
        method: "POST",
        timeoutMs: 5000,
        inlineReturnType: [],
        kind: fn.kind ?? "mutation",
        returnSchemaMode: fn.returns ? "table" : "dataset",
        implKind: entered ? CODE_ENTERED : (fn.implKind ?? "source_procedure"),
        binding: fn.binding ?? {},
        materialize: fn.materialize ?? false,
        requiresApproval: fn.requiresApproval ?? false, // REQ-1924
        writesTable: fn.writesTable ?? "", // REQ-1924, REQ-871
        outputColumns, // REQ-1159
        languageBindings: fn.languageBindings ?? {}, // REQ-2168
        exposedAsTable: fn.exposedAsTable ?? null, // REQ-1986
        hints: fn.hints ?? NO_HINTS, // REQ-2478
        freshnessContract: fn.freshnessContract ?? null, // REQ-858
        enteredCode: entered?.enteredCode ?? "",
        enteredDependencies: entered?.enteredDependencies ?? "",
      };
    }
    const wh = held.webhooks.find((w) => w.name === name);
    if (!wh) return null;
    return {
      actionType: "webhook",
      name: wh.name,
      sourceId: "",
      schemaName: "public",
      functionName: "",
      returns: wh.returns ?? "",
      visibleTo: wh.visibleTo,
      domainId: wh.domainId,
      description: wh.description ?? "",
      arguments: wh.arguments.length > 0 ? wh.arguments : [],
      url: wh.url,
      method: wh.method,
      timeoutMs: wh.timeoutMs,
      inlineReturnType: wh.inlineReturnType.length > 0 ? wh.inlineReturnType : [],
      kind: wh.kind ?? "mutation",
      returnSchemaMode: "table",
      implKind: "source_procedure",
      binding: {},
      materialize: false,
      requiresApproval: wh.requiresApproval, // REQ-209
      writesTable: "",
      outputColumns: [],
      languageBindings: {},
      exposedAsTable: null, // REQ-1986: a webhook has no table form
      hints: wh.hints ?? NO_HINTS, // REQ-2478
      freshnessContract: wh.freshnessContract ?? null, // REQ-858
      enteredCode: "",
      enteredDependencies: "",
    };
  };

  // `held`: the lists as just read, where the page's own have not caught up yet (a command
  // opened in edit straight after it was created).
  const handleEdit = (
    actionType: ActionType,
    name: string,
    held: { functions: TrackedFunction[]; webhooks: TrackedWebhook[]; sources: Source[] } = {
      functions,
      webhooks,
      sources,
    },
  ) => {
    const values = formFor(actionType, name, held);
    if (!values) return;
    setForm(values);
    openCommand(actionType, name);
    setEditingName(name);
    setShowForm(false);
  };

  // "+ Command": the create form, empty whatever command was open or edited before it.
  const openCreate = () => {
    setEditingAgent(null);
    if (!mayAuthor) {
      setNewAgent(EMPTY_AGENT);
      return;
    }
    setForm({ ...EMPTY_FORM });
    setEditingName(null);
    setShowForm(true);
  };

  // The create form's type: a function or a webhook is made in this page's form, an agent in its own.
  const typeField = (type: CommandKind) => (
    <FormField size="medium">
      <Select
        label={t("commandsPage.typeLabel")}
        data={typesHeld.filter((k) => (k.value === "agent" ? mayDefineAgents : mayAuthor))}
        value={type}
        onChange={(v) => {
          setNewAgent(v === "agent" ? EMPTY_AGENT : null);
          setShowForm(v !== "agent");
          if (v !== "agent") setForm({ ...EMPTY_FORM, actionType: v as ActionType });
        }}
        allowDeselect={false}
        data-testid="command-type"
      />
    </FormField>
  );

  // The shipped agent is no command of the model, so no agent names it.
  const ownAgents = agents.filter((a) => !a.shipped);
  const agentChoices = {
    domains: domainHints,
    roles: roles.map((r) => r.id),
    commands: [...functions, ...webhooks, ...ownAgents].map((c) => c.name),
    commandArguments: Object.fromEntries([
      ...[...functions, ...webhooks].map((c) => [c.name, c.arguments]),
      ...ownAgents.map((a) => [a.name, agentArguments(a)]),
    ]),
    agents: ownAgents,
    roleNodes: roles,
  };

  // Duplicate: the same create form, filled with the command's definition and language bindings
  // under a new name. Its grants (who may see it) are not copied. A name that exists is refused
  // by the create on save.
  const handleDuplicate = (actionType: ActionType, name: string) => {
    const values = formFor(actionType, name, { functions, webhooks, sources });
    if (!values) return;
    // An entered code command's copy keeps its code in a source of its own name, made on save.
    const source = values.implKind === CODE_ENTERED ? { sourceId: "" } : {};
    setForm({ ...values, ...source, name: `${name}_copy`, visibleTo: [] });
    setEditingName(null);
    setShowForm(true);
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (contractOf(form)?.role === "") {
      setError(t("freshnessCommand.roleNeeded"));
      return;
    }
    setSaving(true);
    setError("");
    try {
      const visibleTo = form.visibleTo;
      if (form.actionType === "function" && form.implKind === CODE_ENTERED) {
        // REQ-1159 (amended 2026-11-27): the code is saved as the entered code of the source of
        // the command's name, then the command is registered on it by naming its function.
        const sourceId = form.sourceId || form.name;
        const stored = sources.find((s) => s.id === sourceId);
        const input = enteredSourceInput(sourceId, form, stored);
        const result = stored ? await updateSource(input) : await createSource(input);
        if (!result.success) throw refusalError(result);
        await saveFunction(enteredCommandInput(sourceId, form, visibleTo), editingName);
      } else if (form.actionType === "function") {
        // REQ-1159: output is a dataset. In "dataset" mode the IR-typed columns are the sole
        // contract; return_schema (the GraphQL projection) is DERIVED, never authored.
        const outputColumns = form.outputColumns.filter((c) => c.name.trim() !== "");
        const isDataset = form.returnSchemaMode === "dataset";
        // REQ-2001: a statement command's statement declares its kind, its written table and its
        // output; the server derives them, and one sent beside it would have to agree.
        const isStatement = form.implKind === "statement";
        // REQ-2168: a SQL expression function is a query answering one value.
        const isTemplate = form.implKind === "sql_expression";
        await saveFunction(
          {
            name: form.name,
            sourceId: form.sourceId,
            schemaName: form.schemaName,
            functionName: form.functionName,
            returns: isDataset ? "" : form.returns,
            arguments: form.arguments,
            visibleTo,
            domainId: form.domainId,
            description: form.description || undefined,
            kind: isStatement ? undefined : isTemplate ? "query" : form.kind,
            returnSchema:
              isDataset && !isStatement && !isTemplate ? deriveReturnSchema(outputColumns) : null,
            outputColumns: isStatement || isTemplate ? null : declaredOutput(form), // REQ-1159
            implKind: form.implKind,
            binding: form.binding,
            materialize: form.materialize,
            requiresApproval: form.requiresApproval, // REQ-1924
            writesTable: isStatement || isTemplate ? undefined : form.writesTable || null, // REQ-1924, REQ-871
            languageBindings: form.languageBindings, // REQ-2168
            exposedAsTable: form.exposedAsTable ?? undefined, // REQ-1986
            hints: form.hints, // REQ-2478
            freshnessContract: contractOf(form), // REQ-858
          },
          editingName, // the open command is updated; a new one is created
        );
      } else {
        await saveWebhook(
          {
            name: form.name,
            url: form.url,
            method: form.method,
            timeoutMs: form.timeoutMs,
            returns: form.returns || undefined,
            inlineReturnType: form.inlineReturnType,
            arguments: form.arguments,
            visibleTo,
            domainId: form.domainId,
            description: form.description || undefined,
            kind: form.kind,
            requiresApproval: form.requiresApproval, // REQ-209
            hints: form.hints, // REQ-2478
            freshnessContract: contractOf(form), // REQ-858
          },
          editingName,
        );
      }
      notifySuccess(t("commandsPage.savedMessage", { type: form.actionType, name: form.name }));
      setShowForm(false);
      setForm({ ...EMPTY_FORM });
      // A command the short step just made is selected and its detail opens in edit, with
      // everything the step did not ask for at its default.
      const created = editingName ? null : { type: form.actionType, name: form.name };
      setEditingName(null);
      const held = await load();
      // A command saved as entered code changed its source's code with it, so the sources are
      // read again: the command opens, and is edited later, with the code just saved.
      let heldSources = sources;
      if (form.implKind === CODE_ENTERED) {
        const refetched = await refetchSources();
        if (!refetched.data) throw new Error("the sources were not read again after the save");
        heldSources = refetched.data.sources;
      }
      if (created && held) {
        openCommand(created.type, created.name);
        handleEdit(created.type, created.name, { ...held, sources: heldSources });
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  // REQ-1008 (amended 2026-12-02): a system command's grant is saved on its own; the server
  // rebuilds the served schemas before it answers, as for any command's save.
  const handleGrantSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (grantEdit === null) return;
    setSaving(true);
    setError("");
    try {
      await setSystemGrant(grantEdit.name, grantEdit.roles);
      notifySuccess(t("commandsPage.savedMessage", { type: "function", name: grantEdit.name }));
      setGrantEdit(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleGrantReset = async (name: string) => {
    setError("");
    try {
      await removeSystemGrant(name);
      notifySuccess(t("commandsPage.grantResetMessage", { name }));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleCancel = () => {
    setShowForm(false);
    setForm({ ...EMPTY_FORM });
    setEditingName(null);
  };

  // REQ-2478: what its author declares of a command, function or webhook alike.
  const hintsOfForm = (
    <FormLayout>
      <CommandHintFields hints={form.hints} onChange={(hints) => setForm({ ...form, hints })} />
      {mayDeclareContract(form) && (
        <FreshnessContractFields
          contract={form.freshnessContract}
          roles={roles.map((r) => r.id)}
          onChange={(freshnessContract) => setForm({ ...form, freshnessContract })}
        />
      )}
    </FormLayout>
  );
  const formFieldsProps = {
    form,
    setForm,
    sources,
    tables,
    domainHints,
    availableFunctions,
    loadingFunctions,
    roleOptions: roles.map((r) => ({ id: r.id, label: r.id })),
    // REQ-2365: pass the full roles tree so the output-column restriction editor can show
    // "Also admits N roles through inheritance".
    roles,
  };

  const filteredFunctions = functions.filter((fn) =>
    shownCommands.has(commandId("function", fn.name)),
  );

  const filteredWebhooks = webhooks.filter((wh) =>
    shownCommands.has(commandId("webhook", wh.name)),
  );

  // REQ-1940: sort and group are the shared list mechanism.
  const fnColumns: ListColumn<TrackedFunction>[] = [
    { key: "name", label: t("commandsPage.colName"), sortValue: (f) => f.name },
    {
      key: "source",
      label: t("commandsPage.colSource"),
      sortValue: (f) => f.sourceId,
      groupValue: (f) => f.sourceId,
    },
    {
      key: "domain",
      label: t("commandsPage.colDomain"),
      sortValue: (f) => f.domainId || t("commandsPage.dash"),
      groupValue: (f) => f.domainId || t("commandsPage.dash"),
    },
    {
      key: "function",
      label: t("commandsPage.colFunction"),
      sortValue: (f) => `${f.schemaName}.${f.functionName}`,
    },
    {
      key: "returns",
      label: t("commandsPage.colReturns"),
      sortValue: (f) => returnsCell(f, t("commandsPage.dash")),
      groupValue: (f) => returnsCell(f, t("commandsPage.dash")),
    },
    { key: "args", label: t("commandsPage.colArgs"), sortValue: (f) => f.arguments.length },
    {
      key: "visibleTo",
      label: t("commandsPage.colVisibleTo"),
      sortValue: (f) => f.visibleTo.join(", ") || t("restrictedToCell.noRole"),
    },
  ];
  const whColumns: ListColumn<TrackedWebhook>[] = [
    { key: "name", label: t("commandsPage.colName"), sortValue: (w) => w.name },
    {
      key: "status",
      label: t("commandsPage.colStatus"),
      sortValue: (w) =>
        w.approved === false ? t("commandsPage.statusPending") : t("commandsPage.statusApproved"),
      groupValue: (w) =>
        w.approved === false ? t("commandsPage.statusPending") : t("commandsPage.statusApproved"),
    },
    {
      key: "domain",
      label: t("commandsPage.colDomain"),
      sortValue: (w) => w.domainId || t("commandsPage.dash"),
      groupValue: (w) => w.domainId || t("commandsPage.dash"),
    },
    { key: "url", label: t("commandsPage.colUrl"), sortValue: (w) => w.url },
    {
      key: "method",
      label: t("commandsPage.colMethod"),
      sortValue: (w) => w.method,
      groupValue: (w) => w.method,
    },
    { key: "timeout", label: t("commandsPage.colTimeout"), sortValue: (w) => w.timeoutMs },
    {
      key: "returns",
      label: t("commandsPage.colReturns"),
      sortValue: (w) =>
        w.returns || t("commandsPage.inlineReturns", { count: w.inlineReturnType.length }),
      groupValue: (w) =>
        w.returns || t("commandsPage.inlineReturns", { count: w.inlineReturnType.length }),
    },
    { key: "args", label: t("commandsPage.colArgs"), sortValue: (w) => w.arguments.length },
    {
      key: "visibleTo",
      label: t("commandsPage.colVisibleTo"),
      sortValue: (w) => w.visibleTo.join(", ") || t("restrictedToCell.noRole"),
    },
  ];
  const fnSortGroup = useListSortGroup(filteredFunctions, fnColumns, "commands-fn");
  const whSortGroup = useListSortGroup(filteredWebhooks, whColumns, "commands-wh");

  // What the right-hand panel shows: the short step that creates a command, or the selected
  // command -- being edited, or read. A command is run through its Query it line (REQ-1159,
  // amended 2026-11-27).
  const selectedFn =
    opened?.kind === "function" ? (functions.find((f) => f.name === opened.name) ?? null) : null;
  const selectedWh =
    opened?.kind === "webhook" ? (webhooks.find((w) => w.name === opened.name) ?? null) : null;
  const selectedAgent =
    opened?.kind === "agent" ? (agents.find((a) => a.name === opened.name) ?? null) : null;
  const panelBody: React.ReactNode =
    newAgent !== null ? (
      <AgentCreate
        start={newAgent}
        taken={new Set(agents.map((a) => a.name))}
        type={typeField("agent")}
        choices={agentChoices}
        onCreated={async (name) => {
          await load();
          setNewAgent(null);
          openCommand("agent", name);
        }}
        onCancel={() => setNewAgent(null)}
      />
    ) : showForm && !editingName ? (
      <Card component="form" id="commands-form" withBorder onSubmit={handleSave}>
        <Stack gap="sm">
          <FormLayout>
            <FormIdentifiers>
              <FormField size="medium">
                <TextInput
                  label={t("commandsPage.nameLabel")}
                  required
                  value={form.name}
                  onChange={(e) => setForm({ ...form, name: e.target.value })}
                  placeholder={t("commandsPage.namePlaceholder")}
                  // REQ-1986: a source read's name is its operation's, filled in when it is chosen.
                  readOnly={isSourceRead(availableFunctions, form.functionName)}
                  data-testid="command-name-input"
                />
              </FormField>
            </FormIdentifiers>
            {typeField(form.actionType)}
          </FormLayout>
          {/* Only what a command needs in order to exist; the rest is set in the edit form
            the new command opens in. */}
          <CommandFormFields {...formFieldsProps} essential />
          <FormFooter
            panel
            submit
            form="commands-form"
            saving={saving}
            onCancel={handleCancel}
            saveProps={{ "data-testid": "commands-save" }}
          />
        </Stack>
      </Card>
    ) : selectedFn ? (
      ((fn: TrackedFunction) =>
        editingName === fn.name ? (
          <Stack component="form" id="commands-form" gap="sm" onSubmit={handleSave}>
            <CommandSectionTabs value={fnSection} onChange={setFnSection} />
            {fnSection === "bindings" ? (
              <CommandBindingsFields
                name={form.name}
                bindings={form.languageBindings}
                returned={returnedColumns({ ...fn, outputColumns: form.outputColumns })}
                onChange={(languageBindings) => setForm({ ...form, languageBindings })}
              />
            ) : fnSection === "columns" ? (
              <CommandColumnsFields
                columns={form.outputColumns}
                onChange={(outputColumns) => setForm({ ...form, outputColumns })}
                roleOptions={formFieldsProps.roleOptions}
              />
            ) : (
              <>
                <CommandFormFields {...formFieldsProps} />
                {hintsOfForm}
              </>
            )}
            <FormFooter panel submit form="commands-form" saving={saving} onCancel={handleCancel} />
          </Stack>
        ) : fn.system && grantEdit?.name === fn.name ? (
          <Stack component="form" id="commands-grant-form" gap="sm" onSubmit={handleGrantSave}>
            <FormLayout>
              <FormField size="medium">
                <MultiSelect
                  label={t("commandFormFields.visibleTo")}
                  options={formFieldsProps.roleOptions}
                  value={grantEdit.roles}
                  onChange={(roles) => setGrantEdit({ name: fn.name, roles })}
                />
              </FormField>
            </FormLayout>
            <Text size="sm" c="dimmed" data-testid="command-grant-default">
              {t("commandsPage.grantDefault", {
                roles: (fn.defaultVisibleTo ?? []).join(", ") || t("restrictedToCell.noRole"),
              })}
            </Text>
            <FormFooter
              panel
              submit
              form="commands-grant-form"
              saving={saving}
              onCancel={() => setGrantEdit(null)}
              saveProps={{ "data-testid": "command-grant-save" }}
            />
          </Stack>
        ) : (
          <>
            <Stack gap="sm">
              <CommandSectionTabs value={fnSection} onChange={setFnSection} />
              {fnSection === "bindings" ? (
                <CommandBindingsRead name={fn.name} bindings={fn.languageBindings ?? {}} />
              ) : fnSection === "columns" ? (
                <CommandColumnsRead
                  name={fn.name}
                  columns={fn.outputColumns ?? []}
                  roles={roles}
                  column={columnParam}
                />
              ) : (
                <>
                  <CommandQueryLinks call={fn} actingRole={actingRoles} tables={tables} />
                  <FunctionRead
                    fn={fn}
                    roles={roles}
                    productNames={(fn.productIds ?? []).map(
                      (id) => dataProducts.find((dp) => dp.id === id)?.name ?? id,
                    )}
                    entered={enteredFieldsOf(
                      fn.implKind ?? "",
                      sources.find((s) => s.id === fn.sourceId),
                    )}
                  />
                </>
              )}
              {fn.system && (
                <Text size="sm" c="dimmed" data-testid="command-system-note">
                  {t("commandsPage.systemNote")}
                </Text>
              )}
              {fn.system && fn.grantOverridden && (
                <Text size="sm" c="dimmed" data-testid="command-grant-default">
                  {t("commandsPage.grantDefault", {
                    roles: (fn.defaultVisibleTo ?? []).join(", ") || t("restrictedToCell.noRole"),
                  })}
                </Text>
              )}
              <PanelActions>
                <Group gap="sm" wrap="nowrap">
                  {/* REQ-1008 (amended 2026-12-02): a system command's grant is edited here, as any
                    command's is; its definition is Provisa's, never edited. */}
                  {mayAuthor && fn.system && (
                    <ActionIcon
                      aria-label={t("commandsPage.editGrantAria", { name: fn.name })}
                      onClick={(e) => {
                        e.stopPropagation();
                        setGrantEdit({ name: fn.name, roles: [...fn.visibleTo] });
                      }}
                    >
                      <Pencil size={14} />
                    </ActionIcon>
                  )}
                  {mayAuthor && fn.system && fn.grantOverridden && (
                    <Button
                      data-changes="true"
                      data-testid={`command-grant-reset-${fn.name}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        void handleGrantReset(fn.name);
                      }}
                    >
                      {t("commandsPage.useDefaultGrant")}
                    </Button>
                  )}
                  {mayAuthor && !fn.system && (
                    <ActionIcon
                      data-changes="false"
                      aria-label={t("commandsPage.editAria", { name: fn.name })}
                      onClick={(e) => {
                        e.stopPropagation();
                        handleEdit("function", fn.name);
                      }}
                    >
                      <Pencil size={14} />
                    </ActionIcon>
                  )}
                  {mayAuthor && !fn.system && (
                    <PanelDuplicate
                      name={fn.name}
                      onDuplicate={() => handleDuplicate("function", fn.name)}
                      testId="command-duplicate-fn"
                    />
                  )}
                  {/* REQ-2198: resolves once the list is read again without it. */}
                  {mayAuthor && !fn.system && (
                    <PanelDelete
                      itemKey={`fn:${fn.name}`}
                      title={t("commandsPage.deleteFunctionTitle", { name: fn.name })}
                      consequence={t("commandsPage.deleteFunctionConsequence")}
                      ariaLabel={t("commandsPage.deleteFunctionAria", { name: fn.name })}
                      testId={`command-delete-fn-${fn.name}`}
                      onDelete={async () => {
                        await deleteFunction(fn.name);
                        await load();
                        detail.close({ only: commandId("function", fn.name) });
                      }}
                    />
                  )}
                </Group>
              </PanelActions>
            </Stack>
          </>
        ))(selectedFn)
    ) : selectedWh ? (
      ((wh: TrackedWebhook) =>
        editingName === wh.name ? (
          <Stack component="form" id="commands-form" gap="sm" onSubmit={handleSave}>
            <CommandFormFields {...formFieldsProps} />
            {hintsOfForm}
            <FormFooter panel submit form="commands-form" saving={saving} onCancel={handleCancel} />
          </Stack>
        ) : (
          <>
            <Stack gap="sm">
              {wh.approved === false && (
                <Alert color="yellow" data-testid={`webhook-pending-${wh.name}`}>
                  {t("commandsPage.webhookPendingHint")}
                </Alert>
              )}
              <CommandQueryLinks call={wh} actingRole={actingRoles} tables={tables} />
              <WebhookRead wh={wh} roles={roles} />
              <PanelActions>
                <Group gap="sm" wrap="nowrap">
                  {mayAuthor && (
                    <ActionIcon
                      data-changes="false"
                      aria-label={t("commandsPage.editAria", { name: wh.name })}
                      onClick={(e) => {
                        e.stopPropagation();
                        handleEdit("webhook", wh.name);
                      }}
                    >
                      <Pencil size={14} />
                    </ActionIcon>
                  )}
                  {mayAuthor && (
                    <PanelDuplicate
                      name={wh.name}
                      onDuplicate={() => handleDuplicate("webhook", wh.name)}
                      testId="command-duplicate-wh"
                    />
                  )}
                  {/* REQ-2198: resolves once the list is read again without it. */}
                  {mayAuthor && (
                    <PanelDelete
                      itemKey={`wh:${wh.name}`}
                      title={t("commandsPage.deleteWebhookTitle", { name: wh.name })}
                      consequence={t("commandsPage.deleteWebhookConsequence")}
                      ariaLabel={t("commandsPage.deleteWebhookAria", { name: wh.name })}
                      testId={`command-delete-wh-${wh.name}`}
                      onDelete={async () => {
                        await deleteWebhook(wh.name);
                        await load();
                        detail.close({ only: commandId("webhook", wh.name) });
                      }}
                    />
                  )}
                </Group>
              </PanelActions>
            </Stack>
          </>
        ))(selectedWh)
    ) : selectedAgent ? (
      <AgentPanel
        key={selectedAgent.name}
        agent={selectedAgent}
        editing={editingAgent === selectedAgent.name && !selectedAgent.shipped}
        onEditing={(editing) => setEditingAgent(editing ? selectedAgent.name : null)}
        section={(detail.tab ?? "command") as AgentSection}
        onSection={detail.setTab}
        choices={agentChoices}
        mayChat={mayChat}
        onSaved={async () => void (await load())}
        onDuplicate={() =>
          setNewAgent({
            ...(selectedAgent.shipped ? copyOf(selectedAgent) : draftOf(selectedAgent)),
            name: `${selectedAgent.name}_copy`,
            roles: [],
          })
        }
        onDeleted={async () => {
          await load();
          detail.close({ only: commandId("agent", selectedAgent.name) });
        }}
      />
    ) : null;
  const panelIsReadOnly =
    !showForm && editingName === null && newAgent === null && editingAgent === null;
  const panelTitle =
    newAgent !== null || (showForm && !editingName)
      ? t("commandsPage.panelNewCommand")
      : (selectedFn?.name ?? selectedWh?.name ?? selectedAgent?.name ?? "");
  const closePanel = () => {
    if (showForm || editingName) handleCancel();
    setNewAgent(null);
    setEditingAgent(null);
    detail.close();
  };

  if (loading) return <PageLoading message={t("commandsPage.loading")} />;

  return (
    <div className="page page-sticky-head">
      <div className="page-header">
        <FilterLine
          filter={
            <FilterInput
              value={cmdSearch}
              onChange={(v) => {
                setCmdSearch(v);
              }}
              placeholder={t("commandsPage.filterPlaceholder")}
            />
          }
          counts={
            <CountStrip
              items={shownBy(commandRows, untyped)}
              status={{
                of: (c) => c.kind,
                values: typesHeld,
                active: typeShown,
                onSelect: setTypeShown,
              }}
              testId="commands-counts"
            />
          }
        />
        <PageActions>
          {(mayAuthor || mayDefineAgents) && panelIsReadOnly && (
            <PageCommand
              description={t("pageCommands.addCommand")}
              docs="commands/#authoring-a-command"
            >
              <CreateButton
                label={t("commandsPage.addCommand")}
                data-testid="commands-toggle-form"
                onClick={openCreate}
              />
            </PageCommand>
          )}
        </PageActions>
      </div>

      {error && (
        <Alert color="red" mb="md" data-testid="commands-error">
          {error}
        </Alert>
      )}

      <SplitPane
        outOfList={detail.outOfList}
        testId="commands-split"
        storageKey="provisa.commands.detailWidth"
        title={panelTitle}
        onClose={closePanel}
        // Escape closes a command that is only being looked at; it never drops what is being typed.
        closeOnEscape={panelIsReadOnly}
        labels={{
          panel: t("commandsPage.detailPanel"),
          resize: t("commandsPage.resizeDetail"),
          expand: t("commandsPage.expandDetail"),
          restore: t("commandsPage.restoreDetail"),
          close: t("commandsPage.closeDetail"),
          backToList: t("commandsPage.backToList"),
        }}
        list={
          // Each list is the pane's own child: it scrolls sideways under the panel's edge,
          // where a wrapper would let it hang out from under it.
          <>
            {showsType("function") && (
              <>
                <Title order={3} mb="sm">
                  {t("commandsPage.dbFunctionsHeading")}
                </Title>
                <ListTable minWidth={720} testId="commands-functions-list">
                  <ListHead
                    sortGroup={fnSortGroup}
                    columns={[
                      { col: "name" },
                      { col: "source" },
                      { col: "domain" },
                      // The columns of detail give way, first to last, when the detail panel leaves
                      // the list too little room.
                      { col: "function", hide: 4 },
                      { col: "returns", hide: 2 },
                      { col: "args", hide: 1 },
                      { col: "visibleTo", hide: 3 },
                    ]}
                  />
                  <Table.Tbody>
                    {filteredFunctions.length === 0 && (
                      <ListEmpty colSpan={7} testId="commands-functions-empty">
                        {/* A list a filter emptied says so, never that nothing is registered. */}
                        {functions.length === 0
                          ? t("commandsPage.noFunctions")
                          : t("commandsPage.noFunctionsMatch")}
                      </ListEmpty>
                    )}
                    <ListItems
                      state={fnSortGroup}
                      colSpan={7}
                      rowKey={(fn) => `fn:${fn.name}`}
                      render={(fn) => {
                        const isExpanded = selectedFn?.name === fn.name;
                        const isEditing = editingName === fn.name;
                        return (
                          <React.Fragment key={fn.name}>
                            <ListRow
                              testId={`commands-fn-row-${fn.name}`}
                              selected={isExpanded}
                              onClick={() => {
                                openCommand("function", isExpanded ? null : fn.name);
                                if (isEditing) setEditingName(null);
                              }}
                            >
                              <Table.Td>
                                <Group gap="xs" wrap="wrap">
                                  {fn.name}
                                  {fn.system && (
                                    <Badge
                                      size="sm"
                                      variant="light"
                                      color="gray"
                                      data-testid={`commands-fn-system-${fn.name}`}
                                    >
                                      {t("commandsPage.system")}
                                    </Badge>
                                  )}
                                  <TagControl objectType="command" commandName={fn.name} />
                                </Group>
                              </Table.Td>
                              <Table.Td>{entityName("source", fn.sourceId)}</Table.Td>
                              <Table.Td>
                                {entityName("domain", fn.domainId) ?? t("commandsPage.dash")}
                              </Table.Td>
                              <Table.Td>
                                {fn.schemaName}.{fn.functionName}
                              </Table.Td>
                              <Table.Td
                                data-testid={`commands-fn-returns-${fn.name}`}
                                title={returnsTitle(fn)}
                              >
                                {returnsCell(fn, t("commandsPage.dash"))}
                              </Table.Td>
                              <Table.Td>{fn.arguments.length}</Table.Td>
                              <Table.Td>
                                <RestrictedToCell
                                  entries={fn.visibleTo}
                                  roles={roles}
                                  testId={`commands-fn-restricted-${fn.name}`}
                                />
                              </Table.Td>
                            </ListRow>
                          </React.Fragment>
                        );
                      }}
                    />
                  </Table.Tbody>
                </ListTable>
                <ListPager state={fnSortGroup} />
              </>
            )}
            {showsType("webhook") && (
              <>
                <Title order={3} mt="md">
                  {t("commandsPage.webhooksHeading")}
                </Title>
                <ListTable minWidth={720} testId="commands-webhooks-list">
                  <ListHead
                    sortGroup={whSortGroup}
                    columns={[
                      { col: "name" },
                      { col: "status" },
                      { col: "domain" },
                      { col: "url", hide: 6 },
                      { col: "method", hide: 3 },
                      { col: "timeout", hide: 4 },
                      { col: "returns", hide: 2 },
                      { col: "args", hide: 1 },
                      { col: "visibleTo", hide: 5 },
                    ]}
                  />
                  <Table.Tbody>
                    {filteredWebhooks.length === 0 && (
                      <ListEmpty colSpan={9} testId="commands-webhooks-empty">
                        {webhooks.length === 0
                          ? t("commandsPage.noWebhooks")
                          : t("commandsPage.noWebhooksMatch")}
                      </ListEmpty>
                    )}
                    <ListItems
                      state={whSortGroup}
                      colSpan={9}
                      rowKey={(wh) => `wh:${wh.name}`}
                      render={(wh) => {
                        const isExpanded = selectedWh?.name === wh.name;
                        const isEditing = editingName === wh.name;
                        return (
                          <React.Fragment key={wh.name}>
                            <ListRow
                              testId={`commands-wh-row-${wh.name}`}
                              selected={isExpanded}
                              onClick={() => {
                                openCommand("webhook", isExpanded ? null : wh.name);
                                if (isEditing) setEditingName(null);
                              }}
                            >
                              <Table.Td>
                                <Group gap="xs" wrap="wrap">
                                  {wh.name}
                                  <TagControl objectType="command" commandName={wh.name} />
                                </Group>
                              </Table.Td>
                              <Table.Td>
                                <Badge
                                  size="sm"
                                  variant="light"
                                  color={wh.approved === false ? "yellow" : "green"}
                                  data-testid={`webhook-status-${wh.name}`}
                                >
                                  {wh.approved === false
                                    ? t("commandsPage.statusPending")
                                    : t("commandsPage.statusApproved")}
                                </Badge>
                              </Table.Td>
                              <Table.Td>
                                {entityName("domain", wh.domainId) ?? t("commandsPage.dash")}
                              </Table.Td>
                              <Table.Td>{wh.url}</Table.Td>
                              <Table.Td>{wh.method}</Table.Td>
                              <Table.Td>{wh.timeoutMs}ms</Table.Td>
                              <Table.Td>
                                {wh.returns ||
                                  t("commandsPage.inlineReturns", {
                                    count: wh.inlineReturnType.length,
                                  })}
                              </Table.Td>
                              <Table.Td>{wh.arguments.length}</Table.Td>
                              <Table.Td>
                                <RestrictedToCell
                                  entries={wh.visibleTo}
                                  roles={roles}
                                  testId={`commands-wh-restricted-${wh.name}`}
                                />
                              </Table.Td>
                            </ListRow>
                          </React.Fragment>
                        );
                      }}
                    />
                  </Table.Tbody>
                </ListTable>
                <ListPager state={whSortGroup} />
              </>
            )}
            {mayDefineAgents && showsType("agent") && (
              <>
                <Title order={3} mt="md">
                  {t("agents.title")}
                </Title>
                <AgentCommandList
                  agents={agents.filter((a) => shownCommands.has(commandId("agent", a.name)))}
                  held={agents.length}
                  roles={roles}
                  selected={selectedAgent?.name ?? null}
                  onSelect={(name) => {
                    setEditingAgent(null);
                    openCommand("agent", selectedAgent?.name === name ? null : name);
                  }}
                  onCreate={() => setNewAgent(EMPTY_AGENT)}
                />
              </>
            )}
          </>
        }
      >
        {panelBody}
      </SplitPane>
    </div>
  );
}
