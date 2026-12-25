// Copyright (c) 2026 Kenneth Stott
// Canary: 5c1e8126-83d6-4b4d-afb2-d8812e3b10fb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The per-column editor table of the Register Table form, extracted so RegisterTableForm stays
// within its line budget (REQ-788 wiring needed the room). Pure presentation over the form's
// column state; updateCol mutates one column's one field.

import { RestrictedToCell } from "../../components/RestrictedToCell";
import { RestrictedToInherited } from "../../components/RestrictedToInherited";
import { Tip } from "../../components/Tip";
import { Fragment, useEffect, useRef, useState } from "react";
import { Button, Checkbox, Table, Text, TextInput } from "@mantine/core";
import { Select } from "../../components/Select";
import { MultiSelect } from "../../components/MultiSelect";
import { useTranslation } from "react-i18next";

import { isMeasured, shownType, toIrType } from "../../irTypes";
import { ListPager } from "../../components/list/ListTable";
import { useListPage } from "../../components/list/useListSortGroup";
import { NumericSizeInputs } from "./NumericSizeInputs";
import { useNumericSizeDrafts } from "./numericSizeDrafts";
import type { Role } from "../../types/auth";
import type { ColumnForm } from "./types";
import { MaskListEditor } from "../../components/MaskListEditor";
import type { MaskEntry } from "../../lib/masks";
import { masksSummary } from "./helpers";
import { ColumnGlossaryHover, type ColumnDefinitionLine } from "./ColumnGlossaryHover";
import { ColumnTabs } from "./ColumnTabs";
import { DescriptionField } from "./DescriptionField";
import { ColumnBadge } from "./ColumnBadge";
import { METADATA_TABS, useColumnTab, type ColumnTab } from "./columnTopics";

export function ColumnsTable({
  columns,
  updateCol,
  roles,
  irTypes,
  sourceType,
  readOnly = false,
  tableId,
  testId,
  describeColumn,
  setError,
  empty,
  tabs = METADATA_TABS,
  selectable = true,
  tabValue,
  onTabChange,
  physicalNames = false,
  marked,
  refusedColumn,
}: {
  columns: ColumnForm[];
  /** The column the last Save was refused over, a new object per refusal: its page opens. */
  refusedColumn?: { column: string } | null;
  /** Read-only: the column a link names, its row marked and brought into view. */
  marked?: string;
  /** Read-only: the admin's read of the columns' own names, each with its SQL alias (a command's
   *  output columns, REQ-1159); else the consumer's view, one queried name per column (REQ-2158). */
  physicalNames?: boolean;
  /** The topics shown; a command's output columns have no Type tab's key and scope. */
  tabs?: ColumnTab[];
  /** Whether each row has the checkbox that includes it: a registering table's columns do. */
  selectable?: boolean;
  /** The tab in view, when the page holds it (its deep link); else the editor holds it. */
  tabValue?: ColumnTab;
  onTabChange?: (tab: ColumnTab) => void;
  /** Absent in read-only mode: nothing is edited. */
  updateCol?: (
    i: number,
    key: keyof ColumnForm,
    value: string | boolean | string[] | MaskEntry[],
  ) => void;
  /** The roles the page loaded: the editor's grant options, and in read-only mode what a read
   *  grant's +N lists (REQ-2365). */
  roles: Pick<Role, "id" | "parents">[];
  irTypes: string[];
  sourceType: string;
  /** REQ-2239 (amended 2026-11-11): the same table, read-only -- a column of a data product's
   *  contract looks as it does here, its mask a badge beside its name. REQ-2158 (amended
   *  2026-11-25): its consumers see each column by the one name they query it by, so this table
   *  names it once, as Name, with no physical name and no SQL Alias column. */
  readOnly?: boolean;
  /** The registered table the columns are of, for their glossary hover. */
  tableId?: number;
  testId?: string;
  /** The AI describe of one column, by name: the sparkle on its description. */
  describeColumn?: (column: string) => Promise<string>;
  /** Where a describe that failed says so. */
  setError?: (e: string | null) => void;
  /** Read-only: what each tab says in place of a header-only table when there are no columns. */
  empty?: string;
}) {
  if (readOnly) {
    return (
      <ReadOnlyColumns
        columns={columns}
        roles={roles}
        sourceType={sourceType}
        tableId={tableId}
        testId={testId}
        empty={empty}
        tabs={tabs}
        tabValue={tabValue}
        onTabChange={onTabChange}
        physicalNames={physicalNames}
        marked={marked}
      />
    );
  }
  if (updateCol === undefined) throw new Error("ColumnsTable: updateCol is required to edit");
  return (
    <EditableColumns
      columns={columns}
      updateCol={updateCol}
      roles={roles}
      irTypes={irTypes}
      sourceType={sourceType}
      describeColumn={describeColumn}
      setError={setError}
      tabs={tabs}
      selectable={selectable}
      refusedColumn={refusedColumn}
      tabValue={tabValue}
      onTabChange={onTabChange}
    />
  );
}

/** What a list of columns is of: other columns open on its first page (REQ-2367). */
const listOf = (columns: ColumnForm[]): string => columns.map((c) => c.name).join("\n");

/** A column's every attribute, as the hover lists it. A consumer's view (``consumer``) names the
 *  column once, by the name it is queried by (REQ-2158, amended 2026-11-25). */
function useDefinitionOf(sourceType: string, consumer = false) {
  const { t } = useTranslation();
  return (col: ColumnForm): ColumnDefinitionLine[] => [
    ...(consumer
      ? [{ label: t("dataProductsTab.colName"), value: col.name }]
      : [
          { label: t("registerTableForm.colHeaderColumn"), value: col.name },
          { label: t("registerTableForm.colHeaderAlias"), value: col.alias || "" },
        ]),
    { label: t("registerTableForm.colHeaderDescription"), value: col.description },
    ...(sourceType === "ingest"
      ? [{ label: t("registerTableForm.colHeaderJsonPath"), value: col.path ?? "" }]
      : []),
    {
      label: t("registerTableForm.colHeaderDataType"),
      value: shownType(col.dataType, col.subtype),
    },
    {
      label: t("registerTableForm.colHeaderPk"),
      value: col.isPrimaryKey ? "✓" : "",
    },
    { label: t("registerTableForm.colHeaderScope"), value: col.scope },
    { label: t("registerTableForm.colHeaderVisibleTo"), value: col.visibleTo.join(", ") },
    { label: t("registerTableForm.colHeaderMasking"), value: masksSummary(col.masks, t) },
  ];
}

/** The kinds of a column's masks, in words; empty when it is unmasked. */
function maskKinds(col: ColumnForm, t: (k: string) => string): string {
  return col.masks
    .map((m) => (m.mask ? t(`maskList.${m.mask.type}`) : t("maskList.unmasked")))
    .join(", ");
}

function ReadOnlyColumns({
  columns,
  roles,
  sourceType,
  tableId,
  testId,
  empty,
  tabs,
  tabValue,
  onTabChange,
  physicalNames,
  marked,
}: {
  columns: ColumnForm[];
  roles: Pick<Role, "id" | "parents">[];
  sourceType: string;
  tableId?: number;
  testId?: string;
  empty?: string;
  tabs: ColumnTab[];
  tabValue?: ColumnTab;
  onTabChange?: (tab: ColumnTab) => void;
  physicalNames: boolean;
  marked?: string;
}) {
  const { t } = useTranslation();
  // REQ-2367: one page of the columns is drawn, first the one holding the column a link names.
  const page = useListPage(columns, `${testId ?? "columns"}-list`, {
    of: listOf(columns),
    open:
      marked === undefined
        ? null
        : { key: marked, index: columns.findIndex((c) => c.name === marked) },
  });
  // The row a link names is brought into view when it is first shown, not at each render.
  const markedRow = useRef<HTMLTableRowElement | null>(null);
  useEffect(() => {
    markedRow.current?.scrollIntoView({ block: "center" });
  }, [marked]);
  const [heldTab, setHeldTab] = useColumnTab(tabs);
  const tab = tabValue ?? heldTab;
  const setTab = onTabChange ?? setHeldTab;
  const definitionOf = useDefinitionOf(sourceType, !physicalNames);
  return (
    <>
      <ColumnTabs value={tab} onChange={setTab} shown={tabs} nested />
      {columns.length === 0 && empty !== undefined ? (
        <Text size="sm" c="dimmed" data-testid={testId && `${testId}-empty`}>
          {empty}
        </Text>
      ) : (
        <Table.ScrollContainer minWidth={480}>
          <Table striped withTableBorder verticalSpacing="xs" data-testid={testId}>
            <Table.Thead>
              <Table.Tr>
                <Table.Th>
                  {physicalNames
                    ? t("registerTableForm.colHeaderColumn")
                    : t("dataProductsTab.colName")}
                </Table.Th>
                {tab === "naming" && (
                  <>
                    {physicalNames && <Table.Th>{t("registerTableForm.colHeaderAlias")}</Table.Th>}
                    <Table.Th w="60%">{t("registerTableForm.colHeaderDescription")}</Table.Th>
                  </>
                )}
                {tab === "type" && (
                  <>
                    <Table.Th>{t("registerTableForm.colHeaderDataType")}</Table.Th>
                    <Table.Th ta="center">{t("registerTableForm.colHeaderPk")}</Table.Th>
                    <Table.Th>{t("registerTableForm.colHeaderScope")}</Table.Th>
                  </>
                )}
                {tab === "access" && (
                  <>
                    <Table.Th>{t("registerTableForm.colHeaderVisibleTo")}</Table.Th>
                    <Table.Th>{t("registerTableForm.colHeaderMasking")}</Table.Th>
                  </>
                )}
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {page.rows.map((col) => (
                <Table.Tr
                  key={col.name}
                  ref={col.name === marked ? markedRow : undefined}
                  className={col.name === marked ? "row-selected" : undefined}
                  data-linked={col.name === marked || undefined}
                  data-testid={testId && `${testId}-col-${col.name}`}
                >
                  <Table.Td ff="monospace" fz="sm">
                    <ColumnGlossaryHover
                      tableId={tableId}
                      columnName={col.name}
                      queried={!physicalNames}
                      definition={definitionOf(col)}
                    >
                      <Text
                        ff="monospace"
                        fz="sm"
                        truncate="end"
                        maw={220}
                        component="span"
                        style={{ display: "inline-block", verticalAlign: "bottom" }}
                      >
                        {col.name}
                      </Text>
                    </ColumnGlossaryHover>
                    {col.masks.some((m) => m.mask) && (
                      <ColumnBadge color="orange">{maskKinds(col, t)}</ColumnBadge>
                    )}
                  </Table.Td>
                  {tab === "naming" && (
                    <>
                      {physicalNames && <Table.Td fz="sm">{col.alias}</Table.Td>}
                      <Table.Td fz="sm">{col.description}</Table.Td>
                    </>
                  )}
                  {tab === "type" && (
                    <>
                      <Table.Td fz="sm" ff="monospace">
                        {shownType(col.dataType, col.subtype)}
                      </Table.Td>
                      <Table.Td ta="center">{col.isPrimaryKey ? "✓" : ""}</Table.Td>
                      <Table.Td fz="sm">{col.scope}</Table.Td>
                    </>
                  )}
                  {tab === "access" && (
                    <>
                      <Table.Td fz="sm">
                        <RestrictedToCell
                          entries={col.visibleTo}
                          roles={roles}
                          testId={testId && `${testId}-restricted-${col.name}`}
                        />
                      </Table.Td>
                      <Table.Td fz="sm">{maskKinds(col, t) || t("maskList.unmasked")}</Table.Td>
                    </>
                  )}
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
        </Table.ScrollContainer>
      )}
      <ListPager state={page.state} />
    </>
  );
}

function EditableColumns({
  columns,
  updateCol,
  roles,
  irTypes,
  sourceType,
  describeColumn,
  setError,
  tabs,
  selectable,
  tabValue,
  onTabChange,
  refusedColumn,
}: {
  columns: ColumnForm[];
  updateCol: (
    i: number,
    key: keyof ColumnForm,
    value: string | boolean | string[] | MaskEntry[],
  ) => void;
  roles: Pick<Role, "id" | "parents">[];
  irTypes: string[];
  sourceType: string;
  describeColumn?: (column: string) => Promise<string>;
  setError?: (e: string | null) => void;
  tabs: ColumnTab[];
  selectable: boolean;
  tabValue?: ColumnTab;
  onTabChange?: (tab: ColumnTab) => void;
  refusedColumn?: { column: string } | null;
}) {
  const { t } = useTranslation();
  // REQ-2367: one page of the columns is drawn. An edit names a column by its place among all.
  const page = useListPage(columns, "columns-list", {
    of: listOf(columns),
    open: refusedColumn && {
      key: refusedColumn,
      index: columns.findIndex((c) => c.name === refusedColumn.column),
    },
  });
  const sizeDraft = useNumericSizeDrafts();
  // A table not registered yet has no test data: its columns' own attributes only.
  const [heldTab, setHeldTab] = useColumnTab(tabs);
  const tab = tabValue ?? heldTab;
  const setTab = onTabChange ?? setHeldTab;
  // The column whose description the AI is writing.
  const [describing, setDescribing] = useState<string | null>(null);
  const generateFor = (i: number, column: string) =>
    describeColumn &&
    (async () => {
      setDescribing(column);
      try {
        const desc = await describeColumn(column);
        if (desc) updateCol(i, "description", desc);
      } catch (err) {
        if (setError === undefined) throw err;
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setDescribing(null);
      }
    });
  // The columns whose mask list is open below their row.
  const [masksOpen, setMasksOpen] = useState<Set<string>>(new Set());
  const toggleMasks = (column: string) =>
    setMasksOpen((open) => {
      const next = new Set(open);
      if (next.has(column)) next.delete(column);
      else next.add(column);
      return next;
    });
  // What Save will refuse, per tab: a selected column with no data type.
  const errors = { type: columns.filter((c) => c.selected && !c.dataType).length };
  const definitionOf = useDefinitionOf(sourceType);
  return (
    <>
      <ColumnTabs value={tab} onChange={setTab} shown={tabs} errors={errors} />
      <Table.ScrollContainer minWidth={640}>
        <Table striped highlightOnHover withTableBorder verticalSpacing="xs">
          <Table.Thead>
            <Table.Tr>
              {selectable && <Table.Th></Table.Th>}
              <Table.Th>{t("registerTableForm.colHeaderColumn")}</Table.Th>
              {tab === "naming" && (
                <>
                  <Table.Th>{t("registerTableForm.colHeaderAlias")}</Table.Th>
                  <Table.Th w="60%">{t("registerTableForm.colHeaderDescription")}</Table.Th>
                  {sourceType === "ingest" && (
                    <Table.Th>{t("registerTableForm.colHeaderJsonPath")}</Table.Th>
                  )}
                </>
              )}
              {tab === "type" && (
                <>
                  <Table.Th>{t("registerTableForm.colHeaderDataType")}</Table.Th>
                  <Table.Th ta="center">{t("registerTableForm.colHeaderPk")}</Table.Th>
                  <Table.Th>{t("registerTableForm.colHeaderScope")}</Table.Th>
                </>
              )}
              {tab === "access" && (
                <>
                  <Table.Th>{t("registerTableForm.colHeaderVisibleTo")}</Table.Th>
                  <Table.Th>{t("registerTableForm.colHeaderMasking")}</Table.Th>
                </>
              )}
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {page.rows
              .map((col, at) => ({ col, i: page.first + at }))
              .map(({ col, i }) => (
                <Fragment key={col.name}>
                  <Table.Tr>
                    {selectable && (
                      <Table.Td>
                        <Checkbox
                          checked={col.selected}
                          onChange={(e) => updateCol(i, "selected", e.currentTarget.checked)}
                          aria-label={t("registerTableForm.includeColumnAriaLabel", {
                            name: col.name,
                          })}
                          data-testid={`register-table-col-selected-${col.name}`}
                        />
                      </Table.Td>
                    )}
                    <Table.Td ff="monospace" fz="sm">
                      <ColumnGlossaryHover columnName={col.name} definition={definitionOf(col)}>
                        {/* A raw source column name can run to 60+ characters: it is cut with an
                      ellipsis here, and the hover shows it whole with the rest of the column. */}
                        <Text
                          ff="monospace"
                          fz="sm"
                          truncate="end"
                          maw={220}
                          component="span"
                          style={{ display: "inline-block", verticalAlign: "bottom" }}
                        >
                          {col.name}
                        </Text>
                      </ColumnGlossaryHover>
                    </Table.Td>
                    {tab === "naming" && (
                      <>
                        <Table.Td>
                          <TextInput
                            aria-label={t("registerTableForm.colHeaderAlias")}
                            value={col.alias || ""}
                            onChange={(e) => updateCol(i, "alias", e.currentTarget.value)}
                          />
                        </Table.Td>
                        <Table.Td data-testid={`register-table-col-description-${col.name}`}>
                          <DescriptionField
                            value={col.description}
                            onChange={(v) => updateCol(i, "description", v)}
                            placeholder={t("registerTableForm.descriptionColPlaceholder")}
                            ariaLabel={t("registerTableForm.colHeaderDescription")}
                            rows={1}
                            generating={describing === col.name}
                            onGenerate={generateFor(i, col.name)}
                          />
                        </Table.Td>
                        {sourceType === "ingest" && (
                          <Table.Td>
                            <TextInput
                              aria-label={t("registerTableForm.colHeaderJsonPath")}
                              value={col.path ?? ""}
                              onChange={(e) => updateCol(i, "path", e.currentTarget.value)}
                              placeholder="payload.order_id"
                              data-testid={`register-table-col-path-${col.name}`}
                            />
                          </Table.Td>
                        )}
                      </>
                    )}
                    {tab === "type" && (
                      <>
                        <Table.Td>
                          <Select
                            aria-label={t("registerTableForm.colHeaderDataType")}
                            placeholder={t("registerTableForm.dataTypePlaceholder")}
                            data={Array.from(
                              new Set([
                                ...(col.dataType ? [toIrType(col.dataType)] : []),
                                ...irTypes,
                              ]),
                            )}
                            value={col.dataType ? toIrType(col.dataType) : null}
                            onChange={(v) => updateCol(i, "dataType", v ?? "")}
                            error={col.selected && !col.dataType}
                            searchable
                            allowDeselect={false}
                            data-testid={`register-table-col-datatype-${col.name}`}
                          />
                          {col.subtype && (
                            // REQ-2171: the subtype the column registers as, beside its base.
                            <Text
                              size="xs"
                              ff="monospace"
                              c="dimmed"
                              data-testid={`register-table-col-subtype-${col.name}`}
                            >
                              {shownType(col.dataType, col.subtype)}
                            </Text>
                          )}
                          {col.dataType && toIrType(col.dataType) === "numeric" && (
                            <NumericSizeInputs
                              key={col.name}
                              draft={sizeDraft(col.name)}
                              dataType={col.dataType}
                              onChange={(v) => updateCol(i, "dataType", v)}
                              inKey={col.isPrimaryKey}
                              measured={
                                isMeasured(col)
                                  ? {
                                      declared: col.declareSize ?? false,
                                      onDeclare: (on) => updateCol(i, "declareSize", on),
                                    }
                                  : undefined
                              }
                              testId={`register-table-col-numeric-size-${col.name}`}
                            />
                          )}
                        </Table.Td>
                        <Table.Td ta="center">
                          <Tip text={t("registerTableForm.primaryKeyTitle")}>
                            <Checkbox
                              checked={col.isPrimaryKey}
                              onChange={(e) =>
                                updateCol(i, "isPrimaryKey", e.currentTarget.checked)
                              }
                              aria-label={t("registerTableForm.primaryKeyAriaLabel", {
                                name: col.name,
                              })}
                              data-testid={`register-table-col-pk-${col.name}`}
                            />
                          </Tip>
                        </Table.Td>
                        <Table.Td>
                          <Select
                            aria-label={t("registerTableForm.colHeaderScope")}
                            title={t("registerTableForm.scopeHelp")}
                            data={[
                              { value: "domain", label: t("registerTableForm.scopeDomain") },
                              { value: "listed", label: t("registerTableForm.scopeListed") },
                              { value: "public", label: t("registerTableForm.scopePublic") },
                              {
                                value: "own-domain",
                                label: t("registerTableForm.scopeOwnDomain"),
                              },
                            ]}
                            value={col.scope}
                            onChange={(v) => updateCol(i, "scope", v ?? "domain")}
                            allowDeselect={false}
                          />
                        </Table.Td>
                      </>
                    )}
                    {tab === "access" && (
                      <>
                        <Table.Td>
                          <MultiSelect
                            options={roles.map((r) => ({ id: r.id, label: r.id }))}
                            value={col.visibleTo}
                            onChange={(selected) => updateCol(i, "visibleTo", selected)}
                            ariaLabel={t("registerTableForm.colHeaderVisibleTo")}
                          />
                          <RestrictedToInherited
                            value={col.visibleTo}
                            roles={roles}
                            testId={`col-inherited-${col.name}`}
                          />
                        </Table.Td>
                        <Table.Td>
                          <Button
                            variant="subtle"
                            size="xs"
                            aria-expanded={masksOpen.has(col.name)}
                            onClick={() => toggleMasks(col.name)}
                            data-testid={`register-mask-toggle-${col.name}`}
                          >
                            {masksSummary(col.masks, t)}
                          </Button>
                        </Table.Td>
                      </>
                    )}
                  </Table.Tr>
                  {tab === "access" && masksOpen.has(col.name) && (
                    <Table.Tr>
                      {selectable && <Table.Td></Table.Td>}
                      <Table.Td colSpan={4}>
                        <MaskListEditor
                          value={col.masks}
                          onChange={(next) => updateCol(i, "masks", next)}
                          roleOptions={roles.map((r) => ({ id: r.id, label: r.id }))}
                          dataType={col.dataType || null}
                          testId={`register-mask-list-${col.name}`}
                        />
                      </Table.Td>
                    </Table.Tr>
                  )}
                </Fragment>
              ))}
          </Table.Tbody>
        </Table>
      </Table.ScrollContainer>
      <ListPager state={page.state} />
    </>
  );
}
