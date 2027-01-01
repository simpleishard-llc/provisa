// Copyright (c) 2026 Kenneth Stott
// Canary: 84411f38-7e14-4234-aa7f-d75c21f82700
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Group, Stack, Table, Text } from "@mantine/core";
import { PageLoading } from "../../components/PageLoading";
import {
  chooseTypeEntity,
  decideFoundNames,
  fetchFoundNames,
  type FoundName,
  type FoundNameDecision,
  type FoundNames,
  type UndecidedType,
} from "../../api/entityText";
import type { HubRow } from "../../api/entityInstances";
import { RowPicker } from "../../components/entities/RowPicker";
import { DataMultiSelect, Select } from "../../components/Select";
import { FilterInput } from "../../components/admin/FilterInput";
import { FieldGroup, FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { useRequiredFields } from "../../components/form/useRequiredFields";
import { CountStrip } from "../../components/list/CountStrip";
import { EmptyState } from "../../components/list/EmptyState";
import { undoNarrowingAction } from "../../components/list/emptyStateAction";
import { FilterLine } from "../../components/list/FilterLine";
import { filterNarrowing } from "../../components/list/leftOut";
import { statusNarrowing, useStatusFilter } from "../../components/list/statusFilter";
import { useUrlFilter } from "../../components/list/useUrlFilter";
import { ListRow } from "../../components/list/ListTable";
import { PanelSection } from "../../components/list/PanelBody";
import { SortGroupTable } from "../../components/list/SortGroupTable";
import { useListSelection } from "../../components/list/listSelection";
import { readerLabel } from "../library/libraryParts";
import { matchesQuery } from "../../lib/searchItems";
import { notifySuccess } from "../../lib/notifySuccess";

const STATES = ["waiting", "added", "rejected"] as const;

const stateOf = (n: FoundName): (typeof STATES)[number] =>
  n.approved || n.resolved_to.length > 0 ? "added" : n.rejected ? "rejected" : "waiting";

/** A found name's identity: one normalized name of one type. */
const keyOf = (n: FoundName) => JSON.stringify([n.entity, n.norm_value]);

/** The type a key names (text_person: person). */
const typeOf = (n: FoundName) => n.entity.replace(/^text_/, "");

const percentOf = (n: FoundName) => `${Math.round(n.confidence * 100)}%`;

const DOCS = "ontology/#text-scanning";

/** The choice of a separate term, beside the existing terms' ids. */
const SEPARATE = "separate";

/**
 * REQ-2282 (amended 2026-12-27, NAME ALREADY TAKEN): a type whose names wait because a term of its
 * name exists. A steward chooses once: that term's entity, or a separate term's.
 */
function TypeChoice({
  type,
  busy,
  onChoose,
}: {
  type: UndecidedType;
  busy: boolean;
  onChoose: (termId: number | null) => void;
}) {
  const { t } = useTranslation();
  const [chosen, setChosen] = useState<string | null>(null);
  const required = useRequiredFields({ chosen });
  const save = () => {
    if (!required.validate() || chosen === null) return;
    onChoose(chosen === SEPARATE ? null : Number(chosen));
  };
  const label = t(`entityTextScan.type.${type.type}`);
  return (
    <PanelSection
      title={t("entitiesPage.foundNames.choiceTitle", { type: label })}
      data-testid={`found-names-choice-${type.type}`}
    >
      <Text fz="sm">{t("entitiesPage.foundNames.choiceWhy", { name: type.name })}</Text>
      <FormLayout>
        <FieldGroup row>
          <FormField size="medium" help={t("entitiesPage.foundNames.choiceHelp")} docs={DOCS}>
            <Select
              {...required.field("chosen")}
              label={t("entitiesPage.foundNames.choiceLabel")}
              data={[
                ...type.terms.map((term) => ({
                  value: String(term.term_id),
                  label: t(
                    term.open
                      ? "entitiesPage.foundNames.choiceExisting"
                      : "entitiesPage.foundNames.choiceClosed",
                    {
                      name: term.name,
                      domains: term.domains.map((d) => readerLabel(d, t)).join(", "),
                    },
                  ),
                  disabled: !term.open,
                })),
                {
                  value: SEPARATE,
                  label: t("entitiesPage.foundNames.choiceSeparate", { name: type.separate }),
                },
              ]}
              value={chosen}
              onChange={setChosen}
              data-testid={`found-names-choice-term-${type.type}`}
            />
          </FormField>
        </FieldGroup>
        <FormFooter
          onSave={save}
          saving={busy}
          saveProps={{ "data-testid": `found-names-choice-save-${type.type}` }}
        />
      </FormLayout>
    </PanelSection>
  );
}

/**
 * What a steward fills in to give the names selected to entities, or to make them aliases of one
 * name: the entities offered are those every selected name's type resolves against, in order.
 */
function DecisionForm({
  kind,
  found,
  selected,
  busy,
  onDecide,
  onCancel,
}: {
  kind: "add" | "alias";
  found: FoundNames;
  selected: FoundName[];
  busy: boolean;
  onDecide: (decision: FoundNameDecision) => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const types = [...new Set(selected.map((n) => n.entity))];
  const against = found.choices[types[0]].against.filter(({ entity }) =>
    types.every((type) => found.choices[type].against.some((a) => a.entity === entity)),
  );
  const own = types.length === 1 ? types[0] : null;
  const aliasEntities = [
    ...against.map(({ entity }) => ({ value: entity, label: entity })),
    ...(own === null
      ? []
      : [
          {
            value: own,
            label: found.choices[own].own ?? t(`entityTextScan.type.${own.replace(/^text_/, "")}`),
          },
        ]),
  ];
  const [entities, setEntities] = useState<string[]>([]);
  const [entity, setEntity] = useState<string | null>(aliasEntities[0]?.value ?? null);
  const [row, setRow] = useState<HubRow | null>(null);
  const [name, setName] = useState<string | null>(null);

  const chosen = new Set(selected.map(keyOf));
  const kept = found.values.filter(
    (n) => n.entity === own && n.approved && n.alias_of === null && !chosen.has(keyOf(n)),
  );
  const canonical = entity === own ? name : (row?.name ?? null);
  const decision: FoundNameDecision | null =
    kind === "add"
      ? entities.length > 0
        ? { decision: "add", entities }
        : null
      : entity !== null && canonical !== null
        ? { decision: "alias", entity, canonical }
        : null;

  return (
    <FormLayout data-testid={`found-names-${kind}-form`}>
      <FieldGroup row>
        {kind === "add" ? (
          <FormField size="medium" help={t("entitiesPage.foundNames.addHelp")} docs={DOCS}>
            <DataMultiSelect
              label={t("entitiesPage.foundNames.addLabel")}
              data={against.filter((a) => a.open).map((a) => a.entity)}
              value={entities}
              onChange={setEntities}
              data-testid="found-names-add-entities"
            />
          </FormField>
        ) : (
          <>
            <FormField
              size="medium"
              help={t("entitiesPage.foundNames.aliasEntityHelp")}
              docs={DOCS}
            >
              <Select
                label={t("entitiesPage.foundNames.aliasEntityLabel")}
                data={aliasEntities}
                value={entity}
                allowDeselect={false}
                onChange={(v) => {
                  setEntity(v);
                  setRow(null);
                  setName(null);
                }}
                data-testid="found-names-alias-entity"
              />
            </FormField>
            {entity !== null && entity === own && (
              <FormField
                size="medium"
                help={t("entitiesPage.foundNames.aliasNameHelp")}
                docs={DOCS}
              >
                <Select
                  label={t("entitiesPage.foundNames.aliasNameLabel")}
                  searchable
                  data={kept.map((n) => ({ value: n.norm_value, label: n.display_value }))}
                  value={name}
                  onChange={setName}
                  data-testid="found-names-alias-name"
                />
              </FormField>
            )}
            {entity !== null && entity !== own && (
              <FormField size="medium">
                <RowPicker
                  key={entity}
                  entity={entity}
                  row={row}
                  onPick={setRow}
                  testId="found-names-alias-row"
                />
              </FormField>
            )}
          </>
        )}
      </FieldGroup>
      <FormFooter
        onSave={() => decision !== null && onDecide(decision)}
        onCancel={onCancel}
        saving={busy}
        saveProps={{ "data-testid": "found-names-apply", disabled: decision === null }}
      />
    </FormLayout>
  );
}

/**
 * REQ-2282 (amended 2026-12-26): the Entities page's Found names tab. Each name the statistical
 * model found in scanned text, those waiting first: every new name of a type set to Review, and
 * the ambiguous ones of a type set to Add. A steward accepts what is suggested, adds the names
 * selected to entities, makes them aliases, keeps them as their type or rejects them; a name
 * already decided can be decided again.
 */
export function FoundNamesReview({ onSettings }: { onSettings: () => void }) {
  const { t } = useTranslation();
  const [found, setFound] = useState<FoundNames | null>(null);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState<"add" | "alias" | null>(null);

  const load = () =>
    fetchFoundNames()
      .then(setFound)
      .catch((e) => setProblem(String(e)));
  useEffect(() => {
    void load();
  }, []);

  const items = useMemo(() => found?.values ?? [], [found]);
  const position = useMemo(() => new Map(items.map((n, i) => [keyOf(n), i])), [items]);
  // No name of these types can be added before the choice of their entity.
  const undecided = new Set(found?.undecided.map((u) => u.entity));
  const expectedOf = (n: FoundName) => {
    if (stateOf(n) !== "waiting") return null;
    const expected = found?.choices[n.entity].expected ?? null;
    return expected?.decision === "keep" && undecided.has(n.entity) ? null : expected;
  };
  /** The entity the names of its type are records of, or the type before it has one. */
  const typeName = (n: FoundName) =>
    found?.choices[n.entity].own ?? t(`entityTextScan.type.${typeOf(n)}`);
  /** What a name is now, or what is suggested for it. */
  const resolvedOf = (n: FoundName): string => {
    if (n.resolved_to.length > 0)
      return n.resolved_to
        .map(({ entity, canonical }) =>
          canonical === undefined
            ? entity
            : t("entitiesPage.foundNames.aliasTarget", { entity, name: canonical }),
        )
        .join(", ");
    if (n.approved) {
      const other = items.find((o) => o.entity === n.entity && o.norm_value === n.alias_of);
      return other === undefined
        ? typeName(n)
        : t("entitiesPage.foundNames.aliasTarget", {
            entity: typeName(n),
            name: other.display_value,
          });
    }
    const expected = expectedOf(n);
    if (expected === null) return "";
    return t("entitiesPage.foundNames.suggested", {
      what: expected.decision === "add" ? expected.entities.join(", ") : typeName(n),
    });
  };

  /** Every text a name's row shows: the filter finds a row by any of them. */
  const textsOf = (n: FoundName) => [
    n.display_value,
    t(`entityTextScan.type.${typeOf(n)}`),
    t(`entitiesPage.foundNames.state.${stateOf(n)}`),
    resolvedOf(n),
    percentOf(n),
    n.mentions.toLocaleString(),
    ...n.examples,
  ];
  const [search, setSearch] = useUrlFilter("foundName");
  const [status, setStatus] = useStatusFilter("foundStatus");
  const searched = filterNarrowing<FoundName>(
    t,
    search.trim() !== "",
    t("entitiesPage.foundNames.columnName"),
    (n) => matchesQuery(textsOf(n), search),
    () => setSearch(""),
  );
  const narrowed = statusNarrowing<FoundName>(t, status, stateOf, () => setStatus(""));
  // The strip counts the names the search leaves; the list shows those of the status chosen too.
  const counted = items.filter((n) => !searched?.hides(n));
  const shown = counted.filter((n) => !narrowed?.hides(n));
  const undo =
    items.length > 0 && shown.length === 0
      ? undoNarrowingAction(t, items, [searched, narrowed])
      : null;
  const keys = shown.map(keyOf);
  const selection = useListSelection(keys);
  const selected = shown.filter((n) => selection.selected.has(keyOf(n)));

  /** Each decision with the names it is made of, one after another. */
  const decide = async (decisions: [FoundName[], FoundNameDecision][]) => {
    setBusy(true);
    setProblem("");
    try {
      for (const [names, decision] of decisions)
        await decideFoundNames(
          names.map(({ entity, norm_value }) => ({ entity, norm_value })),
          decision,
        );
      notifySuccess(t("entitiesPage.foundNames.decided", { count: selected.length }));
      selection.clear();
      setForm(null);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      await load();
      setBusy(false);
    }
  };

  const choose = async (type: UndecidedType, termId: number | null) => {
    setBusy(true);
    setProblem("");
    try {
      const { entity } = await chooseTypeEntity(type.entity, termId);
      notifySuccess(t("entitiesPage.foundNames.chosen", { entity }));
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      await load();
      setBusy(false);
    }
  };

  /** The selected names of each type with the decision suggested for them; null: not all have one. */
  const suggestions = (): [FoundName[], FoundNameDecision][] | null => {
    const out = new Map<string, [FoundName[], FoundNameDecision]>();
    for (const n of selected) {
      const expected = expectedOf(n);
      if (expected === null) return null;
      const held = out.get(n.entity);
      if (held) held[0].push(n);
      else out.set(n.entity, [[n], expected]);
    }
    return [...out.values()];
  };

  const alert = problem && (
    <Alert color="red" data-testid="found-names-problem">
      {problem}
    </Alert>
  );
  if (found === null) return alert || <PageLoading message={t("entitiesPage.loading")} />;

  const suggested = suggestions();
  // A choice of entity is offered only where every selected name's type resolves against it.
  const shared =
    selected.length === 0
      ? []
      : found.choices[selected[0].entity].against.filter(({ entity }) =>
          selected.every((n) => found.choices[n.entity].against.some((a) => a.entity === entity)),
        );
  const oneType = selected.every((n) => n.entity === selected[0].entity);

  return (
    <Stack gap="md" mt="md" className="page-aux" data-testid="found-names">
      {alert}
      {found.undecided.map((type) => (
        <TypeChoice
          key={type.entity}
          type={type}
          busy={busy}
          onChoose={(termId) => void choose(type, termId)}
        />
      ))}
      <PanelSection
        title={t("entitiesPage.foundNames.title")}
        help={{ text: t("entitiesPage.foundNames.help"), docs: "ontology/#text-scanning" }}
      >
        {!found.can_decide ? (
          <Text fz="sm" data-testid="found-names-readonly">
            {t("entitiesPage.foundNames.stewardsOnly")}
          </Text>
        ) : (
          <>
            {selected.length > 0 && (
              <Group gap="sm" role="toolbar" data-testid="found-names-bulk">
                <Text fz="sm" fw={600}>
                  {t("list.selectedCount", { count: selected.length })}
                </Text>
                {suggested !== null && (
                  <Button
                    data-changes="true"
                    size="xs"
                    disabled={busy}
                    data-testid="found-names-accept"
                    onClick={() => void decide(suggested)}
                  >
                    {t("entitiesPage.foundNames.accept", { count: selected.length })}
                  </Button>
                )}
                <Button
                  size="xs"
                  variant="light"
                  disabled={busy || !shared.some((a) => a.open)}
                  data-testid="found-names-add"
                  onClick={() => setForm("add")}
                >
                  {t("entitiesPage.foundNames.add")}
                </Button>
                <Button
                  size="xs"
                  variant="light"
                  disabled={busy || (shared.length === 0 && !oneType)}
                  data-testid="found-names-alias"
                  onClick={() => setForm("alias")}
                >
                  {t("entitiesPage.foundNames.alias")}
                </Button>
                <Button
                  data-changes="true"
                  size="xs"
                  variant="light"
                  disabled={busy || selected.some((n) => undecided.has(n.entity))}
                  data-testid="found-names-keep"
                  onClick={() => void decide([[selected, { decision: "keep" }]])}
                >
                  {t("entitiesPage.foundNames.keep", { count: selected.length })}
                </Button>
                <Button
                  data-changes="true"
                  size="xs"
                  variant="light"
                  color="red"
                  disabled={busy}
                  data-testid="found-names-reject"
                  onClick={() => void decide([[selected, { decision: "reject" }]])}
                >
                  {t("entitiesPage.foundNames.reject", { count: selected.length })}
                </Button>
              </Group>
            )}
            {selected.length > 0 && form !== null && (
              <DecisionForm
                key={`${form}:${[...new Set(selected.map((n) => n.entity))].join()}`}
                kind={form}
                found={found}
                selected={selected}
                busy={busy}
                onDecide={(decision) => void decide([[selected, decision]])}
                onCancel={() => setForm(null)}
              />
            )}
            <FilterLine
              filter={
                <FilterInput
                  testId="found-names-filter"
                  value={search}
                  onChange={setSearch}
                  placeholder={t("entitiesPage.foundNames.filterPlaceholder")}
                />
              }
              counts={
                <CountStrip
                  items={counted}
                  status={{
                    of: stateOf,
                    values: STATES.map((value) => ({
                      value,
                      label: t(`entitiesPage.foundNames.state.${value}`),
                    })),
                    active: status,
                    onSelect: setStatus,
                  }}
                  testId="found-names-counts"
                />
              }
            />
            <SortGroupTable
              testPrefix="found-names"
              testId="found-names-table"
              rows={shown}
              selection={selection}
              initialSortCol="state"
              columns={[
                {
                  key: "name",
                  label: t("entitiesPage.foundNames.columnName"),
                  sortValue: (n) => n.display_value,
                },
                {
                  key: "type",
                  label: t("entitiesPage.foundNames.columnType"),
                  sortValue: (n) => t(`entityTextScan.type.${typeOf(n)}`),
                  groupValue: (n) => t(`entityTextScan.type.${typeOf(n)}`),
                },
                {
                  key: "state",
                  label: t("entitiesPage.foundNames.columnState"),
                  sortValue: (n) => STATES.indexOf(stateOf(n)),
                  groupValue: (n) => t(`entitiesPage.foundNames.state.${stateOf(n)}`),
                },
                {
                  key: "resolved",
                  label: t("entitiesPage.foundNames.columnResolved"),
                  sortValue: resolvedOf,
                  groupValue: resolvedOf,
                },
                {
                  key: "confidence",
                  label: t("entitiesPage.foundNames.columnConfidence"),
                  sortValue: (n) => -n.confidence,
                },
                {
                  key: "mentions",
                  label: t("entitiesPage.foundNames.columnMentions"),
                  sortValue: (n) => -n.mentions,
                },
                {
                  key: "examples",
                  label: t("entitiesPage.foundNames.columnExamples"),
                  sortValue: (n) => n.examples.join(", "),
                },
              ]}
              headers={[
                { col: "name" },
                { col: "type" },
                { col: "state" },
                { col: "resolved" },
                { col: "confidence" },
                { col: "mentions" },
                { col: "examples" },
              ]}
              colSpan={7}
              rowKey={keyOf}
              empty={
                <EmptyState
                  message={
                    undo === null
                      ? t("entitiesPage.foundNames.empty")
                      : t("entitiesPage.foundNames.noMatch")
                  }
                  action={
                    undo === null
                      ? { label: t("entitiesPage.tab.settings"), onClick: onSettings }
                      : undo
                  }
                  testId="found-names-empty"
                />
              }
              emptyTestId="found-names-empty-row"
              render={(n) => {
                const key = keyOf(n);
                const at = position.get(key);
                return (
                  <ListRow key={key} itemKey={key} testId={`found-names-item-${at}`}>
                    <Table.Td>{n.display_value}</Table.Td>
                    <Table.Td>{t(`entityTextScan.type.${typeOf(n)}`)}</Table.Td>
                    <Table.Td data-testid={`found-names-state-${at}`}>
                      {t(`entitiesPage.foundNames.state.${stateOf(n)}`)}
                    </Table.Td>
                    <Table.Td data-testid={`found-names-resolved-${at}`}>{resolvedOf(n)}</Table.Td>
                    <Table.Td>{percentOf(n)}</Table.Td>
                    <Table.Td>{n.mentions.toLocaleString()}</Table.Td>
                    <Table.Td>{n.examples.join(", ")}</Table.Td>
                  </ListRow>
                );
              }}
            />
            {found.hidden_count > 0 && (
              <Text fz="xs" c="dimmed" data-testid="found-names-hidden">
                {t("entitiesPage.foundNames.hidden", { count: found.hidden_count })}
              </Text>
            )}
          </>
        )}
      </PanelSection>
    </Stack>
  );
}
