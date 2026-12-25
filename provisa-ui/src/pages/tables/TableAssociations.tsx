// Copyright (c) 2026 Kenneth Stott
// Canary: ab8e5482-81ff-49d4-93c6-018fc14d3ccf
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { Anchor, Stack, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import type { RegisteredTable, Relationship } from "../../types/admin";
import { fetchRelatedGlossaryTerms, type RelatedGlossaryTerm } from "../../api/glossary";
import { useRelationships } from "../../hooks/useAdminQueries";
import { detailHref } from "../../components/list/useDetailParam";
import { TagControl } from "../../components/TagControl";
import { DetailFields, type DetailField } from "../../components/detail/DetailFields";
import { TableClassTerm } from "./TableClassTerm";
import { TableMetrics } from "./TableMetrics";
import { termLabel } from "../../components/admin/termLabel";

/**
 * What a table is associated with besides its data product, the same in its read view and its
 * edit form: its tags, the glossary terms that name its columns, the relationships it takes
 * part in, and the governed metrics it uses. The two lists are read-only links; a relationship is changed on the Relationships page, a
 * term on the Ontology page.
 */
export function TableAssociations({
  table,
  relationships,
  leading = [],
}: {
  /** The table, by its id: all the associations are read by it; its domain, when known, is the one
   *  it is technical through (REQ-1375). */
  table: Pick<RegisteredTable, "id"> & Partial<Pick<RegisteredTable, "domainId">>;
  relationships: Relationship[];
  /** Fields listed first: the data product, where it is read rather than chosen. */
  leading?: DetailField[];
}) {
  const { t } = useTranslation();
  const terms = useColumnTerms(table.id);
  // The system's own relationships are not listed: the server's `relationships` read is the model's
  // own, the ones its entities generate among them (REQ-2281), and `relationships` (read with the system's) is narrowed to them.
  const { relationships: made, loading: madeLoading } = useRelationships();
  const madeIds = new Set(made.map((r) => r.id));
  const related = relationships.filter(
    (r) => madeIds.has(r.id) && (r.sourceTableId === table.id || r.targetTableId === table.id),
  );
  return (
    <DetailFields
      testId="table-associations"
      fields={[
        ...leading,
        {
          // REQ-2130: what each of its rows is, set and cleared in place.
          label: t("tableSections.classTerm"),
          testId: "table-associations-class-term",
          value: <TableClassTerm tableId={table.id} />,
        },
        {
          label: t("tableSections.tags"),
          value: <TagControl objectType="table" tableId={table.id} domainId={table.domainId} />,
        },
        {
          label: t("tableSections.glossaryTerms"),
          testId: "table-associations-terms",
          value:
            terms === "loading" ? (
              <Text span size="sm" c="dimmed">
                {t("common.loading")}
              </Text>
            ) : terms instanceof Error ? (
              <Text span size="sm" c="var(--destructive)">
                {terms.message}
              </Text>
            ) : terms.length === 0 ? (
              <Text span size="sm" c="dimmed">
                {t("tableSections.noTerms")}
              </Text>
            ) : (
              // REQ-1591: a name two listed terms share carries its domains
              <Text span size="sm">
                {terms.map((term, i) => (
                  <span key={term.id}>
                    {i > 0 && ", "}
                    <Anchor
                      component={Link}
                      to={detailHref("ontology", term.id)}
                      size="sm"
                      data-testid={`table-association-term-${term.id}`}
                    >
                      {termLabel(term, terms)}
                    </Anchor>
                  </span>
                ))}
              </Text>
            ),
        },
        {
          label: t("tableSections.relationships"),
          testId: "table-associations-relationships",
          value: madeLoading ? (
            <Text span size="sm" c="dimmed">
              {t("common.loading")}
            </Text>
          ) : related.length === 0 ? (
            <Text span size="sm" c="dimmed">
              {t("tableSections.noRelationships")}
            </Text>
          ) : (
            <Stack gap={2}>
              {related.map((r) => (
                <Anchor
                  key={r.id}
                  component={Link}
                  to={relationshipHref(r)}
                  size="sm"
                  data-testid={`table-association-relationship-${r.id}`}
                >
                  {`${r.sourceTableName}.${r.sourceColumn} → ${r.targetTableName}${
                    r.targetColumn ? `.${r.targetColumn}` : ""
                  }`}
                </Anchor>
              ))}
            </Stack>
          ),
        },
        {
          // REQ-2243: the governed metrics the table uses, with the terms they name.
          label: t("tableSections.metrics"),
          testId: "table-associations-metrics",
          value: <TableMetrics tableId={table.id} />,
        },
      ]}
    />
  );
}

/**
 * The glossary terms that name this table's columns: the terms holding a reference to one of its
 * columns. The server's related-terms answer also carries the abstract terms reachable from those;
 * they name no column, so they are not listed here.
 */
function useColumnTerms(tableId: number): RelatedGlossaryTerm[] | "loading" | Error {
  // Kept with the table it was read for: another table's answer is not this one's.
  const [read, setRead] = useState<{ tableId: number; terms: RelatedGlossaryTerm[] | Error }>();
  useEffect(() => {
    let live = true;
    fetchRelatedGlossaryTerms([tableId]).then(
      (all) => live && setRead({ tableId, terms: all.filter((term) => !term.is_abstract) }),
      (err: Error) => live && setRead({ tableId, terms: err }),
    );
    return () => {
      live = false;
    };
  }, [tableId]);
  return read?.tableId === tableId ? read.terms : "loading";
}

/**
 * The Relationships page scoped to the relationship's source table, with its panel open: the
 * page's own detail link plus the search that narrows its list.
 */
function relationshipHref(r: Relationship): string {
  const [route, query] = detailHref("relationships", r.id).split("?");
  const params = new URLSearchParams(query);
  params.set("search", r.sourceTableName);
  return `${route}?${params.toString()}`;
}
