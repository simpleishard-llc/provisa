// Copyright (c) 2026 Kenneth Stott
// Canary: 0f6b3d92-41c7-4e8a-b5d2-7a9c1e3f8b64
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: the record and graph widgets of an agent's page. Each draws an entity's record by the
// key a page value holds, with the product's own record view and instance graph, as the reader.

import { Alert, Loader, Paper, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { EntityInstanceGraph } from "../entities/EntityInstanceGraph";
import { rowId } from "../entities/instanceGraph";
import { entityErdHref } from "../graph3d/nodeHref";
import { detailHref } from "../list/useDetailParam";
import { RecordView } from "../../pages/context/RecordView";
import { useEntityRecord, useHubGraph } from "../../pages/context/useEntityRecord";
import type { BlockProps } from "../../pages/agents/AgentBlocks";
import { readable } from "../../pages/agents/agentPage";
import { sourceOf } from "./pageValues";

/** The record an entity widget draws: its entity and the key a page value holds. */
function keyOf({ block, of }: BlockProps): { entity: string; key: string | null } {
  const value = of.values[String(block.parameters.key)];
  return {
    entity: sourceOf(block)!.name,
    key: value === null || value === undefined || value === "" ? null : String(value),
  };
}

function NoKey({ block }: BlockProps) {
  const { t } = useTranslation();
  return (
    <Text size="sm" c="dimmed" data-testid="agent-entity-no-key">
      {t("agents.noKey", { value: readable(String(block.parameters.key)) })}
    </Text>
  );
}

/** In the live view beside the agent's form, which reads nothing: what the widget draws. */
function ReadsEntity({ entity }: { entity: string }) {
  const { t } = useTranslation();
  return (
    <Text size="sm" c="dimmed">
      {t("agents.readsSource", { kind: t("agents.source_entity"), name: entity })}
    </Text>
  );
}

const hrefOf = (row: { entity: string; key: string }) =>
  detailHref("entities", row.entity, "records", { record: row.key });

function EntityRecord({ entity, recordKey }: { entity: string; recordKey: string }) {
  const navigate = useNavigate();
  const open = useEntityRecord(entity, recordKey);
  const { graph, problem } = useHubGraph();
  return (
    <RecordView
      open={open}
      graph={graph}
      graphProblem={problem}
      hrefOf={hrefOf}
      onMap={(name) => navigate(entityErdHref(name))}
    />
  );
}

export function RecordWidget(props: BlockProps) {
  const { entity, key } = keyOf(props);
  return (
    <Paper withBorder radius="md" p="md" data-testid="agent-record">
      {props.of.readRows === null ? (
        <ReadsEntity entity={entity} />
      ) : key === null ? (
        <NoKey {...props} />
      ) : (
        <EntityRecord entity={entity} recordKey={key} />
      )}
    </Paper>
  );
}

function EntityGraph({ entity, recordKey }: { entity: string; recordKey: string }) {
  const navigate = useNavigate();
  const { graph, problem } = useHubGraph();
  const root = { entity, key: recordKey, name: recordKey };
  if (problem !== null) return <Alert color="yellow">{problem}</Alert>;
  if (graph === null) return <Loader size="sm" />;
  return (
    <EntityInstanceGraph
      key={rowId(root)}
      graph={graph}
      root={root}
      hrefOf={hrefOf}
      onMap={(name) => navigate(entityErdHref(name))}
    />
  );
}

export function GraphWidget(props: BlockProps) {
  const { entity, key } = keyOf(props);
  return (
    <Paper withBorder radius="md" p="md" data-testid="agent-graph">
      {props.of.readRows === null ? (
        <ReadsEntity entity={entity} />
      ) : key === null ? (
        <NoKey {...props} />
      ) : (
        <EntityGraph entity={entity} recordKey={key} />
      )}
    </Paper>
  );
}
