// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 6d2b8f40-3a1e-4c7b-9e25-b4f1a8c3d769
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): an entity's panel on the Entities page: its term (linked), its
// groundings and their roles, its canonical setting (an ordered list of domain.table.column
// groundings), its normalization, scan, references grouped by domain, aliases (typed entries and
// alias tables in one section, amended 2026-12-09), exclusions, and
// its edges -- a read-only list of the registered relationships that state them, each linking to
// its relationship. A steward edits the rules (EntityEditForm); nothing here declares an edge.
// Its body is in five tabs, the one shown named in the address (?section=): Records (REQ-2450,
// the first: the search for a record and the record open, ?record=), Overview, Sources
// (groundings and roles, canonical sources), Matching (normalization, aliases, thresholds,
// blocking, exclusions) and References (references and edges).

import { useEffect, useState } from "react";
import { Trans, useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Code,
  Group,
  List,
  Stack,
  Tabs,
  Text,
  TextInput,
} from "@mantine/core";
import { commaSeparated } from "../../components/entityName";
import { LoadingLine } from "../../components/LoadingLine";
import { DetailTabList } from "../../components/detail/DetailTabList";
import { Pencil, RefreshCw } from "lucide-react";
import {
  IDENTIFIER_KIND_RULES,
  NAME_RULES,
  fetchEntityReferences,
  refreshEntity,
  reverseEntityExclusion,
  type EntityDetail,
  type EntityReferenceLink,
  type EntityReferences,
  type EntityScan,
  type TermGrounding,
} from "../../api/entities";
import { fetchStatingRelationships, type StatingRelationship } from "../../api/entityGraph";
import { EntityLink } from "../../components/EntityLink";
import {
  AliasListLabel,
  AliasesTitle,
  TypedAliasLabel,
} from "../../components/entities/AliasesFields";
import { isAttribute } from "../../components/entities/groundingChoice";
import { Tip } from "../../components/Tip";
import { CollapsibleItem, Collapsibles } from "../../components/collapsible/Collapsible";
import { DetailFields } from "../../components/detail/DetailFields";
import { FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { useRequiredFields } from "../../components/form/useRequiredFields";
import { PanelBody, PanelSection } from "../../components/list/PanelBody";
import { DefinedSections } from "../../components/DefinedSections";
import { PanelActions } from "../../components/list/SplitPane";
import {
  servedColumn,
  servedColumnName,
  servedTableColumn,
  servedTableName,
  type ColumnRowNames,
  type TableRowNames,
} from "../../lib/servedNames";
import { blockingKeyLabel, identifierKinds, placeOf } from "./entityPlaces";
import { RecordsTab } from "./RecordsTab";
import { GeneratedBadge, TextHandlingLink } from "./textSource";

const SCAN_COLOR: Record<EntityScan["state"], string> = {
  never: "gray",
  running: "blue",
  built: "green",
  failed: "red",
};

/** An entity's last refresh: its state, when, and why it failed. */
export function ScanStatus({ name, scan }: { name: string; scan: EntityScan }) {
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
      {scan.state === "failed" && scan.built_at && (
        <Text fz="xs" c="dimmed" data-testid={`entity-scan-${name}-built`}>
          {t("entitiesPage.lastBuilt", { at: scan.built_at })}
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

/** The rules as a list of their names. */
const ruleNames = (t: TFunction, rules: readonly string[]) =>
  rules.map((r) => t(`entitiesPage.rule.${r}`)).join(", ");

/** The relationships whose edges start or end at entity ``name``. */
function edgesOf(name: string, stating: StatingRelationship[]): StatingRelationship[] {
  return stating.filter((d) => d.row_entity === name || d.end_entity === name);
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
          <Button
            data-changes="true"
            onClick={save}
            loading={saving}
            data-testid="entity-reverse-submit"
          >
            {t("entitiesPage.reverse")}
          </Button>
        }
      />
    </FormLayout>
  );
}

/** REQ-2281 (amended 2026-12-04): a column's links counted by the rung that resolved them (and
 * its key space), in ladder order, so an identifier match is told from a name match. */
const RUNG_ORDER: EntityReferenceLink["rung"][] = [
  "locator",
  "identifier",
  "key",
  "name",
  "probabilistic",
  "unresolved",
];

function rungCounts(links: EntityReferenceLink[]) {
  const counts = new Map<string, { link: EntityReferenceLink; count: number }>();
  for (const link of links) {
    const id = `${link.rung}|${link.rung_key_space ?? ""}`;
    const held = counts.get(id);
    counts.set(id, { link, count: (held?.count ?? 0) + 1 });
  }
  return [...counts.entries()]
    .sort(
      ([a, x], [b, y]) =>
        RUNG_ORDER.indexOf(x.link.rung) - RUNG_ORDER.indexOf(y.link.rung) || (a < b ? -1 : 1),
    )
    .map(([id, held]) => ({ id, ...held }));
}

function RungBadges({ testId, links }: { testId: string; links: EntityReferenceLink[] }) {
  const { t } = useTranslation();
  return (
    <Group gap={4} component="span" display="inline-flex" data-testid={testId}>
      {rungCounts(links).map(({ id, link, count }) => (
        <Badge key={id} variant="light" color="gray" size="sm" tt="none">
          {t("entitiesPage.rungCount", {
            rung: t(`entitiesPage.rung.${link.rung}`, { space: link.rung_key_space }),
            count,
          })}
        </Badge>
      ))}
    </Group>
  );
}

/** The link to column ``column`` of table ``table``, its words filled in by a translated sentence. */
const columnLink = (table: number, column: string) => (
  <EntityLink kind="column" id={column} table={table}>
    {null}
  </EntityLink>
);

/** A grounding that is a source: a confirmed role. */
function isSource(g: TermGrounding): boolean {
  return g.role !== null;
}

/** REQ-2281 (amended 2026-12-10): a foreign-key column, shown apart with the relationship it refers
 * to the entity through, never among the groundings: REQ-2459's second group, what only refers to
 * the entity. */
function ReferencedBySection({ referencing }: { referencing: TermGrounding[] }) {
  const { t } = useTranslation();
  return (
    <PanelSection
      title={t("graph3d.section_reference")}
      help={{
        text: t("groundingRoles.referencesHelp"),
        docs: "ontology/#identifier-kinds-and-foreign-keys",
      }}
      data-testid="entity-referenced-by"
    >
      <List size="sm">
        {referencing.map((g) =>
          g.references === null ? null : (
            <List.Item
              key={`${g.table_id}.${g.column_name}`}
              data-testid={`entity-referenced-by-${g.table_id}.${g.column_name}`}
            >
              <EntityLink kind="column" id={g.column_name} table={g.table_id}>
                {placeOf(g)}
              </EntityLink>{" "}
              <Text span fz="xs" c="dimmed">
                <Trans
                  i18nKey="entitiesPage.refersTo"
                  values={{
                    relationship: g.references.relationship,
                    table_name: servedTableName(g.references),
                    column_name: servedColumnName(g.references),
                  }}
                  components={{
                    column: columnLink(g.references.table_id, g.references.column_name),
                  }}
                />
              </Text>
            </List.Item>
          ),
        )}
      </List>
    </PanelSection>
  );
}

/** One grounding of the Sources tab: its column, then its role or why it is not a source. */
function GroundingItem({ entity, g }: { entity: EntityDetail; g: TermGrounding }) {
  const { t } = useTranslation();
  return (
    <List.Item data-testid={`entity-grounding-${g.table_id}.${g.column_name}`}>
      <EntityLink kind="column" id={g.column_name} table={g.table_id}>
        {placeOf(g)}
      </EntityLink>{" "}
      {g.role !== null ? (
        <>
          <Badge variant="light">{t(`groundingRoles.role.${g.role}`)}</Badge>
          {g.key_space && (
            <Text span fz="xs" c="dimmed">
              {" "}
              {t("entitiesPage.keySpaceOf", { keySpace: g.key_space })}
            </Text>
          )}
        </>
      ) : isAttribute(g) ? (
        <Text span fz="xs" c="dimmed">
          {t("groundingRoles.keepAttribute")}
        </Text>
      ) : g.not_a_source === "withdrawn" ? (
        <Text span fz="xs" c="dimmed">
          {t("entitiesPage.notASourceWithdrawn")}
        </Text>
      ) : (
        <Text span fz="xs" c="dimmed">
          {t("entitiesPage.notASource", {
            suggested:
              g.suggested === null
                ? t("groundingRoles.noSuggestion")
                : t(`groundingRoles.role.${g.suggested.role}`),
          })}
        </Text>
      )}
      {g.term_id !== entity.term_id && (
        <Text span fz="xs" c="dimmed">
          {" "}
          {t("entitiesPage.viaTerm", { term: g.term_name })}
        </Text>
      )}
    </List.Item>
  );
}

/** A column holding references, as its link; its name alone once its table is out of service. */
function ReferencingColumn({
  table,
  column,
  names,
}: {
  table: string;
  column: string;
  names: EntityReferences["names"][string][string][string];
}) {
  const name = (
    <Code>{servedTableColumn({ table_name: table, column_name: column, ...names })}</Code>
  );
  if (names.table_id === null) return name;
  return (
    <EntityLink kind="column" id={column} table={names.table_id}>
      {name}
    </EntityLink>
  );
}

/** The entity's references the reader may see, as counts of links per column, by domain. */
function ReferencesSection({ entity }: { entity: EntityDetail }) {
  const { t } = useTranslation();
  const [refs, setRefs] = useState<EntityReferences | null>(null);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    fetchEntityReferences(entity.name)
      .then(setRefs)
      .catch((e) => setProblem(String(e)));
  }, [entity.name, entity.scan.refreshed_at]);
  const domains =
    refs === null ? [] : Object.entries(refs.references).sort(([a], [b]) => (a < b ? -1 : 1));
  return (
    <PanelSection title={t("entitiesPage.referencesTitle")} data-testid="entity-references">
      {problem && <Alert color="red">{problem}</Alert>}
      {refs === null && !problem && <LoadingLine message={t("entitiesPage.loading")} />}
      {refs !== null && domains.length === 0 && refs.hidden_count === 0 && (
        <Text c="dimmed" fz="sm">
          {t("entitiesPage.noReferences")}
        </Text>
      )}
      {refs !== null &&
        domains.map(([domain, byTable]) => (
          <div key={domain} data-testid={`entity-references-${domain}`}>
            <Badge variant="light">
              <EntityLink kind="domain" id={domain}>
                {domain}
              </EntityLink>
            </Badge>
            <List size="sm">
              {Object.entries(byTable).flatMap(([table, byColumn]) =>
                Object.entries(byColumn).map(([column, links]) => (
                  <List.Item key={`${table}.${column}`}>
                    <ReferencingColumn
                      table={table}
                      column={column}
                      names={refs.names[domain][table][column]}
                    />{" "}
                    {t("entitiesPage.linkCount", { count: links.length })}{" "}
                    <RungBadges
                      testId={`entity-reference-rungs-${domain}.${table}.${column}`}
                      links={links}
                    />
                  </List.Item>
                )),
              )}
            </List>
          </div>
        ))}
      {refs !== null && refs.hidden_count > 0 && (
        <Text fz="sm" c="dimmed" data-testid="entity-hidden-references">
          {t("entitiesPage.hiddenReferences", { count: refs.hidden_count })}
        </Text>
      )}
    </PanelSection>
  );
}

/** The entity's edges: the registered relationships that state them, read only. */
function EdgesSection({ name }: { name: string }) {
  const { t } = useTranslation();
  const [edges, setEdges] = useState<{ rows: StatingRelationship[]; hidden: number } | null>(null);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    fetchStatingRelationships()
      .then((de) => setEdges({ rows: edgesOf(name, de.relationships), hidden: de.hidden_count }))
      .catch((e) => setProblem(String(e)));
  }, [name]);
  return (
    <PanelSection
      title={t("entitiesPage.edgesTitle")}
      help={{ text: t("entitiesPage.edgesIntro"), docs: "ontology/#relationship-kinds" }}
      data-testid="entity-edges"
    >
      {problem && <Alert color="red">{problem}</Alert>}
      {edges === null && !problem && <LoadingLine message={t("entitiesPage.loading")} />}
      {edges !== null && edges.rows.length === 0 && (
        <Text c="dimmed" fz="sm" data-testid="entity-edges-empty">
          {t("entitiesPage.noEdges")}
        </Text>
      )}
      {edges !== null && edges.rows.length > 0 && (
        <List size="sm">
          {edges.rows.map((d) => (
            <List.Item key={d.id} data-testid={`entity-edge-${d.id}`}>
              <EntityLink
                kind="relationship"
                id={d.relationship_id}
                testId={`entity-edge-relationship-${d.id}`}
              >
                {`${servedColumn({ ...d, column_name: d.source_column })} → ${servedTableColumn({
                  table_name: d.target_table_name,
                  alias: d.target_alias,
                  column_name: d.target_column,
                  column_alias: d.target_column_alias,
                })}`}
              </EntityLink>{" "}
              <Code>{d.edge_type}</Code>
            </List.Item>
          ))}
        </List>
      )}
      {edges !== null && edges.hidden > 0 && (
        <Text fz="xs" c="dimmed">
          {t("entitiesPage.hiddenEdges", { count: edges.hidden })}
        </Text>
      )}
    </PanelSection>
  );
}

export function EntityPanel({
  entity,
  tab,
  onTab,
  record,
  onRecord,
  onEdit,
  onChanged,
}: {
  entity: EntityDetail;
  /** The tab shown, as the address names it (useDetailParam): a link opens a section's tab. */
  tab: string;
  onTab: (tab: string) => void;
  /** The record open on the Records tab, by its hub key, as the address names it. */
  record: string | null;
  onRecord: (key: string | null) => void;
  onEdit: () => void;
  onChanged: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const [problem, setProblem] = useState("");
  const [reversing, setReversing] = useState<number | null>(null);
  const act = async (fn: () => Promise<unknown>) => {
    setProblem("");
    try {
      await fn();
      await onChanged();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    }
  };
  const byKey = new Map(entity.groundings.map((g) => [`${g.table_id}.${g.column_name}`, g]));
  const kinds = identifierKinds(entity.groundings);
  const declaredName = entity.normalization.name;
  const referencing = entity.groundings.filter((g) => g.references !== null);
  const notSources = entity.groundings.filter((g) => !isSource(g) && g.references === null);
  return (
    <PanelBody data-testid={`entity-detail-${entity.name}`}>
      {entity.can_edit && (
        <PanelActions>
          <fieldset className="panel-action-set">
            <Group gap="xs" wrap="nowrap">
              <Tip text={t("entitiesPage.edit")} named>
                <ActionIcon
                  aria-label={t("entitiesPage.edit")}
                  data-testid={`entity-edit-${entity.name}`}
                  onClick={onEdit}
                >
                  <Pencil size={14} />
                </ActionIcon>
              </Tip>
              <Tip text={t("entitiesPage.refresh")} named>
                <ActionIcon
                  data-changes="true"
                  aria-label={t("entitiesPage.refresh")}
                  data-testid={`entity-refresh-${entity.name}`}
                  onClick={() => void act(() => refreshEntity(entity.name))}
                >
                  <RefreshCw size={14} />
                </ActionIcon>
              </Tip>
            </Group>
          </fieldset>
        </PanelActions>
      )}
      {problem && (
        <Alert color="red" data-testid={`entity-problem-${entity.name}`}>
          {problem}
        </Alert>
      )}
      <Tabs value={tab} onChange={(next) => next !== null && onTab(next)} keepMounted={false}>
        <DetailTabList aria-label={t("entitiesPage.panelTabs")}>
          <Tabs.Tab value="records" data-testid="entity-tab-records">
            {t("entitiesPage.panelTab.records")}
          </Tabs.Tab>
          <Tabs.Tab value="overview" data-testid="entity-tab-overview">
            {t("entitiesPage.panelTab.overview")}
          </Tabs.Tab>
          <Tabs.Tab value="sources" data-testid="entity-tab-sources">
            {t("entitiesPage.panelTab.sources")}
          </Tabs.Tab>
          <Tabs.Tab value="matching" data-testid="entity-tab-matching">
            {t("entitiesPage.panelTab.matching")}
          </Tabs.Tab>
          <Tabs.Tab value="references" data-testid="entity-tab-references">
            {t("entitiesPage.panelTab.references")}
          </Tabs.Tab>
        </DetailTabList>
        <Tabs.Panel value="records" pt="sm">
          <RecordsTab
            key={`${entity.name}|${record ?? ""}|${entity.scan.built_at ?? ""}`}
            entity={entity.name}
            record={record}
            onRecord={onRecord}
          />
        </Tabs.Panel>
        <Tabs.Panel value="overview" pt="sm">
          <PanelBody>
            <DetailFields
              testId={`entity-read-${entity.name}`}
              fields={[
                {
                  label: t("entitiesPage.termLabel"),
                  value: (
                    <EntityLink
                      kind="term"
                      id={entity.term_id}
                      testId={`entity-term-${entity.name}`}
                    >
                      {entity.name}
                    </EntityLink>
                  ),
                },
                {
                  label: t("entitiesPage.definitionLabel"),
                  value: entity.definition_generated ? (
                    <>
                      {entity.definition} <GeneratedBadge testId="entity-definition-generated" />
                    </>
                  ) : (
                    (entity.definition ?? "")
                  ),
                },
                {
                  label: t("entitiesPage.disclosureLabel"),
                  value: t(`entitiesPage.disclosure.${entity.disclosure}`),
                },
                {
                  label: t("entitiesPage.survivorshipLabel"),
                  value: t(`entitiesPage.survivorship.${entity.survivorship}`),
                },
                { label: t("entitiesPage.columnOwner"), value: entity.owner ?? "" },
                {
                  label: t("entitiesPage.closedLabel"),
                  value: entity.closed ? t("entitiesPage.closedYes") : t("entitiesPage.closedNo"),
                },
              ]}
            />
            {/* REQ-2281 (amended 2026-12-16): the sections that define the entity, read from its
                term's Defined tags. */}
            <PanelSection title={t("entitiesPage.definedTitle")} data-testid="entity-defined">
              <DefinedSections
                key={entity.term_id}
                termId={entity.term_id}
                testId={`entity-defined-${entity.name}`}
              />
            </PanelSection>
            <PanelSection title={t("entitiesPage.columnScan")}>
              <ScanStatus name={`detail-${entity.name}`} scan={entity.scan} />
            </PanelSection>
          </PanelBody>
        </Tabs.Panel>
        <Tabs.Panel value="sources" pt="sm">
          <PanelBody>
            <PanelSection title={t("graph3d.section_source")} data-testid="entity-groundings">
              {entity.groundings.length === 0 &&
                entity.hidden_groundings === 0 &&
                entity.text_type === null && (
                  <Text c="dimmed" fz="sm">
                    {t("entitiesPage.noGroundings")}
                  </Text>
                )}
              {/* REQ-2281 (amended 2026-12-27, ONE KIND OF ENTITY): names found in text are a
                  source. */}
              {entity.text_type !== null && (
                <Text fz="sm" data-testid="entity-text-source">
                  {t("entitiesPage.textSourceOf", {
                    type: t(`entityTextScan.type.${entity.text_type}`),
                  })}{" "}
                  <TextHandlingLink testId="entity-text-handling" />
                </Text>
              )}
              {/* Maintainer request 2026-12-08: the sources first; every grounding that is not a source
                  (no confirmed role and no reference) behind one expander, closed until opened.
                  REQ-2281 (amended 2026-12-10): a foreign key is under Referenced by instead. */}
              <List size="sm">
                {entity.groundings.filter(isSource).map((g) => (
                  <GroundingItem key={`${g.table_id}.${g.column_name}`} entity={entity} g={g} />
                ))}
              </List>
              {notSources.length > 0 && (
                <Collapsibles id="entities.groundings">
                  <CollapsibleItem
                    value="not-a-source"
                    title={t("entitiesPage.notASourceGroup", { count: notSources.length })}
                    controlTestId="entity-not-a-source-toggle"
                    defaultOpen={false}
                    mountWhenOpen
                  >
                    <List size="sm">
                      {notSources.map((g) => (
                        <GroundingItem
                          key={`${g.table_id}.${g.column_name}`}
                          entity={entity}
                          g={g}
                        />
                      ))}
                    </List>
                  </CollapsibleItem>
                </Collapsibles>
              )}
              {entity.hidden_groundings > 0 && (
                <Text fz="xs" c="dimmed" data-testid="entity-hidden-groundings">
                  {t("entitiesPage.hiddenSources", { count: entity.hidden_groundings })}
                </Text>
              )}
            </PanelSection>
            {referencing.length > 0 && <ReferencedBySection referencing={referencing} />}
            {/* REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): derived from the term.
                Maintainer 2026-12-09: an entity with no attributes shows no Attributes section. */}
            {entity.attributes.length > 0 && (
              <PanelSection
                title={t("entitiesPage.attributesTitle")}
                help={{
                  text: t("entitiesPage.attributesIntro"),
                  docs: "ontology/#entity-settings",
                }}
                data-testid="entity-attributes"
              >
                <List size="sm">
                  {entity.attributes.map((a) => (
                    <List.Item key={a.attribute} data-testid={`entity-attribute-${a.attribute}`}>
                      <Code>{a.attribute}</Code>{" "}
                      <Badge variant="light">
                        {t(`entitiesPage.survivorship.${a.survivorship}`)}
                      </Badge>{" "}
                      <Text span fz="xs" c="dimmed">
                        {commaSeparated(
                          a.columns.map((c) => (
                            <EntityLink kind="column" id={c.column_name} table={c.table_id}>
                              {servedTableColumn(c)}
                            </EntityLink>
                          )),
                        )}
                        {a.hidden_columns > 0 &&
                          ` · ${t("entitiesPage.hiddenSources", { count: a.hidden_columns })}`}
                      </Text>
                    </List.Item>
                  ))}
                </List>
              </PanelSection>
            )}
            {/* Maintainer 2026-12-09: no canonical sources, no section; a steward adds them in the
                edit form (EntityEditForm). */}
            {entity.canonical.length > 0 && (
              <PanelSection
                title={t("entitiesPage.canonicalTitle")}
                help={{
                  text: t("entitiesPage.canonicalIntro"),
                  docs: "ontology/#closed-entities-and-canonical-sources",
                }}
                data-testid="entity-canonical"
              >
                <List type="ordered" size="sm" data-testid="entity-canonical-list">
                  {entity.canonical.map((c) => {
                    const g = byKey.get(`${c.table_id}.${c.column_name}`);
                    return (
                      <List.Item key={`${c.table_id}.${c.column_name}`}>
                        {g !== undefined ? (
                          <EntityLink kind="column" id={g.column_name} table={g.table_id}>
                            <Code>{placeOf(g)}</Code>
                          </EntityLink>
                        ) : (
                          <Text span fz="sm" c="dimmed">
                            {t("entitiesPage.canonicalHidden")}
                          </Text>
                        )}
                      </List.Item>
                    );
                  })}
                </List>
              </PanelSection>
            )}
          </PanelBody>
        </Tabs.Panel>
        <Tabs.Panel value="matching" pt="sm">
          <PanelBody>
            <PanelSection
              title={t("entitiesPage.normalizationTitle")}
              data-testid="entity-normalization"
            >
              <DetailFields
                fields={[
                  {
                    label: t("entitiesPage.nameRulesLabel"),
                    value:
                      declaredName === undefined
                        ? t("entitiesPage.rulesStated", { rules: ruleNames(t, NAME_RULES) })
                        : ruleNames(t, declaredName),
                  },
                  ...kinds.map((kind) => {
                    const declared = entity.normalization.identifier?.[kind];
                    const stated = IDENTIFIER_KIND_RULES[kind];
                    return {
                      label: t("entitiesPage.identifierRulesLabel", { kind }),
                      value:
                        declared !== undefined
                          ? ruleNames(t, declared)
                          : stated !== undefined
                            ? t("entitiesPage.rulesStated", { rules: ruleNames(t, stated) })
                            : t("entitiesPage.noRules"),
                    };
                  }),
                ]}
              />
            </PanelSection>
            {/* REQ-2281 (amended 2026-12-09, ONE ALIASES SECTION): the typed entries and the
                alias tables in one list, edited in the entity's edit form. */}
            <PanelSection title={<AliasesTitle />} data-testid="entity-aliases-section">
              {entity.aliases.length === 0 && entity.alias_lists.length === 0 ? (
                <Text c="dimmed" fz="sm">
                  {t("entitiesPage.noAliases")}
                </Text>
              ) : (
                <List size="sm" data-testid="entity-aliases">
                  {entity.aliases.map((a) => (
                    <List.Item key={`typed:${a.alias}`} data-testid={`entity-alias-${a.alias}`}>
                      <TypedAliasLabel entry={a} />
                    </List.Item>
                  ))}
                  {entity.alias_lists.map((a, i) => (
                    <List.Item key={`table:${i}`} data-testid={`entity-alias-list-${i}`}>
                      {a.hidden ? (
                        <Text span fz="sm" c="dimmed">
                          {t("entitiesPage.aliasListHidden")}
                        </Text>
                      ) : (
                        <AliasListLabel place={a.shown} cutoff={a.cutoff} list={a} />
                      )}
                    </List.Item>
                  ))}
                </List>
              )}
            </PanelSection>
            <DetailFields
              testId={`entity-matching-${entity.name}`}
              fields={[
                {
                  label: t("entitiesPage.fuzzyThresholdLabel"),
                  value:
                    entity.fuzzy_threshold === null
                      ? t("entitiesPage.fuzzyThresholdNone")
                      : String(entity.fuzzy_threshold),
                },
                {
                  label: t("entitiesPage.nameFrequencyLabel"),
                  value:
                    entity.name_frequency_threshold === null
                      ? t("entitiesPage.nameFrequencyNone")
                      : String(entity.name_frequency_threshold),
                },
                {
                  label: t("entitiesPage.blockingKeysLabel"),
                  value:
                    entity.blocking_keys === null
                      ? t("entitiesPage.blockingKeysDefault")
                      : entity.blocking_keys.map((k) => blockingKeyLabel(k, t)).join(", "),
                },
                {
                  label: t("entitiesPage.blockSizeLimitLabel"),
                  value: String(entity.block_size_limit),
                },
                {
                  label: t("entitiesPage.hubSizeLimitLabel"),
                  value: String(entity.hub_size_limit),
                },
              ]}
            />
            <PanelSection
              title={t("entitiesPage.exclusionsTitle")}
              data-testid="entity-exclusions-section"
            >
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
                                  place: servedTableColumn(
                                    // A link neither hidden nor a whole key names its place.
                                    x as TableRowNames & ColumnRowNames,
                                  ),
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
        </Tabs.Panel>
        <Tabs.Panel value="references" pt="sm">
          <PanelBody>
            {/* Read afresh for each entity and each refresh. */}
            <ReferencesSection key={`${entity.name}:${entity.scan.refreshed_at}`} entity={entity} />
            <EdgesSection key={entity.name} name={entity.name} />
          </PanelBody>
        </Tabs.Panel>
      </Tabs>
    </PanelBody>
  );
}
