// Copyright (c) 2026 Kenneth Stott
// Canary: e79cb9b1-d78b-4d3b-a2b8-4cc6b7a399f9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Checkbox, Text, TextInput } from "@mantine/core";
import { DataMultiSelect as MultiSelect, Select } from "../Select";
import type { ListedTable } from "../../types/admin";
import type { TrackedFunction } from "../../api/actions";
import { isCodeResolver, keyColumns, tableRef, type RelForm } from "./relationship-types";
import { FormChecks, FormField, FormFooter, FormIdentifiers, FormLayout } from "../form/FormLayout";
import { ResolverIncrementalFields } from "./ResolverIncrementalFields";

interface AddRelationshipFormProps {
  form: RelForm;
  setForm: (f: RelForm) => void;
  tables: ListedTable[];
  functions: TrackedFunction[];
  saving: string | null;
  /** What the form says of a save that did not go through. */
  problem: string;
  /** REQ-2249: a code resolver set being changed: its id and resolver kind stay as they are. */
  changingResolver?: boolean;
  onSave: () => void;
  onCancel: () => void;
}

/** The columns one table joins by, in the order they pair with the other table's: several for a
 * composite key (REQ-1586). The list closes on each pick, as a single select's does. */
function KeyColumnsSelect({
  label,
  columns,
  value,
  onChange,
  error,
  testId,
}: {
  label: string;
  columns: { value: string; label: string }[];
  /** The columns as the form declares them, separated by commas. */
  value: string;
  onChange: (value: string) => void;
  error?: string;
  testId: string;
}) {
  const { t } = useTranslation();
  const [opened, setOpened] = useState(false);
  const selected = keyColumns(value);
  return (
    <FormField size="medium">
      <MultiSelect
        label={label}
        placeholder={selected.length === 0 ? t("addRelationshipForm.selectPlaceholder") : undefined}
        data={columns}
        value={selected}
        onChange={(v) => onChange(v.join(","))}
        dropdownOpened={opened}
        onDropdownOpen={() => setOpened(true)}
        onDropdownClose={() => setOpened(false)}
        onOptionSubmit={() => setOpened(false)}
        searchable
        error={error}
        data-testid={testId}
      />
    </FormField>
  );
}

/**
 * The first step of a new relationship: only what one needs in order to exist -- its id, what it
 * joins, and how many rows meet. It is the head of the form that edits a relationship; the rest
 * (aliases, materializing, the junction table) is edited in the detail the save opens.
 */
export function AddRelationshipForm({
  form,
  setForm,
  tables,
  functions,
  saving,
  problem,
  onSave,
  onCancel,
  changingResolver = false,
}: AddRelationshipFormProps) {
  const { t } = useTranslation();

  const tableOptions = tables.map((tbl) => ({ value: tableRef(tbl), label: tableRef(tbl) }));
  const sourceColumnOptions = (
    tables.find((tbl) => tableRef(tbl) === form.sourceTableId)?.columns ?? []
  ).map((c) => ({ value: c.columnName, label: c.columnName }));
  const targetColumnOptions = (
    tables.find((tbl) => tableRef(tbl) === form.targetTableId)?.columns ?? []
  ).map((c) => ({ value: c.columnName, label: c.columnName }));
  // Two tables join by paired columns, so each names as many as the other.
  const sourceKey = keyColumns(form.sourceColumn);
  const targetKey = keyColumns(form.targetColumn);
  const unpaired =
    form.targetType === "table" &&
    sourceKey.length > 0 &&
    targetKey.length > 0 &&
    sourceKey.length !== targetKey.length;
  const functionOptions = functions.map((f) => ({ value: f.name, label: f.name }));
  const resolverOptions = functions
    .filter(isCodeResolver)
    .map((f) => ({ value: f.name, label: f.name }));
  const matchOptions = (functions.find((f) => f.name === form.resolver)?.outputColumns ?? []).map(
    (c) => ({ value: c.name, label: c.name }),
  );

  return (
    <div data-testid="add-relationship-form">
      <FormLayout>
        <FormIdentifiers>
          <FormField size="medium">
            <TextInput
              label={t("addRelationshipForm.idLabel")}
              placeholder={t("addRelationshipForm.idPlaceholder")}
              value={form.id}
              disabled={changingResolver}
              onChange={(e) => setForm({ ...form, id: e.currentTarget.value })}
              data-testid="rel-form-id"
            />
          </FormField>
        </FormIdentifiers>
        <FormField size="medium">
          <Select
            label={t("addRelationshipForm.sourceTableLabel")}
            placeholder={t("addRelationshipForm.selectPlaceholder")}
            data={tableOptions}
            value={form.sourceTableId || null}
            onChange={(v) => setForm({ ...form, sourceTableId: v ?? "", sourceColumn: "" })}
            data-testid="rel-form-source-table"
          />
        </FormField>
        {form.targetType === "table" ? (
          <KeyColumnsSelect
            label={t("addRelationshipForm.sourceColumnLabel")}
            columns={sourceColumnOptions}
            value={form.sourceColumn}
            onChange={(v) => setForm({ ...form, sourceColumn: v })}
            testId="rel-form-source-column"
          />
        ) : (
          <FormField size="medium">
            <Select
              label={t("addRelationshipForm.sourceColumnLabel")}
              placeholder={t("addRelationshipForm.selectPlaceholder")}
              data={sourceColumnOptions}
              value={form.sourceColumn || null}
              onChange={(v) => setForm({ ...form, sourceColumn: v ?? "" })}
              data-testid="rel-form-source-column"
            />
          </FormField>
        )}
        <FormField size="medium">
          <Select
            label={t("addRelationshipForm.targetTypeLabel")}
            data={[
              { value: "table", label: t("addRelationshipForm.targetTypeTable") },
              { value: "function", label: t("addRelationshipForm.targetTypeFunction") },
              { value: "resolver", label: t("addRelationshipForm.targetTypeResolver") },
            ]}
            value={form.targetType}
            allowDeselect={false}
            disabled={changingResolver}
            onChange={(v) =>
              setForm({
                ...form,
                targetType: (v ?? "table") as RelForm["targetType"],
                // A function and a code resolver read one source column.
                sourceColumn: sourceKey.length > 1 ? "" : form.sourceColumn,
                targetTableId: "",
                targetColumn: "",
                targetFunctionName: "",
                functionArg: "",
                resolver: "",
                sourceMatch: "",
                targetMatch: "",
              })
            }
            data-testid="rel-form-target-type"
          />
        </FormField>
        {form.targetType === "resolver" ? (
          <>
            <FormField size="medium">
              <Select
                label={t("addRelationshipForm.targetTableLabel")}
                placeholder={t("addRelationshipForm.selectPlaceholder")}
                data={tableOptions}
                value={form.targetTableId || null}
                onChange={(v) => setForm({ ...form, targetTableId: v ?? "", targetColumn: "" })}
                data-testid="rel-form-target-table"
              />
            </FormField>
            <FormField size="medium">
              <Select
                label={t("addRelationshipForm.targetColumnLabel")}
                placeholder={t("addRelationshipForm.selectPlaceholder")}
                data={targetColumnOptions}
                value={form.targetColumn || null}
                onChange={(v) => setForm({ ...form, targetColumn: v ?? "" })}
                data-testid="rel-form-target-column"
              />
            </FormField>
            <FormField
              size="medium"
              docs="code-sources/#code-resolvers"
              help={t("addRelationshipForm.resolverHelp")}
            >
              <Select
                label={t("addRelationshipForm.resolverLabel")}
                placeholder={t("addRelationshipForm.selectPlaceholder")}
                data={resolverOptions}
                nothingFoundMessage={t("addRelationshipForm.resolverNone")}
                value={form.resolver || null}
                onChange={(v) =>
                  setForm({ ...form, resolver: v ?? "", sourceMatch: "", targetMatch: "" })
                }
                data-testid="rel-form-resolver"
              />
            </FormField>
            <FormField size="medium">
              <Select
                label={t("addRelationshipForm.sourceMatchLabel")}
                placeholder={t("addRelationshipForm.selectPlaceholder")}
                data={matchOptions}
                value={form.sourceMatch || null}
                onChange={(v) => setForm({ ...form, sourceMatch: v ?? "" })}
                data-testid="rel-form-source-match"
              />
            </FormField>
            <FormField size="medium">
              <Select
                label={t("addRelationshipForm.targetMatchLabel")}
                placeholder={t("addRelationshipForm.selectPlaceholder")}
                data={matchOptions}
                value={form.targetMatch || null}
                onChange={(v) => setForm({ ...form, targetMatch: v ?? "" })}
                data-testid="rel-form-target-match"
              />
            </FormField>
            <ResolverIncrementalFields form={form} setForm={setForm} />
          </>
        ) : form.targetType === "table" ? (
          <>
            <FormField size="medium">
              <Select
                label={t("addRelationshipForm.targetTableLabel")}
                placeholder={t("addRelationshipForm.selectPlaceholder")}
                data={tableOptions}
                value={form.targetTableId || null}
                onChange={(v) => setForm({ ...form, targetTableId: v ?? "", targetColumn: "" })}
                data-testid="rel-form-target-table"
              />
            </FormField>
            <KeyColumnsSelect
              label={t("addRelationshipForm.targetColumnLabel")}
              columns={targetColumnOptions}
              value={form.targetColumn}
              onChange={(v) => setForm({ ...form, targetColumn: v })}
              error={
                unpaired
                  ? t("addRelationshipForm.columnsUnpaired", {
                      source: sourceKey.length,
                      target: targetKey.length,
                    })
                  : undefined
              }
              testId="rel-form-target-column"
            />
          </>
        ) : (
          <>
            <FormField size="medium">
              <Select
                label={t("addRelationshipForm.functionLabel")}
                placeholder={t("addRelationshipForm.selectPlaceholder")}
                data={functionOptions}
                value={form.targetFunctionName || null}
                onChange={(v) => setForm({ ...form, targetFunctionName: v ?? "" })}
                data-testid="rel-form-function"
              />
            </FormField>
            <FormField size="medium">
              <TextInput
                label={t("addRelationshipForm.functionArgLabel")}
                placeholder={t("addRelationshipForm.functionArgPlaceholder")}
                value={form.functionArg}
                onChange={(e) => setForm({ ...form, functionArg: e.currentTarget.value })}
                data-testid="rel-form-function-arg"
              />
            </FormField>
          </>
        )}
        {form.targetType === "table" && (
          <>
            <FormField size="medium">
              <Select
                label={t("addRelationshipForm.cardinalityLabel")}
                data={[
                  { value: "many-to-one", label: t("addRelationshipForm.cardinalityManyToOne") },
                  { value: "one-to-many", label: t("addRelationshipForm.cardinalityOneToMany") },
                  { value: "one-to-one", label: t("addRelationshipForm.cardinalityOneToOne") },
                ]}
                value={form.cardinality}
                allowDeselect={false}
                onChange={(v) => setForm({ ...form, cardinality: v ?? "many-to-one" })}
                data-testid="rel-form-cardinality"
              />
            </FormField>
            {form.cardinality === "many-to-one" && (
              <FormField size="full">
                <Text c="var(--warning, #b45309)" fz="xs">
                  {t("addRelationshipForm.cardinalityWarning")}
                </Text>
              </FormField>
            )}
            {/* REQ-2141: as the detail's edit holds it; the server holds the rule and says
                why when it refuses. */}
            <FormChecks>
              <FormField
                size="short"
                docs="ontology/#the-same-entity-in-several-tables"
                help={t("relationshipRow.sameEntityHint")}
              >
                <Checkbox
                  label={t("relationshipRow.sameEntity")}
                  checked={form.sameEntity}
                  onChange={(e) => setForm({ ...form, sameEntity: e.currentTarget.checked })}
                  data-testid="rel-form-same-entity"
                />
              </FormField>
            </FormChecks>
          </>
        )}
        <FormFooter
          panel
          problem={problem || undefined}
          onSave={onSave}
          saving={saving === "new"}
          onCancel={onCancel}
          saveProps={{ "data-testid": "rel-form-save", disabled: unpaired }}
        />
      </FormLayout>
    </div>
  );
}
