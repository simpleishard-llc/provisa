// Copyright (c) 2026 Kenneth Stott
// Canary: 937af58d-09ba-4ca8-97f2-baf0fb7e0ced
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import React from "react";
import { useTranslation } from "react-i18next";
import { Group, Table, Text } from "@mantine/core";
import type { Relationship } from "../../types/admin";
import { kindReading, relationshipTargetLabel } from "./relationship-types";
import { TagControl } from "../TagControl";
import { ListRow } from "../list/ListTable";
import { FkBadge } from "./FkBadge";
import { GeneratedBadge } from "./GeneratedBadge";
import { PropBadge, RelShapeBadge } from "./RelShape";

interface RelationshipRowProps {
  rel: Relationship;
  /** This row's detail is the one the page's right-hand panel shows. */
  selected: boolean;
  onToggle: () => void;
  tableDomainById: Record<string, string>;
  domainsEnabled: boolean;
}

export function RelationshipRow({
  rel: r,
  selected,
  onToggle,
  tableDomainById,
  domainsEnabled,
}: RelationshipRowProps) {
  const { t } = useTranslation();

  const targetLabel = relationshipTargetLabel(r, tableDomainById, domainsEnabled);

  return (
    <React.Fragment>
      <ListRow
        onClick={onToggle}
        selected={selected}
        // REQ-2010: a demo's tour points at a relationship by its alias.
        data-tour-relationship={r.alias ?? undefined}
        role="button"
        tabIndex={0}
        aria-expanded={selected}
        aria-label={t("relationshipRow.toggleDetails")}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onToggle();
          }
        }}
      >
        {domainsEnabled && <Table.Td>{r.sourceDomainId || t("relationshipRow.none")}</Table.Td>}
        <Table.Td>
          <Group gap="0.4rem" wrap="wrap">
            {r.autoSuggested && <FkBadge />}
            {r.generated && <GeneratedBadge />}
            {/* REQ-1586 (amended 2026-11-22): only where it has properties. */}
            <PropBadge properties={r.properties} />
            <span>{`${r.sourceTableName}.${r.sourceColumn}`}</span>
            {/* REQ-2281: a generated one is stored nowhere, so there is nothing to tag. */}
            {!r.generated && <TagControl objectType="relationship" relationshipId={String(r.id)} />}
          </Group>
        </Table.Td>
        <Table.Td>{targetLabel}</Table.Td>
        <Table.Td data-testid={`relationship-rel-type-${r.id}`}>
          <RelShapeBadge shape={r.shape} table={r.viaTableName} />
        </Table.Td>
        {/* REQ-2371 (amended 2026-12-05): a kind no steward has confirmed reads as suggested, in
            the detail's words, dimmed and italic as the row's other server-suggested values. */}
        <Table.Td
          data-testid={`relationship-kind-${r.id}`}
          data-kind-confirmed={r.relationKindConfirmed ? "true" : "false"}
        >
          {r.relationKindConfirmed ? (
            kindReading(t, r)
          ) : (
            <Text span c="dimmed" fs="italic" inherit>
              {kindReading(t, r)}
            </Text>
          )}
        </Table.Td>
        <Table.Td>
          <div style={{ fontSize: "0.8rem", lineHeight: 1.4 }}>
            <div>
              <Text span c="dimmed">
                {t("relationshipRow.gqlLabel")}
              </Text>{" "}
              <code>{r.graphqlAlias ?? t("relationshipRow.none")}</code>
            </div>
            <div>
              <Text span c="dimmed">
                {t("relationshipRow.cqlLabel")}
              </Text>{" "}
              <code>
                {/* REQ-1586: a junction-backed edge is exposed under its nomination, not its
                    alias, so the row shows the type a Cypher pattern actually matches. */}
                {r.viaTableName
                  ? (r.cypherType ?? t("relationshipRow.none"))
                  : (r.alias ?? (
                      <Text span c="dimmed" fs="italic">
                        {r.computedCypherAlias ?? t("relationshipRow.none")}
                      </Text>
                    ))}
              </code>
            </div>
          </div>
        </Table.Td>
        <Table.Td>{r.cardinality}</Table.Td>
        <Table.Td>{r.materialize ? t("relationshipRow.yes") : t("relationshipRow.no")}</Table.Td>
        <Table.Td>{r.materialize ? r.refreshInterval : t("relationshipRow.none")}</Table.Td>
      </ListRow>
    </React.Fragment>
  );
}
