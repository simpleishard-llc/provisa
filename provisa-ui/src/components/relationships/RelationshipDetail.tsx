// Copyright (c) 2026 Kenneth Stott
// Canary: 9c9d740c-8fca-47e8-ad1a-32409bac647d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A relationship's detail, shown in the page's right-hand panel: what it joins, or the form that
// edits it. Its actions sit in the panel's pinned head; the form's Save and Cancel take their
// place while it is open.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { FormChecks, FormField, FormFooter, FormLayout } from "../form/FormLayout";
import { ActionIcon, Checkbox, Group, Text, TextInput, NumberInput } from "@mantine/core";
import { Select } from "../Select";
import { Pencil, ArrowLeftRight } from "lucide-react";
import { RELATION_KINDS, type Relationship, type ListedTable } from "../../types/admin";
import type { TrackedFunction } from "../../api/actions";
import { kindLabel, oneColumn, tableRef, unpairedKeys, type RelForm } from "./relationship-types";
import { KeyColumnsSelect } from "./KeyColumnsSelect";
import { KeyColumnSizes } from "./KeyColumnSizes";
import { domainToSqlName } from "../../naming";
import { RelationshipRead } from "./RelationshipRead";
import { JunctionPanel } from "./JunctionPanel";
import { ParametersPanel } from "./ParametersPanel";
import { PanelActions } from "../list/SplitPane";
import { PanelDelete } from "../list/PanelDelete";
import { PanelDuplicate } from "../list/PanelDuplicate";
import { Tip } from "../Tip";
import { RelationshipQueryLinks } from "./RelationshipQueryLinks";
import { relationshipQueryRef } from "./relationshipQueries";
import { useRelationshipSurfaces } from "./useRelationshipSurfaces";
import { RelationshipEntityEdges } from "./RelationshipEntityEdges";

interface RelationshipDetailProps {
  rel: Relationship;
  editingRel: RelForm | null;
  setEditingRel: (f: RelForm | null) => void;
  canManage: boolean;
  onStartEdit: () => void;
  /** Opens the create form filled from this relationship, under a new id. */
  onDuplicate: () => void;
  /** Opens the form that creates this relationship's reverse; absent while it cannot be offered. */
  onReverse?: () => void;
  /** REQ-2198: resolves once the relationship is deleted and the list read again (PanelDelete). */
  onDelete: () => Promise<boolean | void>;
  onEditSave: () => void;
  saving: string | null;
  /** What the form says of a save that did not go through. */
  problem: string;
  tables: ListedTable[];
  /** Reads the registered tables again: a relationship's table the list lacks is looked up once. */
  refetchTables: () => Promise<unknown>;
  functions: TrackedFunction[];
  tableDomainById: Record<string, string>;
  domainsEnabled: boolean;
  /** REQ-2249: opens the form of the code resolver set ``set`` this relationship is part of. */
  onChangeResolver?: (set: string) => void;
  /** REQ-2249: retires the code resolver set ``set``, all of it. */
  onRetireResolver?: (set: string) => Promise<boolean | void>;
  /** REQ-2252: the acting roles, whose names the relationship's query links use; null while none. */
  actingRole: string | null;
}

export function RelationshipDetail({
  rel: r,
  editingRel,
  setEditingRel,
  canManage,
  onStartEdit,
  onDuplicate,
  onReverse,
  onDelete,
  onEditSave,
  saving,
  problem,
  tables,
  refetchTables,
  functions,
  tableDomainById,
  domainsEnabled,
  onChangeResolver,
  onRetireResolver,
  actingRole,
}: RelationshipDetailProps) {
  const { t } = useTranslation();
  const surfaces = useRelationshipSurfaces(actingRole);
  const queryRef = r.withdrawn ? null : relationshipQueryRef(r, tables);
  // A table the relationship names that the cached list lacks (registered or changed since it was
  // read) is read again once, never silently dropping the links; if it is still missing, say so.
  // A withdrawn relationship (REQ-1921) is served to no role: it has no query to link to.
  const missingKey = r.withdrawn
    ? ""
    : [r.sourceTableId, r.targetTableId, r.viaTableId]
        .filter((id): id is number => id !== null && !tables.some((tb) => tb.id === id))
        .join(",");
  const [lookedUp, setLookedUp] = useState<{ key: string; error: string | null } | null>(null);
  useEffect(() => {
    if (missingKey === "") return;
    let live = true;
    refetchTables().then(
      () => live && setLookedUp({ key: missingKey, error: null }),
      (e: unknown) =>
        live && setLookedUp({ key: missingKey, error: e instanceof Error ? e.message : String(e) }),
    );
    return () => {
      live = false;
    };
  }, [missingKey, refetchTables]);
  const linksUnavailable =
    queryRef === null && missingKey !== "" && lookedUp?.key === missingKey ? lookedUp : null;
  // REQ-2249: one of a code resolver set's objects is changed and retired with the set.
  const set = r.codeResolver ?? null;
  const unpaired = editingRel === null ? null : unpairedKeys(editingRel);
  const columnsOf = (table: string) =>
    (tables.find((t2) => tableRef(t2) === table)?.columns ?? []).map((c) => ({
      value: c.columnName,
      label: c.columnName,
    }));

  return (
    <>
      {r.withdrawn && (
        <Text fz="sm" c="dimmed" mb="md" data-testid="relationship-detail-withdrawn">
          {t("relationshipRow.withdrawnNote")}
        </Text>
      )}
      {set !== null && (
        <Text fz="sm" c="dimmed" mb="md" data-testid="relationship-detail-resolver-note">
          {t("relationshipRow.resolverNote", { resolver: set })}
        </Text>
      )}
      {canManage && editingRel === null && set !== null && (
        <PanelActions>
          <fieldset className="panel-action-set">
            <Group gap="sm">
              <Tip text={t("relationshipRow.changeResolver")} named>
                <ActionIcon
                  aria-label={t("relationshipRow.changeResolver")}
                  disabled={!onChangeResolver}
                  onClick={(e) => {
                    e.stopPropagation();
                    onChangeResolver?.(set);
                  }}
                  data-testid="relationship-detail-change-resolver"
                >
                  <Pencil size={14} />
                </ActionIcon>
              </Tip>
              <PanelDelete
                itemKey={set}
                title={t("relationshipRow.retireResolverTitle", { resolver: set })}
                consequence={t("relationshipRow.retireResolverConsequence")}
                ariaLabel={t("relationshipRow.retireResolver")}
                confirmLabel={t("relationshipRow.retireResolver")}
                testId="relationship-detail-retire-resolver"
                onDelete={() => (onRetireResolver ? onRetireResolver(set) : Promise.resolve(false))}
              />
            </Group>
          </fieldset>
        </PanelActions>
      )}
      {/* While the form is open the panel's head is the form's: its Save and Cancel. */}
      {canManage && editingRel === null && set === null && (
        <PanelActions>
          <fieldset className="panel-action-set">
            <Group gap="sm">
              <Tip text={t("relationshipRow.edit")} named>
                <ActionIcon
                  aria-label={t("relationshipRow.edit")}
                  onClick={(e) => {
                    e.stopPropagation();
                    onStartEdit();
                  }}
                >
                  <Pencil size={14} />
                </ActionIcon>
              </Tip>
              <Tip text={t("relationshipRow.generateReverse")} named>
                <ActionIcon
                  aria-label={t("relationshipRow.generateReverse")}
                  disabled={!onReverse}
                  onClick={(e) => {
                    e.stopPropagation();
                    onReverse?.();
                  }}
                >
                  <ArrowLeftRight size={14} />
                </ActionIcon>
              </Tip>
              <PanelDuplicate
                name={String(r.id)}
                onDuplicate={onDuplicate}
                testId="relationship-detail-duplicate"
              />
              <PanelDelete
                itemKey={r.id}
                title={t("relationshipRow.deleteTitle", { id: r.id })}
                consequence={t("relationshipRow.deleteConsequence")}
                ariaLabel={t("relationshipRow.delete")}
                testId="relationship-detail-delete"
                onDelete={onDelete}
              />
            </Group>
          </fieldset>
        </PanelActions>
      )}
      {!editingRel && queryRef !== null && (
        <RelationshipQueryLinks
          rel={queryRef}
          name={String(r.id)}
          heading={t("relationshipRow.queryLinks.heading")}
          surfaces={surfaces}
          testIdPrefix="relationship-detail"
        />
      )}
      {!editingRel && linksUnavailable !== null && (
        <Text fz="sm" c="dimmed" mb="md" data-testid="relationship-detail-query-links-unavailable">
          {linksUnavailable.error === null
            ? t("relationshipRow.queryLinks.tableMissing", { ids: missingKey })
            : t("relationshipRow.queryLinks.tablesUnread", { error: linksUnavailable.error })}
        </Text>
      )}
      {!editingRel ? (
        <RelationshipRead
          rel={r}
          junction={tables.find((tb) => tb.id === r.viaTableId)}
          tableDomainById={tableDomainById}
          domainsEnabled={domainsEnabled}
        />
      ) : (
        <FormLayout>
          <FormField size="medium">
            <TextInput
              label={t("relationshipRow.aliasLabel")}
              value={editingRel.alias}
              onChange={(e) => setEditingRel({ ...editingRel, alias: e.target.value })}
              placeholder={r.computedCypherAlias ?? "PLACED_BY"}
            />
          </FormField>
          <FormField size="medium">
            <TextInput
              label={t("relationshipRow.graphqlAliasLabel")}
              value={editingRel.graphqlAlias}
              onChange={(e) => setEditingRel({ ...editingRel, graphqlAlias: e.target.value })}
              placeholder={r.graphqlAlias ?? ""}
            />
          </FormField>
          {/* Source panel */}
          {(() => {
            const uniqueDomains = [
              ...new Set(tables.map((t2) => domainToSqlName(t2.domainId)).filter(Boolean)),
            ].sort();
            const filteredSrcTables = editingRel.sourceDomain
              ? tables.filter((t2) => domainToSqlName(t2.domainId) === editingRel.sourceDomain)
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
                      value={editingRel.sourceDomain}
                      onChange={(v) =>
                        setEditingRel({
                          ...editingRel,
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
                    value={editingRel.sourceTableId}
                    onChange={(v) =>
                      setEditingRel({ ...editingRel, sourceTableId: v ?? "", sourceColumn: "" })
                    }
                    allowDeselect={false}
                  />
                </FormField>
                {editingRel.targetType === "table" ? (
                  <KeyColumnsSelect
                    label={t("relationshipRow.columnLabel")}
                    columns={columnsOf(editingRel.sourceTableId)}
                    value={editingRel.sourceColumn}
                    onChange={(v) => setEditingRel({ ...editingRel, sourceColumn: v })}
                    testId="rel-edit-source-column"
                  />
                ) : (
                  <FormField size="medium">
                    <Select
                      label={t("relationshipRow.columnLabel")}
                      data={[
                        { value: "", label: t("relationshipRow.selectPlaceholder") },
                        ...columnsOf(editingRel.sourceTableId),
                      ]}
                      value={editingRel.sourceColumn}
                      onChange={(v) => setEditingRel({ ...editingRel, sourceColumn: v ?? "" })}
                      allowDeselect={false}
                      data-testid="rel-edit-source-column"
                    />
                  </FormField>
                )}
                <KeyColumnSizes
                  tables={tables}
                  end={{ table: editingRel.sourceTableId, columns: editingRel.sourceColumn }}
                  sizes={editingRel.keySizes}
                  onChange={(keySizes) => setEditingRel({ ...editingRel, keySizes })}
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
                value={editingRel.targetType}
                onChange={(v) =>
                  setEditingRel({
                    ...editingRel,
                    targetType: (v ?? "table") as "table" | "function",
                    sourceColumn: oneColumn(editingRel.sourceColumn),
                    targetTableId: "",
                    targetColumn: "",
                    targetFunctionName: "",
                    functionArg: "",
                  })
                }
                allowDeselect={false}
              />
            </FormField>
            {editingRel.targetType === "table" ? (
              (() => {
                const uniqueDomains = [
                  ...new Set(tables.map((t2) => domainToSqlName(t2.domainId)).filter(Boolean)),
                ].sort();
                const filteredTgtTables = editingRel.targetDomain
                  ? tables.filter((t2) => domainToSqlName(t2.domainId) === editingRel.targetDomain)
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
                          value={editingRel.targetDomain}
                          onChange={(v) =>
                            setEditingRel({
                              ...editingRel,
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
                        value={editingRel.targetTableId}
                        onChange={(v) =>
                          setEditingRel({ ...editingRel, targetTableId: v ?? "", targetColumn: "" })
                        }
                        allowDeselect={false}
                      />
                    </FormField>
                    <KeyColumnsSelect
                      label={t("relationshipRow.columnLabel")}
                      columns={columnsOf(editingRel.targetTableId)}
                      value={editingRel.targetColumn}
                      onChange={(v) => setEditingRel({ ...editingRel, targetColumn: v })}
                      unpaired={unpaired}
                      testId="rel-edit-target-column"
                    />
                    <KeyColumnSizes
                      tables={tables}
                      end={{ table: editingRel.targetTableId, columns: editingRel.targetColumn }}
                      sizes={editingRel.keySizes}
                      onChange={(keySizes) => setEditingRel({ ...editingRel, keySizes })}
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
                    value={editingRel.targetFunctionName}
                    onChange={(v) => setEditingRel({ ...editingRel, targetFunctionName: v ?? "" })}
                    allowDeselect={false}
                  />
                </FormField>
                <FormField size="medium">
                  <TextInput
                    label={t("relationshipRow.functionArgLabel")}
                    value={editingRel.functionArg}
                    onChange={(e) => setEditingRel({ ...editingRel, functionArg: e.target.value })}
                    placeholder={t("relationshipRow.functionArgPlaceholder")}
                  />
                </FormField>
              </>
            )}
          </FormLayout>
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
                disabled: k === "hierarchical" && editingRel.cardinality === "one-to-one",
              }))}
              value={editingRel.relationKind || null}
              placeholder={
                r.relationKindConfirmed
                  ? undefined
                  : t("relationshipRow.relationKindSuggested", {
                      kind: kindLabel(t, r.relationKind),
                    })
              }
              onChange={(v) =>
                setEditingRel({ ...editingRel, relationKind: (v ?? "") as RelForm["relationKind"] })
              }
              allowDeselect={false}
              data-testid="relationship-kind"
            />
          </FormField>
          {/* REQ-2281 (amended 2026-12-01): the entity edges the stored kind yields, re-derived
              when a changed kind is saved. */}
          {editingRel.targetType === "table" && r.id && (
            <RelationshipEntityEdges id={String(r.id)} kind={r.relationKind} />
          )}
          {editingRel.targetType === "table" && (
            <FormField size="medium">
              <Select
                label={t("relationshipRow.cardinality")}
                data={[
                  { value: "many-to-one", label: t("relationshipRow.cardinalityManyToOne") },
                  { value: "one-to-many", label: t("relationshipRow.cardinalityOneToMany") },
                  { value: "one-to-one", label: t("relationshipRow.cardinalityOneToOne") },
                ]}
                value={editingRel.cardinality}
                onChange={(v) => setEditingRel({ ...editingRel, cardinality: v ?? "many-to-one" })}
                allowDeselect={false}
              />
            </FormField>
          )}
          <FormChecks>
            <FormField size="short">
              <Checkbox
                label={t("relationshipRow.materializeCheckbox")}
                checked={editingRel.materialize}
                onChange={(e) =>
                  setEditingRel({ ...editingRel, materialize: e.currentTarget.checked })
                }
              />
            </FormField>
            <FormField size="short">
              <Checkbox
                label={t("relationshipRow.excludeFromCypher")}
                checked={editingRel.disableCypher}
                onChange={(e) =>
                  setEditingRel({ ...editingRel, disableCypher: e.currentTarget.checked })
                }
              />
            </FormField>
            {/* REQ-2141: the server holds the rule (one term grounds both tables, 1:1 on keys)
                and says why when it refuses. */}
            <FormField
              size="short"
              docs="ontology/#the-same-entity-in-several-tables"
              help={t("relationshipRow.sameEntityHint")}
            >
              <Checkbox
                label={t("relationshipRow.sameEntity")}
                checked={editingRel.sameEntity}
                onChange={(e) =>
                  setEditingRel({ ...editingRel, sameEntity: e.currentTarget.checked })
                }
                data-testid="relationship-same-entity"
              />
            </FormField>
          </FormChecks>
          {editingRel.materialize && (
            <FormField size="short">
              <NumberInput
                label={t("relationshipRow.refreshIntervalSeconds")}
                value={editingRel.refreshInterval}
                onChange={(v) => setEditingRel({ ...editingRel, refreshInterval: String(v) })}
              />
            </FormField>
          )}
          {editingRel.targetType === "table" && editingRel.cardinality === "many-to-one" && (
            <FormField size="full">
              <Text c="orange.7" fz="0.78rem">
                {t("relationshipRow.cardinalityWarning")}
              </Text>
            </FormField>
          )}
          {editingRel.targetType === "table" && (
            <FormField size="full">
              <ParametersPanel
                form={editingRel}
                setForm={setEditingRel}
                tables={tables}
                testIdPrefix="rel-edit"
              />
            </FormField>
          )}
          {editingRel.targetType === "table" && (
            <FormField size="full">
              <JunctionPanel
                form={editingRel}
                setForm={setEditingRel}
                tables={tables}
                testIdPrefix="rel-edit"
              />
            </FormField>
          )}
          <FormFooter
            panel
            problem={problem || undefined}
            onSave={onEditSave}
            saving={!!saving}
            onCancel={() => setEditingRel(null)}
            saveProps={{ "data-testid": "rel-edit-save", disabled: unpaired !== null }}
          />
        </FormLayout>
      )}
    </>
  );
}
