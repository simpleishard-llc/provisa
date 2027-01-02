// Copyright (c) 2026 Kenneth Stott
// Canary: 2b6d9e47-3f1a-4c8b-a5e2-7d0f4c9b2e65
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { TableAccessPanel } from "./TableAccessPanel";
import { maskSpecLabel, maskToLabel } from "../../lib/masks";
import { grantLabel } from "../../lib/grants";
import { RestrictedToCell } from "../../components/RestrictedToCell";
import type { RoleNode } from "../../components/restrictedToRoles";
import { Fragment, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { ChartColumn, DatabaseZap, Eye, Pencil, ShieldCheck } from "lucide-react";
import { Tip } from "../../components/Tip";
import { SqlExplorerButton } from "../../components/SqlExplorerButton";
import { FavoriteButton } from "../../components/FavoriteButton";
import { ActionIcon, Badge, Box, Button, Group, Table, Text } from "@mantine/core";
import { isPlatformSource } from "../../lib/platformSources";
import type { NavigateFunction } from "react-router-dom";
import type { RegisteredTable, DataProduct, Relationship, Source } from "../../types/admin";
import type { ReplicaBuild } from "../../api/admin";
import { ReplicatingMark } from "./ReplicatingMark";
import { ListPager } from "../../components/list/ListTable";
import { useListPage } from "../../components/list/useListSortGroup";
import { PanelBody, PanelStrip } from "../../components/list/PanelBody";
import { computeProfile, masksSummary } from "./helpers";
import { TagControl } from "../../components/TagControl";
import { CopiedTagsNote } from "./CopiedTagsField";
import { ColumnGlossaryHover } from "./ColumnGlossaryHover";
import { OwnerResolutionIcon } from "../../components/OwnerResolution";
import { LatestProfilePanel } from "./LatestProfilePanel";
import { ProfileRunsButton } from "./ProfileRunsButton";
import { PanelActions } from "../../components/list/SplitPane";
import { PanelDuplicate } from "../../components/list/PanelDuplicate";
import { PanelDelete } from "../../components/list/PanelDelete";
import { PanelWithdraw } from "../../components/list/PanelWithdraw";
import type { PutBackRegions } from "../../hooks/useWithdrawal";
import { ColumnTabs } from "./ColumnTabs";
import { COLUMN_TABS, useColumnTab, type ColumnTab } from "./columnTopics";
import { shownType } from "../../irTypes";
import { TableSectionTabs } from "./TableSectionTabs";
import { WriteGrantsPanel } from "./WriteGrantsPanel";
import { useTableSection, type TableSection } from "./tableSections";
import { TableAssociations } from "./TableAssociations";
import { ParametersPanel } from "./ParametersPanel";
import { parameterName } from "./parameters";
import { TableEmbeddingLines } from "../../components/embedding/TableEmbeddingLines";
import { IdentityRead, LoadRead, QualityRead, QueryRead } from "./TableSectionsRead";
import { dataProductField } from "./tableSectionFields";
import { KeepsHistoryNote } from "./KeepsHistoryNote";
import { definitionEdited } from "./generatedView";
import { ComputedColumnRows } from "./ComputedColumnRows";

/** How many cells a row of each column tab spans: the column's name and the tab's attributes. */
const COLUMN_TAB_WIDTH: Record<ColumnTab, number> = {
  naming: 3,
  type: 4,
  access: 3,
  testing: 4,
  writeGrants: 1,
};

interface TableProfileResult {
  columns: string[];
  rows: Record<string, unknown>[];
  rowCount: number;
}

interface TableReadViewProps {
  t: RegisteredTable;
  /** The table's replica build as last reported; undefined when it has none. */
  build?: ReplicaBuild;
  dataProducts: DataProduct[]; // REQ-1634
  navigate: NavigateFunction;
  viewsOnly: boolean;
  deploying: Record<number, boolean>;
  setDeploying: React.Dispatch<React.SetStateAction<Record<number, boolean>>>;
  deployMsg: Record<number, { success: boolean; message: string }>;
  setDeployMsg: React.Dispatch<
    React.SetStateAction<Record<number, { success: boolean; message: string }>>
  >;
  tableProfiles: Record<number, TableProfileResult | "loading" | string>;
  deployViewToDb: (id: number) => Promise<{ success: boolean; message: string }>;
  reload: () => void;
  startEditing: (t: RegisteredTable) => void;
  /** Opens the create form filled from this table, under a new name. */
  onDuplicate?: (t: RegisteredTable) => void;
  /** REQ-2198: resolves once the table is deleted and the list read again (PanelDelete). */
  handleDelete: (id: number) => Promise<boolean | void>;
  /** REQ-1921: take the table out of production, and return it; each rejects with the refusal. */
  onWithdraw: (id: number) => Promise<void>;
  onPutBack: (id: number, region: string | null) => Promise<void>;
  /** Where a withdrawn table may be put back; null where the platform declares no regions. */
  putBackRegions: PutBackRegions | null;
  handleProfile: (id: number) => void;
  /** REQ-1944: a governance-only viewer: no registration, deploy, profiling or delete. */
  hidingOnly?: boolean;
  // REQ-1386: opens the governed SELECT * preview modal.
  onPreview: (t: RegisteredTable) => void;
  // REQ-1318: opens the Views-page definition-mode editor (SQL | Metrics toggle).
  onEditDefinition?: (t: RegisteredTable) => void;
  // REQ-1934: the table's registered profile columns table, when one is registered.
  profileColumnsTable?: RegisteredTable | null;
  /** Render the action row alone: the edit form shows it, disabled, in the panel's head. */
  actionsOnly?: boolean;
  /** The table's source: what Identity, Load and timeliness and Quality say depends on it. */
  source?: Source;
  /** The relationships the table takes part in are listed on Associations. */
  relationships: Relationship[];
  /** REQ-2252: the acting roles, whose names Identity's query links use. */
  actingRole: string | null;
  /** REQ-2365: the roles the page loaded; a read grant's +N lists those inheriting it. */
  roles: readonly RoleNode[];
  /**
   * Drops the table's cached results, for a table whose source caches them; absent for any
   * other table, which then shows no such action.
   */
  onInvalidateCache?: (id: number) => void;
  /** Whether the table's cache is being dropped now. */
  invalidating?: boolean;
  /** The section in view, kept by the page across the read view and the edit form. */
  section?: TableSection;
  onSectionChange?: (section: TableSection) => void;
  /** The column topic the Columns section opens on (a link's ``tab``); else its first. */
  columnTab?: ColumnTab;
  /** A column a link names (``column``): its row is marked, and scrolled to once. */
  column?: string;
}

export function TableReadView({
  t: table,
  build,
  dataProducts,
  navigate,
  viewsOnly,
  deploying,
  setDeploying,
  deployMsg,
  setDeployMsg,
  tableProfiles,
  deployViewToDb,
  reload,
  startEditing,
  onDuplicate,
  handleDelete,
  onWithdraw,
  onPutBack,
  putBackRegions,
  handleProfile,
  hidingOnly = false,
  onPreview,
  onEditDefinition,
  profileColumnsTable,
  actionsOnly = false,
  source,
  relationships,
  actingRole,
  roles,
  section: sectionIn,
  onSectionChange,
  columnTab,
  column,
  onInvalidateCache,
  invalidating = false,
}: TableReadViewProps) {
  const { t } = useTranslation();
  const [section, setSection] = useTableSection(sectionIn, onSectionChange);
  // The platform's own table, which the ERD's click opens (REQ-2187), is read here, never changed.
  const platformTable = isPlatformSource(table.sourceId);
  const registrar = !hidingOnly && !platformTable;
  // The same topics as the column editor. A caller who may change only how columns are hidden
  // is not offered Testing, here as in the editor.
  const shownTabs = COLUMN_TABS.filter((topic) => !(topic === "testing" && hidingOnly));
  const [tab, setTab] = useColumnTab(shownTabs, columnTab);
  // REQ-1986: the Columns tab lists the table's data columns, then its parameters apart, each
  // under the name a caller gives it.
  const dataColumns = table.columns.filter((c) => !c.nativeFilterType);
  const parameterColumns = table.columns.filter((c) => c.nativeFilterType);
  const firstParameter = parameterColumns[0];
  // REQ-2367: the columns, the parameters and the computed columns are one list, drawn a page at a
  // time; it opens on the page of the column a link names.
  const listedColumns = [...dataColumns, ...parameterColumns];
  const columnPage = useListPage<RegisteredTable["columns"][number] | number>(
    [...listedColumns, ...table.computedColumns.keys()],
    "table-read-columns",
    {
      of: table.id,
      open:
        column === undefined
          ? null
          : { key: column, index: listedColumns.findIndex((c) => c.columnName === column) },
    },
  );
  // The row a link names is brought into view when it is first shown, not at each render.
  const linkedRow = useRef<HTMLTableRowElement | null>(null);
  useEffect(() => {
    linkedRow.current?.scrollIntoView({ block: "center" });
  }, [column, section]);
  // The profile the header button asks for is brought into view on Quality, when it is there
  // (or, while it runs, its progress line).
  const profileRef = useRef<HTMLDivElement | null>(null);
  const shownProfile = tableProfiles[table.id];
  useEffect(() => {
    if (section === "quality") profileRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [section, shownProfile]);

  // The table's actions. In a detail panel they sit in its pinned head (PanelActions); under a
  // list row they stay in place. While the table is being edited they are not there: the form's
  // Save and Cancel have the head (FormFooter `panel`).
  const actions = (
    <PanelActions>
      <fieldset className="panel-action-set">
        <Group justify="flex-start" wrap="wrap">
          <ReplicatingMark build={build} size="detail" />
          {/* REQ-2425: a view is kept from its own page, where its favorite opens. */}
          {viewsOnly && !table.withdrawn && (
            <FavoriteButton
              label={table.alias || table.tableName}
              target={{ kind: "view", objectId: String(table.id) }}
              data-testid="table-read-view-favorite"
            />
          )}
          {table.viewSql && (
            <SqlExplorerButton
              sql={table.viewSql}
              viewTable={table}
              tip={table.generatedFrom ? undefined : t("tableReadView.editSqlTitle")}
              data-testid="table-read-view-edit-sql"
            >
              {viewsOnly && !table.generatedFrom
                ? t("tableReadView.editSqlButton")
                : t("tableReadView.openInExplorerButton")}
            </SqlExplorerButton>
          )}
          {table.viewSql && onEditDefinition && registrar && definitionEdited(table) && (
            <Tip text={t("tableReadView.editDefinitionTitle")}>
              <Button
                data-testid="table-read-view-edit-definition"
                onClick={(e) => {
                  e.stopPropagation();
                  onEditDefinition(table);
                }}
              >
                {t("tableReadView.editDefinitionButton")}
              </Button>
            </Tip>
          )}
          {table.canDeployToDb && registrar && (
            <Tip text={t("tableReadView.deployToDbTitle")}>
              <Button
                data-changes="true"
                data-testid="table-read-view-deploy"
                onClick={async (e) => {
                  e.stopPropagation();
                  setDeploying((prev) => ({ ...prev, [table.id]: true }));
                  setDeployMsg((prev) => {
                    const next = { ...prev };
                    delete next[table.id];
                    return next;
                  });
                  const result = await deployViewToDb(table.id);
                  setDeploying((prev) => ({ ...prev, [table.id]: false }));
                  setDeployMsg((prev) => ({ ...prev, [table.id]: result }));
                  if (result.success) reload();
                }}
                disabled={deploying[table.id]}
              >
                {deploying[table.id]
                  ? t("tableReadView.deployingButton")
                  : t("tableReadView.deployToDbButton")}
              </Button>
            </Tip>
          )}
          {/* A table that needs a value for a required parameter is asked for it first: Preview
              in its own viewer, Profile in the dialog its handler opens. */}
          {/* Preview, Profile and Policies are icon actions, named by their word, with the
              word's longer telling in the tip. */}
          <Tip text={t("tableReadView.previewTitle")}>
            <ActionIcon
              aria-label={t("tableReadView.previewButton")}
              data-testid="table-read-view-preview"
              onClick={(e) => {
                e.stopPropagation();
                onPreview(table);
              }}
            >
              <Eye size={14} />
            </ActionIcon>
          </Tip>
          {registrar && (
            <Tip text={t("tableReadView.profileTitle")}>
              <ActionIcon
                data-changes="true"
                aria-label={
                  tableProfiles[table.id] === "loading"
                    ? t("tableReadView.profilingButton")
                    : t("tableReadView.profileButton")
                }
                data-testid="table-read-view-profile"
                onClick={(e) => {
                  e.stopPropagation();
                  // The profile is read on Quality, where it lands. A profile already taken is
                  // opened there at once; only from Quality does the button hide it again.
                  const taken = tableProfiles[table.id];
                  if (taken !== undefined && taken !== "loading" && section !== "quality") {
                    setSection("quality");
                    return;
                  }
                  handleProfile(table.id);
                  setSection("quality");
                }}
                loading={tableProfiles[table.id] === "loading"}
                disabled={tableProfiles[table.id] === "loading"}
              >
                <ChartColumn size={14} />
              </ActionIcon>
            </Tip>
          )}
          <Tip text={t("tableReadView.policiesTitle")}>
            <ActionIcon
              aria-label={t("tableReadView.policiesButton")}
              data-testid="table-read-view-policies"
              onClick={(e) => {
                e.stopPropagation();
                navigate("/security/rls", {
                  state: { tableFilter: table.tableName },
                });
              }}
            >
              <ShieldCheck size={14} />
            </ActionIcon>
          </Tip>
          {onInvalidateCache && (
            <Tip text={t("tablesPage.invalidateCache")} named>
              <ActionIcon
                data-changes="true"
                aria-label={t("tablesPage.invalidateCache")}
                data-testid="table-read-view-invalidate-cache"
                loading={invalidating}
                disabled={invalidating}
                onClick={(e) => {
                  e.stopPropagation();
                  onInvalidateCache(table.id);
                }}
              >
                <DatabaseZap size={14} />
              </ActionIcon>
            </Tip>
          )}
          {/* REQ-1958: the editor opens for a caller who is not shown the grant lists and masks
              too; it shows none of them and its save names none, so the store keeps them. */}
          {!platformTable && (
            <ActionIcon
              aria-label={t("tableReadView.editButtonLabel", { name: table.tableName })}
              data-testid="table-read-view-edit"
              onClick={(e) => {
                e.stopPropagation();
                startEditing(table);
              }}
            >
              <Pencil size={14} />
            </ActionIcon>
          )}
          {registrar && onDuplicate && (
            <PanelDuplicate
              name={table.tableName}
              onDuplicate={() => onDuplicate(table)}
              testId="table-read-view-duplicate"
            />
          )}
          {registrar && (
            <PanelWithdraw
              name={table.tableName}
              withdrawn={table.withdrawn}
              consequence={t("tableReadView.withdrawConsequence")}
              region={table.region}
              putBackRegions={putBackRegions}
              scope={table.viewSql != null || table.viewSqlWithheld != null ? "view" : "table"}
              onWithdraw={() => onWithdraw(table.id)}
              onPutBack={(region) => onPutBack(table.id, region)}
              testId="table-read-view"
            />
          )}
          {registrar && (
            <PanelDelete
              itemKey={table.id}
              title={t("tableReadView.deleteTitle", { name: table.tableName })}
              consequence={t("tableReadView.deleteConsequence")}
              ariaLabel={t("tableReadView.deleteButtonLabel", { name: table.tableName })}
              testId="table-read-view-delete"
              onDelete={() => handleDelete(table.id)}
            />
          )}
        </Group>
      </fieldset>
    </PanelActions>
  );
  if (actionsOnly) return actions;

  return (
    <PanelBody>
      <KeepsHistoryNote table={table} navigate={navigate} />
      {/* The same seven sections as the edit form, each read-only. */}
      <PanelStrip>
        <TableSectionTabs value={section} onChange={setSection} />
      </PanelStrip>
      {/* The section in view, as a demo tour step anchors on it (`open: <section>`); Columns
          carries its own. */}
      <PanelBody data-testid={section === "columns" ? undefined : `table-section-${section}-panel`}>
        {section === "identity" && (
          <IdentityRead table={table} source={source} actingRole={actingRole} />
        )}
        {section === "associations" && (
          <TableAssociations
            table={table}
            relationships={relationships}
            leading={[dataProductField(t, table, dataProducts)]}
          />
        )}
        {section === "load" && (
          <>
            <LoadRead table={table} source={source} />
            {/* REQ-2282: how far its natural_language columns are embedded. */}
            <TableEmbeddingLines tableId={table.id} />
          </>
        )}
        {section === "query" && (
          <>
            <QueryRead table={table} actingRole={actingRole} />
            {/* REQ-1986: the table's parameters and which are required. */}
            <ParametersPanel columns={table.columns} />
          </>
        )}
        {section === "quality" && (
          <>
            <QualityRead table={table} source={source} />
            {/* REQ-2123 (amended): a profiler's member opens its runs here as in the editor. */}
            {table.profilerSourceId && registrar && <ProfileRunsButton table={table} />}
            {profileColumnsTable && <LatestProfilePanel profileTable={profileColumnsTable} />}
            {(() => {
              const p = tableProfiles[table.id];
              if (!p) return null;
              if (p === "loading")
                return (
                  <Box
                    ref={profileRef}
                    data-testid="table-read-view-profiling"
                    px="0.75rem"
                    py="0.5rem"
                    fz="0.8rem"
                    c="dimmed"
                  >
                    {t("tableReadView.profilingButton")}
                  </Box>
                );
              if (typeof p === "string")
                return (
                  <Box ref={profileRef} px="0.75rem" py="0.5rem" c="var(--destructive)" fz="0.8rem">
                    {p}
                  </Box>
                );
              const prof = computeProfile(p.columns, p.rows);
              return (
                <Box
                  ref={profileRef}
                  data-testid="table-read-view-profile-result"
                  style={{ borderTop: "1px solid var(--border)" }}
                  px="0.75rem"
                  py="0.5rem"
                >
                  <Box fz="0.75rem" c="dimmed" mb="0.4rem">
                    {t("tableReadView.profileHeading", { count: p.rowCount })}
                  </Box>
                  <Table.ScrollContainer minWidth={640}>
                    <Table className="data-table" style={{ fontSize: "0.72rem" }}>
                      <Table.Thead>
                        <Table.Tr>
                          <Table.Th>{t("tableReadView.colColumn")}</Table.Th>
                          <Table.Th title={t("tableReadView.colNullsTitle")}>
                            {t("tableReadView.colNulls")}
                          </Table.Th>
                          <Table.Th title={t("tableReadView.colBlanksTitle")}>
                            {t("tableReadView.colBlanks")}
                          </Table.Th>
                          <Table.Th title={t("tableReadView.colDistinctTitle")}>
                            {t("tableReadView.colDistinct")}
                          </Table.Th>
                          <Table.Th>{t("tableReadView.colMin")}</Table.Th>
                          <Table.Th>{t("tableReadView.colMax")}</Table.Th>
                          <Table.Th>{t("tableReadView.colMean")}</Table.Th>
                          <Table.Th>{t("tableReadView.colTopValues")}</Table.Th>
                        </Table.Tr>
                      </Table.Thead>
                      <Table.Tbody>
                        {prof.map((c) => {
                          const nullPct =
                            p.rowCount > 0 ? Math.round((c.nullCount / p.rowCount) * 100) : 0;
                          const isHighNull = nullPct >= 50;
                          return (
                            <Table.Tr key={c.col}>
                              <Table.Td style={{ fontFamily: "monospace", fontWeight: 600 }}>
                                {c.col}
                              </Table.Td>
                              <Table.Td>
                                <Group gap="0.4rem" wrap="nowrap">
                                  <Box
                                    style={{
                                      width: 52,
                                      height: 5,
                                      borderRadius: 3,
                                      background: "var(--border)",
                                      position: "relative",
                                      flexShrink: 0,
                                    }}
                                  >
                                    {c.nullCount > 0 && (
                                      <Box
                                        style={{
                                          position: "absolute",
                                          left: 0,
                                          top: 0,
                                          bottom: 0,
                                          width: `${nullPct}%`,
                                          borderRadius: 3,
                                          background: isHighNull
                                            ? "var(--destructive)"
                                            : "var(--text-muted)",
                                        }}
                                      />
                                    )}
                                  </Box>
                                  <Text
                                    span
                                    fz="0.7rem"
                                    c={
                                      isHighNull
                                        ? "var(--destructive)"
                                        : c.nullCount > 0
                                          ? undefined
                                          : "dimmed"
                                    }
                                  >
                                    {c.nullCount > 0 ? `${nullPct}%` : "—"}
                                  </Text>
                                </Group>
                              </Table.Td>
                              <Table.Td c={c.blankCount > 0 ? undefined : "dimmed"}>
                                {c.blankCount > 0 ? c.blankCount : "—"}
                              </Table.Td>
                              <Table.Td>{c.distinctCount}</Table.Td>
                              <Table.Td style={{ fontFamily: "monospace" }}>
                                {c.min !== null ? String(c.min).slice(0, 16) : "—"}
                              </Table.Td>
                              <Table.Td style={{ fontFamily: "monospace" }}>
                                {c.max !== null ? String(c.max).slice(0, 16) : "—"}
                              </Table.Td>
                              <Table.Td style={{ fontFamily: "monospace" }}>
                                {c.mean !== null ? c.mean.toFixed(2) : "—"}
                              </Table.Td>
                              <Table.Td>
                                <Box
                                  style={{
                                    display: "flex",
                                    flexDirection: "column",
                                    gap: "0.18rem",
                                    minWidth: 140,
                                  }}
                                >
                                  {c.topValues.map(({ value, count }) => {
                                    const barPct =
                                      c.topValues[0].count > 0
                                        ? (count / c.topValues[0].count) * 100
                                        : 0;
                                    return (
                                      <Group key={value} gap="0.3rem" wrap="nowrap">
                                        <Box
                                          style={{
                                            width: 52,
                                            height: 5,
                                            borderRadius: 2,
                                            background: "var(--border)",
                                            position: "relative",
                                            flexShrink: 0,
                                          }}
                                        >
                                          <Box
                                            style={{
                                              position: "absolute",
                                              left: 0,
                                              top: 0,
                                              bottom: 0,
                                              width: `${barPct}%`,
                                              borderRadius: 2,
                                              background: "var(--primary)",
                                            }}
                                          />
                                        </Box>
                                        <Text
                                          span
                                          style={{
                                            fontFamily: "monospace",
                                            fontSize: "0.68rem",
                                            whiteSpace: "nowrap",
                                            overflow: "hidden",
                                            maxWidth: 110,
                                            textOverflow: "ellipsis",
                                          }}
                                          title={value}
                                        >
                                          {value.slice(0, 22)}
                                        </Text>
                                        <Text
                                          span
                                          c="dimmed"
                                          fz="0.65rem"
                                          ml="auto"
                                          style={{ flexShrink: 0 }}
                                        >
                                          ×{count}
                                        </Text>
                                      </Group>
                                    );
                                  })}
                                </Box>
                              </Table.Td>
                            </Table.Tr>
                          );
                        })}
                      </Table.Tbody>
                    </Table>
                  </Table.ScrollContainer>
                </Box>
              );
            })()}
          </>
        )}
        {section === "columns" && (
          <div data-testid="table-section-columns-panel">
            {/* The same topics as the column editor: the name first, a tab's attributes after. */}
            <ColumnTabs value={tab} onChange={setTab} shown={shownTabs} nested />
            {tab === "writeGrants" ? (
              // REQ-2074: what each role may write to the table.
              <WriteGrantsPanel
                grants={table.writeGrants}
                columns={table.columns.map((c) => c.columnName)}
                sourceWriteOps={table.writeOps}
                roles={[]}
                kept={false}
              />
            ) : (
              <>
                <Table.ScrollContainer minWidth={480}>
                  <Table className="data-table" style={{ margin: 0 }}>
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>{t("tableReadView.colColumn")}</Table.Th>
                        {tab === "naming" && (
                          <>
                            <Table.Th>{t("tableReadView.colSqlAlias")}</Table.Th>
                            <Table.Th w="60%">{t("tableReadView.colDescription")}</Table.Th>
                          </>
                        )}
                        {tab === "type" && (
                          <>
                            <Table.Th>{t("tableEditForm.dataTypeHeader")}</Table.Th>
                            <Table.Th>{t("tableReadView.colPk")}</Table.Th>
                            <Table.Th>{t("tableReadView.colScope")}</Table.Th>
                          </>
                        )}
                        {tab === "access" && (
                          <>
                            <Table.Th>{t("tableReadView.colVisibleTo")}</Table.Th>
                            <Table.Th>{t("tableReadView.colMasking")}</Table.Th>
                          </>
                        )}
                        {tab === "testing" && (
                          <>
                            <Table.Th>{t("testData.fake")}</Table.Th>
                            <Table.Th>{t("testData.syntheticRule")}</Table.Th>
                            <Table.Th>{t("testData.stable")}</Table.Th>
                          </>
                        )}
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {columnPage.rows
                        .filter((c) => typeof c !== "number")
                        .map((c) => (
                          <Fragment key={c.id}>
                            {c === firstParameter && (
                              <Table.Tr data-testid="table-read-parameters-heading">
                                <Table.Td colSpan={COLUMN_TAB_WIDTH[tab]}>
                                  <Text size="sm" fw={600}>
                                    {t("parametersPanel.title")}
                                  </Text>
                                </Table.Td>
                              </Table.Tr>
                            )}
                            <Table.Tr
                              ref={c.columnName === column ? linkedRow : undefined}
                              className={c.columnName === column ? "row-selected" : undefined}
                              data-linked={c.columnName === column || undefined}
                              data-testid={`table-read-column-${c.columnName}`}
                            >
                              <Table.Td>
                                {/* REQ-1387: glossary term summary card on column-name hover. */}
                                <ColumnGlossaryHover
                                  tableId={table.id}
                                  columnName={c.columnName}
                                  // Every attribute of the column, whichever tab shows it.
                                  definition={[
                                    { label: t("tableReadView.colColumn"), value: c.columnName },
                                    {
                                      label: t("tableReadView.colSqlAlias"),
                                      value: c.computedSqlAlias || "",
                                    },
                                    {
                                      label: t("tableReadView.colDescription"),
                                      value: c.description || "",
                                    },
                                    {
                                      label: t("tableEditForm.dataTypeHeader"),
                                      value: shownType(c.dataType, c.subtype),
                                    },
                                    {
                                      label: t("tableReadView.colPk"),
                                      value: c.isPrimaryKey ? "✓" : "",
                                    },
                                    {
                                      label: t("tableReadView.colScope"),
                                      value: c.scope || t("tableReadView.scopeDomain"),
                                    },
                                    {
                                      label: t("tableReadView.colVisibleTo"),
                                      value:
                                        c.visibleTo === null
                                          ? ""
                                          : c.visibleTo.map((e) => grantLabel(e, t)).join(", "),
                                    },
                                    {
                                      label: t("tableReadView.colMasking"),
                                      value: c.masks === null ? "" : masksSummary(c.masks, t),
                                    },
                                  ]}
                                >
                                  <code>
                                    {c.nativeFilterType
                                      ? parameterName(c.columnName)
                                      : c.columnName}
                                  </code>
                                </ColumnGlossaryHover>
                                {c.nativeFilterType && (
                                  <Badge
                                    ml="0.4rem"
                                    size="xs"
                                    variant="light"
                                    color={c.nativeFilterType === "path_param" ? "yellow" : "blue"}
                                    style={{ fontFamily: "monospace" }}
                                  >
                                    {c.nativeFilterType === "path_param"
                                      ? t("tableReadView.pathBadge")
                                      : t("tableReadView.queryBadge")}
                                  </Badge>
                                )}
                                {c.isForeignKey && (
                                  <Badge
                                    ml="0.4rem"
                                    size="xs"
                                    variant="light"
                                    color="green"
                                    style={{ fontFamily: "monospace" }}
                                  >
                                    {t("tableReadView.fkBadge")}
                                  </Badge>
                                )}
                                {c.isAlternateKey && (
                                  <Badge
                                    ml="0.4rem"
                                    size="xs"
                                    variant="light"
                                    color="yellow"
                                    style={{ fontFamily: "monospace" }}
                                  >
                                    {t("tableReadView.akBadge")}
                                  </Badge>
                                )}{" "}
                                <TagControl
                                  objectType="column"
                                  tableId={table.id}
                                  columnName={c.columnName}
                                  piiTerm={c.piiTerm}
                                  readOnly={platformTable}
                                />
                                <CopiedTagsNote tags={table.copiedTags} column={c.columnName} />
                              </Table.Td>
                              {tab === "naming" && (
                                <>
                                  <Table.Td c={c.alias ? "white" : "dimmed"}>
                                    {c.computedSqlAlias}
                                  </Table.Td>
                                  <Table.Td className="reasoning-cell">
                                    {c.description || ""}
                                  </Table.Td>
                                </>
                              )}
                              {tab === "type" && (
                                <>
                                  <Table.Td ff="monospace">
                                    {shownType(c.dataType, c.subtype)}
                                  </Table.Td>
                                  <Table.Td ta="center">
                                    {c.isPrimaryKey && (
                                      <Text span c="blue">
                                        &#10003;
                                      </Text>
                                    )}
                                  </Table.Td>
                                  <Table.Td>{c.scope || t("tableReadView.scopeDomain")}</Table.Td>
                                </>
                              )}
                              {tab === "testing" && (
                                <>
                                  {/* REQ-1494: what the column shows in test data. No fake is the real
                              value, said as that; a pii column with none is marked. */}
                                  <Table.Td data-testid={`read-fake-${c.columnName}`}>
                                    {c.fake ? (
                                      <Text span ff="monospace" size="sm">
                                        {c.fake}
                                      </Text>
                                    ) : (
                                      <Text span size="sm" c="dimmed">
                                        {t("testData.realValue")}
                                      </Text>
                                    )}
                                    {c.isPii && !c.fake && (
                                      <Badge ml="xs" size="xs" color="red" variant="light">
                                        {t("testData.piiNoFake")}
                                      </Badge>
                                    )}
                                  </Table.Td>
                                  <Table.Td
                                    ff="monospace"
                                    data-testid={`read-rule-${c.columnName}`}
                                  >
                                    {c.syntheticRule || ""}
                                  </Table.Td>
                                  <Table.Td ta="center">
                                    {c.fakeStable && (
                                      <Text span c="blue">
                                        &#10003;
                                      </Text>
                                    )}
                                  </Table.Td>
                                </>
                              )}
                              {tab === "access" && (
                                <>
                                  {/* REQ-1958/REQ-1134: null grant lists are withheld (the caller lacks
                              view_governance), which is said — never shown as "all" or "none". */}
                                  <Table.Td>
                                    {c.visibleTo === null ? (
                                      <Text
                                        span
                                        size="sm"
                                        c="dimmed"
                                        data-testid="grants-not-shown"
                                      >
                                        {t("tableReadView.notShown")}
                                      </Text>
                                    ) : (
                                      <Group gap={4} wrap="nowrap" align="flex-start">
                                        <RestrictedToCell
                                          entries={c.visibleTo}
                                          roles={roles}
                                          testId={`restricted-to-${c.columnName}`}
                                        />
                                        {c.visibleTo.length > 0 && (
                                          <OwnerResolutionIcon
                                            refs={c.visibleTo}
                                            ariaLabel={t("ownerResolution.columnIconLabel")}
                                          />
                                        )}
                                      </Group>
                                    )}
                                  </Table.Td>
                                  <Table.Td c={c.visibleTo === null ? "dimmed" : undefined}>
                                    {c.visibleTo === null
                                      ? t("tableReadView.notShown")
                                      : c.masks !== null && masksSummary(c.masks, t)}
                                  </Table.Td>
                                </>
                              )}
                            </Table.Tr>
                            {tab === "access" && c.masks !== null && c.masks.length > 0 && (
                              <Table.Tr>
                                <Table.Td
                                  colSpan={4}
                                  c="dimmed"
                                  fz="0.75rem"
                                  pl="1.5rem"
                                  data-testid={`mask-list-read-${c.columnName}`}
                                >
                                  {c.masks.map((e, n) => (
                                    <div key={n}>
                                      {t("maskList.entryLine", {
                                        n: n + 1,
                                        to: maskToLabel(e.to, t),
                                        mask: maskSpecLabel(e.mask, t),
                                      })}
                                    </div>
                                  ))}
                                </Table.Td>
                              </Table.Tr>
                            )}
                          </Fragment>
                        ))}
                      <ComputedColumnRows
                        computed={table.computedColumns}
                        shown={columnPage.rows.filter((c) => typeof c === "number")}
                        width={COLUMN_TAB_WIDTH[tab]}
                        typed={tab === "type"}
                        tagged={{
                          tableId: table.id,
                          readOnly: platformTable,
                          copied: table.copiedTags,
                        }}
                      />
                    </Table.Tbody>
                  </Table>
                </Table.ScrollContainer>
                <ListPager state={columnPage.state} />
              </>
            )}
          </div>
        )}
        {actions}
        {/* REQ-1921: out of production, by itself or through its source; its preview still
            reads it, for its domain's stewards. */}
        {(table.withdrawn || table.sourceWithdrawn) && (
          <Text
            size="xs"
            c="dimmed"
            px="0.5rem"
            pb="0.25rem"
            data-testid="table-read-view-withdrawn-note"
          >
            {table.withdrawn
              ? t("tableReadView.withdrawnNote")
              : t("tableReadView.sourceWithdrawnNote", { source: table.sourceId })}
          </Text>
        )}
        {/* REQ-2162: who can read or write each column. */}
        {section === "access" && <TableAccessPanel tableId={table.id} />}
      </PanelBody>
      {deployMsg[table.id] && (
        <Box
          px="0.75rem"
          py="0.5rem"
          fz="0.8rem"
          c={deployMsg[table.id].success ? "var(--color-success, #22c55e)" : "var(--destructive)"}
        >
          {deployMsg[table.id].message}
        </Box>
      )}
    </PanelBody>
  );
}
