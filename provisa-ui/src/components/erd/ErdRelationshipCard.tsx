// Copyright (c) 2026 Kenneth Stott
// Canary: 0b7d4c52-6e1f-4a98-8d37-c25f9e60a1b4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2187: what the ERD says of a relationship whose line is hovered. Every value is the server's,
// as the page loaded it; one the relationship has none of is left out.

import { useTranslation } from "react-i18next";
import type { ListedTable, Relationship } from "../../types/admin";
import { keyColumns, kindReading } from "../relationships/relationship-types";
import { relationshipEnds } from "./erd-relationship-ends";
import "./erdRelationshipCard.css";

/** The server's cardinalities (core/models.py Cardinality), in words. */
const CARDINALITY_WORDS: Record<string, string> = {
  "many-to-one": "relationshipRow.cardinalityManyToOne",
  "one-to-many": "relationshipRow.cardinalityOneToMany",
  "one-to-one": "relationshipRow.cardinalityOneToOne",
};

/** One end of the join, each key column as `table.column` by the names SQL serves them by; null
 * when SQL serves no such table or column. */
function sqlEnd(tables: ListedTable[], tableId: number | null, stored: string | null) {
  const table = tables.find((tb) => tb.id === tableId);
  if (!table?.sqlName || !stored) return null;
  const names = keyColumns(stored).map(
    (key) => table.columns.find((c) => c.columnName === key)?.computedSqlAlias,
  );
  return names.every(Boolean) ? names.map((name) => `${table.sqlName}.${name}`).join(", ") : null;
}

/** As the line and the Relationships page name it: a junction's by the type it is served as. */
const nameOf = (r: Relationship) =>
  r.viaTableName ? r.cypherType : r.alias || r.computedCypherAlias;

/** REQ-2459: the card of a line drawing several relationships of one name: what each joins. */
export function ErdLineCard({ relationships }: { relationships: Relationship[] }) {
  const { t } = useTranslation();
  const name = nameOf(relationships[0]);
  return (
    <div data-testid="erd-line-card">
      {name && <b>{name}</b>}
      <div>{t("erdModal.lineChoice", { count: relationships.length })}</div>
      {relationships.map((r) => (
        <div key={r.id}>
          <code dir="ltr">{relationshipEnds(r)}</code>
        </div>
      ))}
    </div>
  );
}

export function ErdRelationshipCard({
  relationship: r,
  tables,
}: {
  relationship: Relationship;
  tables: ListedTable[];
}) {
  const { t } = useTranslation();
  const source = sqlEnd(tables, r.sourceTableId, r.sourceColumn);
  const target = sqlEnd(tables, r.targetTableId, r.targetColumn);
  // A name is code: left to right in every language.
  const code = (value: string | null) => value && <code dir="ltr">{value}</code>;
  const state = [
    r.needsReview && t("erdModal.cardNeedsReview"),
    r.withdrawn && t("tablesPage.withdrawn"),
    r.generated && t("relationshipRow.generatedBadge"),
  ].filter(Boolean);
  const rows = [
    { key: "state", label: t("erdModal.cardState"), value: state.join(", ") },
    {
      key: "join",
      label: t("erdModal.cardJoin"),
      value: code(source && target && `${source} → ${target}`),
    },
    {
      key: "cardinality",
      label: t("relationshipRow.cardinality"),
      value: t(CARDINALITY_WORDS[r.cardinality]),
    },
    { key: "via", label: t("addRelationshipForm.viaTableLabel"), value: code(r.viaTableName) },
    {
      key: "kind",
      label: t("relationshipRow.relationKind"),
      value: r.relationKind && kindReading(t, r),
    },
    {
      key: "graphql",
      label: t("relationshipRow.queryLinks.surfaces.graphql"),
      value: code(r.graphqlAlias),
    },
    {
      key: "sql",
      label: t("relationshipRow.queryLinks.surfaces.sql"),
      value: code(r.physicalName),
    },
    {
      key: "cypher",
      label: t("relationshipRow.queryLinks.surfaces.cypher"),
      value: r.disableCypher ? null : code(r.cypherType),
    },
  ].filter((row) => row.value);
  const name = nameOf(r);
  return (
    <div data-testid="erd-relationship-card">
      {name && <b>{name}</b>}
      <dl className="erd-rel-card">
        {rows.map((row) => (
          <div key={row.key} data-testid={`erd-relationship-card-${row.key}`}>
            <dt>{row.label}</dt>
            <dd>{row.value}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}
