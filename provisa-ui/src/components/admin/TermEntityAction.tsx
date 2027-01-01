// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 8a3c5e71-2f4b-4d9a-b6c1-7e0d3f5a2b84
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): a term's entity, from its panel on the Ontology page. A term that
// is an entity shows Open entity, its panel on the Entities page. Otherwise a holder of the table
// registration right in the Entities domain sees Make an entity: a dialog listing the term's
// groundings (and those of every term that is a kind of it), each at its confirmed role or the one
// suggested from its column, to confirm as the entity's sources. The server refuses a term with no
// name or identifier grounding, and the dialog shows its reason. Amended 2026-12-03 (keyed
// entities): a table's key is offered the role "authoritative key"; choosing it saves a keyed
// entity, which needs no name or identifier grounding. An identifier's kind with no rules the
// requirement states (only lei and email_address have them) asks for its normalization rules, and
// Save is blocked until they are picked: the entity declares them. Amended 2026-12-10: the dialog
// lists only the groundings that can take a role (listedGroundings): no number, date, time,
// timestamp or boolean column, and no foreign key. Amended 2026-12-24: + Entity on the Entities page
// opens the same form (MakeEntityForm) in its detail panel, on the term picked there.

import { useEffect, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ActionIcon, Text } from "@mantine/core";
import { Fingerprint, SquareArrowOutUpRight } from "lucide-react";
import type { GlossaryTermDetail } from "../../api/glossary";
import {
  createEntity,
  type GroundingDecision,
  fetchTermGroundings,
  type EntityRule,
  type TermGroundings,
} from "../../api/entities";
import { useAuth } from "../../context/AuthContext";
import { entityLink } from "../../lib/entityHref";
import { Tip } from "../Tip";
import { FormField, FormFooter, FormLayout } from "../form/FormLayout";
import { PanelBody } from "../list/PanelBody";
import { usePanelDirty } from "../list/panelLeave";
import { detailHref } from "../list/useDetailParam";
import { ModalLayout } from "../modal/ModalLayout";
import { GroundingRolesFields } from "../entities/GroundingRolesFields";
import { IdentifierRulesFields } from "../entities/IdentifierRulesFields";
import { chosenKinds, hasStatedRules, useKindRulesRequired } from "../entities/identifierRules";
import {
  ATTRIBUTE,
  ATTRIBUTE_CHOICE,
  cleanChoice,
  groundingKey,
  initialChoice,
  isAttribute,
  kindOf,
  listedGroundings,
  roleChoice,
  type GroundingChoice,
} from "../entities/groundingChoice";

export function TermEntityAction({ term }: { term: GlossaryTermDetail }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { capabilities } = useAuth();
  const [making, setMaking] = useState(false);

  if (term.entity) {
    const href = entityLink(capabilities, "entity", term.entity);
    if (href === undefined) return null;
    const label = t("termEntity.open", { name: term.entity });
    return (
      <Tip text={label} named>
        <ActionIcon
          variant="subtle"
          aria-label={label}
          onClick={() => navigate(href)}
          data-testid="term-open-entity"
        >
          <SquareArrowOutUpRight size={14} />
        </ActionIcon>
      </Tip>
    );
  }
  if (!term.can_make_entity) return null;
  return (
    <>
      <Tip text={t("termEntity.makeTip", { name: term.name })} named>
        <ActionIcon
          variant="subtle"
          aria-label={t("termEntity.make")}
          onClick={() => setMaking(true)}
          data-testid="term-make-entity"
        >
          <Fingerprint size={14} />
        </ActionIcon>
      </Tip>
      <ModalLayout
        opened={making}
        onClose={() => setMaking(false)}
        title={t("termEntity.makeTitle", { name: term.name })}
        size="xl"
      >
        {making && (
          <MakeEntityForm
            termId={term.id}
            what={t("termEntity.makeTitle", { name: term.name })}
            onCancel={() => setMaking(false)}
            onMade={(name) => {
              setMaking(false);
              navigate(detailHref("entities", name));
            }}
          />
        )}
      </ModalLayout>
    </>
  );
}

export function MakeEntityForm({
  termId,
  what,
  above,
  onCancel,
  onMade,
}: {
  termId: number;
  /** What is being made, for the question asked on leaving a panel with a changed form. */
  what: string;
  /** Given where the form is a detail panel's body, its Save and Cancel in the panel's head: what
   * the panel holds above it. */
  above?: ReactNode;
  onCancel: () => void;
  onMade: (name: string) => void;
}) {
  const { t } = useTranslation();
  const [listing, setListing] = useState<TermGroundings | null>(null);
  const [choices, setChoices] = useState<Record<string, GroundingChoice>>({});
  const [changed, setChanged] = useState(false);
  usePanelDirty(changed, what);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // REQ-2281: the rules picked for each identifier kind the requirement states none for.
  const [kindRules, setKindRules] = useState<Record<string, string[]>>({});
  const unstated = chosenKinds(Object.values(choices).map(roleChoice)).filter(
    (k) => !hasStatedRules(k),
  );
  const required = useKindRulesRequired(unstated, kindRules);

  useEffect(() => {
    fetchTermGroundings(termId)
      .then((read) => {
        // REQ-2281 (amended 2026-12-10, ONLY COLUMNS THAT TAKE A ROLE): only the groundings that
        // can take a role are listed; a foreign key shows on the entity's page under Referenced by.
        const l = { ...read, groundings: listedGroundings(read.groundings, read.kinds) };
        setListing(l);
        setChoices(
          Object.fromEntries(l.groundings.map((g) => [groundingKey(g), initialChoice(g, true)])),
        );
      })
      .catch((e) => setProblem(e instanceof Error ? e.message : String(e)));
  }, [termId]);

  const save = async () => {
    // Save is offered only once the groundings are read.
    if (listing === null) return;
    if (!required.validate()) return;
    setSaving(true);
    setProblem(null);
    try {
      const sources = listing.groundings.flatMap((g): GroundingDecision[] => {
        const at = { table_id: g.table_id, column_name: g.column_name };
        const held = choices[groundingKey(g)];
        // An attribute is one already unless a person decided otherwise, which this undoes.
        if (held === ATTRIBUTE) return isAttribute(g) ? [] : [{ ...at, ...ATTRIBUTE_CHOICE }];
        // Leave out and undecided confirm no role.
        const choice = roleChoice(held);
        return choice ? [{ ...at, ...cleanChoice(choice) }] : [];
      });
      // REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT): Not a source (null) is recorded as
      // withdrawn with the entity; undecided is left unrecorded.
      const notSources = listing.groundings
        .filter((g) => choices[groundingKey(g)] === null)
        .map((g) => ({ table_id: g.table_id, column_name: g.column_name }));
      // REQ-2281 (amended 2026-12-03): an authoritative key makes the entity keyed, saved with no
      // name or identifier grounding.
      const kind = kindOf(
        listing.groundings.map((g) => roleChoice(choices[groundingKey(g)] ?? null)),
      );
      const { name } = await createEntity({
        term_id: termId,
        kind,
        sources,
        ...(notSources.length > 0 ? { not_sources: notSources } : {}),
        // Every chosen kind without stated rules has its rules picked (required.validate above);
        // the stated kinds keep the requirement's.
        ...(unstated.length > 0
          ? {
              normalization: {
                identifier: Object.fromEntries(
                  unstated.map((k) => [k, kindRules[k] as EntityRule[]]),
                ),
              },
            }
          : {}),
      });
      onMade(name);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const form = (
    <FormLayout data-testid="term-entity-form">
      <FormField size="full">
        <Text fz="sm" c="dimmed">
          {t("termEntity.intro")}
        </Text>
      </FormField>
      {listing === null && problem === null && (
        <FormField size="full">
          <Text fz="sm">{t("termEntity.loading")}</Text>
        </FormField>
      )}
      {listing !== null && (
        <GroundingRolesFields
          groundings={listing.groundings}
          kinds={listing.kinds}
          choices={choices}
          onChange={(key, choice) => {
            setChanged(true);
            setChoices((all) => ({ ...all, [key]: choice }));
          }}
          testPrefix="term-entity"
        />
      )}
      {listing !== null && (
        <IdentifierRulesFields
          kinds={unstated}
          rules={kindRules}
          onChange={(kind, rules) => {
            setChanged(true);
            setKindRules((all) => ({ ...all, [kind]: rules }));
          }}
          required={required}
          testPrefix="term-entity"
        />
      )}
      {listing !== null && listing.hidden_groundings > 0 && (
        <FormField size="full">
          <Text fz="xs" c="dimmed" data-testid="term-entity-hidden">
            {t("termEntity.hidden", { count: listing.hidden_groundings })}
          </Text>
        </FormField>
      )}
      <FormFooter
        panel={above !== undefined}
        onSave={save}
        saving={saving}
        onCancel={onCancel}
        problem={problem ?? undefined}
        saveProps={{ "data-testid": "term-entity-submit", disabled: listing === null }}
      />
    </FormLayout>
  );
  if (above === undefined) return form;
  return (
    <PanelBody>
      {above}
      {form}
    </PanelBody>
  );
}
