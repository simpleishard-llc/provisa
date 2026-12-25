// Copyright (c) 2026 Kenneth Stott
// Canary: d8ab0549-f116-4818-a5ed-f80c3f153554
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Split out of GlossaryTab.tsx to keep that file under the max-lines limit. Owns only the
// Relationships table + add-edge row; the edit-mode toggle it renders under is state the parent
// still holds, since the same toggle also gates whether the heading shows the pencil.

import { useState } from "react";
import {
  ActionIcon,
  Anchor,
  Badge,
  Button,
  Code,
  Group,
  Stack,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import { Select } from "../Select";
import type { TFunction } from "i18next";
import { ArrowLeftRight, Trash2 } from "lucide-react";
import {
  addGlossaryEdge as postEdge,
  ALIASED_EDGE_TYPES,
  EDGE_ALIAS,
  shapeEdges,
  type GlossaryEdge,
  type GlossaryRelType,
  type GlossaryTermDetail,
  type ResolveShape,
} from "../../api/glossary";
import { RelatedToDialog, ShapeTermForm, type PairTerm } from "./RelatedToDialog";
import { RelationshipListCount } from "../relationships/RelationshipListCount";
import { GroundingGuideLink, RelTypeOptionView } from "./relTypeGuide";
import { ListPager } from "../list/ListTable";
import { useListPage } from "../list/useListSortGroup";
import { TermTableRelationships } from "./TermTableRelationships";
import { edgeKey } from "./termDraft";
import { detailHref } from "../list/useDetailParam";
import { termLabel, type TermOption } from "./termLabel";

// REQ-1387: each option reads its label, then the type's test.
const renderRelTypeOption = ({ option }: { option: { value: string; label: string } }) => (
  <RelTypeOptionView value={option.value} label={option.label} />
);

interface RelTypeOption {
  value: string;
  label: string;
}

interface GlossaryRelationshipsProps {
  detail: GlossaryTermDetail;
  canEdit: boolean;
  relEditMode: boolean;
  relTypeOptions: RelTypeOption[];
  otherTermOptions: TermOption[];
  edgeTermId: string | null;
  setEdgeTermId: (v: string | null) => void;
  edgeRelType: string | null;
  setEdgeRelType: (v: string | null) => void;
  edgeFlipped: boolean;
  setEdgeFlipped: (fn: (flipped: boolean) => boolean) => void;
  navigateToTerm: (termId: number) => void;
  act: (fn: () => Promise<void>, successMessage?: string) => Promise<void>;
  relLabel: (options: RelTypeOption[], relType: string) => string;
  t: TFunction;
  retypeGlossaryEdge: (
    fromId: number,
    toId: number,
    relType: GlossaryRelType,
    next: GlossaryRelType,
  ) => Promise<void>;
  removeGlossaryEdge: (fromId: number, toId: number, relType: GlossaryRelType) => Promise<void>;
  /** ``name`` names a term the options do not hold yet (one a shape just created). */
  addGlossaryEdge: (
    fromId: number,
    toId: number,
    relType: GlossaryRelType,
    name?: string,
  ) => Promise<void>;
  /** REQ-2281 rule 3 (amended 2026-12-03): name a PART_OF or RELATED_TO edge's entity edges (null
   * serves them under the type). Absent where nothing is edited. */
  setGlossaryEdgeAlias?: (
    fromId: number,
    toId: number,
    relType: GlossaryRelType,
    alias: string | null,
  ) => Promise<void>;
  /** REQ-2281 rule 2 (amended 2026-12-03): confirm an edge a table relationship's kind proposed,
   * its type as proposed. Given only to a curator; absent, a proposal is shown and not offered. */
  confirmGlossaryEdge?: (fromId: number, toId: number, relType: GlossaryRelType) => Promise<void>;
  /** REQ-2281 rule 2: reject a proposed edge (it is never proposed again), and restore a rejected
   * one to a proposal. Given only to a curator; absent, neither is offered. */
  rejectGlossaryEdge?: (fromId: number, toId: number, relType: GlossaryRelType) => Promise<void>;
  restoreGlossaryEdge?: (fromId: number, toId: number, relType: GlossaryRelType) => Promise<void>;
  /** REQ-1387 (CHOOSING RELATED_TO OPENS THE ALTERNATIVES): what the new-term form a shape starts
   * needs, and who hears that a term was created. Absent where nothing is edited. */
  newTerm?: {
    domainOptions: { value: string; label: string }[];
    domainsEnabled: boolean;
    onCreated: () => void;
  };
  /** The edge the last Save was refused over (`edgeKey`), a new object per refusal: its page of the
   * relationships opens (REQ-2367). */
  refusedEdge?: { edge: string } | null;
}

/** A row of the relationships table. */
type ListedEdge =
  | { side: "out" | "in"; edge: GlossaryEdge }
  | { side: "uncovered"; u: GlossaryTermDetail["uncovered"][number] };

// Choosing Related to between two terms: the dialog's pair, and what "add anyway" does.
type Asked = { from: PairTerm; to: PairTerm; anyway: () => Promise<void> };
type Started = { from: PairTerm; to: PairTerm; shape: ResolveShape; name: string };

export function GlossaryRelationships({
  detail,
  canEdit,
  relEditMode,
  relTypeOptions,
  otherTermOptions,
  edgeTermId,
  setEdgeTermId,
  edgeRelType,
  setEdgeRelType,
  edgeFlipped,
  setEdgeFlipped,
  navigateToTerm,
  act,
  relLabel,
  t,
  retypeGlossaryEdge,
  removeGlossaryEdge,
  addGlossaryEdge,
  setGlossaryEdgeAlias,
  confirmGlossaryEdge,
  rejectGlossaryEdge,
  restoreGlossaryEdge,
  newTerm,
  refusedEdge,
}: GlossaryRelationshipsProps) {
  const [asked, setAsked] = useState<Asked | null>(null);
  const [started, setStarted] = useState<Started | null>(null);
  const self: PairTerm = { id: detail.id, name: detail.name };
  // REQ-1591: the terms a row shows together; a name two of them share carries its domains.
  const shownTerms = [
    detail,
    ...[...detail.edges_out, ...detail.edges_in, ...detail.edges_rejected].map((e) => ({
      id: e.term_id,
      name: e.name,
      domains: e.domains,
    })),
  ];
  const labelOf = (id: number, name: string, domains: string[]) =>
    termLabel({ id, name, domains }, shownTerms);
  const termOf = (id: string): PairTerm => ({
    id: Number(id),
    name: otherTermOptions.find((o) => o.value === id)?.name ?? id,
  });
  // The edge being added, once its type is Related to and its other term is picked: ask first.
  const askAdding = (termId: string | null, relType: string | null) => {
    if (relType !== "RELATED_TO" || termId === null) return;
    const other = termOf(termId);
    const [from, to] = edgeFlipped ? [other, self] : [self, other];
    setAsked({
      from,
      to,
      anyway: () => act(() => add(from.id, to.id, "RELATED_TO")),
    });
  };
  // A shape's term created: its edge to this term joins the form, its edge to the other term is
  // written, since it touches neither this term nor the form.
  const placeEdges = async (s: Started, created: PairTerm) => {
    for (const e of shapeEdges(s.shape, s.from, s.to, created)) {
      if (e.from.id === detail.id || e.to.id === detail.id)
        await add(e.from.id, e.to.id, e.rel_type, created.name);
      else await postEdge(e.from.id, e.to.id, e.rel_type);
    }
    setStarted(null);
    setEdgeTermId(null);
    setEdgeRelType(null);
    newTerm?.onCreated();
  };
  // Retyping to Related to asks first, too; "anyway" is then the retype.
  const retype = (from: PairTerm, to: PairTerm, rel: GlossaryRelType, next: GlossaryRelType) => {
    const run = () => act(() => retypeGlossaryEdge(from.id, to.id, rel, next));
    if (next === "RELATED_TO") setAsked({ from, to, anyway: run });
    else void run();
  };
  // REQ-2281 rule 3: a PART_OF or RELATED_TO edge's alias, the name its entity edges are served
  // under; typed in place while editing, shown beside the type otherwise.
  const aliasCell = (edge: GlossaryEdge, from: number, to: number, side: "out" | "in") => {
    if (!ALIASED_EDGE_TYPES.includes(edge.rel_type)) return <Table.Td />;
    const alias = edge.alias ?? "";
    const testId = `glossary-edge-${side}-alias-${edge.term_id}`;
    if (canEdit && relEditMode && setGlossaryEdgeAlias)
      return (
        <Table.Td>
          <TextInput
            size="xs"
            w={170}
            value={alias}
            placeholder={edge.rel_type}
            aria-label={t("glossaryTab.edgeAliasLabel")}
            error={
              alias !== "" && !EDGE_ALIAS.test(alias) ? t("glossaryTab.edgeAliasFormat") : null
            }
            onChange={(e) =>
              void setGlossaryEdgeAlias(
                from,
                to,
                edge.rel_type,
                e.currentTarget.value === "" ? null : e.currentTarget.value,
              )
            }
            data-testid={testId}
          />
        </Table.Td>
      );
    return (
      <Table.Td>
        {alias !== "" && (
          <Code title={t("glossaryTab.edgeAliasLabel")} data-testid={testId}>
            {alias}
          </Code>
        )}
      </Table.Td>
    );
  };
  // REQ-2281 rule 2: a proposed edge is marked, with Confirm and Reject actions for a curator; a
  // confirmed edge shows nothing here.
  const statusCell = (edge: GlossaryEdge, from: number, to: number, side: "out" | "in") => {
    if (edge.status !== "proposed") return <Table.Td />;
    return (
      <Table.Td>
        <Group gap={6} wrap="nowrap">
          <Badge
            size="sm"
            variant="light"
            color="yellow"
            data-testid={`glossary-edge-${side}-proposed-${edge.term_id}-${edge.rel_type}`}
          >
            {t("glossaryTab.edgeProposed")}
          </Badge>
          {confirmGlossaryEdge && (
            <Button
              size="compact-xs"
              variant="light"
              onClick={() => void act(() => confirmGlossaryEdge(from, to, edge.rel_type))}
              data-testid={`glossary-edge-${side}-confirm-${edge.term_id}-${edge.rel_type}`}
            >
              {t("glossaryTab.confirmEdge")}
            </Button>
          )}
          {rejectGlossaryEdge && (
            <Button
              size="compact-xs"
              variant="subtle"
              color="red"
              onClick={() => void act(() => rejectGlossaryEdge(from, to, edge.rel_type))}
              data-testid={`glossary-edge-${side}-reject-${edge.term_id}-${edge.rel_type}`}
            >
              {t("glossaryTab.rejectEdge")}
            </Button>
          )}
        </Group>
      </Table.Td>
    );
  };
  // REQ-2281 rule 8: per pair of terms, the live count of uncovered table relationships, rolled up
  // from narrower terms, opening its list.
  const uncoveredWith = new Map(detail.uncovered.map((u) => [u.term_id, u]));
  const uncoveredCell = (termId: number, testId: string) => {
    const u = uncoveredWith.get(termId);
    return (
      <Table.Td>
        {u && (
          <Group gap={4} wrap="nowrap" title={t("glossaryTab.uncoveredLabel")}>
            <Text size="xs" c="dimmed">
              {t("glossaryTab.uncoveredShort")}
            </Text>
            <RelationshipListCount
              count={u.count}
              relationships={u.relationships}
              testId={testId}
            />
          </Group>
        )}
      </Table.Td>
    );
  };
  const edgeTerms = new Set([...detail.edges_out, ...detail.edges_in].map((e) => e.term_id));
  const uncoveredOnly = detail.uncovered.filter((u) => !edgeTerms.has(u.term_id));
  // A PART_OF or RELATED_TO edge from this term to itself (REQ-2281 rule 3) is listed once, as
  // outgoing.
  const edgesIn = detail.edges_in.filter((e) => e.term_id !== detail.id);
  // REQ-2367: the outgoing edges, the incoming ones and the uncovered terms are one table, drawn a
  // page at a time; the rejected edges are another.
  const listed: ListedEdge[] = [
    ...detail.edges_out.map((edge) => ({ side: "out" as const, edge })),
    ...edgesIn.map((edge) => ({ side: "in" as const, edge })),
    ...uncoveredOnly.map((u) => ({ side: "uncovered" as const, u })),
  ];
  const page = useListPage(listed, "glossary-relationships", {
    of: detail.id,
    open: refusedEdge && {
      key: refusedEdge,
      index: listed.findIndex(
        (r) =>
          r.side !== "uncovered" &&
          refusedEdge.edge ===
            (r.side === "out"
              ? edgeKey(detail.id, r.edge.term_id, r.edge.rel_type)
              : edgeKey(r.edge.term_id, detail.id, r.edge.rel_type)),
      ),
    },
  });
  // REQ-2281 (THE TABLES SAY HOW THEY CONNECT): what the data says is read, never edited.
  const fromData = relEditMode ? [] : detail.table_relationships;
  const outgoing = page.rows.flatMap((r) => (r.side === "out" ? [r.edge] : []));
  const incoming = page.rows.flatMap((r) => (r.side === "in" ? [r.edge] : []));
  const uncovered = page.rows.flatMap((r) => (r.side === "uncovered" ? [r.u] : []));
  const rejected = useListPage(detail.edges_rejected, "glossary-edges-rejected", { of: detail.id });
  // An edge just added is listed last among those of its direction: its page opens.
  const add = async (from: number, to: number, rel: GlossaryRelType, name?: string) => {
    await addGlossaryEdge(from, to, rel, name);
    page.showRow(
      from === detail.id ? detail.edges_out.length : detail.edges_out.length + edgesIn.length,
    );
  };
  const currentTermNode = (
    <Text size="sm" fw={500} data-testid="glossary-edge-add-current-term">
      {detail.name}
    </Text>
  );
  const pickedTermNode = (
    <Select
      label={t("glossaryTab.edgeTermLabel")}
      data={otherTermOptions}
      value={edgeTermId}
      onChange={(v) => {
        setEdgeTermId(v);
        askAdding(v, edgeRelType);
      }}
      searchable
      w={220}
      data-testid="glossary-edge-term-select"
    />
  );

  return (
    <>
      <Table
        withTableBorder={false}
        withRowBorders={false}
        verticalSpacing={4}
        horizontalSpacing="xs"
        style={{ width: "fit-content" }}
        data-testid="glossary-relationships-table"
      >
        <Table.Tbody>
          {outgoing.map((edge) => (
            <Table.Tr
              key={`out:${edge.term_id}:${edge.rel_type}`}
              data-testid={`glossary-edge-out-${edge.term_id}-${edge.rel_type}`}
            >
              {/* Read as {current term} {relationship} {connected term} (REQ-1590). First-column
                  name is fixed width and non-wrapping so the relationship and target columns stay
                  aligned across rows. */}
              <Table.Td style={{ width: 180, whiteSpace: "nowrap" }}>
                <Text size="sm">{labelOf(detail.id, detail.name, detail.domains)}</Text>
              </Table.Td>
              {/* The type is part of the edge's identity, so correcting it is a retype, not a
                  delete plus an add — the curator is fixing one statement about one pair of
                  terms. */}
              <Table.Td>
                {canEdit && relEditMode ? (
                  <Select
                    data={relTypeOptions}
                    renderOption={renderRelTypeOption}
                    comboboxProps={{ width: 340, position: "bottom-start" }}
                    value={edge.rel_type}
                    onChange={(next) =>
                      next &&
                      next !== edge.rel_type &&
                      retype(
                        self,
                        { id: edge.term_id, name: edge.name },
                        edge.rel_type,
                        next as GlossaryRelType,
                      )
                    }
                    size="xs"
                    w={190}
                    aria-label={t("glossaryTab.edgeRelLabel")}
                    data-testid={`glossary-edge-out-rel-${edge.term_id}`}
                  />
                ) : (
                  <Text size="sm" w={190}>
                    {relLabel(relTypeOptions, edge.rel_type)}
                  </Text>
                )}
              </Table.Td>
              {aliasCell(edge, detail.id, edge.term_id, "out")}
              <Table.Td>
                <Anchor
                  component="a"
                  href={detailHref("ontology", edge.term_id)}
                  size="sm"
                  onClick={(e) => {
                    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
                    e.preventDefault();
                    navigateToTerm(edge.term_id);
                  }}
                  data-testid={`glossary-edge-out-link-${edge.term_id}`}
                >
                  {labelOf(edge.term_id, edge.name, edge.domains)}
                </Anchor>
              </Table.Td>
              {statusCell(edge, detail.id, edge.term_id, "out")}
              {uncoveredCell(
                edge.term_id,
                `glossary-edge-out-uncovered-${edge.term_id}-${edge.rel_type}`,
              )}
              <Table.Td>
                {canEdit && relEditMode && (
                  <ActionIcon
                    variant="subtle"
                    color="red"
                    size="sm"
                    aria-label={t("glossaryTab.removeEdge")}
                    onClick={() =>
                      void act(() => removeGlossaryEdge(detail.id, edge.term_id, edge.rel_type))
                    }
                  >
                    <Trash2 size={13} />
                  </ActionIcon>
                )}
              </Table.Td>
            </Table.Tr>
          ))}
          {incoming.map((edge) => (
            <Table.Tr
              key={`in:${edge.term_id}:${edge.rel_type}`}
              data-testid={`glossary-edge-in-${edge.term_id}-${edge.rel_type}`}
            >
              {/* Read as {connected term} {relationship} {current term} (REQ-1590) — the stored
                  type is forward regardless of which term's page this is, so the picker and label
                  are the same relTypeOptions used for edges_out. */}
              <Table.Td style={{ width: 180, whiteSpace: "nowrap" }}>
                <Anchor
                  component="a"
                  href={detailHref("ontology", edge.term_id)}
                  size="sm"
                  onClick={(e) => {
                    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
                    e.preventDefault();
                    navigateToTerm(edge.term_id);
                  }}
                  data-testid={`glossary-edge-in-link-${edge.term_id}`}
                >
                  {labelOf(edge.term_id, edge.name, edge.domains)}
                </Anchor>
              </Table.Td>
              <Table.Td>
                {canEdit && relEditMode ? (
                  <Select
                    data={relTypeOptions}
                    renderOption={renderRelTypeOption}
                    comboboxProps={{ width: 340, position: "bottom-start" }}
                    value={edge.rel_type}
                    onChange={(next) =>
                      next &&
                      next !== edge.rel_type &&
                      retype(
                        { id: edge.term_id, name: edge.name },
                        self,
                        edge.rel_type,
                        next as GlossaryRelType,
                      )
                    }
                    size="xs"
                    w={190}
                    aria-label={t("glossaryTab.edgeRelLabel")}
                    data-testid={`glossary-edge-in-rel-${edge.term_id}`}
                  />
                ) : (
                  <Text size="sm" w={190}>
                    {relLabel(relTypeOptions, edge.rel_type)}
                  </Text>
                )}
              </Table.Td>
              {aliasCell(edge, edge.term_id, detail.id, "in")}
              <Table.Td>
                <Text size="sm">{labelOf(detail.id, detail.name, detail.domains)}</Text>
              </Table.Td>
              {statusCell(edge, edge.term_id, detail.id, "in")}
              {uncoveredCell(
                edge.term_id,
                `glossary-edge-in-uncovered-${edge.term_id}-${edge.rel_type}`,
              )}
              <Table.Td>
                {canEdit && relEditMode && (
                  <ActionIcon
                    variant="subtle"
                    color="red"
                    size="sm"
                    aria-label={t("glossaryTab.removeEdge")}
                    onClick={() =>
                      void act(() => removeGlossaryEdge(edge.term_id, detail.id, edge.rel_type))
                    }
                  >
                    <Trash2 size={13} />
                  </ActionIcon>
                )}
              </Table.Td>
            </Table.Tr>
          ))}
          {/* REQ-2281 rule 8: a term this one has uncovered table relationships with and no term
              edge to yet. */}
          {uncovered.map((u) => (
            <Table.Tr
              key={`uncovered:${u.term_id}`}
              data-testid={`glossary-uncovered-${u.term_id}`}
            >
              <Table.Td style={{ width: 180, whiteSpace: "nowrap" }}>
                <Text size="sm">{labelOf(detail.id, detail.name, detail.domains)}</Text>
              </Table.Td>
              <Table.Td>
                <Text size="sm" c="dimmed" w={190}>
                  {t("glossaryTab.noTermEdge")}
                </Text>
              </Table.Td>
              <Table.Td />
              <Table.Td>
                <Anchor
                  component="a"
                  href={detailHref("ontology", u.term_id)}
                  size="sm"
                  onClick={(e) => {
                    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
                    e.preventDefault();
                    navigateToTerm(u.term_id);
                  }}
                  data-testid={`glossary-uncovered-link-${u.term_id}`}
                >
                  {u.name}
                </Anchor>
              </Table.Td>
              <Table.Td />
              {uncoveredCell(u.term_id, `glossary-uncovered-count-${u.term_id}`)}
              <Table.Td />
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
      <ListPager state={page.state} />
      {listed.length === 0 && fromData.length === 0 && (
        <Text size="xs" c="dimmed">
          {t("glossaryTab.noEdges")}
        </Text>
      )}
      {fromData.length > 0 && (
        <TermTableRelationships
          termId={detail.id}
          relationships={fromData}
          navigateToTerm={navigateToTerm}
        />
      )}
      {/* REQ-2281 rule 2: the proposals a steward rejected, read nowhere else, each restorable to
          a proposal by a curator. */}
      {detail.edges_rejected.length > 0 && (
        <Stack gap={4} mt="xs" data-testid="glossary-edges-rejected">
          <Text size="xs" fw={500} c="dimmed">
            {t("glossaryTab.rejectedEdges")}
          </Text>
          <Table
            withTableBorder={false}
            withRowBorders={false}
            verticalSpacing={4}
            horizontalSpacing="xs"
            style={{ width: "fit-content" }}
          >
            <Table.Tbody>
              {rejected.rows.map((edge) => {
                const here = { id: detail.id, name: detail.name, domains: detail.domains };
                const there = { id: edge.term_id, name: edge.name, domains: edge.domains };
                const [from, to] = edge.direction === "out" ? [here, there] : [there, here];
                const key = `${edge.direction}-${edge.term_id}-${edge.rel_type}`;
                return (
                  <Table.Tr key={key} data-testid={`glossary-edge-rejected-${key}`}>
                    <Table.Td style={{ width: 180, whiteSpace: "nowrap" }}>
                      <Text size="sm" c="dimmed">
                        {labelOf(from.id, from.name, from.domains)}
                      </Text>
                    </Table.Td>
                    <Table.Td>
                      <Text size="sm" c="dimmed" w={190}>
                        {relLabel(relTypeOptions, edge.rel_type)}
                      </Text>
                    </Table.Td>
                    <Table.Td>
                      <Text size="sm" c="dimmed">
                        {labelOf(to.id, to.name, to.domains)}
                      </Text>
                    </Table.Td>
                    <Table.Td>
                      {restoreGlossaryEdge && (
                        <Button
                          size="compact-xs"
                          variant="light"
                          onClick={() =>
                            void act(() => restoreGlossaryEdge(from.id, to.id, edge.rel_type))
                          }
                          data-testid={`glossary-edge-restore-${key}`}
                        >
                          {t("glossaryTab.restoreEdge")}
                        </Button>
                      )}
                    </Table.Td>
                  </Table.Tr>
                );
              })}
            </Table.Tbody>
          </Table>
          <ListPager state={rejected.state} />
        </Stack>
      )}
      {canEdit && relEditMode && (
        <Group align="flex-end" gap="sm">
          {edgeFlipped ? pickedTermNode : currentTermNode}
          <Select
            label={t("glossaryTab.edgeRelLabel")}
            data={relTypeOptions}
            renderOption={renderRelTypeOption}
            comboboxProps={{ width: 340, position: "bottom-start" }}
            value={edgeRelType}
            onChange={(v) => {
              setEdgeRelType(v);
              askAdding(edgeTermId, v);
            }}
            w={180}
            data-testid="glossary-edge-rel-select"
          />
          {edgeFlipped ? currentTermNode : pickedTermNode}
          <Button
            variant="default"
            disabled={edgeTermId === null || edgeRelType === null}
            onClick={() =>
              void act(() =>
                add(
                  edgeFlipped ? Number(edgeTermId) : detail.id,
                  edgeFlipped ? detail.id : Number(edgeTermId),
                  edgeRelType as GlossaryRelType,
                ),
              )
            }
            data-testid="glossary-edge-add-btn"
          >
            {t("glossaryTab.addEdge")}
          </Button>
          <ActionIcon
            variant="subtle"
            aria-label={t("glossaryTab.flipEdgeLabel")}
            onClick={() => setEdgeFlipped((flipped) => !flipped)}
            data-testid="glossary-edge-flip-btn"
          >
            <ArrowLeftRight size={14} />
          </ActionIcon>
          {/* REQ-1387: how to choose a type that grounds, and what resolves a Related to. */}
          <GroundingGuideLink testId="glossary-edge-guide" />
        </Group>
      )}
      {asked && (
        <RelatedToDialog
          from={asked.from}
          to={asked.to}
          onCancel={() => {
            setAsked(null);
            setEdgeRelType(null);
          }}
          onAnyway={() => {
            const { anyway } = asked;
            setAsked(null);
            void anyway();
          }}
          onStart={(shape, name) => {
            setStarted({ from: asked.from, to: asked.to, shape, name });
            setAsked(null);
          }}
        />
      )}
      {started && newTerm && (
        <ShapeTermForm
          shape={started.shape}
          from={started.from}
          to={started.to}
          initialName={started.name}
          initialDomains={detail.domains.filter((d) =>
            newTerm.domainOptions.some((o) => o.value === d),
          )}
          domainOptions={newTerm.domainOptions}
          domainsEnabled={newTerm.domainsEnabled}
          onCreated={(created) => placeEdges(started, created)}
          onCancel={() => setStarted(null)}
        />
      )}
    </>
  );
}
