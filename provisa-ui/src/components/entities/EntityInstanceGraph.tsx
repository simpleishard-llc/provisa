// Copyright (c) 2026 Kenneth Stott
// Canary: ad5d1383-6d63-48a6-8a4e-494a55574af2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2450 (amended 2026-12-23): a record view's Related records, or why there are none.
// REQ-2281 (amended 2026-12-03, ENTITY MAP AND INSTANCE GRAPH): the actual graph of one hub row --
// the row and its neighbours one hop out, expanded a hop at a time, drawn by the one 2D graph
// (REQ-2239). Parallel edges are one line with their count; picking it lists them with their
// attributes, a page at a time. Each row can show its entity's place on the map.

import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Anchor, Button, Group, Loader, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import {
  branchesOf,
  fetchEdges,
  fetchHubRow,
  fetchNeighbours,
  type EdgeFacts,
  type HubGraph,
  type HubRow,
} from "../../api/entityInstances";
import { entityHref } from "../../lib/entityHref";
import { CollapsibleItem, Collapsibles } from "../collapsible/Collapsible";
import { SidePanel } from "../collapsible/SidePanel";
import { EntityLink, EntityPageLink } from "../EntityLink";
import { BreakableName } from "../list/BreakableName";
import { ProvisaGraph } from "../provisa-graph/ProvisaGraph";
import {
  instanceGraph,
  rowId,
  rowName,
  type Expanded,
  type Hop,
  type InstanceEdge,
} from "./instanceGraph";
import "../../pages/tables/profile3d/profile3d.css";
import "../graph3d/graph3d.css";

const messageOf = (e: unknown): string => (e instanceof Error ? e.message : String(e));

/** ``values`` as label and value rows; a value not held is left out. */
function Facts({ values, testId }: { values: Record<string, unknown>; testId: string }) {
  return (
    <dl className="g3d-facts" data-testid={testId}>
      {Object.entries(values)
        .filter(([, v]) => v !== null)
        .map(([name, v]) => (
          <div key={name} className="g3d-fact">
            <dt>{name}</dt>
            <dd>
              <BreakableName name={String(v)} />
            </dd>
          </div>
        ))}
    </dl>
  );
}

/** A hub row's own fields as the reader reads them. */
function RowFacts({ graph, row }: { graph: HubGraph; row: HubRow }) {
  const [values, setValues] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    fetchHubRow(graph, row.entity, row.key).then(
      (found) => {
        if (live) setValues(found ?? {});
      },
      (e: unknown) => {
        if (live) setError(messageOf(e));
      },
    );
    return () => {
      live = false;
    };
  }, [graph, row]);
  if (error !== null)
    return (
      <Alert color="red" data-testid="entity-instance-row-error">
        {error}
      </Alert>
    );
  if (values === null) return <Loader size="sm" />;
  return <Facts values={values} testId="entity-instance-row-facts" />;
}

function OnMap({ onMap }: { onMap: () => void }) {
  const { t } = useTranslation();
  return (
    <Button size="xs" variant="default" onClick={onMap} data-testid="entity-instance-on-map">
      {t("entityGraph.instance.showOnMap")}
    </Button>
  );
}

/** A record picked: its own view, its ways on, and its hub row's fields under Details. */
function RowDetail({
  graph,
  row,
  href,
  expanded,
  onToggle,
  onMap,
}: {
  graph: HubGraph;
  row: HubRow;
  /** The address of its record view; null for the record whose view this is. */
  href: string | null;
  /** null: the row has no way out to expand. */
  expanded: boolean | null;
  onToggle: () => void;
  onMap: () => void;
}) {
  const { t } = useTranslation();
  return (
    <section data-testid="entity-instance-row" aria-live="polite">
      <div className="p3d-col-head">
        <h4>
          {href === null ? (
            <BreakableName name={rowName(row)} />
          ) : (
            <Anchor component={Link} to={href} inherit data-testid="entity-instance-open">
              <BreakableName name={rowName(row)} />
            </Anchor>
          )}
        </h4>
        <span className="p3d-kind">
          <Anchor component={Link} to={entityHref("entity", row.entity)} size="xs">
            {row.entity}
          </Anchor>
        </span>
      </div>
      <Group gap="xs">
        {expanded !== null && (
          <Button
            data-changes="false"
            size="xs"
            variant="default"
            onClick={onToggle}
            data-testid="entity-instance-toggle"
          >
            {t(expanded ? "entityGraph.instance.collapse" : "entityGraph.instance.expand")}
          </Button>
        )}
        <OnMap onMap={onMap} />
      </Group>
      {/* The record whose view this is has its own Details there. */}
      {href !== null && (
        <Collapsibles id="entities.related">
          <CollapsibleItem
            value="details"
            title={t("entityRecord.details")}
            controlTestId="entity-instance-details-toggle"
            defaultOpen={false}
            mountWhenOpen
          >
            <RowFacts graph={graph} row={row} />
          </CollapsibleItem>
        </Collapsibles>
      )}
    </section>
  );
}

/** A line picked: the individual edges it stands for, each with its attributes. */
function EdgeDetail({ graph, line }: { graph: HubGraph; line: InstanceEdge }) {
  const { t } = useTranslation();
  const [read, setRead] = useState<{ edges: EdgeFacts[]; more: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    fetchEdges(graph, line.edge, line.from.key, line.to.key, 0).then(
      (page) => {
        if (live) setRead(page);
      },
      (e: unknown) => {
        if (live) setError(messageOf(e));
      },
    );
    return () => {
      live = false;
    };
  }, [graph, line.edge, line.from.key, line.to.key]);
  const readMore = (shown: EdgeFacts[]) =>
    void fetchEdges(graph, line.edge, line.from.key, line.to.key, shown.length).then(
      (page) => setRead({ edges: [...shown, ...page.edges], more: page.more }),
      (e: unknown) => setError(messageOf(e)),
    );
  return (
    <section data-testid="entity-instance-edge" aria-live="polite">
      <div className="p3d-col-head">
        <h4>{line.edge.type}</h4>
        <span className="p3d-kind">{t("entityGraph.instance.edges", { count: line.count })}</span>
      </div>
      <Text size="xs">
        <BreakableName name={rowName(line.from)} /> → <BreakableName name={rowName(line.to)} />
      </Text>
      {error !== null && (
        <Alert color="red" data-testid="entity-instance-edge-error">
          {error}
        </Alert>
      )}
      {read === null && error === null && <Loader size="sm" />}
      {read?.edges.map((e, i) => (
        <div key={i} data-testid={`entity-instance-edge-${i}`}>
          {e.relationship !== null && (
            <Text size="xs" data-testid={`entity-instance-edge-relationship-${i}`}>
              {t("entityGraph.instance.fromRelationship")}{" "}
              <EntityLink kind="relationship" id={e.relationship.id}>
                {e.relationship.alias ?? e.relationship.id}
              </EntityLink>
            </Text>
          )}
          {e.attributes.map((values, a) => (
            <Facts key={a} values={values} testId={`entity-instance-edge-attributes-${i}-${a}`} />
          ))}
          <Facts values={e.values} testId={`entity-instance-edge-facts-${i}`} />
        </div>
      ))}
      {read?.more && (
        <Group>
          <Button
            data-changes="true"
            size="xs"
            variant="default"
            onClick={() => readMore(read.edges)}
            data-testid="entity-instance-edge-more"
          >
            {t("entityGraph.instance.moreEdges")}
          </Button>
        </Group>
      )}
    </section>
  );
}

/** Every way out of ``row``, each read as far as its first page. */
const readHops = (graph: HubGraph, row: HubRow): Promise<Hop[]> =>
  Promise.all(
    branchesOf(graph, row.entity).map(async (branch): Promise<Hop> => ({
      branch,
      ...(await fetchNeighbours(graph, row, branch, 0)),
    })),
  );

/** The records of other entities hub row ``root`` is connected to: its graph, opened on it and its
 * neighbours one hop out, or why there is none to draw. A view of one row: the caller keys it by
 * the row. */
export function EntityInstanceGraph({
  graph,
  root,
  hrefOf,
  onMap,
}: {
  graph: HubGraph;
  root: HubRow;
  /** The address of a record's own view. */
  hrefOf: (row: HubRow) => string;
  /** Show an entity's place on the map. */
  onMap: (entity: string) => void;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState<Expanded>(new Map());
  // The first hop is read as the view opens; ``reading`` counts the reads asked for after it.
  const [opening, setOpening] = useState(true);
  const [reading, setReading] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<{ kind: "row" | "edge"; id: string } | null>({
    kind: "row",
    id: rowId(root),
  });
  const [picks, setPicks] = useState(0);
  const live = useRef(true);

  /** Runs one read, saying it runs and what refused it; its answer is dropped once the view is gone. */
  const run = <T,>(read: Promise<T>, then: (answer: T) => void) => {
    setReading((n) => n + 1);
    setError(null);
    read
      .then(
        (answer) => {
          if (live.current) then(answer);
        },
        (e: unknown) => {
          if (live.current) setError(messageOf(e));
        },
      )
      .finally(() => {
        if (live.current) setReading((n) => n - 1);
      });
  };
  const opened = (row: HubRow, hops: Hop[]) =>
    setExpanded((was) => new Map(was).set(rowId(row), hops));
  const expand = (row: HubRow) => run(readHops(graph, row), (hops) => opened(row, hops));
  const collapse = (id: string) =>
    setExpanded((was) => {
      const next = new Map(was);
      next.delete(id);
      return next;
    });
  useEffect(() => {
    live.current = true;
    let current = true;
    readHops(graph, root)
      .then(
        (hops) => {
          if (current) opened(root, hops);
        },
        (e: unknown) => {
          if (current) setError(messageOf(e));
        },
      )
      .finally(() => {
        if (current) setOpening(false);
      });
    return () => {
      current = false;
      live.current = false;
    };
  }, [graph, root]);

  const drawn = useMemo(
    () =>
      instanceGraph(root, expanded, {
        edge: (type, count) =>
          count === 1 ? type : t("entityGraph.instance.edgeLabel", { type, count }),
        more: (type) => t("entityGraph.instance.moreOf", { type }),
      }),
    [root, expanded, t],
  );
  const canExpand = (row: HubRow) => branchesOf(graph, row.entity).length > 0;
  const toggle = (id: string) => {
    const row = drawn.rows.get(id);
    if (row === undefined || !canExpand(row)) return;
    if (expanded.has(id)) collapse(id);
    else expand(row);
  };
  const readMore = (id: string, at: number) => {
    const row = drawn.rows.get(id);
    const hop = expanded.get(id)?.[at];
    if (row === undefined || hop === undefined) return;
    run(fetchNeighbours(graph, row, hop.branch, hop.neighbours.length), (page) =>
      setExpanded((was) => {
        const hops = was.get(id);
        // Collapsed, or read further, while this page was on its way: it is not this page's hop.
        if (hops?.[at] !== hop) return was;
        const grown = {
          ...hop,
          neighbours: [...hop.neighbours, ...page.neighbours],
          more: page.more,
        };
        return new Map(was).set(
          id,
          hops.map((h, i) => (i === at ? grown : h)),
        );
      }),
    );
  };
  const pick = (kind: "row" | "edge", id: string) => {
    setPicked({ kind, id });
    setPicks((n) => n + 1);
  };
  const row = picked?.kind === "row" ? drawn.rows.get(picked.id) : undefined;
  const line = picked?.kind === "edge" ? drawn.edges.get(picked.id) : undefined;
  const rootId = rowId(root);
  // Why there is nothing to draw: the entity has no relationships, or this record no connection.
  const none = !canExpand(root)
    ? "noRelationships"
    : expanded.get(rootId)?.every((h) => h.neighbours.length === 0)
      ? "noConnections"
      : null;
  if (none !== null)
    return (
      <Stack gap="xs" align="flex-start">
        <Text fz="sm" c="dimmed" data-testid="entity-instances-none">
          {t(`entityGraph.instance.${none}`, { entity: root.entity, name: rowName(root) })}{" "}
          {none === "noRelationships" && (
            <EntityPageLink href="/relationships" inherit testId="entity-instances-add">
              {t("entityGraph.instance.addRelationship")}
            </EntityPageLink>
          )}
        </Text>
        <OnMap onMap={() => onMap(root.entity)} />
      </Stack>
    );
  const expandable = [...drawn.rows].some(([id, r]) => id !== rootId && canExpand(r));
  return (
    <div className="p3d g3d g3d-related" data-testid="entity-instances">
      {error !== null && (
        <Alert color="red" data-testid="entity-instances-error">
          {error}
        </Alert>
      )}
      <div className="p3d-body">
        <div className="p3d-stage">
          <ProvisaGraph
            graph={drawn.spec}
            preset="force"
            opensOn={rootId}
            testId="entity-instances-graph"
            ariaLabel={t("entityGraph.instance.graphLabel", { name: rowName(root) })}
            exportName={`${root.entity}-records`}
            selected={row === undefined ? null : rowId(row)}
            onNodeClick={(id) => pick("row", id)}
            onEdgeClick={(id) => {
              if (drawn.edges.has(id)) pick("edge", id);
            }}
            onDoubleClick={toggle}
            onMore={(_id, data) => readMore(data("row") as string, data("hop") as number)}
            edgeHasCard={(id) => drawn.edges.has(id)}
            overlay={
              (opening || reading > 0) && (
                <Loader size="sm" data-testid="entity-instances-reading" />
              )
            }
            hint={expandable ? t("entityGraph.instance.hint") : undefined}
          />
        </div>
        <SidePanel view="entity-instances" reveal={picks} testId="entity-instances-side-panel">
          <div className="p3d-detail">
            {row !== undefined && (
              <RowDetail
                key={rowId(row)}
                graph={graph}
                row={row}
                href={rowId(row) === rootId ? null : hrefOf(row)}
                expanded={canExpand(row) ? expanded.has(rowId(row)) : null}
                onToggle={() => toggle(rowId(row))}
                onMap={() => onMap(row.entity)}
              />
            )}
            {line !== undefined && picked !== null && (
              <EdgeDetail key={picked.id} graph={graph} line={line} />
            )}
            {row === undefined && line === undefined && (
              <Text size="xs" c="dimmed">
                {t("entityGraph.instance.pickHint")}
              </Text>
            )}
          </div>
        </SidePanel>
      </div>
    </div>
  );
}
