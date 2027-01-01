// Copyright (c) 2026 Kenneth Stott
// Canary: a132b62f-ffb6-41f5-bd78-07c2ad185615
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2054: the admin Triggers page -- every automatic run in one place. A trigger fires on a cron
// schedule, when a registered table changes, or on a table's error or quarantine event; it runs a
// webhook, a SQL statement or a command, as a role, or starts an agent for the person who saved it
// (REQ-2471). The list shows each with how its last run
// ended; a row's detail opens in the right-hand panel, where it is read, edited, enabled or
// disabled and deleted. What the page shows and edits is what the org's model declares.
// REQ-2282: under the triggers, the embedding of each natural_language column, which runs by itself.
// REQ-2054 (TRIGGER LOAD): between them, the load view of the triggers (TriggerLoad).

import { useEffect, useMemo, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import {
  ActionIcon,
  Alert,
  Badge,
  Group,
  Stack,
  Table,
  Text,
  TextInput,
  Textarea,
} from "@mantine/core";
import { PageLoading } from "../PageLoading";
import { Select } from "../Select";
import { Pencil, Power, PowerOff, Timer } from "lucide-react";
import { PageTitle } from "../PageTitle";
import { EmbeddedColumns } from "./EmbeddedColumns";
import { TriggerLoad } from "./TriggerLoad";
import { FilterInput } from "./FilterInput";
import { useRememberedDetail } from "../list/useDetailParam";
import { detailListOf, searchNarrowing, shownBy } from "../list/leftOut";
import { useUrlFilter } from "../list/useUrlFilter";
import { PanelDelete } from "../list/PanelDelete";
import { PanelDuplicate } from "../list/PanelDuplicate";
import { Tip } from "../Tip";
import {
  useScheduledTasks,
  useToggleScheduledTask,
  useCreateScheduledTask,
  useUpdateScheduledTask,
  useDeleteScheduledTask,
  useDeleteScheduledTasks,
  type CreateScheduledTaskInput,
} from "../../hooks/useAdminOpsQueries";
import { useRoles, useTables } from "../../hooks/useAdminQueries";
import { fetchAgents } from "../../api/agents";
import { fetchActions, type TrackedFunction, type TrackedWebhook } from "../../api/actions";
import type { ScheduledTask } from "../../api/admin";
import { DetailFields, type DetailField } from "../detail/DetailFields";
import { ListEmpty, ListHead, ListItems, ListPager, ListRow, ListTable } from "../list/ListTable";
import { PanelActions, SplitPane } from "../list/SplitPane";
import { useListSortGroup, type ListColumn } from "../list/useListSortGroup";
import { FormField, FormFooter, FormIdentifiers, FormLayout } from "../form/FormLayout";

import { useListSelection } from "../list/listSelection";
import { ListBulkBar } from "../list/ListBulkBar";
import { PageActions } from "../PageActions";
import { PageCommand } from "../PageCommand";
import { CreateButton } from "../CreateButton";
/** What a trigger a person makes runs: the text scan is Provisa's own, changed on its own page. */
type Kind = Exclude<ScheduledTask["kind"], "text_scan">;
type FiresOn = ScheduledTask["firesOn"];

/** A trigger's definition as the form holds it. */
interface TriggerForm {
  id: string;
  name: string;
  firesOn: FiresOn;
  cron: string;
  onTable: string | null;
  /** For a trigger on a table's event: error | quarantine. */
  onEvent: string;
  kind: Kind;
  webhookName: string;
  args: Record<string, string>;
  sql: string;
  command: string | null;
  agent: string | null;
  role: string | null;
}

const EMPTY: TriggerForm = {
  id: "",
  name: "",
  firesOn: "schedule",
  cron: "",
  onTable: null,
  onEvent: "error",
  kind: "webhook",
  webhookName: "",
  args: {},
  sql: "",
  command: null,
  agent: null,
  role: null,
};

/** The form for a trigger that exists: its definition, as the list read it. */
function formOf(task: ScheduledTask & { kind: Kind }, webhooks: TrackedWebhook[]): TriggerForm {
  return {
    ...EMPTY,
    id: task.id,
    name: task.name,
    firesOn: task.firesOn,
    cron: task.cronExpression ?? "",
    onTable: task.onTable,
    onEvent: task.firesOn === "event" ? (task.onEvent ?? "error") : "error",
    kind: task.kind,
    // The list carries a webhook trigger's URL; its webhook is the one registered at that URL.
    webhookName: webhooks.find((w) => w.url === task.webhookUrl)?.name ?? "",
    sql: task.sql ?? "",
    command: task.command,
    agent: task.agent,
    role: task.role,
  };
}

/** What the form says, as the create and update mutations take it. */
function inputOf(form: TriggerForm): CreateScheduledTaskInput {
  const when =
    form.firesOn === "schedule"
      ? { cron: form.cron.trim() }
      : {
          onTable: form.onTable ?? undefined,
          onEvent: form.firesOn === "change" ? "change" : form.onEvent,
        };
  const base = { id: form.id.trim(), name: form.name.trim(), ...when, kind: form.kind };
  if (form.kind === "webhook")
    return {
      ...base,
      webhookName: form.webhookName,
      argsJson: Object.keys(form.args).length ? JSON.stringify(form.args) : undefined,
    };
  if (form.kind === "agent") return { ...base, agent: form.agent ?? undefined };
  if (form.kind === "sql") return { ...base, sql: form.sql.trim(), role: form.role ?? undefined };
  return { ...base, command: form.command ?? undefined, role: form.role ?? undefined };
}

/** REQ-2277: the object management anatomy -- the header (title, filter, Add), the list, and a row
 * opening the trigger's panel (?trigger=<id>), read, edited, duplicated or deleted there. */
export function ScheduledTasks({ title }: { title: string }) {
  const { t } = useTranslation();
  const { scheduledTasks: tasks, loading, refetch: refetchTasks } = useScheduledTasks();
  const { toggleScheduledTask } = useToggleScheduledTask();
  const { createScheduledTask } = useCreateScheduledTask();
  const { updateScheduledTask } = useUpdateScheduledTask();
  const { deleteScheduledTask } = useDeleteScheduledTask();
  const { roles } = useRoles();
  const { tables } = useTables({ inPage: true, columns: false });

  const [webhooks, setWebhooks] = useState<TrackedWebhook[]>([]);
  const [commands, setCommands] = useState<TrackedFunction[]>([]);
  const [agents, setAgents] = useState<string[]>([]);
  const [actionsError, setActionsError] = useState("");
  useEffect(() => {
    fetchActions()
      .then((a) => {
        setWebhooks(a.webhooks);
        setCommands(a.functions);
      })
      .catch((e: unknown) =>
        setActionsError(
          t("scheduledTasks.actionsLoadFailed", {
            error: e instanceof Error ? e.message : String(e),
          }),
        ),
      );
  }, [t]);

  const [search, setSearch] = useUrlFilter();
  const kindLabel = (kind: ScheduledTask["kind"]) =>
    kind === "text_scan"
      ? t("scheduledTasks.kindTextScan")
      : kind === "webhook"
        ? t("scheduledTasks.kindWebhook")
        : kind === "sql"
          ? t("scheduledTasks.kindSql")
          : kind === "agent"
            ? t("scheduledTasks.kindAgent")
            : t("scheduledTasks.kindCommand");
  const eventLabel = (event: string | null) =>
    event === "quarantine"
      ? t("scheduledTasks.eventQuarantine")
      : event === "error"
        ? t("scheduledTasks.eventError")
        : t("scheduledTasks.eventChange");
  const nameOf = (task: ScheduledTask) =>
    task.kind === "text_scan" ? t("scheduledTasks.textScanName") : task.name;
  const firesLabel = (task: ScheduledTask) =>
    task.everyMinutes !== null
      ? t("scheduledTasks.everyMinutes", { minutes: task.everyMinutes })
      : task.firesOn === "schedule"
        ? (task.cronExpression ?? "")
        : t("scheduledTasks.firesOnTable", {
            table: task.onTable,
            event: eventLabel(task.onEvent),
          });
  const targetOf = (task: ScheduledTask) =>
    task.kind === "sql"
      ? task.sql
      : task.kind === "command"
        ? task.command
        : task.kind === "agent"
          ? task.agent
          : task.kind === "text_scan"
            ? null
            : task.webhookUrl;
  const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : null);
  const outcomeLabel = (outcome: string) =>
    outcome === "succeeded"
      ? t("scheduledTasks.outcomeSucceeded")
      : outcome === "refused"
        ? t("scheduledTasks.outcomeRefused")
        : t("scheduledTasks.outcomeFailed");
  // REQ-2277 rule 9: a trigger is open only while the search shows its row.
  const searchNarrowed = searchNarrowing<ScheduledTask>(
    t,
    search,
    () => setSearch(""),
    // Every text a task's row shows, and its id.
    (task) => [
      nameOf(task),
      task.id,
      firesLabel(task),
      kindLabel(task.kind),
      targetOf(task) || t("scheduledTasks.noTarget"),
      task.role ?? t("scheduledTasks.noTarget"),
      task.enabled ? t("scheduledTasks.enabled") : t("scheduledTasks.disabled"),
      when(task.lastRunAt) ?? t("scheduledTasks.never"),
      task.lastOutcome === null ? "" : outcomeLabel(task.lastOutcome),
      when(task.nextRunAt) ?? t("scheduledTasks.noNextRun"),
    ],
  );
  const detail = useRememberedDetail(
    "triggers",
    detailListOf(t, loading ? null : tasks, (task) => task.id, nameOf, [searchNarrowed]),
  );
  const selectedId = detail.id;
  // What the panel shows: the selected trigger, read or being edited, or a new one being made.
  const [mode, setMode] = useState<"read" | "edit" | "create">("read");
  const [form, setForm] = useState<TriggerForm>(EMPTY);
  const [formMsg, setFormMsg] = useState("");
  // The agents the person may use, read once a trigger is to start one.
  const startsAgent = form.kind === "agent";
  useEffect(() => {
    if (!startsAgent) return;
    fetchAgents()
      .then((offers) => setAgents(offers.map((a) => a.name)))
      .catch((e: unknown) =>
        setActionsError(
          t("scheduledTasks.agentsLoadFailed", {
            error: e instanceof Error ? e.message : String(e),
          }),
        ),
      );
  }, [startsAgent, t]);
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState("");

  const selected = tasks.find((task) => task.id === selectedId) ?? null;
  const tableNames = useMemo(
    () => tables.map((tb) => `${tb.sourceId}.${tb.schemaName}.${tb.tableName}`).sort(),
    [tables],
  );

  const outcomeBadge = (outcome: string | null) =>
    outcome === null ? null : (
      <Badge
        variant="light"
        color={outcome === "succeeded" ? "green" : outcome === "refused" ? "yellow" : "red"}
      >
        {outcomeLabel(outcome)}
      </Badge>
    );

  const columns: ListColumn<ScheduledTask>[] = [
    { key: "name", label: t("scheduledTasks.colName"), sortValue: nameOf },
    {
      key: "fires",
      label: t("scheduledTasks.colFires"),
      sortValue: (k) => firesLabel(k),
      groupValue: (k) =>
        k.firesOn === "schedule"
          ? t("scheduledTasks.firesSchedule")
          : k.firesOn === "change"
            ? t("scheduledTasks.firesChange")
            : t("scheduledTasks.firesEvent"),
    },
    {
      key: "runs",
      label: t("scheduledTasks.colRuns"),
      sortValue: (k) => kindLabel(k.kind),
      groupValue: (k) => kindLabel(k.kind),
    },
    {
      key: "role",
      label: t("scheduledTasks.colRole"),
      sortValue: (k) => k.role ?? "",
      groupValue: (k) => k.role ?? "",
    },
    {
      key: "enabled",
      label: t("scheduledTasks.colEnabled"),
      sortValue: (k) => (k.enabled ? 1 : 0),
      groupValue: (k) => (k.enabled ? t("scheduledTasks.enabled") : t("scheduledTasks.disabled")),
    },
    { key: "lastRun", label: t("scheduledTasks.colLastRun"), sortValue: (k) => k.lastRunAt ?? "" },
    { key: "nextRun", label: t("scheduledTasks.colNextRun"), sortValue: (k) => k.nextRunAt ?? "" },
  ];
  const shownTasks = shownBy(tasks, [searchNarrowed]);
  const sortGroup = useListSortGroup(shownTasks, columns, "scheduled-tasks");
  // REQ-2240: scheduled tasks selected and deleted together, each named by its name.
  // The text scan is nobody's to delete, so its row offers no box.
  const shownTaskIds = useMemo(
    () => shownTasks.filter((task) => task.kind !== "text_scan").map((task) => task.id),
    [shownTasks],
  );
  const selection = useListSelection(shownTaskIds);
  const deleteScheduledTasks = useDeleteScheduledTasks();

  // A trigger's toggle or delete: the server's refusal, or the error it raised, is said above the list.
  const listAction = async (
    id: string,
    run: () => Promise<{ success: boolean; message: string }>,
  ): Promise<boolean> => {
    setBusy(id);
    setActionMsg("");
    try {
      const result = await run();
      if (!result.success) setActionMsg(result.message);
      return result.success;
    } catch (e) {
      setActionMsg(e instanceof Error ? e.message : String(e));
      return false;
    } finally {
      setBusy(null);
    }
  };

  const openCreate = () => {
    detail.close();
    setForm(EMPTY);
    setFormMsg("");
    setMode("create");
  };
  // Duplicate, from a trigger's panel head: the create form filled with the trigger's schedule or
  // event and what it runs, under "<id>-copy" (editable; an id that exists is refused on save by
  // the create). The list holds no webhook arguments and no credential, so none is copied (the
  // edit form starts them empty as well).
  const openDuplicate = (task: ScheduledTask & { kind: Kind }) => {
    detail.close();
    setForm({ ...formOf(task, webhooks), id: `${task.id}-copy`, name: `${task.name}-copy` });
    setFormMsg("");
    setMode("create");
  };
  const openEdit = (task: ScheduledTask & { kind: Kind }) => {
    setForm(formOf(task, webhooks));
    setFormMsg("");
    setMode("edit");
  };
  const cancel = () => {
    setFormMsg("");
    setMode("read");
  };
  const closePanel = () => {
    detail.close();
    cancel();
  };

  const refusal = (f: TriggerForm): string | null => {
    if (!f.id.trim() || !f.name.trim()) return t("scheduledTasks.validationRequired");
    if (f.firesOn === "schedule" && !f.cron.trim())
      return t("scheduledTasks.validationCronRequired");
    if (f.firesOn !== "schedule" && !f.onTable) return t("scheduledTasks.validationTableRequired");
    if (f.kind === "webhook" && !f.webhookName)
      return t("scheduledTasks.validationWebhookRequired");
    if (f.kind === "sql" && !f.sql.trim()) return t("scheduledTasks.validationSqlRequired");
    if (f.kind === "command" && !f.command) return t("scheduledTasks.validationCommandRequired");
    if (f.kind === "agent" && !f.agent) return t("scheduledTasks.validationAgentRequired");
    if ((f.kind === "sql" || f.kind === "command") && !f.role)
      return t("scheduledTasks.validationRoleRequired");
    return null;
  };

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    const refused = refusal(form);
    if (refused) {
      setFormMsg(refused);
      return;
    }
    setSaving(true);
    setFormMsg("");
    try {
      const input = inputOf(form);
      const result =
        mode === "create" ? await createScheduledTask(input) : await updateScheduledTask(input);
      if (!result.success) {
        setFormMsg(result.message);
        return;
      }
      detail.open(input.id);
      setMode("read");
    } catch (err) {
      setFormMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const selectedWebhook = webhooks.find((w) => w.name === form.webhookName) ?? null;
  const formFields = (
    <FormLayout>
      <FormIdentifiers>
        <FormField size="medium">
          <TextInput
            label={t("scheduledTasks.idLabel")}
            value={form.id}
            onChange={(e) => setForm({ ...form, id: e.currentTarget.value })}
            placeholder={t("scheduledTasks.idPlaceholder")}
            // A trigger is known by its id: it is set when the trigger is made.
            disabled={mode === "edit"}
          />
        </FormField>
        <FormField size="medium">
          <TextInput
            label={t("scheduledTasks.nameLabel")}
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.currentTarget.value })}
            placeholder={t("scheduledTasks.namePlaceholder")}
          />
        </FormField>
      </FormIdentifiers>
      <FormField size="medium">
        <Select
          label={t("scheduledTasks.firesOnLabel")}
          aria-label={t("scheduledTasks.firesOnLabel")}
          data={[
            { value: "schedule", label: t("scheduledTasks.firesSchedule") },
            { value: "change", label: t("scheduledTasks.firesChange") },
            { value: "event", label: t("scheduledTasks.firesEvent") },
          ]}
          value={form.firesOn}
          onChange={(v) => setForm({ ...form, firesOn: (v as FiresOn) ?? "schedule" })}
          allowDeselect={false}
          data-testid="scheduled-task-fires-on"
        />
      </FormField>
      {form.firesOn === "schedule" ? (
        <FormField size="medium">
          <TextInput
            label={t("scheduledTasks.cronLabel")}
            value={form.cron}
            onChange={(e) => setForm({ ...form, cron: e.currentTarget.value })}
            placeholder={t("scheduledTasks.cronPlaceholder")}
          />
        </FormField>
      ) : (
        <>
          <FormField size="long">
            <Select
              label={t("scheduledTasks.tableLabel")}
              aria-label={t("scheduledTasks.tableLabel")}
              data={tableNames}
              value={form.onTable}
              onChange={(v) => setForm({ ...form, onTable: v })}
              searchable
              data-testid="scheduled-task-table"
            />
          </FormField>
          {form.firesOn === "event" && (
            <FormField size="medium">
              <Select
                label={t("scheduledTasks.eventLabel")}
                aria-label={t("scheduledTasks.eventLabel")}
                data={[
                  { value: "error", label: t("scheduledTasks.eventError") },
                  { value: "quarantine", label: t("scheduledTasks.eventQuarantine") },
                ]}
                value={form.onEvent}
                onChange={(v) => setForm({ ...form, onEvent: v ?? "error" })}
                allowDeselect={false}
              />
            </FormField>
          )}
        </>
      )}
      <FormField size="medium">
        <Select
          label={t("scheduledTasks.kindLabel")}
          aria-label={t("scheduledTasks.kindLabel")}
          data={[
            { value: "webhook", label: t("scheduledTasks.kindWebhook") },
            { value: "sql", label: t("scheduledTasks.kindSql") },
            { value: "command", label: t("scheduledTasks.kindCommand") },
            { value: "agent", label: t("scheduledTasks.kindAgent") },
          ]}
          value={form.kind}
          onChange={(v) => {
            setForm({ ...form, kind: (v as Kind) ?? "webhook" });
            setFormMsg("");
          }}
          allowDeselect={false}
        />
      </FormField>
      {form.kind === "webhook" && (
        <>
          <FormField size="medium">
            <Select
              label={t("scheduledTasks.webhookLabel")}
              placeholder={t("scheduledTasks.webhookPlaceholder")}
              data={webhooks.map((w) => ({ value: w.name, label: w.name }))}
              value={form.webhookName || null}
              onChange={(v) => setForm({ ...form, webhookName: v ?? "", args: {} })}
            />
          </FormField>
          {selectedWebhook?.arguments.map((arg) => (
            <FormField size="medium" key={arg.name}>
              <TextInput
                label={
                  <>
                    {arg.name}{" "}
                    <Text span c="dimmed" fz="xs">
                      ({arg.type})
                    </Text>
                  </>
                }
                value={form.args[arg.name] ?? ""}
                onChange={(e) =>
                  setForm({ ...form, args: { ...form.args, [arg.name]: e.currentTarget.value } })
                }
                placeholder={arg.type}
              />
            </FormField>
          ))}
        </>
      )}
      {form.kind === "sql" && (
        <FormField size="full" hint={t("scheduledTasks.sqlTokensHint")}>
          <Textarea
            label={t("scheduledTasks.sqlLabel")}
            aria-label={t("scheduledTasks.sqlLabel")}
            value={form.sql}
            onChange={(e) => setForm({ ...form, sql: e.currentTarget.value })}
            placeholder={t("scheduledTasks.sqlPlaceholder")}
            rows={4}
            styles={{ input: { fontFamily: "monospace" } }}
          />
        </FormField>
      )}
      {form.kind === "command" && (
        <FormField size="medium" hint={t("scheduledTasks.commandHint")}>
          <Select
            label={t("scheduledTasks.commandLabel")}
            aria-label={t("scheduledTasks.commandLabel")}
            placeholder={t("scheduledTasks.commandPlaceholder")}
            data={commands.map((c) => c.name)}
            value={form.command}
            onChange={(v) => setForm({ ...form, command: v })}
            searchable
            data-testid="scheduled-task-command"
          />
        </FormField>
      )}
      {form.kind === "agent" && (
        <FormField size="medium" hint={t("scheduledTasks.agentHint")}>
          <Select
            label={t("scheduledTasks.agentLabel")}
            aria-label={t("scheduledTasks.agentLabel")}
            placeholder={t("scheduledTasks.agentPlaceholder")}
            data={agents}
            value={form.agent}
            onChange={(v) => setForm({ ...form, agent: v })}
            searchable
            data-testid="scheduled-task-agent"
          />
        </FormField>
      )}
      {(form.kind === "sql" || form.kind === "command") && (
        <FormField size="medium">
          <Select
            label={t("scheduledTasks.roleLabel")}
            aria-label={t("scheduledTasks.roleLabel")}
            data={roles.map((r) => r.id)}
            value={form.role}
            onChange={(v) => setForm({ ...form, role: v })}
            data-testid="scheduled-task-role"
          />
        </FormField>
      )}
      {formMsg && (
        <FormField size="full">
          <Text c="red" fz="sm" data-testid="scheduled-tasks-form-error">
            {formMsg}
          </Text>
        </FormField>
      )}
    </FormLayout>
  );

  const readFields = (task: ScheduledTask): DetailField[] => [
    { label: t("scheduledTasks.idLabel"), value: task.id },
    { label: t("scheduledTasks.nameLabel"), value: nameOf(task) },
    {
      label: t("scheduledTasks.firesOnLabel"),
      value:
        task.firesOn === "schedule"
          ? t("scheduledTasks.firesSchedule")
          : task.firesOn === "change"
            ? t("scheduledTasks.firesChange")
            : t("scheduledTasks.firesEvent"),
    },
    ...(task.firesOn === "schedule"
      ? [
          task.everyMinutes !== null
            ? { label: t("scheduledTasks.intervalLabel"), value: firesLabel(task) }
            : { label: t("scheduledTasks.cronLabel"), value: task.cronExpression },
        ]
      : [
          { label: t("scheduledTasks.tableLabel"), value: task.onTable },
          ...(task.firesOn === "event"
            ? [{ label: t("scheduledTasks.eventLabel"), value: eventLabel(task.onEvent) }]
            : []),
        ]),
    { label: t("scheduledTasks.kindLabel"), value: kindLabel(task.kind) },
    task.kind === "text_scan"
      ? {
          label: t("scheduledTasks.setInLabel"),
          value: (
            <Link to="/context/entities?tab=settings" data-testid="scheduled-task-set-in">
              {t("scheduledTasks.setInEntities")}
            </Link>
          ),
        }
      : {
          label:
            task.kind === "sql"
              ? t("scheduledTasks.sqlLabel")
              : task.kind === "command"
                ? t("scheduledTasks.commandLabel")
                : task.kind === "agent"
                  ? t("scheduledTasks.agentLabel")
                  : t("scheduledTasks.webhookLabel"),
          value: targetOf(task) ? (
            <Text ff="monospace" fz="sm" component="span">
              {targetOf(task)}
            </Text>
          ) : null,
        },
    ...(task.kind === "agent"
      ? [{ label: t("scheduledTasks.personLabel"), value: task.person }]
      : []),
    ...(task.kind === "sql" || task.kind === "command"
      ? [{ label: t("scheduledTasks.roleLabel"), value: task.role }]
      : []),
    {
      label: t("scheduledTasks.colEnabled"),
      value: task.enabled ? t("scheduledTasks.enabled") : t("scheduledTasks.disabled"),
    },
    { label: t("scheduledTasks.colLastRun"), value: when(task.lastRunAt) },
    { label: t("scheduledTasks.lastOutcomeLabel"), value: outcomeBadge(task.lastOutcome) },
    {
      label: t("scheduledTasks.lastErrorLabel"),
      value: task.lastError ? (
        <Text c="red" fz="sm" component="span">
          {task.lastError}
        </Text>
      ) : null,
    },
    { label: t("scheduledTasks.lastFiredByLabel"), value: task.lastFiredBy },
    ...(task.firesOn === "schedule"
      ? [{ label: t("scheduledTasks.colNextRun"), value: when(task.nextRunAt) }]
      : []),
  ];

  const editable =
    selected && selected.kind !== "text_scan" ? { ...selected, kind: selected.kind } : null;
  const panel =
    mode === "create" || (mode === "edit" && selected) ? (
      <Stack component="form" id="scheduled-tasks-form" gap="sm" onSubmit={handleSave}>
        {formFields}
        <FormFooter
          panel
          submit
          form="scheduled-tasks-form"
          saving={saving}
          onCancel={mode === "create" ? closePanel : cancel}
          saveProps={{ "data-testid": "scheduled-tasks-submit" }}
        />
      </Stack>
    ) : selected ? (
      <>
        <DetailFields fields={readFields(selected)} testId="scheduled-task-read" />
        {editable && (
          <PanelActions>
            <Group gap="sm" wrap="nowrap">
              <Tip
                text={
                  selected.enabled
                    ? t("scheduledTasks.disableAria", { name: selected.name })
                    : t("scheduledTasks.enableAria", { name: selected.name })
                }
              >
                <ActionIcon
                  data-changes="true"
                  aria-label={
                    selected.enabled
                      ? t("scheduledTasks.disableAria", { name: selected.name })
                      : t("scheduledTasks.enableAria", { name: selected.name })
                  }
                  disabled={busy === selected.id}
                  onClick={() =>
                    listAction(selected.id, () =>
                      toggleScheduledTask(selected.id, !selected.enabled),
                    )
                  }
                  data-testid="scheduled-task-toggle"
                >
                  {selected.enabled ? <PowerOff size={14} /> : <Power size={14} />}
                </ActionIcon>
              </Tip>
              <Tip text={t("scheduledTasks.editAria", { name: selected.name })}>
                <ActionIcon
                  aria-label={t("scheduledTasks.editAria", { name: selected.name })}
                  onClick={() => openEdit(editable)}
                  data-testid="scheduled-task-edit"
                >
                  <Pencil size={14} />
                </ActionIcon>
              </Tip>
              <PanelDuplicate
                name={selected.name}
                onDuplicate={() => openDuplicate(editable)}
                testId="scheduled-task-duplicate"
              />
              {/* REQ-2198: resolves once the list is read again without the task; a refusal or
                an error is said by the Delete itself, under the panel's head. */}
              <PanelDelete
                itemKey={selected.id}
                title={t("scheduledTasks.deleteTitle", { name: selected.name })}
                consequence={t("scheduledTasks.deleteConsequence")}
                ariaLabel={t("scheduledTasks.deleteAria", { name: selected.name })}
                testId="scheduled-task-delete"
                onDelete={async () => {
                  const result = await deleteScheduledTask(selected.id);
                  if (!result.success) throw new Error(result.message);
                  await refetchTasks();
                }}
              />
            </Group>
          </PanelActions>
        )}
      </>
    ) : null;

  if (loading) return <PageLoading message={t("scheduledTasks.loading")} />;

  return (
    <>
      <div className="page-header">
        <PageTitle icon={Timer}>{title}</PageTitle>
        <FilterInput
          value={search}
          onChange={(v) => {
            setSearch(v);
          }}
          placeholder={t("scheduledTasks.filterPlaceholder")}
          testId="scheduled-tasks-filter"
        />
        <PageActions>
          <PageCommand
            description={t("pageCommands.addScheduledTask")}
            docs="configuration/#scheduled-triggers"
          >
            <CreateButton
              label={t("scheduledTasks.addButton")}
              open={mode === "create"}
              closeLabel={t("scheduledTasks.closeForm")}
              data-testid="scheduled-tasks-toggle-form"
              onClick={() => (mode === "create" ? closePanel() : openCreate())}
            />
          </PageCommand>
        </PageActions>
      </div>
      <Stack gap="md">
        {actionsError && (
          <Alert color="red" data-testid="scheduled-tasks-actions-error">
            {actionsError}
          </Alert>
        )}
        {actionMsg && (
          <Alert color="red" data-testid="scheduled-tasks-action-error">
            {actionMsg}
          </Alert>
        )}
        <SplitPane
          outOfList={detail.outOfList}
          testId="scheduled-tasks-split"
          storageKey="provisa.triggers.detailWidth"
          title={
            mode === "create" ? t("scheduledTasks.panelNew") : selected ? nameOf(selected) : ""
          }
          onClose={closePanel}
          // Escape closes a trigger that is only being looked at; it never drops what is being typed.
          closeOnEscape={mode === "read"}
          labels={{
            panel: t("scheduledTasks.detailPanel"),
            resize: t("scheduledTasks.resizeDetail"),
            expand: t("scheduledTasks.expandDetail"),
            restore: t("scheduledTasks.restoreDetail"),
            close: t("scheduledTasks.closeDetail"),
            backToList: t("scheduledTasks.backToList"),
          }}
          list={
            <>
              <ListBulkBar
                selection={selection}
                nameOf={(id) => {
                  const found = tasks.find((task) => task.id === id);
                  if (!found) throw new Error(`task ${id} is not listed`);
                  return found.name;
                }}
                onDelete={deleteScheduledTasks}
                testId="scheduled-tasks-bulk"
              />
              <ListTable minWidth={720} selection={selection} testId="scheduled-tasks-list">
                <ListHead
                  sortGroup={sortGroup}
                  columns={[
                    { col: "name" },
                    { col: "fires" },
                    { col: "runs" },
                    { col: "role" },
                    { col: "enabled" },
                    { col: "lastRun" },
                    { col: "nextRun" },
                  ]}
                />
                <Table.Tbody>
                  {shownTasks.length === 0 && (
                    <ListEmpty colSpan={7} testId="scheduled-tasks-empty">
                      {tasks.length === 0 ? t("scheduledTasks.empty") : t("scheduledTasks.noMatch")}
                    </ListEmpty>
                  )}
                  <ListItems
                    state={sortGroup}
                    colSpan={7}
                    rowKey={(task) => task.id}
                    render={(task) => (
                      <ListRow
                        key={task.id}
                        testId={`scheduled-task-row-${task.id}`}
                        selected={task.id === selectedId}
                        onClick={() => {
                          if (mode !== "read") return; // a form being filled keeps the panel
                          if (task.id === selectedId) detail.close();
                          else detail.open(task.id);
                        }}
                      >
                        <Table.Td>{nameOf(task)}</Table.Td>
                        <Table.Td>
                          <Text ff={task.cronExpression !== null ? "monospace" : undefined} fz="sm">
                            {firesLabel(task)}
                          </Text>
                        </Table.Td>
                        <Table.Td>
                          <Stack gap={2}>
                            <Badge variant="light">{kindLabel(task.kind)}</Badge>
                            {task.kind !== "text_scan" && (
                              <Text ff="monospace" fz="xs" c="dimmed" lineClamp={2}>
                                {targetOf(task) || t("scheduledTasks.noTarget")}
                              </Text>
                            )}
                          </Stack>
                        </Table.Td>
                        <Table.Td>{task.role ?? t("scheduledTasks.noTarget")}</Table.Td>
                        <Table.Td>
                          <Badge color={task.enabled ? "green" : "gray"} variant="light">
                            {task.enabled
                              ? t("scheduledTasks.enabled")
                              : t("scheduledTasks.disabled")}
                          </Badge>
                        </Table.Td>
                        <Table.Td>
                          <Stack gap={2}>
                            <Text fz="sm">{when(task.lastRunAt) ?? t("scheduledTasks.never")}</Text>
                            {outcomeBadge(task.lastOutcome)}
                          </Stack>
                        </Table.Td>
                        <Table.Td>{when(task.nextRunAt) ?? t("scheduledTasks.noNextRun")}</Table.Td>
                      </ListRow>
                    )}
                  />
                </Table.Tbody>
              </ListTable>
              <ListPager state={sortGroup} />
            </>
          }
        >
          {panel}
        </SplitPane>
        {/* REQ-2054 (TRIGGER LOAD): the load of these triggers; a row opens its trigger's panel. */}
        <TriggerLoad
          nameOf={(id) => tasks.find((task) => task.id === id)?.name ?? null}
          onOpen={(id) => {
            if (mode === "read") detail.open(id); // a form being filled keeps the panel
          }}
        />
        <EmbeddedColumns search={search} />
      </Stack>
    </>
  );
}
