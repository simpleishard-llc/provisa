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
// identifier, surrogate or attribute, or none (the grounding feeds nothing). An identifier names its
// kind, a surrogate its key space, an attribute its name and the survivorship rule that chooses it.
// Make an entity starts each row at its confirmed role, else the one suggested from the column; the
// entity's edit form starts each at its confirmed role.

import { useTranslation } from "react-i18next";
import { Text, TextInput } from "@mantine/core";
import {
  ENTITY_SURVIVORSHIP,
  GROUNDING_ROLES,
  type EntitySurvivorship,
  type GroundingRole,
  type GroundingRoleChoice,
  type TermGrounding,
} from "../../api/entities";
import { Select } from "../Select";
import { choiceFor, groundingKey } from "./groundingChoice";
import { FieldGroup, FormField } from "../form/FormLayout";

const NONE = "none";

export function GroundingRolesFields({
  groundings,
  choices,
  onChange,
  testPrefix,
}: {
  groundings: TermGrounding[];
  choices: Record<string, GroundingRoleChoice | null>;
  onChange: (key: string, choice: GroundingRoleChoice | null) => void;
  testPrefix: string;
}) {
  const { t } = useTranslation();
  const roleOptions = [
    ...GROUNDING_ROLES.map((r) => ({ value: r, label: t(`groundingRoles.role.${r}`) })),
    { value: NONE, label: t("groundingRoles.none") },
  ];
  return (
    <>
      {groundings.map((g) => {
        const key = groundingKey(g);
        const choice = choices[key] ?? null;
        const place = `${g.domain_id}.${g.table_name}.${g.column_name}`;
        return (
          <FieldGroup row key={key} data-testid={`${testPrefix}-grounding-${key}`}>
            <FormField
              size="medium"
              hint={t("groundingRoles.columnOf", {
                term: g.term_name,
                type: g.data_type ?? t("groundingRoles.typeUnknown"),
                suggested: t(`groundingRoles.role.${g.suggested.role}`),
              })}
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
            {choice !== null && choice.role !== "name" && (
              <FormField size="medium" hint={t(`groundingRoles.keySpaceHelp.${choice.role}`)}>
                <TextInput
                  label={t(`groundingRoles.keySpace.${choice.role}`)}
                  value={choice.key_space ?? ""}
                  onChange={(e) => onChange(key, { ...choice, key_space: e.currentTarget.value })}
                  data-testid={`${testPrefix}-key-space-${key}`}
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
