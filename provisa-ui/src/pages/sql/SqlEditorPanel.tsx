// Copyright (c) 2026 Kenneth Stott
// Canary: b81f2f1b-6e85-4118-943b-9cb8470b941b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import React from "react";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Badge,
  Box,
  Button,
  Group,
  Input,
  Menu,
  NumberInput,
  Switch,
  Text,
  TextInput,
  useComputedColorScheme,
} from "@mantine/core";
import { Select } from "../../components/Select";
import { DateTimePicker } from "@mantine/dates";
import { Play, Copy, Check, X, BrushCleaning, GitBranch, ArrowRightLeft } from "lucide-react";
import { format as formatSql } from "sql-formatter";
import CodeMirror from "@uiw/react-codemirror";
import { oneDark } from "@codemirror/theme-one-dark";
import { EditorView } from "@codemirror/view";
import type { Extension } from "@codemirror/state";
import { nlToSql } from "../../api/admin";
import { useViewDomains } from "../../lib/viewDomains";
import type { SqlTab } from "./types";
import type { NamedObject } from "../../lib/queryNames/names";
import { OutsideDomainsNote } from "../../components/explore/OutsideDomainsNote";
import { serverMessage } from "../../i18n/serverMessage";
import type { MutationResult, RegisteredTable } from "../../types/admin";
import { Tip } from "../../components/Tip";
import { StopButton } from "../../components/StopButton";
import { FavoriteButton } from "../../components/FavoriteButton";
import { ShortcutButton } from "../../components/shortcut/ShortcutButton";
import {
  HOVER_BAR_HOST,
  HOVER_BAR_ICON,
  HoverBar,
  HoverBarButton,
} from "../../components/HoverBar";
import { useRequiredFields } from "../../components/form/useRequiredFields";
import { EditorTabStrip } from "../../components/EditorTabStrip";
import { statementHasOwnLimit, statementLabel } from "./sqlHelpers";
import type { TimesTaken } from "./timeTravelArgs";
import { ConvertToApiModal } from "./ConvertToApiModal";
import { AskPollyButton, INLINE_POLLY_HOST } from "../../components/InlinePolly";
import { useInlinePollyReady } from "../../components/inlinePollyReady";
import { usePolly } from "../../context/pollyState";
import { SQL_LANGUAGE, editorAsk } from "./inlinePollySql";

/** The height of the NL strip's box and button (Mantine's xs input). */
const NL_ROW_HEIGHT = "1.875rem";

interface SqlEditorPanelProps {
  // Tab strip
  tabs: SqlTab[];
  activeTabId: string;
  switchTab: (id: string) => void;
  addTab: () => void;
  closeTab: (id: string) => void;
  renameTab: (id: string, title: string) => void;
  // NL strip
  nlText: string;
  setNlText: React.Dispatch<React.SetStateAction<string>>;
  nlLoading: boolean;
  setNlLoading: React.Dispatch<React.SetStateAction<boolean>>;
  nlError: string;
  setNlError: React.Dispatch<React.SetStateAction<string>>;
  setSqlText: React.Dispatch<React.SetStateAction<string>>;
  role: string;
  // Editor
  sqlText: string;
  sqlExtensions: Extension[];
  /** What the statement names outside the selected domains (REQ-2376). */
  outside: readonly NamedObject[];
  outsideError: string | null;
  editorViewRef: React.MutableRefObject<EditorView | null>;
  copied: boolean;
  handleCopy: () => void;
  // Toolbar
  running: boolean;
  handleRun: () => void;
  /** Stop the statement running: Stop stands where Run is while it runs. */
  handleStop: () => void;
  handleAnalyze: () => void;
  /** REQ-1519: the statements to choose among when the editor holds several; null otherwise. */
  analyzeChoices: string[] | null;
  chooseAnalyze: (statement: string) => void;
  dismissAnalyzeChoices: () => void;
  analyzing: boolean;
  sampleMode: "first" | "last" | "random";
  setSampleMode: React.Dispatch<React.SetStateAction<"first" | "last" | "random">>;
  sampleSize: number;
  setSampleSize: React.Dispatch<React.SetStateAction<number>>;
  roles: (string | { value: string; label: string })[];
  /** The picker's "All" entry (every active role), when it offers one. */
  allRoles: string | null;
  setRole: React.Dispatch<React.SetStateAction<string>>;
  // REQ-1163: the time pickers' picks (ISO 8601, or none); a pick is written into the statement.
  asOf: string | null;
  setAsOf: (value: string | null) => void;
  asRecorded: string | null;
  setAsRecorded: (value: string | null) => void;
  // The pickers offered over the statement: the times its relations take (REQ-2401).
  timesOffered: TimesTaken;
  // REQ-2083: the values bound to the next run's $1…$n placeholders.
  boundParams: string[];
  viewTable: RegisteredTable | null;
  viewSaving: boolean;
  setViewSaving: React.Dispatch<React.SetStateAction<boolean>>;
  updateTable: (input: Record<string, unknown>) => Promise<MutationResult>;
  /** REQ-2307: the view was saved, and is stored at this version now. */
  onViewSaved: (version: number) => void;
  canCreateView: boolean;
  canRequestView: boolean;
  onOpenViewModal: () => void;
}

export function SqlEditorPanel({
  tabs,
  activeTabId,
  switchTab,
  addTab,
  closeTab,
  renameTab,
  nlText,
  setNlText,
  nlLoading,
  setNlLoading,
  nlError,
  setNlError,
  setSqlText,
  role,
  sqlText,
  sqlExtensions,
  outside,
  outsideError,
  editorViewRef,
  copied,
  handleCopy,
  running,
  handleRun,
  handleStop,
  handleAnalyze,
  analyzeChoices,
  chooseAnalyze,
  dismissAnalyzeChoices,
  analyzing,
  sampleMode,
  setSampleMode,
  sampleSize,
  setSampleSize,
  roles,
  allRoles,
  setRole,
  asOf,
  setAsOf,
  asRecorded,
  setAsRecorded,
  timesOffered,
  boundParams,
  viewTable,
  viewSaving,
  setViewSaving,
  updateTable,
  onViewSaved,
  canCreateView,
  canRequestView,
  onOpenViewModal,
}: SqlEditorPanelProps) {
  const { t } = useTranslation();
  // Follows the app colour scheme; undefined = CodeMirror's own light theme.
  const cmTheme = useComputedColorScheme("light") === "dark" ? oneDark : undefined;
  const [nlStrict, setNlStrict] = React.useState(true);
  // REQ-2253: NL-to-SQL works only within the navbar's selected domains.
  const viewDomains = useViewDomains();
  // Why the last "Update view" was not saved: the server's refusal, or the error it raised.
  const [viewSaveError, setViewSaveError] = React.useState("");
  // REQ-2377: the statement Convert to API was pressed for; null while its answer is closed.
  const [converting, setConverting] = React.useState<string | null>(null);
  // REQ-2436: Polly asked about the editor's selection, in a box anchored at the editor.
  const inlineReady = useInlinePollyReady();
  const { askInline, closeInline } = usePolly();
  // A box asked about one tab's text closes when another tab is shown: the editor holds another text.
  React.useEffect(() => closeInline(), [activeTabId, closeInline]);

  // REQ-1968, REQ-2277 rule 2: an empty box never disables an action. The press checks what that
  // action needs: the statement, or the NL box for Generate.
  const required = useRequiredFields({ nl: nlText, sql: sqlText });
  const hasStatement = () => required.validate(["sql"]);
  const { ref: editorRef, ...editorField } = required.field("sql");
  // Each tab's boxes start unmarked, as when the page opened.
  const { reset: unmark } = required;
  React.useEffect(() => unmark(), [activeTabId, unmark]);

  // The NL box's SQL, from Enter or the button. nlToSql answers a failure as its error.
  const generateSql = async () => {
    if (!required.validate(["nl"])) return;
    setNlLoading(true);
    setNlError("");
    try {
      const result = await nlToSql(nlText.trim(), role, nlStrict, viewDomains);
      if (result.error) {
        setNlError(result.error);
      } else {
        setSqlText(result.sql);
      }
    } finally {
      setNlLoading(false);
    }
  };

  return (
    <>
      {/* Query tab strip */}
      <EditorTabStrip
        tabs={tabs.map((t2) => ({
          id: t2.id,
          title: t2.title,
          badge: t2.detached ? (
            <Badge
              size="xs"
              color="orange"
              variant="light"
              data-testid={`sql-tab-detached-${t2.id}`}
            >
              {t("sqlEditorPanel.detachedBadge")}
            </Badge>
          ) : undefined,
        }))}
        activeId={activeTabId}
        labels={{
          renameHint: t("sqlEditorPanel.renameHint"),
          newTab: t("sqlEditorPanel.newTab"),
          closeTab: (title) => t("sqlEditorPanel.closeTab", { title }),
        }}
        testIdPrefix="sql"
        onSwitch={switchTab}
        onAdd={addTab}
        onClose={closeTab}
        onRename={renameTab}
      />

      {/* NL-to-SQL strip */}
      <Group
        gap="sm"
        wrap="nowrap"
        // The box's message opens below it, and moves nothing beside it.
        align="flex-start"
        style={{
          padding: "0.35rem 0.75rem",
          borderBottom: "1px solid var(--border)",
          background: "var(--surface)",
          flexShrink: 0,
        }}
      >
        <Box style={{ flex: 1, position: "relative", display: "flex", alignItems: "center" }}>
          <TextInput
            aria-label={t("sqlEditorPanel.nlPlaceholder")}
            placeholder={t("sqlEditorPanel.nlPlaceholder")}
            value={nlText}
            data-testid="sql-nl-input"
            {...required.field("nl")}
            style={{ width: "100%" }}
            size="xs"
            rightSection={
              nlText ? (
                <Tip text={t("sqlEditorPanel.clear")} named>
                  <ActionIcon
                    variant="transparent"
                    size="xs"
                    aria-label={t("sqlEditorPanel.clear")}
                    onClick={() => {
                      setNlText("");
                      setNlError("");
                    }}
                  >
                    <X size={12} />
                  </ActionIcon>
                </Tip>
              ) : null
            }
            onChange={(e) => {
              setNlText(e.currentTarget.value);
              setNlError("");
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !nlLoading) void generateSql();
            }}
          />
        </Box>
        <Tip text={t("sqlEditorPanel.nlStrictHint")}>
          <Switch
            size="xs"
            label={t("sqlEditorPanel.nlStrict")}
            checked={nlStrict}
            onChange={(e) => setNlStrict(e.currentTarget.checked)}
            data-testid="sql-nl-strict-toggle"
            style={{ whiteSpace: "nowrap" }}
            styles={{ body: { height: NL_ROW_HEIGHT, alignItems: "center" } }}
          />
        </Tip>
        <Button
          data-changes="true"
          size="xs"
          disabled={nlLoading}
          data-testid="sql-nl-generate"
          onClick={() => void generateSql()}
          style={{ whiteSpace: "nowrap" }}
        >
          {nlLoading ? t("sqlEditorPanel.generating") : t("sqlEditorPanel.generate")}
        </Button>
        {nlError && (
          <Tip text={nlError}>
            <span
              role="alert"
              style={{
                fontSize: "0.75rem",
                lineHeight: NL_ROW_HEIGHT,
                color: "var(--error)",
                maxWidth: "300px",
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
              }}
            >
              {nlError}
            </span>
          </Tip>
        )}
      </Group>

      <OutsideDomainsNote names={outside} error={outsideError} />

      {/* Editor */}
      {/* REQ-2277: the editor takes the height the stack gives it, less its strips. */}
      <div
        style={{
          flex: "1 1 0",
          minHeight: 0,
          overflow: "hidden",
          borderBottom: "1px solid var(--border)",
          position: "relative",
        }}
        className={HOVER_BAR_HOST}
        {...(inlineReady ? { [INLINE_POLLY_HOST]: "" } : {})}
      >
        {nlLoading && (
          <div
            role="status"
            style={{
              position: "absolute",
              inset: 0,
              zIndex: 10,
              background: "color-mix(in srgb, var(--mantine-color-body) 55%, transparent)",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              gap: "0.5rem",
              color: "var(--text-muted)",
              fontSize: "0.8rem",
              pointerEvents: "none",
            }}
          >
            <span
              style={{
                display: "inline-block",
                width: "14px",
                height: "14px",
                border: "2px solid var(--text-muted)",
                borderTopColor: "transparent",
                borderRadius: "50%",
                animation: "spin 0.7s linear infinite",
              }}
            />
            {t("sqlEditorPanel.generatingSql")}
          </div>
        )}
        <Input.Wrapper
          {...editorField}
          style={{ height: "100%", display: "flex", flexDirection: "column" }}
          styles={{ error: { padding: "0.25rem 0.75rem", flexShrink: 0 } }}
        >
          <CodeMirror
            value={sqlText}
            height="100%"
            theme={cmTheme}
            extensions={sqlExtensions}
            onChange={(v) => {
              setSqlText(v);
            }}
            onCreateEditor={(view) => {
              editorViewRef.current = view;
              editorRef(view.contentDOM);
            }}
            className="sql-editor-input"
            style={{ flex: "1 1 0", minHeight: 0 }}
          />
        </Input.Wrapper>
        <HoverBar testId="sql-editor-canvas-bar" label={t("canvasControls.toolbarLabel")}>
          <HoverBarButton
            label={t("sqlEditorPanel.prettify")}
            icon={<BrushCleaning size={HOVER_BAR_ICON} />}
            onClick={() => {
              if (!hasStatement()) return;
              try {
                setSqlText(formatSql(sqlText, { language: "postgresql" }));
              } catch {
                /* leave SQL unchanged if it can't be parsed */
              }
            }}
            testId="sql-prettify"
          />
          <HoverBarButton
            label={t("sqlEditorPanel.copySql")}
            icon={copied ? <Check size={HOVER_BAR_ICON} /> : <Copy size={HOVER_BAR_ICON} />}
            pressed={copied}
            onClick={() => {
              if (hasStatement()) handleCopy();
            }}
            testId="sql-copy"
          />
          {/* REQ-2377: the statement's equivalent on each other API, or what has none. */}
          <HoverBarButton
            label={t("sqlEditorPanel.convertToApi")}
            icon={<ArrowRightLeft size={HOVER_BAR_ICON} />}
            pressed={converting !== null}
            onClick={() => {
              if (hasStatement()) setConverting(sqlText.trim());
            }}
            testId="sql-convert-api"
          />
          {inlineReady && (
            <AskPollyButton
              testId="sql-ask-polly"
              // The editor this button floats over has been created: it set the view.
              onAsk={() => askInline(editorAsk(editorViewRef.current!, SQL_LANGUAGE, t))}
            />
          )}
        </HoverBar>
        {converting !== null && (
          <ConvertToApiModal
            opened
            onClose={() => setConverting(null)}
            sql={converting}
            role={role}
          />
        )}
      </div>

      {/* Toolbar */}
      <Group
        gap="sm"
        wrap="nowrap"
        align="center"
        style={{
          padding: "0.4rem 0.75rem",
          borderBottom: "1px solid var(--border)",
          flexShrink: 0,
          background: "var(--surface)",
        }}
      >
        {running ? (
          <StopButton onClick={handleStop} tip={t("common.stopQuery")} testId="sql-stop" />
        ) : (
          <ShortcutButton
            shortcut="run"
            size="xs"
            leftSection={<Play size={11} />}
            onClick={() => {
              // With no statement the run sends nothing, and says so in the results.
              hasStatement();
              handleRun();
            }}
            data-changes="true"
            data-testid="sql-run"
            style={{ flexShrink: 0 }}
          >
            {t("sqlEditorPanel.run")}
          </ShortcutButton>
        )}
        {/* REQ-1519: describe the statement instead of running it — the engine's plan for the
            routed SQL, with the Provisa rewrites that produced it called out. */}
        <Menu
          opened={analyzeChoices !== null}
          onChange={(o) => !o && dismissAnalyzeChoices()}
          position="bottom-start"
          withinPortal
          transitionProps={{ duration: 0 }}
        >
          <Menu.Target>
            <div style={{ flexShrink: 0 }}>
              <Tip text={t("sqlEditorPanel.analyzeTitle")}>
                <Button
                  size="xs"
                  variant="default"
                  leftSection={<GitBranch size={11} />}
                  onClick={() => {
                    if (hasStatement()) handleAnalyze();
                  }}
                  disabled={analyzing || running}
                  data-changes="true" // planning a statement runs the commands composed in it
                  data-testid="sql-analyze"
                  style={{ flexShrink: 0 }}
                >
                  {analyzing ? t("sqlEditorPanel.analyzing") : t("sqlEditorPanel.analyze")}
                </Button>
              </Tip>
            </div>
          </Menu.Target>
          <Menu.Dropdown>
            <Menu.Label>{t("sqlEditorPanel.analyzeWhich")}</Menu.Label>
            {(analyzeChoices ?? []).map((statement, i) => (
              <Menu.Item
                key={i}
                onClick={() => chooseAnalyze(statement)}
                data-changes="true"
                data-testid={`sql-analyze-choice-${i}`}
              >
                {statementLabel(statement)}
              </Menu.Item>
            ))}
          </Menu.Dropdown>
        </Menu>
        {/* A statement with its own LIMIT runs as written: the sample controls do not apply. */}
        {!statementHasOwnLimit(sqlText) && (
          <>
            <Select
              aria-label={t("sqlEditorPanel.sampleModeLabel")}
              size="xs"
              data={[
                { value: "first", label: t("sqlEditorPanel.sampleModeFirst") },
                { value: "last", label: t("sqlEditorPanel.sampleModeLast") },
                { value: "random", label: t("sqlEditorPanel.sampleModeRandom") },
              ]}
              value={sampleMode}
              onChange={(v) => setSampleMode((v as "first" | "last" | "random") ?? "first")}
              allowDeselect={false}
              data-testid="sql-sample-mode"
              style={{ width: "110px" }}
            />
            <Tip text={t("sqlEditorPanel.rowCountLabel")} named>
              <NumberInput
                aria-label={t("sqlEditorPanel.rowCountLabel")}
                value={sampleSize}
                min={1}
                max={10000}
                onChange={(v) =>
                  setSampleSize(Math.max(1, typeof v === "number" ? v : parseInt(String(v)) || 100))
                }
                size="xs"
                data-testid="sql-sample-size"
                style={{ width: "90px" }}
              />
            </Tip>
          </>
        )}
        <Select
          aria-label={t("sqlEditorPanel.roleLabel")}
          size="xs"
          data={roles}
          value={role}
          onChange={(v) => setRole(v ?? role)}
          allowDeselect={false}
          data-testid="sql-role"
          // REQ-2010: a demo's tour picks a role here by its id; the "All" set is "all". Another set
          // of roles a step handed over (reviewer,region__eu) is marked as itself.
          renderOption={({ option }) => (
            <span data-sql-role-option={option.value === allRoles ? "all" : option.value}>
              {option.label}
            </span>
          )}
          style={{ width: "140px" }}
        />
        {/* REQ-1163: read a relation as of a time, and as recorded at one: the times it takes. */}
        {timesOffered.asOf && (
          <Tip text={t("sqlEditorPanel.asOfHint")} named>
            <DateTimePicker
              aria-label={t("sqlEditorPanel.asOfLabel")}
              placeholder={t("sqlEditorPanel.asOfLabel")}
              size="xs"
              clearable
              withSeconds
              valueFormat="YYYY-MM-DD HH:mm:ss"
              value={asOf}
              onChange={(v) => setAsOf(v ? v.replace(" ", "T") : null)}
              data-testid="sql-as-of"
              style={{ width: "170px" }}
            />
          </Tip>
        )}
        {timesOffered.asRecorded && (
          <Tip text={t("sqlEditorPanel.asRecordedHint")} named>
            <DateTimePicker
              aria-label={t("sqlEditorPanel.asRecordedLabel")}
              placeholder={t("sqlEditorPanel.asRecordedLabel")}
              size="xs"
              clearable
              withSeconds
              valueFormat="YYYY-MM-DD HH:mm:ss"
              value={asRecorded}
              onChange={(v) => setAsRecorded(v ? v.replace(" ", "T") : null)}
              data-testid="sql-as-recorded"
              style={{ width: "170px" }}
            />
          </Tip>
        )}
        {boundParams.length > 0 && (
          <Tip
            text={t("sqlEditorPanel.boundParams", {
              values: boundParams.map((v, i) => `$${i + 1} = ${v}`).join(", "),
            })}
          >
            <Badge
              size="sm"
              variant="light"
              data-testid="sql-bound-params"
              style={{ flexShrink: 0, textTransform: "none" }}
            >
              {boundParams.map((_v, i) => `$${i + 1}`).join(" ")}
            </Badge>
          </Tip>
        )}
        <div style={{ flex: 1 }} />
        {viewTable && (
          <Tip text={t("sqlEditorPanel.saveViewTitle", { tableName: viewTable.tableName })}>
            <Button
              size="xs"
              disabled={viewSaving}
              data-testid="sql-update-view"
              onClick={async () => {
                if (!hasStatement()) return;
                setViewSaving(true);
                setViewSaveError("");
                try {
                  const result = await updateTable({
                    version: viewTable.version,
                    sourceId: viewTable.sourceId,
                    domainId: viewTable.domainId ?? "",
                    schemaName: viewTable.schemaName ?? "",
                    tableName: viewTable.tableName,
                    alias: viewTable.alias ?? undefined,
                    description: viewTable.description ?? undefined,
                    watermarkColumn: viewTable.watermarkColumn ?? null,
                    viewSql: sqlText.trim(),
                    columns: viewTable.columns.map((c) => ({
                      name: c.columnName,
                      visibleTo: c.visibleTo ?? [],
                      masks: c.masks ?? [],
                      alias: c.alias ?? undefined,
                      description: c.description ?? undefined,
                      nativeFilterType: c.nativeFilterType ?? undefined,
                      nativeFilterRequired: c.nativeFilterRequired ?? undefined,
                      isPrimaryKey: c.isPrimaryKey ?? undefined,
                      isForeignKey: c.isForeignKey ?? undefined,
                      isAlternateKey: c.isAlternateKey ?? undefined,
                      scope: c.scope ?? "domain",
                    })),
                  });
                  if (result.success) onViewSaved(result.params?.version as number);
                  else setViewSaveError(serverMessage(result, result.message));
                } catch (e) {
                  setViewSaveError(e instanceof Error ? e.message : String(e));
                } finally {
                  setViewSaving(false);
                }
              }}
            >
              {viewSaving
                ? t("sqlEditorPanel.saving")
                : t("sqlEditorPanel.updateView", { tableName: viewTable.tableName })}
            </Button>
          </Tip>
        )}
        {viewSaveError && (
          <Text size="xs" c="red" role="alert" data-testid="sql-update-view-error">
            {viewSaveError}
          </Text>
        )}
        {(canCreateView || canRequestView) && (
          <Button
            size="xs"
            variant="default"
            onClick={() => {
              if (hasStatement()) onOpenViewModal();
            }}
            data-testid="sql-open-view-modal"
          >
            {canCreateView ? t("sqlEditorPanel.createView") : t("sqlEditorPanel.requestView")}
          </Button>
        )}
        {/* REQ-2425: keep the statement in Favorites, under its tab's title. */}
        <FavoriteButton
          label={tabs.find((tab) => tab.id === activeTabId)?.title ?? ""}
          target={sqlText.trim() ? { kind: "query", language: "sql", text: sqlText } : null}
          onMissing={hasStatement}
          data-testid="sql-favorite"
        />
      </Group>
    </>
  );
}
