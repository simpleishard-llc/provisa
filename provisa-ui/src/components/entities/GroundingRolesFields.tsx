// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 4e1f7a2c-9b3d-4c58-a6e0-2d8f5b1c7e93
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): a term's groundings, each with its role to confirm -- name,
// identifier or attribute, or none (the grounding feeds nothing). An identifier names its
// kind, an attribute its name and the survivorship rule that chooses it. Make an entity starts each
// row at its confirmed role, else the one suggested from the column; the entity's edit form starts
// each at its confirmed role.
//
// Amended 2026-12-02: there is no surrogate role; a row is located by its table's key. The roles
// offered follow the column's type: an integer key column is offered none (it locates its table's
// rows), another integer column is an attribute, and an identifier only of a declared numeric code
// kind. An identifier's kind is chosen from the org's known kinds, near matches first, or a new kind
// is created, normalized (lowercase, underscores). A foreign-key column takes no role: it is shown
// read-only as referencing its entity through its relationship.
//
// Amended 2026-12-03 (ALIASES FROM A COLUMN): an alias column holds aliases of the name in the same
// row. A text column may state the separator its values are split on (none: one alias per value);
// an array column is read one alias per element and states none.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Text, TextInput } from "@mantine/core";
import {
  ENTITY_SURVIVORSHIP,
  type EntitySurvivorship,
  type GroundingRole,
  type GroundingRoleChoice,
  type IdentifierKind,
  type TermGrounding,
} from "../../api/entities";
import { Select } from "../Select";
import {
  choiceFor,
  groundingKey,
  kindsFor,
  nearKinds,
  normalizeKind,
  rolesFor,
} from "./groundingChoice";
import { FieldGroup, FormField } from "../form/FormLayout";

const NONE = "none";

/** An identifier's kind: one of ``kinds``, near matches of what is typed first, or a new kind,
 * normalized as typed. */
function KindSelect({
  kinds,
  value,
  onChange,
  testId,
}: {
  kinds: IdentifierKind[];
  value: string | null;
  onChange: (kind: string) => void;
  testId: string;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState(value ?? "");
  const typed = normalizeKind(search);
  const known = new Set(kinds.map((k) => k.id));
  // The search box shows the chosen kind's id, so a chosen kind lists every kind.
  const shown = nearKinds(kinds, search === value ? "" : search);
  const data = [
    ...shown.map((k) => ({ value: k.id, label: k.id })),
    ...(typed !== "" && !known.has(typed) ? [{ value: typed, label: typed }] : []),
    ...(value !== null && !known.has(value) && value !== typed ? [{ value, label: value }] : []),
  ];
  const labels = new Map(kinds.map((k) => [k.id, k.label]));
  return (
    <FormField size="medium" help={t("groundingRoles.kindHelp")} docs="ontology/#identifier-kinds-and-foreign-keys">
      <Select
        label={t("groundingRoles.kindLabel")}
        placeholder={t("groundingRoles.kindPlaceholder")}
        searchable
        required
        data={data}
        value={value}
        searchValue={search}
        onSearchChange={setSearch}
        // ``data`` is already the near matches of what is typed, nearest first.
        filter={({ options }) => options}
        nothingFoundMessage={t("groundingRoles.kindNone")}
        allowDeselect={false}
        onChange={(v) => {
          if (v === null) return;
          setSearch(v);
          onChange(v);
        }}
        renderOption={({ option }) =>
          known.has(option.value) ? (
            <span>
              {option.value}
              {labels.get(option.value) !== option.value && (
                <Text span fz="xs" c="dimmed">
                  {" "}
                  {labels.get(option.value)}
                </Text>
              )}
            </span>
          ) : (
            <span data-testid={`${testId}-create`}>
              {t("groundingRoles.createKind", { kind: option.value })}
            </span>
          )
        }
        data-testid={testId}
      />
    </FormField>
  );
}

export function GroundingRolesFields({
  groundings,
  kinds,
  choices,
  onChange,
  testPrefix,
}: {
  groundings: TermGrounding[];
  /** The identifier kinds a grounding's kind is chosen from. */
  kinds: IdentifierKind[];
  choices: Record<string, GroundingRoleChoice | null>;
  onChange: (key: string, choice: GroundingRoleChoice | null) => void;
  testPrefix: string;
}) {
  const { t } = useTranslation();
  return (
    <>
      {groundings.map((g) => {
        const key = groundingKey(g);
        const place = `${g.domain_id}.${g.table_name}.${g.column_name}`;
        if (g.references !== null) {
          return (
            <FieldGroup row key={key} data-testid={`${testPrefix}-grounding-${key}`}>
              <FormField size="long" help={t("groundingRoles.referencesHelp")} docs="ontology/#identifier-kinds-and-foreign-keys">
                <TextInput
                  label={place}
                  value={t("groundingRoles.references", { ...g.references })}
                  readOnly
                  variant="filled"
                  data-testid={`${testPrefix}-references-${key}`}
                />
              </FormField>
            </FieldGroup>
          );
        }
        const choice = choices[key] ?? null;
        const roleOptions = [
          ...rolesFor(g, kinds).map((r) => ({ value: r, label: t(`groundingRoles.role.${r}`) })),
          { value: NONE, label: t("groundingRoles.none") },
        ];
        return (
          <FieldGroup row key={key} data-testid={`${testPrefix}-grounding-${key}`}>
            <FormField
              size="medium"
              hint={
                g.integer && g.key
                  ? t("groundingRoles.keyLocates")
                  : t("groundingRoles.columnOf", {
                      term: g.term_name,
                      type: g.data_type ?? t("groundingRoles.typeUnknown"),
                      suggested:
                        g.suggested === null
                          ? t("groundingRoles.noSuggestion")
                          : t(`groundingRoles.role.${g.suggested.role}`),
                    })
              }
            >
              <Select
                label={place}
                data={roleOptions}
                value={choice === null ? NONE : choice.role}
                allowDeselect={false}
                onChange={(v) =>
                  v !== null && onChange(key, v === NONE ? null : choiceFor(g, v as GroundingRole))
                }
                data-testid={`${testPrefix}-role-${key}`}
              />
            </FormField>
            {choice !== null && choice.role === "identifier" && (
              <KindSelect
                kinds={kindsFor(g, kinds)}
                value={choice.key_space}
                onChange={(kind) => onChange(key, { ...choice, key_space: kind })}
                testId={`${testPrefix}-kind-${key}`}
              />
            )}
            {choice !== null && choice.role === "alias" && g.text_array && (
              <FormField size="medium" help={t("groundingRoles.aliasListHelp")} docs="ontology/#alias-columns">
                <TextInput
                  label={t("groundingRoles.aliasReadAs")}
                  value={t("groundingRoles.aliasList")}
                  readOnly
                  variant="filled"
                  data-testid={`${testPrefix}-alias-list-${key}`}
                />
              </FormField>
            )}
            {choice !== null && choice.role === "alias" && !g.text_array && (
              <FormField size="short" help={t("groundingRoles.separatorHelp")} docs="ontology/#alias-columns">
                <TextInput
                  label={t("groundingRoles.separatorLabel")}
                  placeholder={t("groundingRoles.separatorPlaceholder")}
                  value={choice.separator ?? ""}
                  onChange={(e) => onChange(key, { ...choice, separator: e.currentTarget.value })}
                  data-testid={`${testPrefix}-separator-${key}`}
                />
              </FormField>
            )}
            {choice !== null && choice.role === "attribute" && (
              <FormField size="medium" hint={t("groundingRoles.attributeHelp")}>
                <TextInput
                  label={t("groundingRoles.attributeLabel")}
                  value={choice.key_space ?? ""}
                  onChange={(e) => onChange(key, { ...choice, key_space: e.currentTarget.value })}
                  data-testid={`${testPrefix}-attribute-name-${key}`}
                />
              </FormField>
            )}
            {choice !== null && choice.role === "attribute" && (
              <FormField size="medium">
                <Select
                  label={t("groundingRoles.survivorshipLabel")}
                  data={ENTITY_SURVIVORSHIP.map((s) => ({
                    value: s,
                    label: t(`entitiesPage.survivorship.${s}`),
                  }))}
                  value={choice.survivorship ?? null}
                  allowDeselect={false}
                  onChange={(v) =>
                    v !== null &&
                    onChange(key, { ...choice, survivorship: v as EntitySurvivorship })
                  }
                  data-testid={`${testPrefix}-survivorship-${key}`}
                />
              </FormField>
            )}
          </FieldGroup>
        );
      })}
      {groundings.length === 0 && (
        <Text fz="sm" c="dimmed" data-testid={`${testPrefix}-no-groundings`}>
          {t("groundingRoles.noGroundings")}
        </Text>
      )}
    </>
  );
}
