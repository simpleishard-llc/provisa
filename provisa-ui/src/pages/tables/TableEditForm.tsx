// Copyright (c) 2026 Kenneth Stott
// Canary: 4a8c1f59-6e3d-4b2a-9f7c-0d5e8b1a3c72
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { TableAccessPanel } from "./TableAccessPanel";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert } from "@mantine/core";
import type {
  DataProduct,
  MutationResult,
  RegisteredTable,
  Relationship,
  Source,
  WriteGrant,
} from "../../types/admin";
import type { Role } from "../../types/auth";
import type { PlatformSettings, TextProposal } from "../../api/admin";
import { useLivePolicyPreview } from "./useLivePolicyPreview";
import { roleTtlRowError, tableTtlSignalError } from "./roleTtl";
import { FormChecks, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { ParametersPanel } from "./ParametersPanel";
import { usePanelDirty } from "../../components/list/panelLeave";
import { TableSectionTabs } from "./TableSectionTabs";
import { PanelBody, PanelStrip } from "../../components/list/PanelBody";
import { WriteGrantsPanel } from "./WriteGrantsPanel";
import { useSetTableWriteGrants } from "../../hooks/useWriteGrants";
import { useTableSection, type TableSection } from "./tableSections";
import { IdentityRead, LoadRead, QualityRead, QueryRead } from "./TableSectionsRead";
import { discoversColumns, isCheckerSource } from "./tableSectionFields";
import { DiscoverColumnsField } from "./DiscoverColumnsField";
import { TableIdentitySection } from "./TableIdentitySection";
import { TableAssociationsSection } from "./TableAssociationsSection";
import { MaterializeRequestNotice } from "../../components/requests/MaterializeRequestNotice";
import { TableLoadSection } from "./TableLoadSection";
import { TableQuerySection } from "./TableQuerySection";
import { TableQualitySection } from "./TableQualitySection";
import { useCopiedTags } from "../../hooks/useCopiedTags";
import { CopiedTagsField, CopiedTagsLine } from "./CopiedTagsField";
import { TableColumnsSection } from "./TableColumnsSection";
import { DeclaredDraftColumns } from "./DeclaredDraftColumns";
import { ProseColumnsField } from "./ProseColumnsField";
import { changedText, showsText, type TextTable } from "./proseColumns";
import type { CacheTtlEdit, UpdateEditCol } from "./tableEditTypes";
import {
  useDescribeUnregistered,
  type UnregisteredTable,
} from "../../hooks/useDescribeUnregistered";

interface TableEditFormProps {
  editingTable: RegisteredTable;
  /** REQ-1531: the domains the member may change, offered by the Domain field. */
  domainChoices: string[];
  setEditingTable: React.Dispatch<React.SetStateAction<RegisteredTable | null>>;
  /**
   * The table as last saved: REQ-2109 judges on it whether its versions exist. Null while the
   * table is being created: the same sections are its create form, and nothing of it is saved yet.
   */
  savedTable: RegisteredTable | null;
  /** REQ-1934: the table's profiler membership as last saved. */
  savedProfilerId: string | null;
  editingColumnTypes: Record<string, string>;
  cacheTtlEdits: Record<number, CacheTtlEdit>;
  setCacheTtlEdits: React.Dispatch<React.SetStateAction<Record<number, CacheTtlEdit>>>;
  sources: Source[];
  roles: Role[];
  dataProducts: DataProduct[]; // REQ-1634
  settings: PlatformSettings | null;
  saving: boolean;
  generateTableDescription: (id: number) => Promise<string>;
  generateColumnDescription: (id: number, colName: string) => Promise<string>;
  cancelEditing: () => void;
  handleSaveEdit: () => void;
  /** What the page has to say of a save that did not go through; shown with Save and Cancel. */
  problem?: string | null;
  /** The column the last Save was refused over: its page of the columns opens (REQ-2367). */
  refusedColumn?: { column: string } | null;
  /** Whether anything of the table has been changed since the form opened. */
  dirty?: boolean;
  updateEditCol: UpdateEditCol;
  /**
   * REQ-1944: the editor holds a hiding right but not table_registration -- only how the columns
   * are hidden (grants, masks, fakes, synthetic rules) is editable; the server refuses the rest.
   */
  hidingOnly?: boolean;
  /** The relationships the table takes part in are listed on Associations. */
  relationships: Relationship[];
  /** The section in view, kept by the page across the read view and the edit form. */
  section?: TableSection;
  onSectionChange?: (section: TableSection) => void;
  /** REQ-1924: the table being created is an OpenAPI table whose operation declares no response
   * schema: its columns are declared in the Columns section before it is registered. */
  declaresColumns?: boolean;
  /** REQ-2282: what a sample of the table being created proposed for its text, if one was read. */
  textProposal?: TextProposal | null;
}

export function TableEditForm({
  editingTable,
  domainChoices,
  setEditingTable,
  savedTable,
  savedProfilerId,
  editingColumnTypes,
  cacheTtlEdits,
  setCacheTtlEdits,
  sources,
  roles,
  dataProducts,
  settings,
  saving,
  generateTableDescription,
  generateColumnDescription,
  cancelEditing,
  handleSaveEdit,
  problem,
  refusedColumn,
  dirty = false,
  updateEditCol,
  hidingOnly = false,
  relationships,
  section: sectionIn,
  onSectionChange,
  declaresColumns = false,
  textProposal = null,
}: TableEditFormProps) {
  const { t } = useTranslation();
  const [section, setSection] = useTableSection(sectionIn, onSectionChange);
  const roleOptions = roles.map((r) => ({ id: r.id, label: r.id }));
  const { setTableWriteGrants } = useSetTableWriteGrants();
  const creating = savedTable === null;
  const textTable: TextTable = {
    table: editingTable.tableName,
    columns: editingTable.columns.map((c) => ({ ...c, name: c.columnName })),
    proposal: textProposal,
  };

  // REQ-1143: live-previewed refresh-policy summary; logic extracted to useLivePolicyPreview.
  const stagedTtl = cacheTtlEdits[editingTable.id]?.value;
  const shownPolicy = useLivePolicyPreview(editingTable, stagedTtl);

  const editSource = sources.find((s) => s.id === editingTable.sourceId);
  // Leaving the panel with something changed asks first (the panel's one mechanism).
  // Named as it was when the form opened: its alias may be what is being changed.
  const [openedAs] = useState(() => editingTable.alias || editingTable.tableName);
  usePanelDirty(dirty, openedAs);
  // REQ-1443: a checker source's table is a results table; the source's type is the one authority.
  const isCheckerTable = isCheckerSource(editSource);
  const effLoadProtected =
    editingTable.loadProtected == null
      ? (editSource?.loadProtected ?? false)
      : editingTable.loadProtected;

  // A __derived__ virtual view has no external source, so the source-freshness controls (cache TTL,
  // replicate, load protection, off-peak) don't apply — the view/MV rebuild path reads only
  // materialize + mv_refresh_interval + change_signal. Materialization is driven by the "Materialized
  // View" checkbox, not replicate. Hide those fields for a view to avoid contradictory knobs. A
  // metric view being created has no SQL yet: the server compiles it from its metrics.
  const isView = editingTable.viewSql != null || editingTable.viewMetrics != null;

  const copied = useCopiedTags(editingTable, hidingOnly);

  // A table being created is described from the source table it will register, by its source,
  // schema, name and columns; a saved one by its id. A view being created reads no source table.
  const { describeTable, describeColumn } = useDescribeUnregistered();
  const unregistered: UnregisteredTable | undefined =
    creating && !isView
      ? {
          sourceId: editingTable.sourceId,
          domainId: editingTable.domainId,
          schemaName: editingTable.schemaName,
          tableName: editingTable.tableName,
          columns: editingTable.columns.map((c) => c.columnName),
        }
      : undefined;
  // REQ-2357: a description refused (a table outside the selected domains) says so with Save and
  // Cancel, and leaves the field as it is.
  const [describeProblem, setDescribeProblem] = useState<string | null>(null);
  const described = async (write: () => Promise<string>): Promise<string> => {
    setDescribeProblem(null);
    try {
      return await write();
    } catch (err) {
      setDescribeProblem(err instanceof Error ? err.message : String(err));
      return "";
    }
  };
  const describe = creating
    ? unregistered && (() => described(() => describeTable(unregistered)))
    : () => described(() => generateTableDescription(editingTable.id));
  const describeCol = creating
    ? unregistered && ((column: string) => described(() => describeColumn(unregistered, column)))
    : (column: string) => described(() => generateColumnDescription(editingTable.id, column));

  // REQ-1907/REQ-930: the table's resolved landing cache_ttl — the staged Cache TTL edit, else the
  // saved table value, else the source's. The global default is the response-cache TTL, not a
  // landing clock, so it is not part of this chain. null = neither sets one.
  const tableCacheTtl =
    stagedTtl === undefined ? editingTable.cacheTtl : stagedTtl === "" ? null : Number(stagedTtl);
  const floorTtl = tableCacheTtl ?? editSource?.cacheTtl ?? null;
  // A ttl/ttl_probe signal (the table's own, else inherited from its source) with no resolved
  // landing TTL has no staleness clock; the save refuses it (tableTtlSignalError).
  const ttlSignalError = !isView && tableTtlSignalError(editingTable, editSource, floorTtl);
  // What Save will refuse on Load and timeliness that the form itself can tell: a ttl signal with
  // no Cache TTL, and a role TTL row that is not valid. Shown on the section's tab.
  const loadErrors =
    (ttlSignalError ? 1 : 0) +
    (isView
      ? 0
      : editingTable.roleTtl.filter((_, i) => roleTtlRowError(editingTable.roleTtl, i) !== null)
          .length);

  // While the table is being created its write grants are kept with it and saved once it exists.
  const saveWriteGrants = async (grants: WriteGrant[]): Promise<MutationResult> => {
    if (!creating) return setTableWriteGrants(editingTable.id, grants);
    setEditingTable({ ...editingTable, writeGrants: grants });
    return { success: true, message: "" };
  };

  return (
    <PanelBody>
      {hidingOnly && (
        <Alert color="blue" data-testid="table-edit-hiding-only">
          {t("tableEditForm.hidingOnlyNote")}
        </Alert>
      )}
      {isView && !hidingOnly && (
        <MaterializeRequestNotice
          view={
            editingTable.materialize
              ? {
                  domainId: editingTable.domainId,
                  ...(editingTable.viewMetrics
                    ? {
                        viewMetrics: {
                          metrics: editingTable.viewMetrics.metrics,
                          dimensions: editingTable.viewMetrics.dimensions,
                          filters: editingTable.viewMetrics.filters,
                        },
                      }
                    : { viewSql: editingTable.viewSql }),
                  tableId: savedTable?.id ?? null,
                }
              : null
          }
        />
      )}
      {/* The same seven sections as the read view, when the table is created and when it is
          edited. To a caller who may change only how columns are hidden the first five show
          read-only; Columns is theirs to edit. */}
      <PanelStrip>
        <TableSectionTabs value={section} onChange={setSection} errors={{ load: loadErrors }} />
      </PanelStrip>
      {section === "identity" &&
        (hidingOnly ? (
          <IdentityRead table={editingTable} source={editSource} />
        ) : (
          <TableIdentitySection
            editingTable={editingTable}
            setEditingTable={setEditingTable}
            isView={isView}
            source={editSource}
            describe={describe}
            domainChoices={domainChoices}
            relationships={relationships}
          />
        ))}
      {section === "associations" && (
        <TableAssociationsSection
          editingTable={editingTable}
          dataProducts={dataProducts}
          relationships={relationships}
        />
      )}
      {section === "load" &&
        (hidingOnly ? (
          <LoadRead table={editingTable} source={editSource} />
        ) : (
          <TableLoadSection
            editingTable={editingTable}
            setEditingTable={setEditingTable}
            saved={savedTable}
            isView={isView}
            shownPolicy={shownPolicy}
            sources={sources}
            editSource={editSource}
            roles={roles}
            settings={settings}
            editingColumnTypes={editingColumnTypes}
            cacheTtlEdits={cacheTtlEdits}
            setCacheTtlEdits={setCacheTtlEdits}
            floorTtl={floorTtl}
            ttlSignalError={Boolean(ttlSignalError)}
            effLoadProtected={Boolean(effLoadProtected)}
          />
        ))}
      {section === "query" &&
        (hidingOnly ? (
          <>
            <QueryRead table={editingTable} />
            <ParametersPanel columns={editingTable.columns} />
          </>
        ) : (
          <TableQuerySection
            editingTable={editingTable}
            setEditingTable={setEditingTable}
            editSource={editSource}
            updateEditCol={updateEditCol}
          />
        ))}
      {section === "quality" &&
        (hidingOnly ? (
          <QualityRead table={editingTable} source={editSource} />
        ) : (
          <TableQualitySection
            editingTable={editingTable}
            setEditingTable={setEditingTable}
            editSource={editSource}
            isCheckerTable={isCheckerTable}
            savedProfilerId={savedProfilerId}
            tableId={creating ? undefined : editingTable.id}
          />
        ))}
      {section === "columns" && creating && declaresColumns && (
        <DeclaredDraftColumns
          editingTable={editingTable}
          setEditingTable={setEditingTable}
          visibleTo={roles.map((r) => r.id)}
        />
      )}
      {/* REQ-1923 (amended 2026-12-12): of a table being registered; a saved table's tags are its
          assignments, edited where every column's are. */}
      {section === "columns" && creating && showsText(textTable) && (
        <FormLayout>
          <ProseColumnsField
            single
            tables={[textTable]}
            // REQ-2282 (ESTIMATE): a table over several files is not counted file by file.
            where={
              editingTable.fileGlob
                ? undefined
                : { sourceId: editingTable.sourceId, schemaName: editingTable.schemaName }
            }
            onChange={(_table, change) =>
              setEditingTable({
                ...editingTable,
                columns: changedText(
                  editingTable.columns,
                  (c) => c.columnName,
                  textProposal,
                  change,
                ),
              })
            }
          />
        </FormLayout>
      )}
      {section === "columns" ? (
        (copied.tags.length > 0 || copied.problem !== null) && (
          <FormLayout>
            <CopiedTagsField
              {...copied}
              declined={editingTable.declinedTags ?? []}
              onChange={(declinedTags) => setEditingTable({ ...editingTable, declinedTags })}
            />
          </FormLayout>
        )
      ) : (
        <CopiedTagsLine count={copied.tags.length} onReview={() => setSection("columns")} />
      )}
      {section === "columns" && (
        <TableColumnsSection
          editingTable={editingTable}
          updateEditCol={updateEditCol}
          editSource={editSource}
          roles={roles}
          hidingOnly={hidingOnly}
          writeGrants={
            // REQ-2074: the grants are saved on their own, apart from the table's other settings.
            <WriteGrantsPanel
              grants={editingTable.writeGrants}
              columns={editingTable.columns.map((c) => c.columnName)}
              sourceWriteOps={editingTable.writeOps}
              roles={roleOptions}
              onSave={hidingOnly ? undefined : saveWriteGrants}
              kept={creating}
            />
          }
          discover={
            !hidingOnly &&
            discoversColumns((editSource?.type ?? "").toLowerCase(), editingTable) && (
              <FormLayout data-testid="table-edit-discover" style={{ marginBottom: "0.75rem" }}>
                <FormChecks>
                  <DiscoverColumnsField
                    checked={editingTable.discover === true}
                    onChange={(discover) => setEditingTable({ ...editingTable, discover })}
                    docs="configuration/#tables"
                    help={t("tableEditForm.discoverHint")}
                  />
                </FormChecks>
              </FormLayout>
            )
          }
          scanTableId={creating ? undefined : editingTable.id}
          describeColumn={describeCol}
          refusedColumn={refusedColumn}
          onComputedChange={
            hidingOnly
              ? undefined
              : (computedColumns) => setEditingTable({ ...editingTable, computedColumns })
          }
        />
      )}
      {/* REQ-2162: who can read or write each column, as the read view shows it. */}
      {section === "access" && <TableAccessPanel tableId={creating ? null : editingTable.id} />}
      {/* In the detail panel these are its head's actions while the table is edited, in place of
          the table's own; under a list row they are the form's last row. */}
      <FormFooter
        panel
        problem={problem ?? describeProblem}
        // Starts where the form's fields start: the card's own inset.
        style={{ padding: "0.75rem 1.5rem" }}
        onSave={handleSaveEdit}
        saving={saving}
        onCancel={cancelEditing}
        saveProps={{ "data-testid": "table-edit-save" }}
        cancelProps={{ "data-testid": "table-edit-cancel" }}
      />
    </PanelBody>
  );
}
