// Copyright (c) 2026 Kenneth Stott
// Canary: 41ce9d87-b2f0-4635-9ea7-d83b06f5c12e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { Alert, Loader, Text } from "@mantine/core";
import { fetchRecordCounts, type RecordCounts } from "../../api/entityRecord";
import { EntityPageLink } from "../../components/EntityLink";
import { DetailFields } from "../../components/detail/DetailFields";
import { RowPicker } from "../../components/entities/RowPicker";
import { entityErdHref } from "../../components/graph3d/nodeHref";
import { PanelBody } from "../../components/list/PanelBody";
import { detailHref } from "../../components/list/useDetailParam";
import { RecordView } from "./RecordView";
import { useEntityRecord, useHubGraph } from "./useEntityRecord";

/** The records an entity has, the source rows that went into them and how many need review, each
 * counted under the reader's own rights. */
function Counts({ entity }: { entity: string }) {
  const { t } = useTranslation();
  const [counts, setCounts] = useState<RecordCounts | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    fetchRecordCounts(entity).then(
      (read) => {
        if (live) setCounts(read);
      },
      (e: unknown) => {
        if (live) setProblem(e instanceof Error ? e.message : String(e));
      },
    );
    return () => {
      live = false;
    };
  }, [entity]);
  if (problem !== null)
    return (
      <Alert color="red" data-testid="entity-records-problem">
        {problem}
      </Alert>
    );
  if (counts === null) return <Loader size="sm" />;
  if (!counts.built)
    return (
      <Text fz="sm" c="dimmed" data-testid="entity-records-not-built">
        {t("entitiesPage.goldenNotBuilt")}
      </Text>
    );
  return (
    <DetailFields
      testId="entity-records-counts"
      fields={[
        { label: t("entityRecord.records"), value: counts.records.toLocaleString() },
        { label: t("entityRecord.sourceRows"), value: counts.source_rows.toLocaleString() },
        // A reader who decides no suggestion has none to review.
        ...(counts.review === null
          ? []
          : [
              {
                label: t("entityRecord.needReview"),
                value: (
                  <EntityPageLink
                    href="/context/entities?tab=aliases"
                    inherit
                    testId="entity-records-review"
                  >
                    {counts.review.toLocaleString()}
                  </EntityPageLink>
                ),
              },
            ]),
      ]}
    />
  );
}

/** One record of ``entity`` in the panel, with its related records. */
function OpenedRecord({
  entity,
  record,
  onRecord,
}: {
  entity: string;
  record: string;
  onRecord: (key: string | null) => void;
}) {
  const navigate = useNavigate();
  const open = useEntityRecord(entity, record);
  const { graph, problem } = useHubGraph();
  const shown = open.record;
  return (
    <>
      <RowPicker
        key={shown === null ? "" : shown.hub_key}
        entity={entity}
        row={shown === null ? null : { entity, key: shown.hub_key, name: shown.display_name }}
        onPick={(row) => onRecord(row === null ? null : row.key)}
        testId="entity-records-find"
      />
      <RecordView
        open={open}
        graph={graph}
        graphProblem={problem}
        hrefOf={(row) => detailHref("entities", row.entity, "records", { record: row.key })}
        onMap={(name) => navigate(entityErdHref(name))}
      />
    </>
  );
}

/** REQ-2450 (amended 2026-12-23): the entity panel's first tab. Its Find a record box, what the
 * entity's records hold before a search, and the record chosen, which the address names. */
export function RecordsTab({
  entity,
  record,
  onRecord,
}: {
  entity: string;
  /** The hub key of the record open; null before one is chosen. */
  record: string | null;
  onRecord: (key: string | null) => void;
}) {
  return (
    <PanelBody data-testid="entity-records">
      {record === null ? (
        <>
          <RowPicker
            entity={entity}
            row={null}
            onPick={(row) => onRecord(row === null ? null : row.key)}
            testId="entity-records-find"
          />
          <Counts entity={entity} />
        </>
      ) : (
        <OpenedRecord entity={entity} record={record} onRecord={onRecord} />
      )}
    </PanelBody>
  );
}
