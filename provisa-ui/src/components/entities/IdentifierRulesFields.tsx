// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 01075ca0-adb5-44af-b0b2-28a38ba7eecd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): the normalization rules of each identifier kind an entity
// compares, picked per kind, as Make an entity and the entity edit form ask for them. Only lei and
// email_address have rules the requirement states (normalize.IDENTIFIER_KIND_RULES); every other
// kind's rules are the entity's to declare, so its field is required and Save is blocked until a
// rule is picked.

import { useTranslation } from "react-i18next";
import { ENTITY_RULES } from "../../api/entities";
import { MultiSelect } from "../MultiSelect";
import { FormField } from "../form/FormLayout";
import { hasStatedRules, type useKindRulesRequired } from "./identifierRules";

export function IdentifierRulesFields({
  kinds,
  rules,
  onChange,
  required,
  testPrefix,
}: {
  kinds: string[];
  /** The rules picked per kind; a kind not listed has none picked yet. */
  rules: Record<string, string[]>;
  onChange: (kind: string, rules: string[]) => void;
  required: ReturnType<typeof useKindRulesRequired>;
  testPrefix: string;
}) {
  const { t } = useTranslation();
  const ruleOptions = ENTITY_RULES.map((r) => ({ id: r, label: t(`entitiesPage.rule.${r}`) }));
  return (
    <>
      {kinds.map((kind) => (
        <FormField
          key={kind}
          help={t("entitiesPage.identifierRulesHelp")}
          docs="ontology/#identifier-kinds-and-foreign-keys"
          size="long"
          data-testid={`${testPrefix}-kind-rules-${kind}`}
        >
          <MultiSelect
            label={t("entitiesPage.identifierRulesLabel", { kind })}
            ariaLabel={t("entitiesPage.identifierRulesLabel", { kind })}
            role="combobox"
            placeholder={t("entitiesPage.identifierRulesPick")}
            options={ruleOptions}
            value={rules[kind] ?? []}
            onChange={(v) => onChange(kind, v)}
            {...(hasStatedRules(kind) ? {} : required.field(kind))}
          />
        </FormField>
      ))}
    </>
  );
}
