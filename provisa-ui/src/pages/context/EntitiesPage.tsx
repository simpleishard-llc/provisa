// Copyright (c) 2026 Kenneth Stott
// Canary: 65bcfd42-4b17-426d-ba45-2c9f98473cb5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import {
  Alert,
  Badge,
  Button,
  Code,
  Group,
  List,
  NumberInput,
  Stack,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import { Fingerprint, X } from "lucide-react";
import {
  ENTITY_DISCLOSURES,
  ENTITY_RULES,
  ENTITY_SURVIVORSHIP,
  addEntityAlias,
  createEntity,
  fetchEntities,
  fetchEntity,
  refreshEntity,
  removeEntityAlias,
  reverseEntityExclusion,
  updateEntity,
  type EntityDetail,
  type EntityDisclosure,
  type EntityRule,
  type EntityScan,
  type EntitySource,
  type EntitySummary,
  type EntitySurvivorship,
} from "../../api/entities";
import { listGlossaryTerms, type GlossaryTermSummary } from "../../api/glossary";
import { TextScanLine, TextScanSettingsForm } from "./EntityTextScan";
import { MultiSelect } from "../../components/MultiSelect";
import { EntityLink } from "../../components/EntityLink";
import { Select } from "../../components/Select";
import { PageTitle } from "../../components/PageTitle";
import { PageActions } from "../../components/PageActions";
import { PageCommand } from "../../components/PageCommand";
import { FilterInput } from "../../components/admin/FilterInput";
import { DetailFields } from "../../components/detail/DetailFields";
import {
  FormField,
  FormFooter,
  FormIdentifiers,
  FormLayout,
} from "../../components/form/FormLayout";
import { useRequiredFields } from "../../components/form/useRequiredFields";
import { ListRow } from "../../components/list/ListTable";
import { PanelBody, PanelSection } from "../../components/list/PanelBody";
import { SortGroupTable } from "../../components/list/SortGroupTable";
import { PanelActions, SplitPane } from "../../components/list/SplitPane";
import { useRememberedDetail } from "../../components/list/useDetailParam";
import { detailListOf, searchNarrowing, shownBy } from "../../components/list/leftOut";
import { useUrlFilter } from "../../components/list/useUrlFilter";
import { EntityGraphSection } from "./EntityGraphSection";

/** The domains feeding an entity, each once, in name order. */
function feedingDomains(sources: EntitySource[]): string[] {
  return [...new Set(sources.map((s) => s.domain_id))].sort();
}

/** What an entity's feeding cell says of its tables: how many it reads, where it reads any. */
function tableCountText(t: TFunction, e: EntitySummary): string {
  if (e.sources.length === 0) return "";
  return ` (${t("entitiesPage.tableCount", { count: new Set(e.sources.map((s) => s.table_id)).size })})`;
}

/** Every text an entity's row shows: what the page's filter finds the row by. */
function rowTexts(t: TFunction, e: EntitySummary): (string | null)[] {
  return [
    e.name,
    e.definition,
    e.owner,
    feedingDomains(e.sources).join(", "),
    ...e.sources.map((s) => s.table_name),
    tableCountText(t, e),
    e.hidden_sources > 0 ? t("entitiesPage.hiddenSources", { count: e.hidden_sources }) : null,
    t(`entitiesPage.scan.${e.scan.state}`),
    e.scan.refreshed_at,
    e.scan.error,
  ];
}

/**
 * REQ-2281: Context > Entities, a standard object management page. One line per entity (name,
 * description, owner, feeding domains and tables); + Entity for people with rights in the Entities
 * domain; a deep-linked detail panel (?entity=<name>) with the definition, rules, aliases,
 * references grouped by domain and exclusions. A feeding table in a domain the reader cannot reach
 * is counted, never named.
 */
export function EntitiesPage() {
  const { t } = useTranslation();
  const [state, setState] = useState<{ can_create: boolean; entities: EntitySummary[] } | null>(
    null,
  );
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [search, setSearch] = useUrlFilter();
  const [form, setForm] = useState<"create" | "edit" | "text" | null>(null);
  const narrowings = [
    searchNarrowing<EntitySummary>(
      t,
      search,
      () => setSearch(""),
      (e) => rowTexts(t, e),
    ),
  ];
  const detail = useRememberedDetail(
    "entities",
    detailListOf(
      t,
      state === null ? null : state.entities,
      (e) => e.name,
      (e) => e.name,
      narrowings,
    ),
  );
  // The detail last read; shown only while it is the entity the URL names.
  const [fetched, setFetched] = useState<EntityDetail | null>(null);
  const open = fetched !== null && fetched.name === detail.id ? fetched : null;

  const load = () =>
    fetchEntities()
      .then(setState)
      .catch((e) => setError(String(e)));
  const loadDetail = (name: string) =>
    fetchEntity(name)
      .then(setFetched)
      .catch((e) => setError(String(e)));

  useEffect(() => {
    void load();
  }, []);
  useEffect(() => {
    if (detail.id !== null) void loadDetail(detail.id);
  }, [detail.id]);

  const header = (
    <div className="page-header">
      <PageTitle icon={Fingerprint}>{t("entitiesPage.title")}</PageTitle>
      <FilterInput
        value={search}
        onChange={setSearch}
        placeholder={t("entitiesPage.filterPlaceholder")}
        testId="entities-filter"
      />
      <PageActions>
        <PageCommand description={t("entityTextScan.command")} docs="ontology/">
          <Button
            variant={form === "text" ? "outline" : "default"}
            data-testid="entities-text-scan"
            onClick={() => setForm(form === "text" ? null : "text")}
          >
            {t("entityTextScan.open")}
          </Button>
        </PageCommand>
        {state?.can_create && (
          <PageCommand description={t("entitiesPage.addCommand")} docs="ontology/">
            <Button
              variant={form === "create" ? "outline" : "filled"}
              data-testid="entities-add"
              aria-label={form === "create" ? t("entitiesPage.closeForm") : undefined}
              onClick={() => setForm(form === "create" ? null : "create")}
            >
              {form === "create" ? <X size={14} /> : t("entitiesPage.add")}
            </Button>
          </PageCommand>
        )}
      </PageActions>
    </div>
  );
  if (error && !state)
    return (
      <div className="page page-sticky-head" data-testid="entities-page">
        {header}
        <Alert color="red">{error}</Alert>
      </div>
    );
  if (!state)
    return (
      <div className="page page-sticky-head" data-testid="entities-page">
        {header}
        <Text>{t("entitiesPage.loading")}</Text>
      </div>
    );

  const shown = shownBy(state.entities, narrowings);
  const panelBody =
    form === "text" ? (
      <TextScanSettingsForm onClose={() => setForm(null)} />
    ) : form === "create" ? (
      <CreateEntityForm
        onCancel={() => setForm(null)}
        onCreated={async (name) => {
          setForm(null);
          setMessage(t("entitiesPage.created", { name }));
          await load();
          detail.open(name);
        }}
      />
    ) : open !== null && form === "edit" ? (
      <EditEntityForm
        entity={open}
        onCancel={() => setForm(null)}
        onSaved={async () => {
          setForm(null);
          await loadDetail(open.name);
          await load();
        }}
      />
    ) : open !== null ? (
      <EntityPanel
        entity={open}
        onEdit={() => setForm("edit")}
        onChanged={() => loadDetail(open.name)}
      />
    ) : null;
  const panelTitle =
    form === "text"
      ? t("entityTextScan.title")
      : form === "create"
        ? t("entitiesPage.addTitle")
        : open !== null
          ? open.name
          : "";

  return (
    <div className="page page-sticky-head" data-testid="entities-page">
      {header}
      <Text size="sm" c="dimmed" mb="sm">
        {t("entitiesPage.intro")}
      </Text>
      <TextScanLine />
      {error && <Alert color="red">{error}</Alert>}
      {message && <Alert color="green">{message}</Alert>}
      <SplitPane
        outOfList={detail.outOfList}
        testId="entities-split"
        storageKey="provisa.entities.detailWidth"
        title={panelTitle}
        onClose={() => {
          setForm(null);
          detail.close();
        }}
        closeOnEscape={form === null}
        labels={{
          panel: t("entitiesPage.panelLabel"),
          resize: t("tablesPage.resizeDetail"),
          expand: t("tablesPage.expandDetail"),
          restore: t("tablesPage.restoreDetail"),
          close: t("tablesPage.closeDetail"),
          backToList: t("tablesPage.backToList"),
        }}
        list={
          <SortGroupTable
            testPrefix="entities"
            testId="entities-table"
            rows={shown}
            columns={[
              { key: "name", label: t("entitiesPage.columnName"), sortValue: (e) => e.name },
              {
                key: "description",
                label: t("entitiesPage.columnDescription"),
                sortValue: (e) => e.definition ?? "",
              },
              {
                key: "owner",
                label: t("entitiesPage.columnOwner"),
                sortValue: (e) => e.owner ?? "",
              },
              {
                key: "feeding",
                label: t("entitiesPage.columnFeeding"),
                sortValue: (e) => e.sources.length + e.hidden_sources,
              },
              {
                key: "scan",
                label: t("entitiesPage.columnScan"),
                sortValue: (e) => e.scan.refreshed_at ?? "",
              },
            ]}
            headers={[
              { col: "name" },
              { col: "description" },
              { col: "owner" },
              { col: "feeding" },
              { col: "scan" },
            ]}
            colSpan={5}
            rowKey={(e) => e.name}
            empty={
              state.entities.length === 0 ? t("entitiesPage.empty") : t("entitiesPage.noMatch")
            }
            emptyTestId="entities-empty"
            render={(e) => (
              <ListRow
                key={e.name}
                testId={`entity-row-${e.name}`}
                selected={form !== "create" && form !== "text" && e.name === detail.id}
                onClick={() => {
                  setForm(null);
                  if (detail.id === e.name) detail.close();
                  else detail.open(e.name);
                }}
              >
                <Table.Td>
                  <Code>{e.name}</Code>
                </Table.Td>
                <Table.Td>{e.definition ?? ""}</Table.Td>
                <Table.Td>{e.owner ?? ""}</Table.Td>
                <Table.Td>
                  <Text fz="sm">
                    {feedingDomains(e.sources).join(", ")}
                    {tableCountText(t, e)}
                  </Text>
                  {e.hidden_sources > 0 && (
                    <Text fz="xs" c="dimmed">
                      {t("entitiesPage.hiddenSources", { count: e.hidden_sources })}
                    </Text>
                  )}
                </Table.Td>
                <Table.Td>
                  <ScanStatus name={e.name} scan={e.scan} />
                </Table.Td>
              </ListRow>
            )}
          />
        }
      >
        {panelBody}
      </SplitPane>
      <EntityGraphSection />
    </div>
  );
}

const SCAN_COLOR: Record<EntityScan["state"], string> = {
  never: "gray",
  running: "blue",
  built: "green",
  failed: "red",
};

/** An entity's last refresh: its state, when, and why it failed. */
function ScanStatus({ name, scan }: { name: string; scan: EntityScan }) {
  const { t } = useTranslation();
  return (
    <Stack gap={2} data-testid={`entity-scan-${name}`}>
      <Badge variant="light" color={SCAN_COLOR[scan.state]}>
        {t(`entitiesPage.scan.${scan.state}`)}
      </Badge>
      {scan.refreshed_at && (
        <Text fz="xs" c="dimmed">
          {scan.refreshed_at}
        </Text>
      )}
      {scan.error && (
        <Text fz="xs" c="red">
          {scan.error}
        </Text>
      )}
    </Stack>
  );
}

function ruleOptions(t: (k: string) => string) {
  return ENTITY_RULES.map((r) => ({ id: r, label: t(`entitiesPage.rule.${r}`) }));
}

function CreateEntityForm({
  onCancel,
  onCreated,
}: {
  onCancel: () => void;
  onCreated: (name: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [terms, setTerms] = useState<GlossaryTermSummary[]>([]);
  const [termId, setTermId] = useState<string | null>(null);
  const [rules, setRules] = useState<string[]>([]);
  const [disclosure, setDisclosure] = useState<EntityDisclosure>("count");
  const [survivorship, setSurvivorship] = useState<EntitySurvivorship>("preferred_source");
  // The field as typed ("0." while typing); a number is the threshold, anything else none.
  const [fuzzyThreshold, setFuzzyThreshold] = useState<number | string>("");
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const required = useRequiredFields({ term: termId ?? "" });

  useEffect(() => {
    listGlossaryTerms("", false)
      .then(setTerms)
      .catch((e) => setProblem(String(e)));
  }, []);

  const save = async () => {
    if (!required.validate() || termId === null) return;
    setSaving(true);
    setProblem(null);
    try {
      const { name } = await createEntity({
        term_id: Number(termId),
        rules: rules as EntityRule[],
        disclosure,
        survivorship,
        fuzzy_threshold: thresholdOf(fuzzyThreshold),
      });
      await onCreated(name);
    } catch (e) {
      setProblem(String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <FormLayout data-testid="entity-form">
      <FormIdentifiers>
        <FormField hint={t("entitiesPage.termHelp")} size="long">
          <Select
            label={t("entitiesPage.termLabel")}
            searchable
            data={terms.map((term) => ({ value: String(term.id), label: term.name }))}
            value={termId}
            onChange={setTermId}
            data-testid="entity-term"
            {...required.field("term")}
          />
        </FormField>
      </FormIdentifiers>
      <EntitySettingsFields
        rules={rules}
        setRules={setRules}
        disclosure={disclosure}
        setDisclosure={setDisclosure}
        survivorship={survivorship}
        setSurvivorship={setSurvivorship}
        fuzzyThreshold={fuzzyThreshold}
        setFuzzyThreshold={setFuzzyThreshold}
      />
      <FormFooter
        panel
        onSave={save}
        saving={saving}
        onCancel={onCancel}
        problem={problem ?? undefined}
        saveProps={{ "data-testid": "entity-submit" }}
      />
    </FormLayout>
  );
}

/** REQ-2281: the threshold a fuzzy-threshold field holds; a blank field is no fuzzy matching. */
function thresholdOf(value: number | string): number | null {
  return typeof value === "number" ? value : null;
}

function EntitySettingsFields(props: {
  rules: string[];
  setRules: (v: string[]) => void;
  disclosure: EntityDisclosure;
  setDisclosure: (v: EntityDisclosure) => void;
  survivorship: EntitySurvivorship;
  setSurvivorship: (v: EntitySurvivorship) => void;
  fuzzyThreshold: number | string;
  setFuzzyThreshold: (v: number | string) => void;
}) {
  const { t } = useTranslation();
  return (
    <>
      <FormField hint={t("entitiesPage.rulesHelp")} size="long">
        <MultiSelect
          label={t("entitiesPage.rulesLabel")}
          ariaLabel={t("entitiesPage.rulesLabel")}
          options={ruleOptions(t)}
          value={props.rules}
          onChange={props.setRules}
        />
      </FormField>
      <FormField hint={t("entitiesPage.disclosureHelp")} size="medium">
        <Select
          label={t("entitiesPage.disclosureLabel")}
          data={ENTITY_DISCLOSURES.map((d) => ({
            value: d,
            label: t(`entitiesPage.disclosure.${d}`),
          }))}
          value={props.disclosure}
          allowDeselect={false}
          onChange={(v) => v !== null && props.setDisclosure(v as EntityDisclosure)}
          data-testid="entity-disclosure"
        />
      </FormField>
      <FormField hint={t("entitiesPage.survivorshipHelp")} size="medium">
        <Select
          label={t("entitiesPage.survivorshipLabel")}
          data={ENTITY_SURVIVORSHIP.map((s) => ({
            value: s,
            label: t(`entitiesPage.survivorship.${s}`),
          }))}
          value={props.survivorship}
          allowDeselect={false}
          onChange={(v) => v !== null && props.setSurvivorship(v as EntitySurvivorship)}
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
          value={props.fuzzyThreshold}
          onChange={props.setFuzzyThreshold}
          data-testid="entity-fuzzy-threshold"
        />
      </FormField>
    </>
  );
}

function EditEntityForm({
  entity,
  onCancel,
  onSaved,
}: {
  entity: EntityDetail;
  onCancel: () => void;
  onSaved: () => Promise<void>;
}) {
  const [rules, setRules] = useState<string[]>(entity.rules);
  const [disclosure, setDisclosure] = useState<EntityDisclosure>(entity.disclosure);
  const [survivorship, setSurvivorship] = useState<EntitySurvivorship>(entity.survivorship);
  const [fuzzyThreshold, setFuzzyThreshold] = useState<number | string>(
    entity.fuzzy_threshold ?? "",
  );
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const save = async () => {
    setSaving(true);
    setProblem(null);
    try {
      await updateEntity(entity.name, {
        rules: rules as EntityRule[],
        disclosure,
        survivorship,
        fuzzy_threshold: thresholdOf(fuzzyThreshold),
      });
      await onSaved();
    } catch (e) {
      setProblem(String(e));
    } finally {
      setSaving(false);
    }
  };
  return (
    <FormLayout data-testid="entity-edit-form">
      <EntitySettingsFields
        rules={rules}
        setRules={setRules}
        disclosure={disclosure}
        setDisclosure={setDisclosure}
        survivorship={survivorship}
        setSurvivorship={setSurvivorship}
        fuzzyThreshold={fuzzyThreshold}
        setFuzzyThreshold={setFuzzyThreshold}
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
  );
}

function AliasForm({ entity, onAdded }: { entity: string; onAdded: () => Promise<void> }) {
  const { t } = useTranslation();
  const [alias, setAlias] = useState("");
  const [canonical, setCanonical] = useState("");
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const required = useRequiredFields({ alias, canonical });
  const save = async () => {
    if (!required.validate()) return;
    setSaving(true);
    setProblem(null);
    try {
      await addEntityAlias(entity, { alias, canonical });
      setAlias("");
      setCanonical("");
      await onAdded();
    } catch (e) {
      setProblem(String(e));
    } finally {
      setSaving(false);
    }
  };
  return (
    <FormLayout data-testid="entity-alias-form">
      <FormField size="medium">
        <TextInput
          label={t("entitiesPage.aliasLabel")}
          value={alias}
          onChange={(e) => setAlias(e.currentTarget.value)}
          {...required.field("alias")}
        />
      </FormField>
      <FormField hint={t("entitiesPage.canonicalHelp")} size="medium">
        <TextInput
          label={t("entitiesPage.canonicalLabel")}
          value={canonical}
          onChange={(e) => setCanonical(e.currentTarget.value)}
          {...required.field("canonical")}
        />
      </FormField>
      <FormFooter
        onSave={save}
        saving={saving}
        problem={problem ?? undefined}
        saveProps={{ "data-testid": "entity-alias-submit" }}
      />
    </FormLayout>
  );
}

function ReverseForm({
  onCancel,
  onReverse,
}: {
  onCancel: () => void;
  onReverse: (reason: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const required = useRequiredFields({ reason });
  const save = async () => {
    if (!required.validate()) return;
    setSaving(true);
    try {
      await onReverse(reason);
    } finally {
      setSaving(false);
    }
  };
  return (
    <FormLayout data-testid="entity-reverse-form">
      <FormField size="long">
        <TextInput
          label={t("entitiesPage.reverseReasonLabel")}
          value={reason}
          onChange={(e) => setReason(e.currentTarget.value)}
          {...required.field("reason")}
        />
      </FormField>
      <FormFooter
        onCancel={onCancel}
        saving={saving}
        action={
          <Button onClick={save} loading={saving} data-testid="entity-reverse-submit">
            {t("entitiesPage.reverse")}
          </Button>
        }
      />
    </FormLayout>
  );
}

function EntityPanel({
  entity,
  onEdit,
  onChanged,
}: {
  entity: EntityDetail;
  onEdit: () => void;
  onChanged: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const [problem, setProblem] = useState("");
  const [reversing, setReversing] = useState<number | null>(null);
  const byDomain = new Map<string, EntitySource[]>();
  for (const s of entity.sources)
    byDomain.set(s.domain_id, [...(byDomain.get(s.domain_id) ?? []), s]);
  const act = async (fn: () => Promise<unknown>) => {
    setProblem("");
    try {
      await fn();
      await onChanged();
    } catch (e) {
      setProblem(String(e));
    }
  };
  return (
    <PanelBody data-testid={`entity-detail-${entity.name}`}>
      {entity.can_edit && (
        <PanelActions>
          <fieldset className="panel-action-set">
            <Group gap="xs">
              <Button data-testid={`entity-edit-${entity.name}`} onClick={onEdit}>
                {t("entitiesPage.edit")}
              </Button>
              <Button
                data-testid={`entity-refresh-${entity.name}`}
                onClick={() => void act(() => refreshEntity(entity.name))}
              >
                {t("entitiesPage.refresh")}
              </Button>
            </Group>
          </fieldset>
        </PanelActions>
      )}
      {problem && <Alert color="red">{problem}</Alert>}
      <DetailFields
        testId={`entity-read-${entity.name}`}
        fields={[
          { label: t("entitiesPage.definitionLabel"), value: entity.definition ?? "" },
          {
            label: t("entitiesPage.rulesLabel"),
            value: entity.rules.map((r) => t(`entitiesPage.rule.${r}`)).join(", "),
          },
          {
            label: t("entitiesPage.disclosureLabel"),
            value: t(`entitiesPage.disclosure.${entity.disclosure}`),
          },
          {
            label: t("entitiesPage.survivorshipLabel"),
            value: t(`entitiesPage.survivorship.${entity.survivorship}`),
          },
          {
            label: t("entitiesPage.fuzzyThresholdLabel"),
            value:
              entity.fuzzy_threshold === null
                ? t("entitiesPage.fuzzyThresholdNone")
                : String(entity.fuzzy_threshold),
          },
          { label: t("entitiesPage.columnOwner"), value: entity.owner ?? "" },
        ]}
      />
      <PanelSection title={t("entitiesPage.columnScan")}>
        <ScanStatus name={`detail-${entity.name}`} scan={entity.scan} />
      </PanelSection>
      <PanelSection title={t("entitiesPage.referencesTitle")}>
        {byDomain.size === 0 && entity.hidden_sources === 0 && (
          <Text c="dimmed" fz="sm">
            {t("entitiesPage.noReferences")}
          </Text>
        )}
        {[...byDomain.entries()].map(([domain, sources]) => (
          <div key={domain} data-testid={`entity-references-${domain}`}>
            <Badge variant="light">
              <EntityLink kind="domain" id={domain}>
                {domain}
              </EntityLink>
            </Badge>
            <List size="sm">
              {sources.map((s) => (
                <List.Item key={`${s.table_id}.${s.column_name}`}>
                  <Code>{`${s.table_name}.${s.column_name}`}</Code>
                </List.Item>
              ))}
            </List>
          </div>
        ))}
        {entity.hidden_sources > 0 && (
          <Text fz="sm" c="dimmed" data-testid="entity-hidden-references">
            {t("entitiesPage.hiddenSources", { count: entity.hidden_sources })}
          </Text>
        )}
      </PanelSection>
      <PanelSection title={t("entitiesPage.aliasesTitle")}>
        {entity.aliases.length === 0 ? (
          <Text c="dimmed" fz="sm">
            {t("entitiesPage.noAliases")}
          </Text>
        ) : (
          <List size="sm" data-testid="entity-aliases">
            {entity.aliases.map((a) => (
              <List.Item key={a.alias}>
                <Group gap="xs">
                  <Code>{a.alias}</Code>
                  <Text fz="sm">
                    {a.negative
                      ? t("entitiesPage.negativeAlias", { reason: a.reason ?? "" })
                      : t("entitiesPage.aliasOf", { canonical: a.canonical ?? "" })}
                  </Text>
                  {entity.can_edit && (
                    <Button
                      variant="subtle"
                      size="compact-xs"
                      aria-label={t("entitiesPage.removeAlias", { alias: a.alias })}
                      onClick={() => act(() => removeEntityAlias(entity.name, a.alias))}
                    >
                      <X size={12} />
                    </Button>
                  )}
                </Group>
              </List.Item>
            ))}
          </List>
        )}
        {entity.can_edit && <AliasForm entity={entity.name} onAdded={onChanged} />}
      </PanelSection>
      <PanelSection title={t("entitiesPage.exclusionsTitle")}>
        {entity.exclusions.length === 0 ? (
          <Text c="dimmed" fz="sm">
            {t("entitiesPage.noExclusions")}
          </Text>
        ) : (
          <List size="sm" data-testid="entity-exclusions">
            {entity.exclusions.map((x) => (
              <List.Item key={x.id}>
                <Group gap="xs">
                  <Text fz="sm">
                    {x.hidden
                      ? t("entitiesPage.exclusionHidden")
                      : x.domain_id === null
                        ? t("entitiesPage.exclusionWhole", { key: x.hub_key })
                        : t("entitiesPage.exclusionLink", {
                            place: `${x.table_name ?? ""}.${x.column_name ?? ""}`,
                            value: x.raw_value ?? "",
                          })}
                  </Text>
                  <Text fz="xs" c="dimmed">
                    {x.reason}
                  </Text>
                  {x.reversed ? (
                    <Badge color="gray" variant="light">
                      {t("entitiesPage.reversed")}
                    </Badge>
                  ) : (
                    entity.can_edit && (
                      <Button
                        variant="subtle"
                        size="compact-xs"
                        data-testid={`entity-reverse-${x.id}`}
                        onClick={() => setReversing(reversing === x.id ? null : x.id)}
                      >
                        {t("entitiesPage.reverse")}
                      </Button>
                    )
                  )}
                </Group>
                {reversing === x.id && (
                  <ReverseForm
                    onCancel={() => setReversing(null)}
                    onReverse={(reason) =>
                      act(async () => {
                        await reverseEntityExclusion(x.id, reason);
                        setReversing(null);
                      })
                    }
                  />
                )}
              </List.Item>
            ))}
          </List>
        )}
      </PanelSection>
    </PanelBody>
  );
}
