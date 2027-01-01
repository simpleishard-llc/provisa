// Copyright (c) 2026 Kenneth Stott
// Canary: 34a1003a-0cfc-40cf-b0c1-089cc2799b6d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import { Group, Text } from "@mantine/core";
import type { ListedTable, Relationship } from "../../types/admin";
import { domainToSqlName } from "../../naming";
import { DetailFields } from "../detail/DetailFields";
import { FkBadge } from "./FkBadge";
import { GeneratedBadge } from "./GeneratedBadge";
import { joinOf } from "./joinEnds";
import { JoinLine } from "./JoinLine";
import { kindReading } from "./relationship-types";
import type { RelationshipSection } from "./relationshipSections";
import { EntityLink } from "../EntityLink";
import { RelationshipEntityEdges } from "./RelationshipEntityEdges";

/** A heading over a group of the read view's fields, as the form heads its own. */
function ReadHeading({ children }: { children: string }) {
  return (
    <Text fw={700} c="dimmed" fz="0.75rem" tt="uppercase" mb="xs">
      {children}
    </Text>
  );
}

/** How the relationship came to be, where not by hand: the form has nothing to set it with, the
 * server derives it from the id. */
export function RelationshipBadges({ rel: r }: { rel: Relationship }) {
  return (
    <>
      {r.autoSuggested && (
        <Group gap="xs" mb="xs" data-testid="relationship-read-fk">
          <FkBadge />
        </Group>
      )}
      {r.generated && (
        <Group gap="xs" mb="xs" data-testid="relationship-read-generated">
          <GeneratedBadge />
        </Group>
      )}
    </>
  );
}

/** The type a Cypher pattern matches. A junction-backed edge is matched by its nomination, not by
 * its alias, as the list shows it; one with no alias of its own has the server's, marked derived. */
export function CypherName({
  rel: r,
}: {
  rel: Pick<Relationship, "viaTableName" | "cypherType" | "alias" | "computedCypherAlias">;
}) {
  const { t } = useTranslation();
  const none = t("relationshipRow.none");
  return (
    <code>
      {r.viaTableName
        ? (r.cypherType ?? none)
        : (r.alias ?? (
            <Text span c="dimmed" fs="italic">
              {r.computedCypherAlias ?? none}
            </Text>
          ))}
    </code>
  );
}

/**
 * One section of a relationship, read-only (REQ-2366), under the labels its edit form gives its
 * fields, with the values the server derives beside them. An empty value is shown as such; a part
 * with nothing in it (no junction) is said once, not field by field.
 */
export function RelationshipRead({
  rel: r,
  section,
  junction,
  tableDomainById,
  domainsEnabled,
}: {
  rel: Relationship;
  section: RelationshipSection;
  /** REQ-2459: the junction table the relationship is made through; undefined for one through none,
   * or through a table the reader does not have. */
  junction: ListedTable | undefined;
  tableDomainById: Record<string, string>;
  domainsEnabled: boolean;
}) {
  const { t } = useTranslation();
  const none = t("relationshipRow.none");
  const or = (v: string | number | null | undefined) =>
    v === null || v === undefined || v === "" ? none : v;
  const yesNo = (v: boolean) => (v ? t("relationshipRow.yes") : t("relationshipRow.no"));
  const isFunction = Boolean(r.targetFunctionName);
  const domain = (id: string | null | undefined) => or(id ? domainToSqlName(id) : null);
  // A table the edge names opens that table's detail (REQ-2259); one it names none of shows empty.
  const table = (id: number | null, name: string | null, testId: string) =>
    id === null || !name ? (
      none
    ) : (
      <EntityLink kind="table" id={id} testId={testId}>
        {name}
      </EntityLink>
    );
  const cypherName = {
    label: t("relationshipRow.aliasLabel"),
    value: <CypherName rel={r} />,
  };

  if (section === "overview")
    return (
      <div className="detail-groups" data-testid="relationship-read">
        <RelationshipBadges rel={r} />
        <DetailFields
          testId="relationship-read-overview"
          fields={[
            { label: t("relationshipSections.join"), value: <JoinLine join={joinOf(r)} /> },
            cypherName,
            { label: t("relationshipRow.cardinality"), value: or(r.cardinality) },
            { label: t("relationshipRow.relationKind"), value: kindReading(t, r) },
          ]}
        />
      </div>
    );

  if (section === "names") {
    const labelSource: Record<string, string> = {
      column: t("addRelationshipForm.viaLabelSourceColumn"),
      table: t("addRelationshipForm.viaLabelSourceTable"),
      fixed: t("addRelationshipForm.viaLabelSourceFixed"),
    };
    return (
      <div className="detail-groups" data-testid="relationship-read">
        <DetailFields
          testId="relationship-read-names"
          fields={[
            cypherName,
            {
              label: t("relationshipRow.graphqlAliasLabel"),
              value: <code>{or(r.graphqlAlias)}</code>,
            },
            { label: t("relationshipRow.apiName"), value: <code>{or(r.physicalName)}</code> },
            // Only a junction gives a choice of what the relationship is named from (REQ-1586).
            ...(!isFunction && r.shape !== "direct"
              ? [
                  {
                    label: t("addRelationshipForm.viaLabelSourceLabel"),
                    value: r.viaLabelSource ? labelSource[r.viaLabelSource] : none,
                  },
                ]
              : []),
            { label: t("relationshipRow.excludeFromCypher"), value: yesNo(r.disableCypher) },
          ]}
        />
      </div>
    );
  }

  if (section === "meaning")
    return (
      <div className="detail-groups" data-testid="relationship-read">
        <DetailFields
          testId="relationship-read-meaning"
          fields={[
            { label: t("relationshipRow.relationKind"), value: kindReading(t, r) },
            { label: t("relationshipRow.sameEntity"), value: yesNo(r.sameEntity) },
          ]}
        />
        {/* REQ-2281: a generated one follows from the entities; it yields no edge of its own. */}
        {!isFunction && !r.generated && (
          <>
            <ReadHeading>{t("entityGraph.relationshipEdges.title")}</ReadHeading>
            <RelationshipEntityEdges id={String(r.id)} kind={r.relationKind} />
          </>
        )}
      </div>
    );

  return (
    <div className="detail-groups" data-testid="relationship-read">
      <ReadHeading>{t("relationshipRow.source")}</ReadHeading>
      <DetailFields
        testId="relationship-read-source"
        fields={[
          ...(domainsEnabled
            ? [{ label: t("relationshipRow.domainLabel"), value: domain(r.sourceDomainId) }]
            : []),
          {
            label: t("relationshipRow.tableLabel"),
            value: table(r.sourceTableId, r.sourceTableName, "relationship-read-source-table"),
          },
          { label: t("relationshipRow.columnLabel"), value: or(r.sourceColumn) },
        ]}
      />
      <ReadHeading>{t("relationshipRow.target")}</ReadHeading>
      <DetailFields
        testId="relationship-read-target"
        fields={[
          {
            label: t("relationshipRow.targetTypeLabel"),
            value: isFunction
              ? t("relationshipRow.targetTypeFunction")
              : t("relationshipRow.targetTypeTable"),
          },
          ...(isFunction
            ? [
                { label: t("relationshipRow.functionLabel"), value: or(r.targetFunctionName) },
                { label: t("relationshipRow.functionArgLabel"), value: or(r.functionArg) },
              ]
            : [
                ...(domainsEnabled
                  ? [
                      {
                        label: t("relationshipRow.domainLabel"),
                        value: or(
                          r.targetTableId !== null ? tableDomainById[r.targetTableId] : null,
                        ),
                      },
                    ]
                  : []),
                {
                  label: t("relationshipRow.tableLabel"),
                  value: table(
                    r.targetTableId,
                    r.targetTableName,
                    "relationship-read-target-table",
                  ),
                },
                { label: t("relationshipRow.columnLabel"), value: or(r.targetColumn) },
              ]),
        ]}
      />
      {!isFunction && <ReadHeading>{t("addRelationshipForm.junctionTitle")}</ReadHeading>}
      {!isFunction && r.shape === "direct" && (
        <Text size="sm" mb="md" data-testid="relationship-read-direct">
          {t("relationshipSections.direct")}
        </Text>
      )}
      {!isFunction && r.shape !== "direct" && (
        <DetailFields
          testId="relationship-read-junction"
          fields={[
            {
              label: t("addRelationshipForm.viaTableLabel"),
              value: table(r.viaTableId, r.viaTableName, "relationship-read-junction-table"),
            },
            {
              label: t("addRelationshipForm.viaSourceColumnLabel"),
              value: or(r.viaSourceColumn),
            },
            {
              label: t("addRelationshipForm.viaTargetColumnLabel"),
              value: or(r.viaTargetColumn),
            },
            { label: t("addRelationshipForm.viaTypeColumnLabel"), value: or(r.viaTypeColumn) },
            { label: t("addRelationshipForm.viaTypeValueLabel"), value: or(r.viaTypeValue) },
          ]}
        />
      )}
      {/* REQ-2459: a line drawn in place of its junction shows the junction's columns too. */}
      {!isFunction && junction !== undefined && (
        <>
          <ReadHeading>{t("relationshipRow.junctionColumns")}</ReadHeading>
          <DetailFields
            testId="relationship-read-junction-columns"
            fields={junction.columns.map((c) => ({
              label: c.alias || c.columnName,
              value: <code>{or(c.dataType)}</code>,
            }))}
          />
        </>
      )}
      {r.parameters.length > 0 && (
        <>
          <ReadHeading>{t("relationshipRow.parametersFed")}</ReadHeading>
          <DetailFields
            testId="relationship-read-parameters"
            fields={r.parameters.map((p) => ({ label: p.parameter, value: p.sourceColumn }))}
          />
        </>
      )}
      <ReadHeading>{t("relationshipSections.refresh")}</ReadHeading>
      <DetailFields
        testId="relationship-read-refresh"
        fields={[
          { label: t("relationshipRow.materializeCheckbox"), value: yesNo(r.materialize) },
          {
            label: t("relationshipRow.refreshIntervalSeconds"),
            value: r.materialize ? or(r.refreshInterval) : none,
          },
        ]}
      />
    </div>
  );
}
