// Copyright (c) 2026 Kenneth Stott
// Canary: b77ac0bf-d035-44e8-b4c7-bab6145c8e69
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import { ActionIcon, Group, Stack, Text } from "@mantine/core";
import { Pencil } from "lucide-react";
import type { Metric } from "../../types/admin";
import { PanelActions } from "../../components/list/SplitPane";
import { PanelDelete } from "../../components/list/PanelDelete";
import { PanelDuplicate } from "../../components/list/PanelDuplicate";
import { Tip } from "../../components/Tip";
import { DetailFields } from "../../components/detail/DetailFields";
import { TagControl } from "../../components/TagControl";
import { EntityLink } from "../../components/EntityLink";
import { MetricQueryLinks } from "./MetricQueryLinks";
import { dimensionLabel } from "./metricQueries";

interface MetricDetailPanelProps {
  /** REQ-2259: the Context group's Metrics page -- no Edit, Duplicate or Delete, no tag edits,
   * and the name links to the metric in its editor when the viewer may open it. */
  readOnly?: boolean;
  m: Metric;
  /** REQ-1319: the role Explore runs as; the Query it line offers the surfaces it is served. */
  actingRole: string | null;
  dependentViews: string[];
  /** REQ-1319 (amended 2026-12-04): the metric's domains the user does not reach; while any is
   * named, Edit and Delete are disabled, as the server refuses them. */
  outOfReach: string[];
  onEdit: () => void;
  /** Opens the create form filled from this metric, under a new name. */
  onDuplicate: () => void;
  /** REQ-2198: resolves once the metric is deleted and the list read again (PanelDelete). */
  onDelete: () => Promise<boolean | void>;
}

// A metric's Edit, Duplicate and Delete. In the page's detail panel they sit in its pinned head
// (PanelActions); the form's Save and Cancel take their place while it is open.
function MetricActions({
  m,
  outOfReach,
  onEdit,
  onDuplicate,
  onDelete,
}: {
  m: Metric;
  outOfReach: string[];
  onEdit: () => void;
  onDuplicate: () => void;
  /** REQ-2198: resolves once the metric is deleted and the list read again (PanelDelete). */
  onDelete: () => Promise<boolean | void>;
}) {
  const { t } = useTranslation();
  // REQ-1319 (amended 2026-12-04): editing a metric needs the edit right in every one of its
  // domains; the tip says which the user lacks.
  const blocked =
    outOfReach.length > 0
      ? t("metricsPage.needsEveryDomain", { domains: outOfReach.join(", ") })
      : null;
  return (
    <PanelActions>
      <fieldset className="panel-action-set">
        <Group gap="xs">
          <Tip text={blocked ?? t("metricsPage.editMetric", { name: m.name })} named={!blocked}>
            {/* A disabled button takes no pointer: the tip is held by its wrapper. */}
            <span>
              <ActionIcon
                aria-label={t("metricsPage.editMetric", { name: m.name })}
                data-testid={`metric-detail-edit-${m.name}`}
                disabled={blocked !== null}
                onClick={(e) => {
                  e.stopPropagation();
                  onEdit();
                }}
              >
                <Pencil size={14} />
              </ActionIcon>
            </span>
          </Tip>
          <PanelDuplicate
            name={m.name}
            onDuplicate={onDuplicate}
            testId={`metric-detail-duplicate-${m.name}`}
          />
          <PanelDelete
            itemKey={m.name}
            title={t("metricsPage.deleteTitle")}
            consequence={t("metricsPage.deleteConfirm", { name: m.name })}
            ariaLabel={t("metricsPage.deleteMetric", { name: m.name })}
            testId={`metric-detail-delete-${m.name}`}
            confirmTestId="metric-delete-modal"
            onDelete={onDelete}
            disabled={blocked !== null}
            tip={blocked ?? undefined}
          />
        </Group>
      </fieldset>
    </PanelActions>
  );
}

// Row-click detail view for a metric — detail-then-edit: the read-only facts, with Edit,
// Duplicate and Delete in the panel's head.
export function MetricDetailPanel({
  readOnly = false,
  m,
  actingRole,
  dependentViews,
  outOfReach,
  onEdit,
  onDuplicate,
  onDelete,
}: MetricDetailPanelProps) {
  const { t } = useTranslation();

  return (
    <Stack gap="sm" data-testid={`metric-detail-${m.name}`}>
      {!readOnly && (
        <MetricActions
          m={m}
          outOfReach={outOfReach}
          onEdit={onEdit}
          onDuplicate={onDuplicate}
          onDelete={onDelete}
        />
      )}
      <MetricQueryLinks metric={m.name} dimensions={m.dimensions} actingRole={actingRole} />
      {/* Every value of the metric, under its form's labels. */}
      <DetailFields
        testId={`metric-read-${m.name}`}
        fields={[
          {
            label: t("metricsPage.fieldName"),
            value: readOnly ? (
              <EntityLink kind="metric" id={m.name} testId={`metric-link-${m.name}`}>
                {m.name}
              </EntityLink>
            ) : (
              m.name
            ),
          },
          {
            label: t("metricsPage.fieldExpression"),
            value: (
              <Text component="span" size="sm" ff="monospace" style={{ whiteSpace: "pre-wrap" }}>
                {m.expression}
              </Text>
            ),
          },
          { label: t("metricsPage.fieldDatatype"), value: m.datatype },
          { label: t("metricsPage.fieldDescription"), value: m.description },
          { label: t("metricsPage.fieldAiContext"), value: m.aiContext },
          // REQ-2243: the glossary term the metric names.
          { label: t("metricsPage.fieldTerm"), value: m.term },
          // REQ-2208: a metric carries tags as the model's objects do.
          {
            label: t("metricsPage.fieldTags"),
            value: <TagControl objectType="metric" metricName={m.name} readOnly={readOnly} />,
          },
          {
            label: t("metricsPage.builderFact"),
            value: m.fromFact ?? t("metricsPage.detail.handAuthored"),
          },
          // REQ-1319 (amended 2026-12-04): its domains, derived from the tables it reads.
          {
            label: t("metricsPage.fieldDomains"),
            value: (
              <Text component="span" size="sm" data-testid={`metric-domains-${m.name}`}>
                {m.domains.length ? m.domains.join(", ") : t("metricsPage.detail.noDomains")}
              </Text>
            ),
          },
          // REQ-2342: the people its Owner field names.
          {
            label: t("metricsPage.fieldOwner"),
            value: (
              <Text component="span" size="sm" data-testid={`metric-owners-${m.name}`}>
                {m.owners.length ? m.owners.join(", ") : t("metricsPage.detail.noOwners")}
              </Text>
            ),
          },
          // REQ-2319: whether it is listed in every domain.
          {
            label: t("metricsPage.fieldPublic"),
            value: (
              <Text component="span" size="sm" data-testid={`metric-public-${m.name}`}>
                {m.public ? t("detailFields.yes") : t("detailFields.no")}
              </Text>
            ),
          },
          // REQ-1319: what it can be grouped by, the server's list, before it is queried.
          {
            label: t("metricsPage.fieldDimensions"),
            value: (
              <Text
                component="span"
                size="sm"
                ff="monospace"
                data-testid={`metric-dimensions-${m.name}`}
              >
                {m.dimensions.length
                  ? m.dimensions.map(dimensionLabel).join(", ")
                  : t("metricsPage.detail.noDimensions")}
              </Text>
            ),
          },
          // REQ-1958: null is "not shown to you" (no view_governance), not "granted to everyone".
          {
            label: t("metricsPage.detail.field.visibleTo"),
            value:
              m.visibleTo === null
                ? t("tableReadView.notShown")
                : m.visibleTo.length
                  ? m.visibleTo.join(", ")
                  : "*",
          },
          {
            label: t("metricsPage.detail.field.dependentViews"),
            value: dependentViews.join(", "),
          },
        ]}
      />
    </Stack>
  );
}
