// Copyright (c) 2026 Kenneth Stott
// Canary: f1cb8af4-3963-453c-959e-e5a4d5503201
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Fragment, useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Button, Checkbox, Table, Text, TextInput } from "@mantine/core";
import { Select } from "../../components/Select";
import { Tip } from "../../components/Tip";
import { GrantPicker } from "../../components/GrantPicker";
import { MaskListEditor } from "../../components/MaskListEditor";
import type { ComputedColumn, RegisteredTable, Source, TableColumn } from "../../types/admin";
import type { Role } from "../../types/auth";
import { fetchIrTypes } from "../../api/admin";
import { IR_TYPES_FALLBACK, isMeasured, shownType, toIrType } from "../../irTypes";
import { ListPager } from "../../components/list/ListTable";
import { useListPage } from "../../components/list/useListSortGroup";
import { NumericSizeInputs } from "./NumericSizeInputs";
import { useNumericSizeDrafts } from "./numericSizeDrafts";
import { TestDataColumns } from "./testdata/TestDataColumns";
import { DescriptionField } from "./DescriptionField";
import { ColumnNameCell } from "./ColumnNameCell";
import { ColumnTabs } from "./ColumnTabs";
import { COLUMN_TABS, useColumnTab, type ColumnTab } from "./columnTopics";
import type { ColumnDefinitionLine } from "./ColumnGlossaryHover";
import { QdrantVectorColumns } from "./QdrantVectorColumns";
import { FormLayout } from "../../components/form/FormLayout";
import {
  governanceWithheld,
  masksSummary,
  shownGrants,
  shownGrantsLabel,
  shownMasks,
} from "./helpers";
import type { UpdateEditCol } from "./tableEditTypes";
import { SensitiveHintText, SensitiveScanBar } from "./SensitiveScan";
import { useSensitiveScan } from "./useSensitiveScan";
import { ComputedColumnEditor, ComputedColumnRows } from "./ComputedColumnRows";

/** The Columns section of a table's form: the same when it is created and when it is edited. */
export function TableColumnsSection({
  editingTable,
  updateEditCol,
  editSource,
  roles,
  hidingOnly,
  writeGrants,
  discover,
  describeColumn,
  scanTableId,
  onComputedChange,
  refusedColumn,
}: {
  editingTable: RegisteredTable;
  updateEditCol: UpdateEditCol;
  editSource: Source | undefined;
  roles: Role[];
  hidingOnly: boolean;
  /** The Write grants tab's editor. */
  writeGrants: ReactNode;
  /** REQ-252: reading the columns from the live source, where the table's columns can be. */
  discover?: ReactNode;
  /** Writes a column's description from the saved table; absent while it is being created. */
  describeColumn?: (column: string) => Promise<string>;
  /** REQ-2147: the saved table a scan for sensitive values reads; absent while it is being
   * created, when there is nothing saved to read yet. */
  scanTableId?: number;
  /** REQ-2378: replaces the table's computed columns; absent where they are not edited. */
  onComputedChange?: (computed: ComputedColumn[]) => void;
  /** The column the last Save was refused over, a new object per refusal: its page opens. */
  refusedColumn?: { column: string } | null;
}) {
  const { t } = useTranslation();
  const roleOptions = roles.map((r) => ({ id: r.id, label: r.id }));
  const [generatingColDesc, setGeneratingColDesc] = useState<string | null>(null);
  // The columns whose mask list is open below their row.
  const [masksOpen, setMasksOpen] = useState<Set<string>>(new Set());
  // REQ-1922: what a materialized view's column started with, copied from its source columns.
  const copiedNote = (rules: "masks" | "readers", column: string, from?: string[] | null) =>
    from && from.length > 0 ? (
      <Text size="xs" c="dimmed" data-testid={`copied-${rules}-${column}`}>
        {t(`maskList.copied_${rules}`, { columns: from.join(", ") })}
      </Text>
    ) : null;
  const toggleMasks = (column: string) =>
    setMasksOpen((open) => {
      const next = new Set(open);
      if (next.has(column)) next.delete(column);
      else next.add(column);
      return next;
    });
  // REQ-846: canonical IR type vocabulary for the per-column Data Type override dropdown, fetched
  // from the backend (authoritative list in provisa/core/ir_types.py); fallback if the fetch fails.
  const [irTypes, setIrTypes] = useState<string[]>(IR_TYPES_FALLBACK);
  useEffect(() => {
    fetchIrTypes()
      .then((types) => {
        if (types.length > 0) setIrTypes(types);
      })
      .catch(() => setIrTypes(IR_TYPES_FALLBACK));
  }, []);
  const governanceHidden = governanceWithheld(editingTable);
  // REQ-826: a column of any key declares its size.
  const keyColumns = new Set([
    ...editingTable.columns
      .filter((c) => c.isPrimaryKey || c.isForeignKey || c.isAlternateKey)
      .map((c) => c.columnName),
    ...(editingTable.uniqueConstraints ?? []).flatMap((u) => u.columns),
  ]);
  // The column editor shows a topic at a time. A caller not shown grants is not offered Access;
  // one who may change only how columns are hidden is not offered Testing (their Save writes
  // nothing of a column's test data).
  const shownTabs: ColumnTab[] = COLUMN_TABS.filter(
    (topic) => !(topic === "access" && governanceHidden) && !(topic === "testing" && hidingOnly),
  );
  const [tab, setTab] = useColumnTab(shownTabs);
  const scan = useSensitiveScan(scanTableId);
  const hinted = (scan.state?.hints.length ?? 0) > 0;
  // REQ-2378: the computed column the dialog edits ("new" for one being added).
  const [editingComputed, setEditingComputed] = useState<number | "new" | null>(null);
  const sizeDraft = useNumericSizeDrafts();
  // REQ-2367: the table's columns, then its computed ones, are one list drawn a page at a time.
  // Each row keeps its place in its own array, which is what an edit names.
  const listed = [
    ...editingTable.columns.map((c, i) => ({ name: c.columnName, computed: false, i })),
    ...editingTable.computedColumns.map((c, i) => ({ name: c.name, computed: true, i })),
  ];
  const page = useListPage(listed, "table-columns", {
    of: editingTable.id,
    open: refusedColumn && {
      key: refusedColumn,
      index: listed.findIndex((r) => r.name === refusedColumn.column),
    },
  });
  const pageColumns = page.rows
    .filter((r) => !r.computed)
    .map(({ i }) => ({ c: editingTable.columns[i], i }));
  // The table's column count on the tab in view, which the computed columns' rows span.
  const tabWidth =
    tab === "naming"
      ? 3 + (editSource?.type === "ingest" ? 1 : 0)
      : tab === "type"
        ? 4
        : 3 + (hinted ? 1 : 0);
  // A column's full definition for the hover on its name: every attribute, whichever tab edits it.
  const definitionOf = (c: TableColumn): ColumnDefinitionLine[] => [
    { label: t("tableEditForm.columnHeader"), value: c.columnName },
    { label: t("tableEditForm.sqlAliasHeader"), value: c.alias || c.computedSqlAlias || "" },
    { label: t("tableEditForm.descriptionHeader"), value: c.description || "" },
    ...(editSource?.type === "ingest"
      ? [{ label: t("tableEditForm.jsonPathHeader"), value: c.path || "" }]
      : []),
    { label: t("tableEditForm.dataTypeHeader"), value: shownType(c.dataType, c.subtype) },
    { label: t("tableEditForm.pkHeader"), value: c.isPrimaryKey ? "✓" : "" },
    { label: t("tableEditForm.scopeHeader"), value: c.scope || "domain" },
    ...(governanceHidden
      ? []
      : [
          { label: t("tableEditForm.visibleToHeader"), value: shownGrantsLabel(c.visibleTo, t) },
          { label: t("tableEditForm.maskingHeader"), value: masksSummary(c.masks, t) },
        ]),
  ];
  return (
    <div data-testid="table-section-columns-panel">
      {discover}
      {/* REQ-2000: a Qdrant collection's vectors each name their model here, one editor for the
          table opened unsaved through Register and for a saved one. */}
      {editSource?.type === "qdrant" && !editingTable.queryTemplate && (
        <FormLayout style={{ marginBottom: "0.75rem" }}>
          <QdrantVectorColumns
            sourceId={editingTable.sourceId}
            collection={editingTable.tableName}
            columns={editingTable.columns.map((c) => ({
              name: c.columnName,
              path: c.path,
              embeddingModel: c.embeddingModel,
            }))}
            onModel={(i, m) => updateEditCol(i, "embeddingModel", m)}
          />
        </FormLayout>
      )}
      {/* One tab bar for everything of a column: its own attributes, and its test data. */}
      <ColumnTabs value={tab} onChange={setTab} shown={shownTabs} nested />
      {tab === "access" && <SensitiveScanBar scan={scan} />}
      {tab === "writeGrants" ? (
        writeGrants
      ) : tab === "testing" ? (
        <TestDataColumns
          table={editingTable}
          updateEditCol={updateEditCol}
          refusedColumn={refusedColumn}
        />
      ) : (
        <>
          <Table.ScrollContainer minWidth={640}>
            <Table className="data-table" style={{ margin: "0 0 0.5rem" }}>
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>{t("tableEditForm.columnHeader")}</Table.Th>
                  {tab === "naming" && (
                    <>
                      <Table.Th>{t("tableEditForm.sqlAliasHeader")}</Table.Th>
                      <Table.Th w="60%">{t("tableEditForm.descriptionHeader")}</Table.Th>
                      {editSource?.type === "ingest" && (
                        <Table.Th>{t("tableEditForm.jsonPathHeader")}</Table.Th>
                      )}
                    </>
                  )}
                  {tab === "type" && (
                    <>
                      <Table.Th>{t("tableEditForm.dataTypeHeader")}</Table.Th>
                      <Table.Th>{t("tableEditForm.pkHeader")}</Table.Th>
                      <Table.Th>{t("tableEditForm.scopeHeader")}</Table.Th>
                    </>
                  )}
                  {/* REQ-1958: a caller who is not shown a column's grant lists and mask edits
                  the table without them: the Access tab is not offered, the save names none
                  and the store keeps them. */}
                  {tab === "access" && (
                    <>
                      <Table.Th>{t("tableEditForm.visibleToHeader")}</Table.Th>
                      <Table.Th>{t("tableEditForm.maskingHeader")}</Table.Th>
                      {hinted && <Table.Th>{t("sensitiveScan.header")}</Table.Th>}
                    </>
                  )}
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {pageColumns.map(({ c, i }) => (
                  <Fragment key={c.id}>
                    <Table.Tr data-testid={`column-row-${c.columnName}`}>
                      <ColumnNameCell table={editingTable} c={c} definition={definitionOf(c)} />
                      {tab === "naming" && (
                        <>
                          <Table.Td>
                            <TextInput
                              aria-label={t("tableEditForm.sqlAliasHeader")}
                              value={c.alias || c.computedSqlAlias}
                              onChange={(e) => updateEditCol(i, "alias", e.target.value)}
                              disabled={hidingOnly}
                            />
                          </Table.Td>
                          <Table.Td>
                            {hidingOnly ? (
                              <Text size="sm">{c.description || ""}</Text>
                            ) : (
                              <DescriptionField
                                value={c.description || ""}
                                onChange={(v) => updateEditCol(i, "description", v)}
                                placeholder={t("tableEditForm.descriptionHeader")}
                                rows={1}
                                generating={generatingColDesc === c.columnName}
                                onGenerate={
                                  describeColumn &&
                                  (async () => {
                                    setGeneratingColDesc(c.columnName);
                                    try {
                                      const desc = await describeColumn(c.columnName);
                                      if (desc) updateEditCol(i, "description", desc);
                                    } catch (err) {
                                      console.error("generateColumnDescription failed:", err);
                                    } finally {
                                      setGeneratingColDesc(null);
                                    }
                                  })
                                }
                              />
                            )}
                          </Table.Td>
                          {editSource?.type === "ingest" && (
                            <Table.Td>
                              <TextInput
                                aria-label={t("tableEditForm.jsonPathHeader")}
                                value={c.path || ""}
                                onChange={(e) => updateEditCol(i, "path", e.target.value)}
                                disabled={hidingOnly}
                                placeholder="payload.order_id"
                                data-testid={`table-edit-col-path-${c.columnName}`}
                              />
                            </Table.Td>
                          )}
                        </>
                      )}
                      {tab === "type" && (
                        <>
                          <Table.Td>
                            <Select
                              aria-label={t("tableEditForm.dataTypeHeader")}
                              placeholder={t("tableEditForm.dataTypePlaceholder")}
                              data={Array.from(
                                new Set([
                                  ...(c.dataType ? [toIrType(c.dataType)] : []),
                                  ...irTypes,
                                ]),
                              ).map((v) => ({ value: v, label: v }))}
                              value={c.dataType ? toIrType(c.dataType) : null}
                              onChange={(v) => updateEditCol(i, "dataType", v ?? "")}
                              disabled={hidingOnly}
                              searchable
                              comboboxProps={{ withinPortal: true }}
                              styles={{ input: { fontFamily: "monospace" } }}
                            />
                            {c.subtype && (
                              // REQ-2171: the subtype the column was registered as, beside its base.
                              <Text
                                size="xs"
                                ff="monospace"
                                c="dimmed"
                                data-testid={`edit-table-col-subtype-${c.columnName}`}
                              >
                                {shownType(c.dataType, c.subtype)}
                              </Text>
                            )}
                            {c.dataType && toIrType(c.dataType) === "numeric" && (
                              <NumericSizeInputs
                                key={c.columnName}
                                draft={sizeDraft(c.columnName)}
                                dataType={c.dataType}
                                onChange={(v) => updateEditCol(i, "dataType", v)}
                                disabled={hidingOnly}
                                inKey={keyColumns.has(c.columnName)}
                                measured={
                                  isMeasured(c)
                                    ? {
                                        declared: c.declareSize ?? false,
                                        onDeclare: (on) => updateEditCol(i, "declareSize", on),
                                      }
                                    : undefined
                                }
                                testId={`edit-table-col-numeric-size-${c.columnName}`}
                              />
                            )}
                          </Table.Td>
                          <Table.Td style={{ textAlign: "center" }}>
                            <Tip text={t("tableEditForm.primaryKeyAria")}>
                              <Checkbox
                                aria-label={t("tableEditForm.primaryKeyAria")}
                                checked={c.isPrimaryKey || false}
                                disabled={hidingOnly}
                                onChange={(e) =>
                                  updateEditCol(i, "isPrimaryKey", e.currentTarget.checked)
                                }
                              />
                            </Tip>
                          </Table.Td>
                          <Table.Td>
                            <Select
                              aria-label={t("tableEditForm.scopeHeader")}
                              title={t("tableEditForm.scopeHelp")}
                              data={[
                                { value: "domain", label: t("tableEditForm.scopeDomain") },
                                { value: "listed", label: t("tableEditForm.scopeListed") },
                                { value: "public", label: t("tableEditForm.scopePublic") },
                                {
                                  value: "own-domain",
                                  label: t("tableEditForm.scopeOwnDomain"),
                                },
                              ]}
                              value={c.scope || "domain"}
                              onChange={(v) => updateEditCol(i, "scope", v ?? "domain")}
                              disabled={hidingOnly}
                              comboboxProps={{ withinPortal: true }}
                              allowDeselect={false}
                            />
                          </Table.Td>
                        </>
                      )}
                      {tab === "access" && (
                        <>
                          <Table.Td>
                            <GrantPicker
                              options={roleOptions}
                              value={shownGrants(c.visibleTo)}
                              onChange={(selected) => updateEditCol(i, "visibleTo", selected)}
                              ariaLabel={t("tableEditForm.visibleToHeader")}
                            />
                            {copiedNote("readers", c.columnName, c.readersCopiedFrom)}
                          </Table.Td>
                          <Table.Td>
                            <Button
                              variant="subtle"
                              size="xs"
                              aria-expanded={masksOpen.has(c.columnName)}
                              onClick={() => toggleMasks(c.columnName)}
                              data-testid={`mask-toggle-${c.columnName}`}
                            >
                              {masksSummary(c.masks, t)}
                            </Button>
                            {copiedNote("masks", c.columnName, c.masksCopiedFrom)}
                          </Table.Td>
                          {hinted && (
                            <Table.Td>
                              <SensitiveHintText
                                column={c.columnName}
                                hints={scan.hintsOf(c.columnName)}
                              />
                            </Table.Td>
                          )}
                        </>
                      )}
                    </Table.Tr>
                    {tab === "access" && masksOpen.has(c.columnName) && (
                      <Table.Tr>
                        <Table.Td colSpan={hinted ? 5 : 4} style={{ paddingInlineStart: "1.5rem" }}>
                          <MaskListEditor
                            value={shownMasks(c.masks)}
                            onChange={(next) => updateEditCol(i, "masks", next)}
                            roleOptions={roleOptions}
                            dataType={c.dataType || null}
                            testId={`mask-list-${c.columnName}`}
                          />
                        </Table.Td>
                      </Table.Tr>
                    )}
                  </Fragment>
                ))}
                <ComputedColumnRows
                  computed={editingTable.computedColumns}
                  shown={page.rows.filter((r) => r.computed).map((r) => r.i)}
                  width={tabWidth}
                  typed={tab === "type"}
                  onEdit={onComputedChange && setEditingComputed}
                  onChange={onComputedChange}
                />
              </Table.Tbody>
            </Table>
          </Table.ScrollContainer>
          <ListPager state={page.state} />
        </>
      )}
      {onComputedChange && tab !== "writeGrants" && tab !== "testing" && (
        <ComputedColumnEditor
          computed={editingTable.computedColumns}
          onChange={(next) => {
            onComputedChange(next);
            // One just added is listed last: its page opens.
            if (editingComputed === "new")
              page.showRow(editingTable.columns.length + next.length - 1);
          }}
          editing={editingComputed}
          setEditing={setEditingComputed}
        />
      )}
    </div>
  );
}
