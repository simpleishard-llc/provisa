// Copyright (c) 2026 SimpleIsHard LLC
// Canary: bd2bea91-ace8-4103-8597-d5b12be9029c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-09, ONE ALIASES SECTION): an entity's aliases in its edit form, one
// list of its typed entries and its alias tables. A typed entry is an alias and the name it matches
// as, or a name that never matches with its reason (negative entries are typed only); it wins
// over a table that disagrees about the name. Amended 2026-12-08 (ALIAS LISTS FROM A PAIR OF
// COLUMNS; AN ALIAS LIST MAY CARRY A SCORE): each table is two columns of one table, a canonical
// column and an alias column, with an optional numeric score column and cutoff. The pickers offer
// the readable, published columns of business domains; once the canonical column is picked, the
// others offer only its table's columns, and the score only its numeric ones. A table in a domain
// the editor cannot read is kept in its place, unnamed, and may be removed. Amended 2026-12-09:
// no picker offers a parameterized table (REQ-1986, a parameter column) or any of its columns.

import { useMemo, useState, type ReactNode } from "react";
import { Trans, useTranslation } from "react-i18next";
import { ActionIcon, Button, Code, Group, List, NumberInput, Text, TextInput } from "@mantine/core";
import { X } from "lucide-react";
import type { EntityAlias, EntityAliasListStored } from "../../api/entities";
import { EntityLink } from "../EntityLink";
import { useTables } from "../../hooks/useAdminQueries";
import { isInternalDomain } from "../../lib/internalDomains";
import { isParameterized } from "../nativeParams";
import { catalogTableName, modelColumnName, modelTableLabel } from "../../naming";
import { Select } from "../Select";
import { FieldGroup, FormField, LabelWithHelp } from "../form/FormLayout";
import { useRequiredFields } from "../form/useRequiredFields";
import { isAdded, type AliasListDraft } from "./aliasLists";

/** Column types a score may have: integers, decimals and floating point. The server decides. */
const NUMERIC_TYPE =
  /^(smallint|integer|int|int2|int4|int8|bigint|tinyint|hugeint|decimal|numeric|real|float|float4|float8|double)\b/i;

interface ColumnOption {
  value: string;
  label: string;
  table: string;
  numeric: boolean;
}

/** One list's columns, as its label shows them: by the names SQL serves them by. */
function placeOf(
  d: AliasListDraft,
  columns: ColumnOption[],
): { canonical: string; alias: string; score: string | null } | null {
  if (!isAdded(d)) return d.hidden ? null : d.shown;
  // The address itself for a column offered no longer.
  const label = (value: string) => columns.find((c) => c.value === value)?.label ?? value;
  return {
    canonical: label(d.canonical),
    alias: label(d.alias),
    score: d.score === null ? null : label(d.score),
  };
}

/** The section's title, its explanation behind the (?) beside it. */
export function AliasesTitle() {
  const { t } = useTranslation();
  return (
    <LabelWithHelp
      label={t("entitiesPage.aliasesTitle")}
      help={t("entitiesPage.aliasesHelp")}
      docs="ontology/#alias-columns"
    />
  );
}

/** One typed entry: the alias and the name it matches as, or never matches and why. */
export function TypedAliasLabel({ entry }: { entry: EntityAlias }) {
  const { t } = useTranslation();
  return (
    <Text fz="sm" component="span">
      <Code>{entry.alias}</Code>{" "}
      {entry.negative
        ? t("entitiesPage.negativeAlias", { reason: entry.reason })
        : t("entitiesPage.aliasOf", { canonical: entry.canonical })}
    </Text>
  );
}

export function AliasesFields({
  aliases,
  onAliasesChange,
  lists,
  onChange,
}: {
  aliases: EntityAlias[];
  onAliasesChange: (next: EntityAlias[]) => void;
  lists: AliasListDraft[];
  onChange: (next: AliasListDraft[]) => void;
}) {
  const { t } = useTranslation();
  const { tables } = useTables({ inPage: true });
  // REQ-2382: business domains' tables only; a withdrawn table is read by no engine. REQ-2281
  // (amended 2026-12-09): a parameterized table cannot be read whole, so it is no alias table.
  const columns = useMemo<ColumnOption[]>(() => {
    const out: ColumnOption[] = [];
    for (const tb of tables) {
      if (tb.withdrawn || isInternalDomain(tb.domainId) || isParameterized(tb)) continue;
      const table = catalogTableName(tb);
      for (const c of tb.columns ?? []) {
        out.push({
          value: `${table}.${c.columnName}`,
          label: `${modelTableLabel(tb)}.${modelColumnName(c)}`,
          table,
          numeric: NUMERIC_TYPE.test(c.dataType ?? ""),
        });
      }
    }
    return out.sort((a, b) => a.label.localeCompare(b.label));
  }, [tables]);
  const [canonical, setCanonical] = useState<string | null>(null);
  const [alias, setAlias] = useState<string | null>(null);
  const [score, setScore] = useState<string | null>(null);
  const [cutoff, setCutoff] = useState<number | string>("");
  const table = columns.find((c) => c.value === canonical)?.table ?? null;
  const sameTable = columns.filter((c) => c.table === table && c.value !== canonical);
  const pick = (next: string | null) => {
    setCanonical(next);
    setAlias(null);
    setScore(null);
    setCutoff("");
  };
  const add = () => {
    if (canonical === null || alias === null) return;
    onChange([
      ...lists,
      {
        added: true,
        canonical,
        alias,
        score,
        cutoff: score !== null && typeof cutoff === "number" ? cutoff : null,
      },
    ]);
    pick(null);
  };
  return (
    <>
      {aliases.length === 0 && lists.length === 0 ? (
        <Text c="dimmed" fz="sm">
          {t("entitiesPage.noAliases")}
        </Text>
      ) : (
        <List size="sm" data-testid="entity-edit-aliases">
          {aliases.map((a) => (
            <List.Item key={`typed:${a.alias}`} data-testid={`entity-edit-alias-${a.alias}`}>
              <Group gap="xs" wrap="nowrap">
                <TypedAliasLabel entry={a} />
                <ActionIcon
                  variant="subtle"
                  size="sm"
                  aria-label={t("entitiesPage.removeAlias", { alias: a.alias })}
                  data-testid={`entity-edit-alias-remove-${a.alias}`}
                  onClick={() => onAliasesChange(aliases.filter((x) => x.alias !== a.alias))}
                >
                  <X size={12} />
                </ActionIcon>
              </Group>
            </List.Item>
          ))}
          {lists.map((d, i) => {
            const place = placeOf(d, columns);
            return (
              <List.Item key={`table:${i}`} data-testid={`entity-edit-alias-list-${i}`}>
                <Group gap="xs" wrap="nowrap">
                  {place === null ? (
                    <Text fz="sm" c="dimmed">
                      {t("entitiesPage.aliasListHidden")}
                    </Text>
                  ) : (
                    <AliasListLabel place={place} cutoff={d.cutoff} />
                  )}
                  <ActionIcon
                    variant="subtle"
                    size="sm"
                    aria-label={t("entitiesPage.removeAliasList")}
                    data-testid={`entity-edit-alias-list-remove-${i}`}
                    onClick={() => onChange(lists.filter((_, j) => j !== i))}
                  >
                    <X size={12} />
                  </ActionIcon>
                </Group>
              </List.Item>
            );
          })}
        </List>
      )}
      <TypedAliasAdder aliases={aliases} onChange={onAliasesChange} />
      <FieldGroup row>
        <FormField size="medium">
          <Select
            label={t("entitiesPage.aliasListCanonicalLabel")}
            data={columns}
            value={canonical}
            onChange={pick}
            searchable
            clearable
            data-testid="entity-edit-alias-list-canonical"
          />
        </FormField>
        <FormField size="medium">
          <Select
            label={t("entitiesPage.aliasListAliasLabel")}
            data={sameTable}
            value={alias}
            onChange={setAlias}
            disabled={table === null}
            searchable
            clearable
            data-testid="entity-edit-alias-list-alias"
          />
        </FormField>
        <FormField size="medium">
          <Select
            label={t("entitiesPage.aliasListScoreLabel")}
            placeholder={t("entitiesPage.aliasListScoreNone")}
            data={sameTable.filter((c) => c.numeric && c.value !== alias)}
            value={score}
            onChange={(v) => {
              setScore(v);
              if (v === null) setCutoff("");
            }}
            disabled={table === null}
            searchable
            clearable
            data-testid="entity-edit-alias-list-score"
          />
        </FormField>
        <FormField size="short">
          <NumberInput
            label={t("entitiesPage.aliasListCutoffLabel")}
            placeholder={t("entitiesPage.aliasListCutoffNone")}
            min={0}
            max={1}
            step={0.05}
            decimalScale={2}
            value={cutoff}
            onChange={setCutoff}
            disabled={score === null}
            data-testid="entity-edit-alias-list-cutoff"
          />
        </FormField>
      </FieldGroup>
      <Group>
        <Button
          variant="default"
          disabled={canonical === null || alias === null}
          onClick={add}
          data-testid="entity-edit-alias-list-add"
        >
          {t("entitiesPage.addAliasList")}
        </Button>
      </Group>
    </>
  );
}

/** REQ-2281 (amended 2026-12-09, ONE ALIASES SECTION): a typed entry added to the draft. An alias
 *  already typed is replaced by the new entry. */
function TypedAliasAdder({
  aliases,
  onChange,
}: {
  aliases: EntityAlias[];
  onChange: (next: EntityAlias[]) => void;
}) {
  const { t } = useTranslation();
  const [alias, setAlias] = useState("");
  const [kind, setKind] = useState<"same" | "never">("same");
  const [other, setOther] = useState("");
  const negative = kind === "never";
  const required = useRequiredFields({ alias, other });
  const add = () => {
    if (!required.validate()) return;
    const name = alias.trim();
    const value = other.trim();
    onChange([
      ...aliases.filter((a) => a.alias !== name),
      negative
        ? { alias: name, canonical: null, negative: true, reason: value }
        : { alias: name, canonical: value, negative: false, reason: null },
    ]);
    setAlias("");
    setOther("");
    required.reset();
  };
  return (
    <>
      <FieldGroup row>
        <FormField size="medium">
          <TextInput
            label={t("entitiesPage.aliasLabel")}
            value={alias}
            onChange={(e) => setAlias(e.currentTarget.value)}
            {...required.field("alias")}
            data-testid="entity-edit-alias-name"
          />
        </FormField>
        <FormField size="medium">
          <Select
            label={t("entitiesPage.aliasKindLabel")}
            data={[
              { value: "same", label: t("entitiesPage.aliasKind.same") },
              { value: "never", label: t("entitiesPage.aliasKind.never") },
            ]}
            value={kind}
            allowDeselect={false}
            onChange={(v) => v !== null && setKind(v as "same" | "never")}
            data-testid="entity-edit-alias-kind"
          />
        </FormField>
        <FormField size="medium">
          <TextInput
            label={t(negative ? "entitiesPage.aliasReasonLabel" : "entitiesPage.canonicalLabel")}
            value={other}
            onChange={(e) => setOther(e.currentTarget.value)}
            {...required.field("other")}
            data-testid="entity-edit-alias-other"
          />
        </FormField>
      </FieldGroup>
      <Group>
        <Button variant="default" onClick={add} data-testid="entity-edit-alias-add">
          {t("entitiesPage.addAlias")}
        </Button>
      </Group>
    </>
  );
}

/** One list's columns: its alias column, the canonical column it maps to, and its score. */
export function AliasListLabel({
  place,
  cutoff,
  list,
}: {
  place: { canonical: string; alias: string; score: string | null };
  cutoff: number | null;
  /** The list as stored, where its columns are shown as links. */
  list?: EntityAliasListStored;
}) {
  const linked = (column: string | undefined, name: ReactNode) =>
    list === undefined || column === undefined ? (
      name
    ) : (
      <EntityLink kind="column" id={column} table={list.table_id}>
        {name}
      </EntityLink>
    );
  const { t } = useTranslation();
  return (
    <Text fz="sm" component="span">
      {linked(list?.alias_column, <Code>{place.alias}</Code>)} {t("entitiesPage.aliasListMapsTo")}{" "}
      {linked(list?.canonical_column, <Code>{place.canonical}</Code>)}
      {place.score !== null && (
        <>
          {" "}
          <Trans
            i18nKey={
              cutoff === null
                ? "entitiesPage.aliasListScored"
                : "entitiesPage.aliasListScoredCutoff"
            }
            values={{ score: place.score, cutoff }}
            components={{
              // Trans fills the element itself: the link where the column is one, else its words.
              column:
                list !== undefined && list.score_column !== null ? (
                  <EntityLink kind="column" id={list.score_column} table={list.table_id}>
                    {null}
                  </EntityLink>
                ) : (
                  <span />
                ),
            }}
          />
        </>
      )}
    </Text>
  );
}
