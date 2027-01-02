// Copyright (c) 2026 Kenneth Stott
// Canary: 9b282d96-e710-4507-8581-4d3854335925
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03, GOLDEN RECORDS ARE A CHOSEN MATERIALIZED VIEW): the domains that
// adopted an entity's records as golden records, and adopting them in one more. Each is a
// materialized view the adopting domain owns, and is itself the evidence of the choice: who made
// it, when, and how often it is rebuilt.

import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Group, List, NumberInput, Text, TextInput } from "@mantine/core";
import { Plus } from "lucide-react";
import {
  adoptGoldenRecords,
  fetchGoldenRecords,
  fetchGoldenTags,
  type EntityDetail,
  type GoldenRecords,
} from "../../api/entities";
import { MaterializeRequestAlert } from "../../components/requests/MaterializeRequestNotice";
import { serverMessage } from "../../i18n/serverMessage";
import { EntityLink } from "../../components/EntityLink";
import { Select } from "../../components/Select";
import { FieldGroup, FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { useRequiredFields } from "../../components/form/useRequiredFields";
import { PanelSection } from "../../components/list/PanelBody";
import { ModalLayout } from "../../components/modal/ModalLayout";
import { notifySuccess } from "../../lib/notifySuccess";
import { domainToSqlName, toSnakeCase } from "../../naming";
import type { CopiedTag, DeclinedTag } from "../../types/admin";
import { CopiedTagsField } from "../tables/CopiedTagsField";

/** A materialized view's own default, in seconds (TableInput.mv_refresh_interval). */
const REFRESH_SECONDS = 300;

function AdoptForm({
  entity,
  domains,
  requestDomains,
  onCancel,
  onAdopted,
}: {
  entity: string;
  domains: string[];
  requestDomains: string[];
  onCancel: () => void;
  onAdopted: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const [domain, setDomain] = useState<string | null>(domains.length === 1 ? domains[0] : null);
  // Named after the entity whose records it holds, until the person names it otherwise. An entity's
  // name is its term's, any words; the view's is letters, digits and underscores.
  const [name, setName] = useState(`golden_${toSnakeCase(domainToSqlName(entity))}`);
  const [interval, setInterval] = useState<number | string>(REFRESH_SECONDS);
  const [problem, setProblem] = useState<string | null>(null);
  const [tags, setTags] = useState<CopiedTag[]>([]);
  const [tagsProblem, setTagsProblem] = useState<string | null>(null);
  const [declined, setDeclined] = useState<DeclinedTag[]>([]);
  const required = useRequiredFields({ domain, name, interval });
  useEffect(() => {
    if (domain === null) return;
    let current = true;
    fetchGoldenTags(entity, domain).then(
      (answer) => {
        if (!current) return;
        setTags(answer.tags);
        setTagsProblem(null);
      },
      (e) => current && setTagsProblem(e instanceof Error ? e.message : String(e)),
    );
    return () => {
      current = false;
    };
  }, [entity, domain]);

  const save = async () => {
    if (!required.validate() || domain === null) return;
    setProblem(null);
    let made;
    try {
      made = await adoptGoldenRecords(entity, {
        domain_id: domain,
        table_name: name.trim(),
        refresh_interval: Number(interval),
        declined_tags: declined
          .filter((d) => tags.some((x) => x.column === d.column && x.tagId === d.tagId))
          .map((d) => ({ column: d.column, tag_id: d.tagId })),
      });
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
      return;
    }
    notifySuccess(
      made.request
        ? serverMessage(made.request, made.request.message)
        : t("entitiesPage.goldenAdopted"),
    );
    await onAdopted();
  };

  return (
    <FormLayout data-testid="golden-form">
      <FieldGroup>
        <FormField size="medium" hint={t("entitiesPage.goldenDomainHint")}>
          <Select
            label={t("entitiesPage.goldenDomain")}
            data={domains}
            value={domain}
            onChange={setDomain}
            searchable
            data-testid="golden-domain"
            {...required.field("domain")}
          />
        </FormField>
        <FormField size="medium" hint={t("entitiesPage.goldenNameHint")}>
          <TextInput
            label={t("entitiesPage.goldenName")}
            value={name}
            onChange={(e) => setName(e.currentTarget.value)}
            data-testid="golden-name"
            {...required.field("name")}
          />
        </FormField>
        <FormField size="short">
          <NumberInput
            label={t("entitiesPage.goldenRefresh")}
            min={1}
            allowDecimal={false}
            value={interval}
            onChange={setInterval}
            data-testid="golden-refresh"
            {...required.field("interval")}
          />
        </FormField>
      </FieldGroup>
      {domain !== null && (
        <CopiedTagsField
          tags={tags}
          problem={tagsProblem}
          declined={declined}
          onChange={setDeclined}
        />
      )}
      {domain !== null && requestDomains.includes(domain) && <MaterializeRequestAlert />}
      <FormFooter
        onSave={save}
        onCancel={onCancel}
        problem={problem ?? undefined}
        saveProps={{ "data-testid": "golden-save" }}
      />
    </FormLayout>
  );
}

/** Adopting ``entity``'s records as golden records in one of ``domains``, those the reader may adopt
 * them in: nothing where there is none. */
export function AdoptGoldenRecords({
  entity,
  domains,
  requestDomains,
  onAdopted,
}: {
  entity: string;
  domains: string[];
  /** Those of ``domains`` where adopting them becomes a request (REQ-2516). */
  requestDomains: string[];
  onAdopted: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const [adopting, setAdopting] = useState(false);
  if (domains.length === 0) return null;
  return (
    <>
      <Group>
        <Button
          variant="light"
          size="xs"
          leftSection={<Plus size={14} />}
          onClick={() => setAdopting(true)}
          data-testid="entity-golden-adopt"
        >
          {t("entitiesPage.goldenAdopt")}
        </Button>
      </Group>
      <ModalLayout
        opened={adopting}
        onClose={() => setAdopting(false)}
        title={t("entitiesPage.goldenAdoptTitle", { entity })}
        size="lg"
      >
        <AdoptForm
          entity={entity}
          domains={domains}
          requestDomains={requestDomains}
          onCancel={() => setAdopting(false)}
          onAdopted={async () => {
            setAdopting(false);
            await onAdopted();
          }}
        />
      </ModalLayout>
    </>
  );
}

export function GoldenRecordsSection({ entity }: { entity: EntityDetail }) {
  const { t } = useTranslation();
  const [golden, setGolden] = useState<GoldenRecords | null>(null);
  const [problem, setProblem] = useState("");
  const load = useCallback(
    () =>
      fetchGoldenRecords(entity.name)
        .then((g) => {
          setProblem("");
          setGolden(g);
        })
        .catch((e) => setProblem(e instanceof Error ? e.message : String(e))),
    [entity.name],
  );
  // A refresh may be the first to build the records the views read.
  const refreshed = entity.scan.built_at;
  useEffect(() => {
    void load();
  }, [load, refreshed]);
  return (
    <PanelSection
      title={t("entitiesPage.goldenTitle")}
      help={{ text: t("entitiesPage.goldenHelp"), docs: "ontology/#golden-records" }}
      data-testid="entity-golden"
    >
      {problem && (
        <Alert color="red" data-testid="entity-golden-problem">
          {problem}
        </Alert>
      )}
      {golden !== null && golden.views.length === 0 && golden.hidden_count === 0 && (
        <Text c="dimmed" fz="sm" data-testid="entity-golden-empty">
          {t(golden.built ? "entitiesPage.goldenNone" : "entitiesPage.goldenNotBuilt")}
        </Text>
      )}
      {golden !== null && golden.views.length > 0 && (
        <List size="sm">
          {golden.views.map((v) => (
            <List.Item key={v.table_id} data-testid={`entity-golden-${v.table_id}`}>
              <EntityLink kind="table" id={v.table_id}>
                {`${v.domain_id}.${v.table_name}`}
              </EntityLink>
              <Text fz="xs" c="dimmed">
                {[
                  v.made_by !== null && t("entitiesPage.goldenBy", { by: v.made_by }),
                  v.made_at !== null && new Date(v.made_at).toLocaleString(),
                  t("entitiesPage.goldenEvery", { seconds: v.refresh_interval }),
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </Text>
              {v.kept.map((k) => (
                <Text
                  key={k.column}
                  fz="xs"
                  c="orange"
                  data-testid={`entity-golden-kept-${v.table_id}-${k.column}`}
                >
                  {t("entitiesPage.goldenKept", {
                    column: k.column,
                    users: [
                      ...k.used_by,
                      ...(k.others > 0
                        ? [t("entitiesPage.goldenKeptOthers", { count: k.others })]
                        : []),
                    ].join(", "),
                  })}
                </Text>
              ))}
              {v.kept_hidden > 0 && (
                <Text fz="xs" c="dimmed" data-testid={`entity-golden-kept-hidden-${v.table_id}`}>
                  {t("entitiesPage.aliasReview.hidden", { count: v.kept_hidden })}
                </Text>
              )}
              {v.relationships.length > 0 && (
                <Text fz="xs" component="div" data-testid={`entity-golden-related-${v.table_id}`}>
                  {t("entitiesPage.goldenRelationships")}
                  <List size="xs" listStyleType="none">
                    {v.relationships.map((r) => (
                      <List.Item key={r.id}>
                        <EntityLink kind="relationship" id={r.id}>
                          {`${r.source} → ${r.name} → ${r.target}`}
                        </EntityLink>
                      </List.Item>
                    ))}
                  </List>
                </Text>
              )}
            </List.Item>
          ))}
        </List>
      )}
      {golden !== null && golden.hidden_count > 0 && (
        <Text fz="xs" c="dimmed" data-testid="entity-golden-hidden">
          {t("entitiesPage.hiddenSources", { count: golden.hidden_count })}
        </Text>
      )}
      {golden !== null && golden.built && (
        <AdoptGoldenRecords
          entity={entity.name}
          domains={golden.domains}
          requestDomains={golden.request_domains}
          onAdopted={load}
        />
      )}
    </PanelSection>
  );
}
