// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 2f7a9c13-5e8b-4d06-a1c4-93e6b0d7f258
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): a steward edits an entity's rules from its panel: normalization
// (name rules, and rules per identifier kind), disclosure, survivorship, the fuzzy-matching
// threshold, the name frequency threshold (REQ-2372), the blocking keys and block size limit
// (REQ-2374), the canonical setting (name and identifier groundings in order of precedence: the
// order picked), whether the entity is closed, and its groundings' roles. A role is confirmed at
// once in a domain where the steward may create relationships, else asked of that domain's
// stewards as a request. Amended 2026-12-07 (ATTRIBUTES FROM THE TERM): its attributes come from
// its term and are not edited here; only the survivorship rule of each is chosen. An identifier
// kind with no rules the requirement states (only lei and email_address have them), held or newly
// chosen, needs the entity's own: Save is blocked until they are picked. Amended 2026-12-08 (NOT A
// SOURCE IS KEPT): a column nobody has decided on starts Undecided; moving it, or a role, to Not a
// source withdraws it, and an untouched column sends nothing. Amended 2026-12-08 (ALIAS LISTS FROM A
// PAIR OF COLUMNS): its alias lists are added and removed here. Amended 2026-12-09 (ONE ALIASES
// SECTION): its typed entries and alias tables are one Aliases fold (AliasesFields); the typed
// entries an edit changes are removed and added when it is saved.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { NumberInput, Switch } from "@mantine/core";
import {
  ENTITY_DISCLOSURES,
  ENTITY_RULES,
  ENTITY_SURVIVORSHIP,
  IDENTIFIER_KIND_RULES,
  NAME_RULES,
  addEntityAlias,
  confirmGroundingRole,
  removeEntityAlias,
  updateEntity,
  withdrawGroundingRole,
  type EntityDetail,
  type EntityDisclosure,
  type EntityRule,
  type EntitySurvivorship,
} from "../../api/entities";
import { MultiSelect } from "../../components/MultiSelect";
import { Select } from "../../components/Select";
import { AliasesFields, AliasesTitle } from "../../components/entities/AliasesFields";
import {
  aliasListInput,
  typedAliasChanges,
  type AliasListDraft,
} from "../../components/entities/aliasLists";
import { GroundingRolesFields } from "../../components/entities/GroundingRolesFields";
import { IdentifierRulesFields } from "../../components/entities/IdentifierRulesFields";
import { chosenKinds, useKindRulesRequired } from "../../components/entities/identifierRules";
import {
  ATTRIBUTE,
  ATTRIBUTE_CHOICE,
  UNDECIDED,
  cleanChoice,
  groundingKey,
  initialChoice,
  roleChoice,
  sameChoice,
  type GroundingChoice,
} from "../../components/entities/groundingChoice";
import {
  FieldGroup,
  FormChecks,
  FormField,
  FormFold,
  FormFolds,
  FormFooter,
  FormLayout,
  LabelWithHelp,
} from "../../components/form/FormLayout";
import { PanelBody } from "../../components/list/PanelBody";
import { servedTableColumn } from "../../lib/servedNames";
import { blockingKeyLabel, identifierKinds, placeOf } from "./entityPlaces";

/** REQ-2281, REQ-2372: the threshold a threshold field holds; a blank field is none. */
function thresholdOf(value: number | string): number | null {
  return typeof value === "number" ? value : null;
}

/** REQ-2374: the name blocking keys a steward picks from, and the prefix lengths offered. */
const NAME_BLOCKING_KEYS = ["phonetic", "first_token", "last_token"] as const;
const BLOCKING_PREFIXES = [3, 4, 5] as const;

export function EntityEditForm({
  entity,
  onCancel,
  onSaved,
}: {
  entity: EntityDetail;
  onCancel: () => void;
  /** Saved; ``requested`` counts the role changes asked of another domain's stewards. */
  onSaved: (requested: number) => Promise<void>;
}) {
  const { t } = useTranslation();
  const heldKinds = identifierKinds(entity.groundings);
  // REQ-2281 (amended 2026-12-01): a part of the normalization the entity leaves out keeps the
  // requirement's rules, shown here as the field's starting value.
  const [nameRules, setNameRules] = useState<string[]>([
    ...(entity.normalization.name ?? NAME_RULES),
  ]);
  const [kindRules, setKindRules] = useState<Record<string, string[]>>(() =>
    Object.fromEntries(
      heldKinds.map((k) => [
        k,
        // The kind's own rules, else the requirement's for it; a kind it states none for has none.
        [...(entity.normalization.identifier?.[k] ?? IDENTIFIER_KIND_RULES[k] ?? [])],
      ]),
    ),
  );
  const [disclosure, setDisclosure] = useState<EntityDisclosure>(entity.disclosure);
  const [survivorship, setSurvivorship] = useState<EntitySurvivorship>(entity.survivorship);
  // The field as typed ("0." while typing); a number is the threshold, anything else none.
  const [fuzzyThreshold, setFuzzyThreshold] = useState<number | string>(
    entity.fuzzy_threshold ?? "",
  );
  const [nameFrequency, setNameFrequency] = useState<number | string>(
    entity.name_frequency_threshold ?? "",
  );
  // REQ-2374: none picked blocks by the roles' defaults.
  const [blockingKeys, setBlockingKeys] = useState<string[]>([...(entity.blocking_keys ?? [])]);
  const [blockLimit, setBlockLimit] = useState<number | string>(entity.block_size_limit);
  const [hubLimit, setHubLimit] = useState<number | string>(entity.hub_size_limit);
  const [canonical, setCanonical] = useState<string[]>(
    entity.canonical.map((c) => groundingKey(c)),
  );
  const [closed, setClosed] = useState(entity.closed);
  const [aliasLists, setAliasLists] = useState<AliasListDraft[]>(entity.alias_lists);
  const [aliases, setAliases] = useState(entity.aliases);
  const held = Object.fromEntries(
    entity.groundings.map((g) => [groundingKey(g), initialChoice(g, false)]),
  );
  const [choices, setChoices] = useState<Record<string, GroundingChoice>>(held);
  const [attributeRules, setAttributeRules] = useState<Record<string, EntitySurvivorship>>(() =>
    Object.fromEntries(entity.attributes.map((a) => [a.attribute, a.survivorship])),
  );
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // The kinds the entity compares once saved: those it holds (kept until the save, which may still
  // withdraw them) and those newly chosen.
  const kinds = [
    ...new Set([...heldKinds, ...chosenKinds(Object.values(choices).map(roleChoice))]),
  ].sort();
  // REQ-2281: a kind not yet in kindRules starts at the requirement's rules for it, none when it
  // states none (as the held kinds start above).
  const rulesOf = (k: string) => kindRules[k] ?? [...(IDENTIFIER_KIND_RULES[k] ?? [])];
  const shownRules = Object.fromEntries(kinds.map((k) => [k, rulesOf(k)]));
  const required = useKindRulesRequired(kinds, shownRules);

  // A canonical source is a name or identifier grounding (a keyed entity's, its authoritative key),
  // by the roles as chosen here: one save sets a column's role and makes it canonical. One in a
  // domain the steward cannot reach is kept in its place, unnamed.
  const canonicalRoles = entity.kind === "keyed" ? ["key"] : ["name", "identifier"];
  const takesCanonical = (choice: GroundingChoice) =>
    canonicalRoles.includes(roleChoice(choice)?.role ?? "");
  const shown = new Set(entity.groundings.map((g) => groundingKey(g)));
  const canonicalOptions = [
    ...entity.groundings
      .filter((g) => takesCanonical(choices[groundingKey(g)]))
      .map((g) => ({ id: groundingKey(g), label: placeOf(g) })),
    ...entity.canonical
      .filter((c) => !shown.has(groundingKey(c)))
      .map((c) => ({
        id: groundingKey(c),
        label: t("entitiesPage.canonicalHidden"),
        disabled: true,
      })),
  ];
  // A column whose role is changed to another is canonical no more.
  const picked = canonical.filter((key) => canonicalOptions.some((o) => o.id === key));
  const places = new Map(
    [...entity.groundings, ...entity.canonical].map((c) => [
      groundingKey(c),
      { table_id: c.table_id, column_name: c.column_name },
    ]),
  );
  const blockingOptions = [
    ...new Set([
      ...NAME_BLOCKING_KEYS,
      ...BLOCKING_PREFIXES.map((n) => `prefix:${n}`),
      ...kinds.flatMap((k) => BLOCKING_PREFIXES.map((n) => `identifier_prefix:${k}:${n}`)),
      ...(entity.blocking_keys ?? []),
    ]),
  ].map((key) => ({ id: key, label: blockingKeyLabel(key, t) }));
  const ruleOptions = ENTITY_RULES.map((r) => ({ id: r, label: t(`entitiesPage.rule.${r}`) }));
  const normalization = {
    name: nameRules as EntityRule[],
    identifier: Object.fromEntries(
      Object.entries(shownRules).map(([k, rules]) => [k, rules as EntityRule[]]),
    ),
  };

  const save = async () => {
    if (!required.validate()) return;
    setSaving(true);
    setProblem(null);
    try {
      // A newly chosen identifier kind is refused by the role change unless the entity already
      // has its rules: they are saved first.
      if (kinds.some((k) => !heldKinds.includes(k))) {
        await updateEntity(entity.name, { normalization });
      }
      let requested = 0;
      // A role sent for approval is not held yet, so its column can not be canonical yet either.
      const awaiting = new Set<string>();
      for (const g of entity.groundings) {
        const key = groundingKey(g);
        const next = choices[key];
        if (sameChoice(held[key], next)) continue;
        // Undecided is offered only while the column is undecided, so it is never a change.
        if (next === UNDECIDED) throw new Error(`${key}: undecided is not a change`);
        if (next === null) {
          await withdrawGroundingRole(g.table_id, g.column_name);
        } else {
          const done = await confirmGroundingRole(
            g.table_id,
            g.column_name,
            next === ATTRIBUTE ? ATTRIBUTE_CHOICE : cleanChoice(next),
          );
          if (done.requested !== undefined) {
            requested += 1;
            if (!takesCanonical(held[key])) awaiting.add(key);
          }
        }
      }
      await updateEntity(entity.name, {
        normalization,
        disclosure,
        survivorship,
        fuzzy_threshold: thresholdOf(fuzzyThreshold),
        name_frequency_threshold: thresholdOf(nameFrequency),
        blocking_keys: blockingKeys.length > 0 ? blockingKeys : null,
        // A field cleared while typing changes no limit.
        ...(typeof blockLimit === "number" ? { block_size_limit: blockLimit } : {}),
        ...(typeof hubLimit === "number" ? { hub_size_limit: hubLimit } : {}),
        // Every key picked is an option, and every option is a place.
        canonical: picked.filter((key) => !awaiting.has(key)).map((key) => places.get(key)!),
        closed,
        attribute_survivorship: attributeRules,
        alias_lists: aliasLists.map(aliasListInput),
      });
      const { removed, added } = typedAliasChanges(entity.aliases, aliases);
      for (const alias of removed) await removeEntityAlias(entity.name, alias);
      for (const a of added) await addEntityAlias(entity.name, a);
      await onSaved(requested);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <PanelBody>
      <FormLayout data-testid="entity-edit-form">
        <FormField
          help={t("entitiesPage.nameRulesHelp")}
          docs="ontology/#entity-settings"
          size="long"
        >
          <MultiSelect
            label={t("entitiesPage.nameRulesLabel")}
            ariaLabel={t("entitiesPage.nameRulesLabel")}
            options={ruleOptions}
            value={nameRules}
            onChange={setNameRules}
          />
        </FormField>
        <IdentifierRulesFields
          kinds={kinds}
          rules={shownRules}
          onChange={(kind, v) => setKindRules((all) => ({ ...all, [kind]: v }))}
          required={required}
          testPrefix="entity-edit"
        />
        <FieldGroup>
          <FormField
            help={t("entitiesPage.disclosureHelp")}
            docs="ontology/#entity-settings"
            size="medium"
          >
            <Select
              label={t("entitiesPage.disclosureLabel")}
              data={ENTITY_DISCLOSURES.map((d) => ({
                value: d,
                label: t(`entitiesPage.disclosure.${d}`),
              }))}
              value={disclosure}
              allowDeselect={false}
              onChange={(v) => v !== null && setDisclosure(v as EntityDisclosure)}
              data-testid="entity-disclosure"
            />
          </FormField>
          <FormField
            help={t("entitiesPage.survivorshipHelp")}
            docs="ontology/#closed-entities-and-canonical-sources"
            size="medium"
          >
            <Select
              label={t("entitiesPage.survivorshipLabel")}
              data={ENTITY_SURVIVORSHIP.map((s) => ({
                value: s,
                label: t(`entitiesPage.survivorship.${s}`),
              }))}
              value={survivorship}
              allowDeselect={false}
              onChange={(v) => v !== null && setSurvivorship(v as EntitySurvivorship)}
              data-testid="entity-survivorship"
            />
          </FormField>
          {/* REQ-2281 MATCHING: blank is no fuzzy matching; a candidate never merges. */}
          <FormField
            help={t("entitiesPage.fuzzyThresholdHelp")}
            docs="ontology/#the-same-entity-in-several-tables"
            size="short"
          >
            <NumberInput
              label={t("entitiesPage.fuzzyThresholdLabel")}
              placeholder={t("entitiesPage.fuzzyThresholdNone")}
              min={0}
              max={1}
              step={0.05}
              decimalScale={2}
              value={fuzzyThreshold}
              onChange={setFuzzyThreshold}
              data-testid="entity-fuzzy-threshold"
            />
          </FormField>
          {/* REQ-2372: blank is every equal name merging, scored by how common it is. */}
          <FormField
            help={t("entitiesPage.nameFrequencyHelp")}
            docs="ontology/#the-same-entity-in-several-tables"
            size="short"
          >
            <NumberInput
              label={t("entitiesPage.nameFrequencyLabel")}
              placeholder={t("entitiesPage.nameFrequencyNone")}
              min={0}
              max={1}
              step={0.01}
              decimalScale={4}
              value={nameFrequency}
              onChange={setNameFrequency}
              data-testid="entity-name-frequency-threshold"
            />
          </FormField>
          {/* REQ-2374: a block past the limit is reported on Context Health, never compared. */}
          <FormField
            help={t("entitiesPage.blockSizeLimitHelp")}
            docs="ontology/#the-same-entity-in-several-tables"
            size="short"
          >
            <NumberInput
              label={t("entitiesPage.blockSizeLimitLabel")}
              min={2}
              step={100}
              allowDecimal={false}
              value={blockLimit}
              onChange={setBlockLimit}
              data-testid="entity-block-size-limit"
            />
          </FormField>
          {/* REQ-2375: a hub row past the limit is held on Context Health, never merged unasked. */}
          <FormField
            help={t("entitiesPage.hubSizeLimitHelp")}
            docs="ontology/#the-same-entity-in-several-tables"
            size="short"
          >
            <NumberInput
              label={t("entitiesPage.hubSizeLimitLabel")}
              min={2}
              step={100}
              allowDecimal={false}
              value={hubLimit}
              onChange={setHubLimit}
              data-testid="entity-hub-size-limit"
            />
          </FormField>
        </FieldGroup>
        {/* REQ-2374: none picked is the roles' defaults: a name's phonetic key and first word. */}
        <FormField
          help={t("entitiesPage.blockingKeysHelp")}
          docs="ontology/#the-same-entity-in-several-tables"
          size="long"
        >
          <MultiSelect
            label={t("entitiesPage.blockingKeysLabel")}
            ariaLabel={t("entitiesPage.blockingKeysLabel")}
            placeholder={t("entitiesPage.blockingKeysDefault")}
            options={blockingOptions}
            value={blockingKeys}
            onChange={setBlockingKeys}
          />
        </FormField>
        <FormField
          help={t("entitiesPage.canonicalHelpOrder")}
          docs="ontology/#closed-entities-and-canonical-sources"
          size="long"
        >
          <MultiSelect
            label={t("entitiesPage.canonicalTitle")}
            ariaLabel={t("entitiesPage.canonicalTitle")}
            options={canonicalOptions}
            value={picked}
            onChange={setCanonical}
          />
        </FormField>
        <FormChecks>
          <FormField
            size="medium"
            help={t("entitiesPage.closedHelp")}
            docs="ontology/#closed-entities-and-canonical-sources"
          >
            <Switch
              label={t("entitiesPage.closedLabel")}
              checked={closed}
              onChange={(e) => setClosed(e.currentTarget.checked)}
              data-testid="entity-closed"
            />
          </FormField>
        </FormChecks>
        <FormFolds id="entity-edit-aliases-fold">
          <FormFold
            value="aliases"
            title={<AliasesTitle />}
            defaultOpen={aliases.length > 0 || aliasLists.length > 0}
          >
            <AliasesFields
              aliases={aliases}
              onAliasesChange={setAliases}
              lists={aliasLists}
              onChange={setAliasLists}
            />
          </FormFold>
        </FormFolds>
        {entity.attributes.length > 0 && (
          <FormFolds id="entity-edit-attributes">
            <FormFold
              value="attributes"
              title={
                <LabelWithHelp
                  label={t("entitiesPage.attributesTitle")}
                  help={t("entitiesPage.attributesIntro")}
                  docs="ontology/#entity-settings"
                />
              }
              defaultOpen
            >
              {entity.attributes.map((a) => (
                <FormField
                  key={a.attribute}
                  size="medium"
                  hint={a.columns.map(servedTableColumn).join(", ")}
                >
                  <Select
                    label={a.attribute}
                    data={ENTITY_SURVIVORSHIP.map((s) => ({
                      value: s,
                      label: t(`entitiesPage.survivorship.${s}`),
                    }))}
                    value={attributeRules[a.attribute]}
                    allowDeselect={false}
                    onChange={(v) =>
                      v !== null &&
                      setAttributeRules((all) => ({
                        ...all,
                        [a.attribute]: v as EntitySurvivorship,
                      }))
                    }
                    data-testid={`entity-edit-attribute-survivorship-${a.attribute}`}
                  />
                </FormField>
              ))}
            </FormFold>
          </FormFolds>
        )}
        <GroundingRolesFields
          groundings={entity.groundings}
          kinds={entity.kinds}
          choices={choices}
          onChange={(key, choice) => setChoices((all) => ({ ...all, [key]: choice }))}
          testPrefix="entity-edit"
        />
        <FormFooter
          panel
          onSave={save}
          saving={saving}
          onCancel={onCancel}
          problem={problem ?? undefined}
          saveProps={{ "data-testid": "entity-edit-submit" }}
        />
      </FormLayout>
    </PanelBody>
  );
}
