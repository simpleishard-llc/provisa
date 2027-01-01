// Copyright (c) 2026 Kenneth Stott
// Canary: f8d4f8b9-8fac-4535-9b23-b1e85dffe6c7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import { Checkbox, NumberInput, Text, TextInput } from "@mantine/core";
import { domainToSqlName } from "../../naming";
import type { TrackedFunction } from "../../api/actions";
import { RELATION_KINDS, type ListedTable, type Relationship } from "../../types/admin";
import { DetailFields } from "../detail/DetailFields";
import { FormChecks, FormField, FormLayout } from "../form/FormLayout";
import { Select } from "../Select";
import { joinOfForm } from "./joinEnds";
import { JoinLine } from "./JoinLine";
import { JunctionPanel } from "./JunctionPanel";
import { KeyColumnSizes } from "./KeyColumnSizes";
import { KeyColumnsSelect } from "./KeyColumnsSelect";
import { LabelSourceField } from "./LabelSourceField";
import { ParametersPanel } from "./ParametersPanel";
import { RelationshipEntityEdges } from "./RelationshipEntityEdges";
import { CypherName, RelationshipBadges } from "./RelationshipRead";
import { refusedFields } from "./relationshipErrors";
import { kindLabel, oneColumn, tableRef, unpairedKeys, type RelForm } from "./relationship-types";
import type { RelationshipSection } from "./relationshipSections";

/** One section of a relationship's edit form (REQ-2366): the fields its read view shows there. */
export function RelationshipEdit({
  rel: r,
  section,
  form,
  setForm,
  tables,
  functions,
  domainsEnabled,
}: {
  /** The relationship as saved. */
  rel: Relationship;
  section: RelationshipSection;
  form: RelForm;
  setForm: (f: RelForm) => void;
  tables: ListedTable[];
  functions: TrackedFunction[];
  domainsEnabled: boolean;
}) {
  const { t } = useTranslation();
  const refused = refusedFields(form);
  const toTable = form.targetType === "table";
  const kindShown = form.relationKind
    ? kindLabel(t, form.relationKind)
    : t("relationshipRow.relationKindSuggested", { kind: kindLabel(t, r.relationKind) });

  if (section === "overview")
    return (
      <>
        <div className="detail-groups">
          <RelationshipBadges rel={r} />
          {/* Each is set on its own tab, and read here as the form has it. */}
          <DetailFields
            testId="relationship-edit-overview"
            fields={[
              {
                label: t("relationshipSections.join"),
                value: <JoinLine join={joinOfForm(form)} />,
              },
              {
                label: t("relationshipRow.aliasLabel"),
                value: (
                  <CypherName
                    rel={{ ...r, viaTableName: form.viaTable || null, alias: form.alias || null }}
                  />
                ),
              },
              { label: t("relationshipRow.relationKind"), value: kindShown },
              // A function's is not chosen: it is saved as one-to-many.
              ...(toTable
                ? []
                : [
                    {
                      label: t("relationshipRow.cardinality"),
                      value: t("relationshipRow.cardinalityOneToMany"),
                    },
                  ]),
            ]}
          />
        </div>
        {toTable && (
          <FormLayout>
            <FormField size="medium">
              <Select
                label={t("relationshipRow.cardinality")}
                data={[
                  { value: "many-to-one", label: t("relationshipRow.cardinalityManyToOne") },
                  { value: "one-to-many", label: t("relationshipRow.cardinalityOneToMany") },
                  { value: "one-to-one", label: t("relationshipRow.cardinalityOneToOne") },
                ]}
                value={form.cardinality}
                onChange={(v) => setForm({ ...form, cardinality: v ?? "many-to-one" })}
                allowDeselect={false}
              />
            </FormField>
            {form.cardinality === "many-to-one" && (
              <FormField size="full">
                <Text c="orange.7" fz="0.78rem">
                  {t("relationshipRow.cardinalityWarning")}
                </Text>
              </FormField>
            )}
          </FormLayout>
        )}
      </>
    );

  if (section === "names")
    return (
      <FormLayout>
        <FormField size="medium">
          <TextInput
            label={t("relationshipRow.aliasLabel")}
            value={form.alias}
            onChange={(e) => setForm({ ...form, alias: e.target.value })}
            placeholder={r.computedCypherAlias ?? "PLACED_BY"}
          />
        </FormField>
        <FormField size="medium">
          <TextInput
            label={t("relationshipRow.graphqlAliasLabel")}
            value={form.graphqlAlias}
            onChange={(e) => setForm({ ...form, graphqlAlias: e.target.value })}
            placeholder={r.graphqlAlias ?? ""}
          />
        </FormField>
        {toTable && (form.viaTable || form.junctionDeclared) && (
          <LabelSourceField form={form} setForm={setForm} testIdPrefix="rel-edit" />
        )}
        <FormChecks>
          <FormField size="short">
            <Checkbox
              label={t("relationshipRow.excludeFromCypher")}
              checked={form.disableCypher}
              onChange={(e) => setForm({ ...form, disableCypher: e.currentTarget.checked })}
            />
          </FormField>
        </FormChecks>
      </FormLayout>
    );

  if (section === "meaning")
    return (
      <>
        <FormLayout>
          {/* REQ-2371: the steward's pick confirms the kind; until one is picked the Select shows
              the suggested kind, and a save keeps it as suggested. */}
          <FormField
            size="medium"
            help={t("relationshipRow.relationKindHint")}
            docs="ontology/#relationship-kinds"
          >
            <Select
              label={t("relationshipRow.relationKind")}
              data={RELATION_KINDS.map((k) => ({
                value: k,
                label: kindLabel(t, k),
                // REQ-2371 (amended 2026-12-03): a one-to-one has no one side to be the parent.
                disabled: k === "hierarchical" && form.cardinality === "one-to-one",
              }))}
              value={form.relationKind || null}
              placeholder={
                r.relationKindConfirmed
                  ? undefined
                  : t("relationshipRow.relationKindSuggested", {
                      kind: kindLabel(t, r.relationKind),
                    })
              }
              onChange={(v) =>
                setForm({ ...form, relationKind: (v ?? "") as RelForm["relationKind"] })
              }
              allowDeselect={false}
              error={
                refused.has("relationKind")
                  ? t("serverErrors.schema.hierarchical_one_to_one", { relationship: r.id })
                  : undefined
              }
              data-testid="relationship-kind"
            />
          </FormField>
          <FormChecks>
            {/* REQ-2141: the server holds the rule (one term grounds both tables, 1:1 on keys)
                and says why when it refuses. */}
            <FormField
              size="short"
              docs="ontology/#the-same-entity-in-several-tables"
              help={t("relationshipRow.sameEntityHint")}
            >
              <Checkbox
                label={t("relationshipRow.sameEntity")}
                checked={form.sameEntity}
                onChange={(e) => setForm({ ...form, sameEntity: e.currentTarget.checked })}
                error={
                  refused.has("sameEntityDirect")
                    ? t("serverErrors.schema.relationship_same_entity_direct", {
                        relationship: r.id,
                      })
                    : refused.has("sameEntityCardinality")
                      ? t("serverErrors.schema.relationship_same_entity_cardinality", {
                          relationship: r.id,
                          cardinality: form.cardinality,
                        })
                      : undefined
                }
                data-testid="relationship-same-entity"
              />
            </FormField>
          </FormChecks>
        </FormLayout>
        {/* REQ-2281 (amended 2026-12-01): the entity edges the stored kind yields, re-derived
            when a changed kind is saved. */}
        {toTable && <RelationshipEntityEdges id={String(r.id)} kind={r.relationKind} />}
      </>
    );

  const unpaired = unpairedKeys(form);
  const columnsOf = (table: string) =>
    (tables.find((t2) => tableRef(t2) === table)?.columns ?? []).map((c) => ({
      value: c.columnName,
      label: c.columnName,
    }));
  return (
    <FormLayout>
      {/* Source panel */}
      {(() => {
        const uniqueDomains = [
          ...new Set(tables.map((t2) => domainToSqlName(t2.domainId)).filter(Boolean)),
        ].sort();
        const filteredSrcTables = form.sourceDomain
          ? tables.filter((t2) => domainToSqlName(t2.domainId) === form.sourceDomain)
          : tables;
        return (
          <FormLayout aria-label={t("relationshipRow.source")}>
            <Text fw={700} c="dimmed" fz="0.75rem" tt="uppercase">
              {t("relationshipRow.source")}
            </Text>
            {domainsEnabled && (
              <FormField size="medium">
                <Select
                  label={t("relationshipRow.domainLabel")}
                  data={[
                    { value: "", label: t("relationshipRow.domainAll") },
                    ...uniqueDomains.map((d) => ({ value: d, label: d })),
                  ]}
                  value={form.sourceDomain}
                  onChange={(v) =>
                    setForm({
                      ...form,
                      sourceDomain: v ?? "",
                      sourceTableId: "",
                      sourceColumn: "",
                    })
                  }
                  allowDeselect={false}
                />
              </FormField>
            )}
            <FormField size="medium">
              <Select
                label={t("relationshipRow.tableLabel")}
                data={[
                  { value: "", label: t("relationshipRow.selectPlaceholder") },
                  ...filteredSrcTables.map((t2) => ({
                    value: tableRef(t2),
                    label: tableRef(t2),
                  })),
                ]}
                value={form.sourceTableId}
                error={
                  refused.has("sourceTable") ? t("relationshipSections.chooseTable") : undefined
                }
                onChange={(v) => setForm({ ...form, sourceTableId: v ?? "", sourceColumn: "" })}
                allowDeselect={false}
              />
            </FormField>
            {form.targetType === "table" ? (
              <KeyColumnsSelect
                label={t("relationshipRow.columnLabel")}
                columns={columnsOf(form.sourceTableId)}
                value={form.sourceColumn}
                onChange={(v) => setForm({ ...form, sourceColumn: v })}
                missing={refused.has("sourceColumn")}
                testId="rel-edit-source-column"
              />
            ) : (
              <FormField size="medium">
                <Select
                  label={t("relationshipRow.columnLabel")}
                  data={[
                    { value: "", label: t("relationshipRow.selectPlaceholder") },
                    ...columnsOf(form.sourceTableId),
                  ]}
                  value={form.sourceColumn}
                  error={
                    refused.has("sourceColumn") ? t("relationshipSections.chooseColumn") : undefined
                  }
                  onChange={(v) => setForm({ ...form, sourceColumn: v ?? "" })}
                  allowDeselect={false}
                  data-testid="rel-edit-source-column"
                />
              </FormField>
            )}
            <KeyColumnSizes
              tables={tables}
              end={{ table: form.sourceTableId, columns: form.sourceColumn }}
              sizes={form.keySizes}
              onChange={(keySizes) => setForm({ ...form, keySizes })}
            />
          </FormLayout>
        );
      })()}
      {/* Target panel */}
      <FormLayout aria-label={t("relationshipRow.target")}>
        <Text fw={700} c="dimmed" fz="0.75rem" tt="uppercase">
          {t("relationshipRow.target")}
        </Text>
        <FormField size="medium">
          <Select
            label={t("relationshipRow.targetTypeLabel")}
            data={[
              { value: "table", label: t("relationshipRow.targetTypeTable") },
              { value: "function", label: t("relationshipRow.targetTypeFunction") },
            ]}
            value={form.targetType}
            onChange={(v) =>
              setForm({
                ...form,
                targetType: (v ?? "table") as "table" | "function",
                sourceColumn: oneColumn(form.sourceColumn),
                targetTableId: "",
                targetColumn: "",
                targetFunctionName: "",
                functionArg: "",
              })
            }
            allowDeselect={false}
          />
        </FormField>
        {form.targetType === "table" ? (
          (() => {
            const uniqueDomains = [
              ...new Set(tables.map((t2) => domainToSqlName(t2.domainId)).filter(Boolean)),
            ].sort();
            const filteredTgtTables = form.targetDomain
              ? tables.filter((t2) => domainToSqlName(t2.domainId) === form.targetDomain)
              : tables;
            return (
              <>
                {domainsEnabled && (
                  <FormField size="medium">
                    <Select
                      label={t("relationshipRow.domainLabel")}
                      data={[
                        { value: "", label: t("relationshipRow.domainAll") },
                        ...uniqueDomains.map((d) => ({ value: d, label: d })),
                      ]}
                      value={form.targetDomain}
                      onChange={(v) =>
                        setForm({
                          ...form,
                          targetDomain: v ?? "",
                          targetTableId: "",
                          targetColumn: "",
                        })
                      }
                      allowDeselect={false}
                    />
                  </FormField>
                )}
                <FormField size="medium">
                  <Select
                    label={t("relationshipRow.tableLabel")}
                    data={[
                      { value: "", label: t("relationshipRow.selectPlaceholder") },
                      ...filteredTgtTables.map((t2) => ({
                        value: tableRef(t2),
                        label: tableRef(t2),
                      })),
                    ]}
                    value={form.targetTableId}
                    error={
                      refused.has("targetTable") ? t("relationshipSections.chooseTable") : undefined
                    }
                    onChange={(v) => setForm({ ...form, targetTableId: v ?? "", targetColumn: "" })}
                    allowDeselect={false}
                  />
                </FormField>
                <KeyColumnsSelect
                  label={t("relationshipRow.columnLabel")}
                  columns={columnsOf(form.targetTableId)}
                  value={form.targetColumn}
                  onChange={(v) => setForm({ ...form, targetColumn: v })}
                  unpaired={unpaired}
                  missing={refused.has("targetColumn")}
                  testId="rel-edit-target-column"
                />
                <KeyColumnSizes
                  tables={tables}
                  end={{ table: form.targetTableId, columns: form.targetColumn }}
                  sizes={form.keySizes}
                  onChange={(keySizes) => setForm({ ...form, keySizes })}
                />
              </>
            );
          })()
        ) : (
          <>
            <FormField size="medium">
              <Select
                label={t("relationshipRow.functionLabel")}
                data={[
                  { value: "", label: t("relationshipRow.selectPlaceholder") },
                  ...functions.map((f) => ({ value: f.name, label: f.name })),
                ]}
                value={form.targetFunctionName}
                error={
                  refused.has("targetFunction")
                    ? t("relationshipSections.chooseFunction")
                    : undefined
                }
                onChange={(v) => setForm({ ...form, targetFunctionName: v ?? "" })}
                allowDeselect={false}
              />
            </FormField>
            <FormField size="medium">
              <TextInput
                label={t("relationshipRow.functionArgLabel")}
                value={form.functionArg}
                onChange={(e) => setForm({ ...form, functionArg: e.target.value })}
                placeholder={t("relationshipRow.functionArgPlaceholder")}
              />
            </FormField>
          </>
        )}
      </FormLayout>
      {form.targetType === "table" && (
        <FormField size="full">
          <JunctionPanel form={form} setForm={setForm} tables={tables} testIdPrefix="rel-edit" />
        </FormField>
      )}
      {form.targetType === "table" && (
        <FormField size="full">
          <ParametersPanel form={form} setForm={setForm} tables={tables} testIdPrefix="rel-edit" />
        </FormField>
      )}
      <FormChecks>
        <FormField size="short">
          <Checkbox
            label={t("relationshipRow.materializeCheckbox")}
            checked={form.materialize}
            onChange={(e) => setForm({ ...form, materialize: e.currentTarget.checked })}
          />
        </FormField>
      </FormChecks>
      {form.materialize && (
        <FormField size="short">
          <NumberInput
            label={t("relationshipRow.refreshIntervalSeconds")}
            value={form.refreshInterval}
            onChange={(v) => setForm({ ...form, refreshInterval: String(v) })}
          />
        </FormField>
      )}
    </FormLayout>
  );
}
