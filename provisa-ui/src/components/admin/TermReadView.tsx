// Copyright (c) 2026 Kenneth Stott
// Canary: 7822d30c-3517-4263-8f1f-680c0f4b3639
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A term's panel read: the sections its Edit form has (TermEditForm.tsx), in the same order, each
// value shown and nothing changed here -- the name and definition, the domains, what follows
// from its columns and tables, the columns it names, the tables it is grounded in, its
// relationships, the library documents it cites and its experts.

import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { useEffect, useRef, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { Badge, Group, Stack, Table, Text } from "@mantine/core";
import {
  addGlossaryEdge,
  confirmGlossaryEdge,
  rejectGlossaryEdge,
  removeGlossaryEdge,
  restoreGlossaryEdge,
  retypeGlossaryEdge,
  termRole,
  type GlossaryRelType,
  type GlossaryTermDetail,
} from "../../api/glossary";
import { FormRead, ReadRow } from "../form/FormLayout";
import { CollapsibleItem, Collapsibles } from "../collapsible/Collapsible";
import { TagControl } from "../TagControl";
import { EntityLink } from "../EntityLink";
import { domainNames, entityName } from "../entityName";
import { GeneratedBadge } from "../../pages/context/textSource";
import { ListRow } from "../list/ListTable";
import { SortGroupTable } from "../list/SortGroupTable";
import { GlossaryGroundedTables } from "./GlossaryGroundedTables";
import { GlossaryRelationships } from "./GlossaryRelationships";
import { TermGroundingChip, TermRoleBadge, TermStatusBadge } from "./TermRoleBadge";
import { RetiredTermRecord } from "./RetiredTermRecord";
import { TermClassLists } from "./TermClassLists";
import { TermDocuments } from "./TermDocuments";
import { TERM_CLASS_SECTION } from "../../lib/entityHref";
import { servedColumnName, servedTableName } from "../../lib/servedNames";
import { DefinedSections } from "../DefinedSections";
import { OntologySnippet } from "../graph3d/OntologyGraph";
import { termPreset } from "../graph3d/ontologyPresets";
import { type TermOption } from "./termLabel";

type Option = { value: string; label: string };

/** One section of the term's page: the application's collapsible, its open or closed state
 * remembered per section as a product's detail cards remember theirs (DetailCard). */
/** The system tag natural_language, bare or narrowed (natural_language:<name>,...). */
const NATURAL_LANGUAGE = "natural_language";

function TermSection({
  section,
  title,
  defaultOpen,
  mountWhenOpen,
  reveal = false,
  children,
}: {
  section: string;
  title: string;
  defaultOpen?: boolean;
  /** Its content reads something when mounted: it is read only when the section is opened. */
  mountWhenOpen?: boolean;
  /** A link asks for it: it opens, however it was left. */
  reveal?: boolean;
  children: ReactNode;
}) {
  return (
    <Collapsibles id={`glossary-term.${section}`} reveal={reveal ? section : null}>
      <CollapsibleItem
        value={section}
        title={title}
        defaultOpen={defaultOpen}
        mountWhenOpen={mountWhenOpen}
        controlTestId={`glossary-term-${section}-toggle`}
      >
        {children}
      </CollapsibleItem>
    </Collapsibles>
  );
}

/** REQ-2141 (amended 2026-12-07, CLASSES AND PROPERTIES SHOWN): a Property's Classes, or a Class's
 * Properties and related Classes, whole: where a role card's +N more leads (``?section=``). */
function ClassSection({ term }: { term: GlossaryTermDetail }) {
  const { t } = useTranslation();
  const [params] = useSearchParams();
  const asked = params.get("section") === TERM_CLASS_SECTION;
  const at = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (asked) at.current?.scrollIntoView({ block: "start" });
  }, [asked, term.id]);
  const role = termRole(term);
  if (role === "concept") return null;
  return (
    <div ref={at} data-testid="glossary-term-class-section">
      <TermSection
        section={TERM_CLASS_SECTION}
        title={t(`termClasses.section_${role}`)}
        reveal={asked}
        mountWhenOpen
      >
        <TermClassLists key={term.id} termId={term.id} role={role} testId="glossary-term-classes" />
      </TermSection>
    </div>
  );
}

/** What keeps a term from reaching data, or from reaching it cleanly, beside its Grounding. */
function groundingHint(
  term: GlossaryTermDetail,
  t: TFunction,
): { hint?: string; hintTestId?: string } {
  if (term.grounding === "not_grounded" && (term.status === "draft" || term.status === "approved"))
    return { hint: t("glossaryTab.draftUngrounded"), hintTestId: "glossary-ungrounded" };
  if (term.grounding === "grounded_pending" && term.pending_on.length > 0)
    return {
      hint: t("glossaryTab.pendingOn", { terms: term.pending_on.map((p) => p.name).join(", ") }),
      hintTestId: "glossary-pending-on",
    };
  return {};
}

export function TermReadView({
  term,
  relTypeOptions,
  otherTermOptions,
  relLabel,
  navigateToTerm,
  canEdit,
  onTagsChanged,
  onEdgesChanged,
}: {
  term: GlossaryTermDetail;
  relTypeOptions: Option[];
  otherTermOptions: TermOption[];
  relLabel: (options: Option[], relType: string) => string;
  navigateToTerm: (termId: number) => void;
  /** The reader curates the glossary: the term's tags are changed here, with the chip. */
  canEdit: boolean;
  /** A tag was put on the term or taken off; the term is read again. */
  onTagsChanged: () => void;
  /** REQ-2281 rule 2: a proposed term edge was confirmed; the term is read again. */
  onEdgesChanged: () => void;
}) {
  const { t } = useTranslation();
  // REQ-2145 (amended 2026-12-21): natural_language on the term reaches its text columns only; the
  // others are listed as linked but not text.
  const flowsToText = term.tags.some(
    (tag) => tag.tag_id === NATURAL_LANGUAGE || tag.tag_id.startsWith(`${NATURAL_LANGUAGE}:`),
  );
  // REQ-2281 rule 2: a steward act on an edge's status, then the term is read again.
  const moved =
    (move: (from: number, to: number, rel: GlossaryRelType) => Promise<void>) =>
    async (from: number, to: number, rel: GlossaryRelType) => {
      await move(from, to, rel);
      onEdgesChanged();
    };
  return (
    <Stack gap="md" pb="md">
      {/* REQ-1968: the form layout's read form, the fields in the edit form's order
          (TermEditForm.tsx) and then what the term has that the form does not set. The name and
          what it means take the panel's width; the rest flow. A state's hint sits under the value
          it explains. */}
      <FormRead testId="glossary-read-fields">
        <ReadRow label={t("glossaryTab.nameLabel")} value={term.name} size="full" />
        <ReadRow
          label={t("glossaryTab.definitionLabel")}
          value={
            term.definition_generated ? (
              <>
                {term.definition} <GeneratedBadge testId="glossary-definition-generated" />
              </>
            ) : (
              term.definition || t("glossaryTab.hoverNoDefinition")
            )
          }
          size="full"
        />
        {/* REQ-2243: how the measure is computed, when the term says. */}
        {term.calculation_method && (
          <ReadRow
            label={t("glossaryTab.calculationMethodLabel")}
            value={term.calculation_method}
            size="full"
          />
        )}
        {/* REQ-2243 (amended 2026-12-19, MEASURED BY): under the method, each metric that names
            the term, linked to its panel, as the reader may read metrics. */}
        {term.measured_by.length > 0 && (
          <ReadRow
            label={t("glossaryTab.measuredByLabel")}
            size="full"
            testId="glossary-detail-measured-by"
            value={
              <Group gap="xs">
                {term.measured_by.map((m) => (
                  <EntityLink key={m.name} kind="metric" id={m.name}>
                    {m.name}
                  </EntityLink>
                ))}
              </Group>
            }
          />
        )}
        {/* REQ-1591: derived from the refs for a rooted term, declared for a concept; none means
            unscoped, which the create form names as the enterprise. */}
        <ReadRow
          label={t("glossaryTab.domainsLabel")}
          size="medium"
          value={domainNames(term.domains) ?? t("glossaryTab.enterpriseDomainLabel")}
        />
        <ReadRow
          label={t("glossaryTab.roleLabel")}
          size="short"
          value={<TermRoleBadge term={term} testId="glossary-detail-role" />}
        />
        {/* REQ-2145, REQ-2208: the term's registry tags, with the chip every taggable object has.
            Which tags a term may take, the server says. */}
        <ReadRow
          label={t("glossaryTab.tagsLabel")}
          size="medium"
          value={
            <TagControl
              objectType="term"
              termId={term.id}
              readOnly={!canEdit}
              onChanged={onTagsChanged}
            />
          }
        />
        {/* A draft's tip says which of the two admission tests it still fails. */}
        <ReadRow
          label={t("glossaryTab.statusLabel")}
          size="medium"
          value={
            <TermStatusBadge
              status={term.status}
              testId="glossary-detail-status"
              draftHelp={
                (term.definition ?? "").trim()
                  ? t("glossaryTab.draftDefined")
                  : t("glossaryTab.draftUndefined")
              }
            />
          }
        />
        {/* REQ-1387: computed, beside the status a person set and never with it; what keeps it
            from reaching data, or from reaching it cleanly. */}
        <ReadRow
          label={t("glossaryTab.groundingLabel")}
          size="medium"
          value={
            <Group gap={6} data-testid="glossary-detail-grounding">
              <TermGroundingChip
                grounding={term.grounding}
                columns={term.ref_count}
                tables={term.table_count}
              />
              <Text size="sm">{t(`glossaryTab.groundingValue_${term.grounding}`)}</Text>
              {/* REQ-1387 (amended 2026-12-19): a metric naming the term grounds it through the
                  tables it reads; the metric is named as the grounding. */}
              {term.grounding_metrics.length > 0 && (
                <Text size="sm" c="dimmed" data-testid="glossary-detail-grounding-metrics">
                  {t("glossaryTab.groundingThroughMetrics", {
                    count: term.grounding_metrics.length,
                    metrics: term.grounding_metrics.join(", "),
                  })}
                </Text>
              )}
            </Group>
          }
          {...groundingHint(term, t)}
        />
        {/* A deprecation or a retirement says why, who said so, and a deprecation when it ends. */}
        {(term.status === "deprecated" || term.status === "retired") && (
          <>
            <ReadRow
              label={t("glossaryTab.statusReasonLabel")}
              size="medium"
              value={term.status_reason ?? "—"}
            />
            <ReadRow
              label={t("glossaryTab.statusByLabel")}
              size="short"
              value={term.status_by ?? "—"}
            />
          </>
        )}
        {term.status === "deprecated" && (
          <ReadRow
            label={t("glossaryTab.retireOnLabel")}
            size="short"
            value={term.retire_on ?? "—"}
          />
        )}
        {/* REQ-2237: the IRI of the imported concept the term was aligned with as the same entity,
            or was made from. It is curator work: the term is kept when its columns leave. */}
        {term.iri && (
          <ReadRow
            label={t("ontologyImport.iriLabel")}
            size="full"
            testId="glossary-detail-iri"
            value={
              <Stack gap={2}>
                <Text size="sm" ff="monospace" style={{ wordBreak: "break-all" }}>
                  {term.iri}
                </Text>
                <Text size="xs" c="dimmed" data-testid="glossary-detail-curated-by-iri">
                  {t("ontologyImport.curatedByIri")}
                </Text>
              </Stack>
            }
          />
        )}
      </FormRead>

      {term.status === "retired" && (
        <RetiredTermRecord term={term} navigateToTerm={navigateToTerm} />
      )}

      <TermSection section="graph" title={t("glossaryTab.termGraphTitle")} defaultOpen>
        {/* REQ-2174: the ontology, focused on the term: its ancestors and descendants, and the
            columns, tables and products it reaches. */}
        <OntologySnippet
          key={term.id}
          preset={termPreset(term.id)}
          name={term.name}
          testId="glossary-term-dag"
        />
      </TermSection>

      <ClassSection term={term} />

      <TermSection section="grounded-columns" title={t("glossaryTab.refsTitle")}>
        {term.refs.length === 0 ? (
          <Text size="xs" c="dimmed">
            {t("glossaryTab.noRefs")}
          </Text>
        ) : (
          <SortGroupTable
            testPrefix="glossary-refs"
            minWidth={480}
            rows={term.refs}
            columns={[
              { key: "column", label: t("glossaryTab.colColumn"), sortValue: servedColumnName },
              {
                key: "table",
                label: t("glossaryTab.colTable"),
                sortValue: servedTableName,
              },
              {
                key: "grounding",
                label: t("glossaryTab.colGrounding"),
                sortValue: (r) => r.edge_kind,
                groupValue: (r) => t(`glossaryTab.groundingEdge_${r.edge_kind}`),
              },
              {
                key: "source",
                label: t("glossaryTab.colSource"),
                sortValue: (r) => r.source_id,
                groupValue: (r) => r.source_id,
              },
              {
                key: "domain",
                label: t("glossaryTab.colDomain"),
                sortValue: (r) => r.domain_id,
                groupValue: (r) => r.domain_id,
              },
            ]}
            headers={[
              { col: "column" },
              { col: "table" },
              { col: "grounding" },
              { col: "source", hide: 1 },
              { col: "domain" },
            ]}
            colSpan={5}
            rowKey={(ref) => `${ref.table_id}:${ref.column_name}`}
            render={(ref) => (
              <ListRow
                key={`${ref.table_id}:${ref.column_name}`}
                testId={`glossary-ref-${ref.table_id}-${ref.column_name}`}
              >
                {/* REQ-2384: each names its own page -- the column its table's Columns tab
                    marked at it -- as plain text to a viewer who cannot open that page. */}
                <Table.Td>
                  <Group gap="xs" wrap="nowrap">
                    <EntityLink kind="column" id={ref.column_name} table={ref.table_id}>
                      {servedColumnName(ref)}
                    </EntityLink>
                    {flowsToText && !ref.text && (
                      <Badge
                        size="xs"
                        variant="light"
                        color="gray"
                        data-testid={`glossary-ref-not-text-${ref.table_id}-${ref.column_name}`}
                      >
                        {t("glossaryTab.refNotText")}
                      </Badge>
                    )}
                  </Group>
                </Table.Td>
                <Table.Td>
                  <EntityLink kind="table" id={ref.table_id}>
                    {servedTableName(ref)}
                  </EntityLink>
                </Table.Td>
                <Table.Td data-testid={`glossary-grounding-${ref.table_id}-${ref.column_name}`}>
                  {t(`glossaryTab.groundingEdge_${ref.edge_kind}`)}
                </Table.Td>
                <Table.Td>{entityName("source", ref.source_id)}</Table.Td>
                <Table.Td>{entityName("domain", ref.domain_id)}</Table.Td>
              </ListRow>
            )}
          />
        )}
      </TermSection>

      <TermSection section="grounded-tables" title={t("glossaryTab.groundedTablesTitle")}>
        <GlossaryGroundedTables termId={term.id} canEdit={false} onChanged={() => undefined} />
      </TermSection>

      <TermSection section="relationships" title={t("glossaryTab.relationshipsTitle")}>
        <GlossaryRelationships
          detail={term}
          canEdit={false}
          relEditMode={false}
          relTypeOptions={relTypeOptions}
          otherTermOptions={otherTermOptions}
          edgeTermId={null}
          setEdgeTermId={() => undefined}
          edgeRelType={null}
          setEdgeRelType={() => undefined}
          edgeFlipped={false}
          setEdgeFlipped={() => undefined}
          navigateToTerm={navigateToTerm}
          act={async (fn) => fn()}
          relLabel={relLabel}
          t={t}
          retypeGlossaryEdge={retypeGlossaryEdge}
          removeGlossaryEdge={removeGlossaryEdge}
          addGlossaryEdge={addGlossaryEdge}
          // REQ-2281 rule 2: a curator confirms or rejects a proposed edge, and restores a rejected
          // one, from the read view.
          confirmGlossaryEdge={canEdit ? moved(confirmGlossaryEdge) : undefined}
          rejectGlossaryEdge={canEdit ? moved(rejectGlossaryEdge) : undefined}
          restoreGlossaryEdge={canEdit ? moved(restoreGlossaryEdge) : undefined}
        />
      </TermSection>

      {/* REQ-2179, REQ-2208 (amended 2026-12-16): the sections that define the term, its Defined
          tag's citations. */}
      <TermSection section="defined" title={t("glossaryTab.definedTitle")} mountWhenOpen>
        <DefinedSections key={term.id} termId={term.id} testId="glossary-term-defined" />
      </TermSection>

      {/* REQ-2208, REQ-2179: the library documents the term cites, and what review proposes. */}
      <TermSection section="documents" title={t("glossaryTab.documentsTitle")} mountWhenOpen>
        <TermDocuments key={term.id} termId={term.id} canEdit={canEdit} />
      </TermSection>

      <TermSection section="experts" title={t("glossaryTab.expertsTitle")}>
        <Stack gap={4}>
          {term.experts.map((expert) => (
            <Group key={expert.user_id} gap="xs" data-testid={`glossary-expert-${expert.user_id}`}>
              <Text size="sm">{expert.user_id}</Text>
              <Badge size="sm" variant="light">
                {t(`glossaryTab.kind_${expert.kind}`)}
              </Badge>
            </Group>
          ))}
          {term.experts.length === 0 && (
            <Text size="xs" c="dimmed">
              {t("glossaryTab.noExperts")}
            </Text>
          )}
        </Stack>
      </TermSection>
    </Stack>
  );
}
