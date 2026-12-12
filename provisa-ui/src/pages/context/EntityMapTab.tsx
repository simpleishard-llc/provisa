// Copyright (c) 2026 Kenneth Stott
// Canary: 546f16ae-8841-42d7-8b28-d2b20d209b6c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router-dom";
import { Alert, Button, Group, Loader, Stack, Text } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { Select } from "../../components/Select";
import { EntityMap } from "../../components/graph3d/OntologyGraph";
import { EntityInstanceGraph } from "../../components/entities/EntityInstanceGraph";
import { rowId, rowName } from "../../components/entities/instanceGraph";
import { fetchHubGraph, findHubRows, hubOf, fetchHubRow } from "../../api/entityInstances";
import type { HubGraph, HubRow } from "../../api/entityInstances";
import { inViewDomains, useViewDomains } from "../../lib/viewDomains";

const messageOf = (e: unknown): string => (e instanceof Error ? e.message : String(e));

/** The address names the entity searched (``of``) and the hub row whose graph is shown (``row``);
 * ``focus`` is the map's. */
const OF = "of";
const ROW = "row";

/** A row's name where another row listed has the same one: with its key. */
const namedApart = (row: HubRow): string => `${rowName(row)} (${row.key})`;

/** Finds one hub row of ``entity`` by name, alias or identifier, as the server reads the text. */
function RowPicker({
  entity,
  row,
  onPick,
  onError,
}: {
  entity: string;
  row: HubRow | null;
  onPick: (row: HubRow | null) => void;
  onError: (message: string) => void;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState(row === null ? "" : rowName(row));
  // The box holding the name of the row shown is no search of its own.
  const own = row !== null && (search === rowName(row) || search === namedApart(row));
  const asked = own ? "" : search.trim();
  const [text] = useDebouncedValue(asked, 250);
  const [found, setFound] = useState<{ rows: HubRow[]; more: boolean } | null>(null);
  useEffect(() => {
    let live = true;
    findHubRows(entity, text).then(
      (answer) => {
        if (live) setFound(answer);
      },
      (e: unknown) => {
        if (live) onError(messageOf(e));
      },
    );
    return () => {
      live = false;
    };
  }, [entity, text, onError]);
  const rows = found?.rows ?? [];
  // The row shown is an option whatever the search finds, so the box says its name.
  const options =
    row !== null && !rows.some((r) => rowId(r) === rowId(row)) ? [row, ...rows] : rows;
  return (
    <Stack gap={2} w={360}>
      <Select
        label={t("entityGraph.instance.record")}
        placeholder={t("entityGraph.instance.recordPlaceholder")}
        searchable
        clearable
        data={options.map((r) => ({
          value: r.key,
          label: options.some((o) => o.key !== r.key && rowName(o) === rowName(r))
            ? namedApart(r)
            : rowName(r),
        }))}
        value={row === null ? null : row.key}
        searchValue={search}
        onSearchChange={setSearch}
        // The server has already matched the names, aliases and identifiers.
        filter={({ options: all }) => all}
        nothingFoundMessage={
          found === null ? t("entityGraph.instance.searching") : t("entityGraph.instance.noRecord")
        }
        onChange={(key) => onPick(options.find((r) => r.key === key) ?? null)}
        data-testid="entity-instance-record"
      />
      {found?.more && (
        <Text size="xs" c="dimmed" role="status">
          {t("entityGraph.instance.recordMore")}
        </Text>
      )}
    </Stack>
  );
}

/** The hub row the address names, read by its key; what it says while it is read or is not there. */
function NamedRow({
  graph,
  entity,
  rowKey,
  onRow,
}: {
  graph: HubGraph;
  entity: string;
  rowKey: string;
  onRow: (row: HubRow) => void;
}) {
  const { t } = useTranslation();
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    fetchHubRow(graph, entity, rowKey).then(
      (values) => {
        if (!live) return;
        if (values === null) setProblem(t("entityGraph.instance.gone"));
        else
          onRow({
            entity,
            key: rowKey,
            name: values[hubOf(graph, entity).name] as string | null,
          });
      },
      (e: unknown) => {
        if (live) setProblem(messageOf(e));
      },
    );
    return () => {
      live = false;
    };
  }, [graph, entity, rowKey, onRow, t]);
  return problem === null ? (
    <Loader size="sm" data-testid="entity-instance-named-loading" />
  ) : (
    <Alert color="yellow" data-testid="entity-instance-gone">
      {problem}
    </Alert>
  );
}

/** REQ-2281 (amended 2026-12-03): the map tab, opened on the entity the address names (?focus=,
 * as an entity term's link in the ontology graph opens it), every entity otherwise, and leading to
 * the instance graph of one hub row: an entity picked on the map, or in the box above it, is
 * searched for a row, and the row picked shows its own graph in the map's place. It is the
 * Entities page's embedded work surface (REQ-2277 rule 1, lib/workSurfaces.ts): the ontology graph
 * flipped, so the page around it keeps the standard anatomy. */
export function EntityMapTab() {
  const { t } = useTranslation();
  const [params, setParams] = useSearchParams();
  const within = useViewDomains();
  const [graph, setGraph] = useState<HubGraph | null>(null);
  const [error, setError] = useState<string | null>(null);
  // The row picked or read by its key, shown while it is the one the address names.
  const [known, setKnown] = useState<HubRow | null>(null);
  useEffect(() => {
    let live = true;
    fetchHubGraph().then(
      (read) => {
        if (live) setGraph(read);
      },
      (e: unknown) => {
        if (live) setError(messageOf(e));
      },
    );
    return () => {
      live = false;
    };
  }, []);
  const change = (next: Record<string, string | null>) =>
    setParams((was) => {
      const n = new URLSearchParams(was);
      for (const [name, value] of Object.entries(next))
        if (value === null) n.delete(name);
        else n.set(name, value);
      return n;
    });
  const focus = params.get("focus");
  const hubs = (graph?.hubs ?? []).filter((h) => inViewDomains(within, h.domains));
  const named = params.get(OF) ?? focus;
  const entity = hubs.some((h) => h.entity === named) ? named : null;
  const rowKey = entity === null ? null : params.get(ROW);
  const row = known !== null && known.entity === entity && known.key === rowKey ? known : null;
  return (
    <Stack mt="md" style={{ flex: 1, minHeight: 0 }} data-testid="entities-map">
      {error !== null && (
        <Alert color="red" data-testid="entity-instances-unavailable">
          {error}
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
            onChange={(name) => change({ [OF]: name, [ROW]: null })}
            data-testid="entity-instance-entity"
          />
          {entity !== null && (
            <RowPicker
              key={`${entity}|${row === null ? "" : row.key}`}
              entity={entity}
              row={row}
              onPick={(picked) => {
                setError(null);
                setKnown(picked);
                change({ [OF]: entity, [ROW]: picked === null ? null : picked.key });
              }}
              onError={setError}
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
      {graph !== null && entity !== null && rowKey !== null ? (
        row === null ? (
          <NamedRow
            key={`${entity}|${rowKey}`}
            graph={graph}
            entity={entity}
            rowKey={rowKey}
            onRow={setKnown}
          />
        ) : (
          <EntityInstanceGraph
            key={rowId(row)}
            graph={graph}
            root={row}
            onMap={(name) => change({ focus: name, [OF]: name, [ROW]: null })}
          />
        )
      ) : (
        <EntityMap focus={focus} onEntity={(name) => change({ [OF]: name })} />
      )}
    </Stack>
  );
}
