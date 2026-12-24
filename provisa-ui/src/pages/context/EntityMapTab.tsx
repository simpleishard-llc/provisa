// Copyright (c) 2026 Kenneth Stott
// Canary: 546f16ae-8841-42d7-8b28-d2b20d209b6c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router-dom";
import { Alert, Button, Group, Stack } from "@mantine/core";
import { Select } from "../../components/Select";
import { EntityMap } from "../../components/graph3d/OntologyGraph";
import { entityRowHref } from "../../components/graph3d/nodeHref";
import { RowPicker } from "../../components/entities/RowPicker";
import type { HubRow } from "../../api/entityInstances";
import { inViewDomains, useViewDomains } from "../../lib/viewDomains";
import { RecordView } from "./RecordView";
import { useEntityRecord, useHubGraph } from "./useEntityRecord";

/** The address names the entity searched (``of``) and the record whose view is shown (``row``, its
 * hub key); ``focus`` is the map's. */
const OF = "of";
const ROW = "row";

/** REQ-2281 (amended 2026-12-03): the map tab, opened on the entity the address names (?focus=,
 * as an entity term's link in the ontology graph opens it), every entity otherwise. REQ-2450: an
 * entity picked on the map, or in the box above it (which opens the map on it), has its detail beside
 * the map, which searches it for a record as the box above does, and the record picked opens its
 * record view in the map's place. It is the
 * Entities page's embedded work surface (REQ-2277 rule 1, lib/workSurfaces.ts): the ontology graph
 * flipped, so the page around it keeps the standard anatomy. */
export function EntityMapTab() {
  const { t } = useTranslation();
  const [params, setParams] = useSearchParams();
  const within = useViewDomains();
  const { graph, problem } = useHubGraph();
  const change = (next: Record<string, string | null>) =>
    setParams((was) => {
      const n = new URLSearchParams(was);
      for (const [name, value] of Object.entries(next))
        if (value === null) n.delete(name);
        else n.set(name, value);
      return n;
    });
  const focus = params.get("focus");
  const [asked, setAsked] = useState(0);
  const hubs = (graph?.hubs ?? []).filter((h) => inViewDomains(within, h.domains));
  const named = params.get(OF) ?? focus;
  const entity = hubs.some((h) => h.entity === named) ? named : null;
  const rowKey = entity === null ? null : params.get(ROW);
  const open = useEntityRecord(entity, rowKey);
  const { record } = open;
  const row: HubRow | null =
    record === null
      ? null
      : { entity: record.entity, key: record.hub_key, name: record.display_name };
  const show = (of: string, picked: HubRow | null) =>
    change({ [OF]: of, [ROW]: picked === null ? null : picked.key });
  return (
    <Stack mt="md" style={{ flex: 1, minHeight: 0 }} data-testid="entities-map">
      {problem !== null && (
        <Alert color="red" data-testid="entity-instances-unavailable">
          {problem}
        </Alert>
      )}
      {graph !== null && hubs.length > 0 && (
        <Group align="flex-start" gap="sm">
          <Select
            label={t("entityGraph.instance.entity")}
            placeholder={t("entityGraph.instance.entityPlaceholder")}
            searchable
            clearable
            data={hubs.map((h) => h.entity)}
            value={entity}
            onChange={(name) => {
              change({ focus: name, [OF]: name, [ROW]: null });
              setAsked((n) => n + 1);
            }}
            data-testid="entity-instance-entity"
          />
          {entity !== null && (
            <RowPicker
              key={`${entity}|${row === null ? "" : row.key}`}
              entity={entity}
              row={row}
              onPick={(picked) => show(entity, picked)}
            />
          )}
          {rowKey !== null && (
            <Button
              variant="default"
              mt={25}
              onClick={() => change({ [ROW]: null })}
              data-testid="entity-instance-back"
            >
              {t("entityGraph.instance.backToMap")}
            </Button>
          )}
        </Group>
      )}
      {rowKey !== null ? (
        // A record's view is as long as its parts: it scrolls in the map's place.
        <div style={{ flex: 1, minHeight: 0, overflowY: "auto" }}>
          <RecordView
            open={open}
            graph={graph}
            graphProblem={problem}
            hrefOf={(r) => entityRowHref(r.entity, r.key)}
            onMap={(name) => change({ focus: name, [OF]: name, [ROW]: null })}
          />
        </div>
      ) : (
        <EntityMap
          focus={focus}
          entity={named}
          asked={asked}
          onEntity={(name) => change({ [OF]: name })}
          recordsOf={(name) =>
            hubs.some((h) => h.entity === name) ? (
              <RowPicker
                key={name}
                entity={name}
                row={null}
                onPick={(picked) => show(name, picked)}
                testId="entity-map-record"
              />
            ) : null
          }
        />
      )}
    </Stack>
  );
}
