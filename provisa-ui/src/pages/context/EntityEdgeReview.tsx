// Copyright (c) 2026 Kenneth Stott
// Canary: 5b1d7e94-2c63-4f08-a9e1-7d40c2b6f385
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import {
  Alert,
  Button,
  Code,
  Group,
  NumberInput,
  Stack,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import {
  acceptEdgeTypes,
  createEdgeType,
  fetchEdgeReview,
  fetchEdgeThresholds,
  rejectEdgeRelationships,
  reopenEdgeRelationship,
  saveEdgeThresholds,
  undoEdgeType,
  type EdgeReview,
  type EdgeReviewItem,
  type EdgeSignals,
  type EdgeThresholds,
} from "../../api/entityGraph";
import { EntityLink, EntityPageLink } from "../../components/EntityLink";
import { Select } from "../../components/Select";
import { FieldGroup, FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { ListActions, ListRow } from "../../components/list/ListTable";
import { PanelBody, PanelSection } from "../../components/list/PanelBody";
import { SortGroupTable } from "../../components/list/SortGroupTable";
import { useListSelection } from "../../components/list/listSelection";

/** A score as a whole percent, or null where none was given. */
const percentOf = (v: number | null): number | null =>
  v === null ? null : Number((v * 100).toFixed(0));

/** A long proposed type name (no spaces to break at) wraps inside its cell. */
const WRAP_NAME = { overflowWrap: "anywhere", whiteSpace: "normal" } as const;

const SIGNALS: (keyof EdgeSignals)[] = [
  "confidence",
  "domain_fit",
  "shape_fit",
  "resolution",
  "agreement",
];

/** The relationship a row names, linked to its form. */
function RelationshipCell({ item }: { item: EdgeReviewItem }) {
  return (
    <EntityLink
      kind="relationship"
      id={item.relationship_id}
      testId={`entity-review-relationship-${item.relationship_id}`}
    >
      {`${item.domain_id}.${item.table_name}.${item.source_column} → ${item.target_table_name}.${item.target_column}`}
    </EntityLink>
  );
}

function EntitiesCell({ item }: { item: EdgeReviewItem }) {
  return (
    <Text fz="sm">
      <EntityLink kind="entity" id={item.row_entity}>
        {item.row_entity}
      </EntityLink>
      {" → "}
      <EntityLink kind="entity" id={item.end_entity}>
        {item.end_entity}
      </EntityLink>
    </Text>
  );
}

/** The score, its signals as its title, or why there is none. */
function ScoreCell({ t, item }: { t: TFunction; item: EdgeReviewItem }) {
  if (item.guess_error !== null)
    return (
      <Text fz="sm" c="red" data-testid={`entity-review-error-${item.relationship_id}`}>
        {t("entityGraph.review.guessFailed", { error: item.guess_error })}
      </Text>
    );
  if (item.options.length === 0)
    return (
      <Text fz="sm" c="dimmed" data-testid={`entity-review-no-type-${item.relationship_id}`}>
        {t("entityGraph.review.noType")}
      </Text>
    );
  const score = percentOf(item.score);
  if (score === null)
    return (
      <Text fz="sm" c="dimmed" data-testid={`entity-review-unscored-${item.relationship_id}`}>
        {t("entityGraph.review.unscored")}
      </Text>
    );
  const signals = item.signals ?? ({} as Partial<EdgeSignals>);
  const title = SIGNALS.filter((k) => signals[k] !== null && signals[k] !== undefined)
    .map((k) => `${t(`entityGraph.review.signal.${k}`)}: ${percentOf(signals[k] ?? null)}%`)
    .join(", ");
  return (
    <Text fz="sm" title={title} data-testid={`entity-review-score-${item.relationship_id}`}>
      {`${score}%`}
    </Text>
  );
}

/**
 * REQ-2281 (amended 2026-12-01): the Entities page's Review tab, in relationship discovery's
 * layout. Each association relationship whose ends resolve to entities that several types, none,
 * or a type relating an entity to itself connect waits here with the model's guess and its hybrid
 * score, highest first; one below the org's floor is not listed. A steward picks a type per row
 * (the guess preselected) and accepts the rows selected in one step, or rejects them with a
 * reason. Where no type connects the entities the model proposes a new type's name and inverse
 * (REQ-2371, amended 2026-12-02), which a steward confirms. Below: the automatic applications (each undoable) and the rejected relationships (each
 * reopened). The thresholds are shown, set in the Settings tab.
 */
export function EntityEdgeReview() {
  const { t } = useTranslation();
  const [review, setReview] = useState<EdgeReview | null>(null);
  const [problem, setProblem] = useState("");
  const [message, setMessage] = useState("");
  const [chosen, setChosen] = useState<Record<string, string>>({});
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  const load = () =>
    fetchEdgeReview()
      .then((r) => {
        setReview(r);
        setChosen(
          Object.fromEntries(
            r.items
              .filter((i) => i.options.length > 0)
              .map((i) => [
                i.relationship_id,
                i.guess !== null && i.options.includes(i.guess) ? i.guess : i.options[0],
              ]),
          ),
        );
      })
      .catch((e) => setProblem(String(e)));
  useEffect(() => {
    void load();
  }, []);

  const items = useMemo(() => review?.items ?? [], [review]);
  const shownKeys = useMemo(() => items.map((i) => i.relationship_id), [items]);
  const selection = useListSelection(shownKeys);
  const selectedKeys = shownKeys.filter((k) => selection.selected.has(k));
  const acceptable = selectedKeys.filter((k) => chosen[k] !== undefined);

  const act = async (run: () => Promise<unknown>, done: string) => {
    setBusy(true);
    setProblem("");
    setMessage("");
    try {
      await run();
      selection.clear();
      setReason("");
      setMessage(done);
      await load();
    } catch (e) {
      setProblem(String(e));
    } finally {
      setBusy(false);
    }
  };

  /** REQ-2371 (amended 2026-12-02): a steward confirms the type the model proposed, its name and
   * inverse: it joins the list from the row's entity to the referenced one, and is accepted for
   * the relationship. */
  const confirmType = (r: EdgeReviewItem) => {
    const name = r.guess as string;
    return act(async () => {
      await createEdgeType({
        name,
        inverse_name: r.guess_inverse as string,
        from_entity: r.row_entity,
        to_entity: r.end_entity,
        hierarchical: false,
        transitive: false,
        description: null,
      });
      await acceptEdgeTypes({ [r.relationship_id]: name });
    }, t("entityGraph.review.typeConfirmed", { name }));
  };

  if (review === null) return problem ? <Alert color="red">{problem}</Alert> : null;
  const th = review.thresholds;

  return (
    <Stack gap="md" mt="md" data-testid="entity-review">
      {problem && <Alert color="red">{problem}</Alert>}
      {message && <Alert color="green">{message}</Alert>}
      <PanelSection
        title={t("entityGraph.review.title")}
        description={t("entityGraph.review.intro")}
        data-testid="entity-review-pending"
      >
        <Text fz="sm" c="dimmed" data-testid="entity-review-thresholds">
          {t("entityGraph.review.thresholdsLine", {
            auto: percentOf(th.auto_threshold),
            floor: percentOf(th.floor),
          })}
        </Text>
        {review.can_decide && selectedKeys.length > 0 && (
          <FormLayout data-testid="entity-review-bulk">
            <FormField size="medium">
              <TextInput
                label={t("entityGraph.review.reasonLabel")}
                placeholder={t("entityGraph.review.reasonPlaceholder")}
                value={reason}
                onChange={(e) => setReason(e.currentTarget.value)}
                data-testid="entity-review-reason"
              />
            </FormField>
            <Group gap="sm" role="toolbar">
              <Text fz="sm" fw={600}>
                {t("list.selectedCount", { count: selectedKeys.length })}
              </Text>
              <Button
                size="xs"
                disabled={busy || acceptable.length === 0}
                data-testid="entity-review-accept"
                onClick={() =>
                  act(
                    () =>
                      acceptEdgeTypes(Object.fromEntries(acceptable.map((k) => [k, chosen[k]]))),
                    t("entityGraph.review.accepted", { count: acceptable.length }),
                  )
                }
              >
                {t("entityGraph.review.accept", { count: acceptable.length })}
              </Button>
              <Button
                size="xs"
                variant="light"
                color="red"
                disabled={busy || reason.trim() === ""}
                data-testid="entity-review-reject"
                onClick={() =>
                  act(
                    () => rejectEdgeRelationships(selectedKeys, reason.trim()),
                    t("entityGraph.review.rejected", { count: selectedKeys.length }),
                  )
                }
              >
                {t("entityGraph.review.reject", { count: selectedKeys.length })}
              </Button>
            </Group>
          </FormLayout>
        )}
        <SortGroupTable
          testPrefix="entity-review"
          testId="entity-review-table"
          rows={items}
          selection={review.can_decide ? selection : undefined}
          initialSortCol="score"
          columns={[
            {
              key: "score",
              label: t("entityGraph.review.columnScore"),
              sortValue: (r) => -(r.score ?? -1),
            },
            {
              key: "relationship",
              label: t("entityGraph.review.columnRelationship"),
              sortValue: (r) => `${r.domain_id}.${r.table_name}.${r.source_column}`,
            },
            {
              key: "entities",
              label: t("entityGraph.review.columnEntities"),
              sortValue: (r) => `${r.row_entity} ${r.end_entity}`,
            },
            {
              key: "type",
              label: t("entityGraph.review.columnType"),
              sortValue: (r) => r.guess ?? "",
            },
          ]}
          headers={[
            { col: "score" },
            { col: "relationship" },
            { col: "entities" },
            { col: "type" },
          ]}
          colSpan={4}
          rowKey={(r) => r.relationship_id}
          empty={t("entityGraph.review.empty")}
          emptyTestId="entity-review-empty"
          render={(r) => (
            <ListRow
              key={r.relationship_id}
              itemKey={r.relationship_id}
              testId={`entity-review-item-${r.relationship_id}`}
            >
              <Table.Td>
                <ScoreCell t={t} item={r} />
              </Table.Td>
              <Table.Td>
                <RelationshipCell item={r} />
              </Table.Td>
              <Table.Td>
                <EntitiesCell item={r} />
              </Table.Td>
              <Table.Td>
                {r.options.length > 0 ? (
                  <Select
                    size="xs"
                    aria-label={t("entityGraph.review.typeLabel", { id: r.relationship_id })}
                    data={r.options.map((o) => ({ value: o, label: o }))}
                    value={chosen[r.relationship_id] ?? null}
                    allowDeselect={false}
                    disabled={!review.can_decide}
                    onChange={(v) => v && setChosen((c) => ({ ...c, [r.relationship_id]: v }))}
                    data-testid={`entity-review-type-${r.relationship_id}`}
                  />
                ) : (
                  <Stack gap={4} align="flex-start">
                    {r.guess !== null && (
                      <Code
                        style={WRAP_NAME}
                        title={r.guess}
                        data-testid={`entity-review-guess-${r.relationship_id}`}
                      >
                        {r.guess}
                      </Code>
                    )}
                    {r.guess !== null && r.guess_inverse !== null && (
                      <Text fz="xs" c="dimmed" style={WRAP_NAME}>
                        {t("entityGraph.review.inverse")}{" "}
                        <Code
                          style={WRAP_NAME}
                          data-testid={`entity-review-guess-inverse-${r.relationship_id}`}
                        >
                          {r.guess_inverse}
                        </Code>
                      </Text>
                    )}
                    <Group gap="xs">
                      {r.guess !== null && r.guess_inverse !== null && review.can_decide && (
                        <Button
                          size="compact-xs"
                          variant="light"
                          disabled={busy}
                          data-testid={`entity-review-confirm-type-${r.relationship_id}`}
                          onClick={() => confirmType(r)}
                        >
                          {t("entityGraph.review.confirmType")}
                        </Button>
                      )}
                      <Text fz="sm">
                        <EntityPageLink
                          href="/context/entities?tab=types"
                          testId={`entity-review-add-type-${r.relationship_id}`}
                        >
                          {t("entityGraph.review.addType")}
                        </EntityPageLink>
                      </Text>
                    </Group>
                  </Stack>
                )}
              </Table.Td>
            </ListRow>
          )}
        />
      </PanelSection>
      <PanelSection
        title={t("entityGraph.review.appliedTitle")}
        description={t("entityGraph.review.appliedIntro")}
        data-testid="entity-review-applied"
      >
        <DecidedTable
          rows={review.applied}
          prefix="entity-review-applied"
          empty={t("entityGraph.review.appliedEmpty")}
          action={
            review.can_decide
              ? {
                  label: t("entityGraph.review.undo"),
                  testId: "entity-review-undo",
                  run: (id) => act(() => undoEdgeType(id), t("entityGraph.review.undone")),
                }
              : null
          }
        />
      </PanelSection>
      <PanelSection
        title={t("entityGraph.review.rejectedTitle")}
        data-testid="entity-review-rejected"
      >
        <DecidedTable
          rows={review.rejected}
          prefix="entity-review-rejected"
          empty={t("entityGraph.review.rejectedEmpty")}
          action={
            review.can_decide
              ? {
                  label: t("entityGraph.review.reopen"),
                  testId: "entity-review-reopen",
                  run: (id) =>
                    act(() => reopenEdgeRelationship(id), t("entityGraph.review.reopened")),
                }
              : null
          }
        />
      </PanelSection>
      {review.hidden_count > 0 && (
        <Text fz="xs" c="dimmed" data-testid="entity-review-hidden">
          {t("entityGraph.review.hidden", { count: review.hidden_count })}
        </Text>
      )}
    </Stack>
  );
}

function DecidedTable({
  rows,
  prefix,
  empty,
  action,
}: {
  rows: EdgeReviewItem[];
  prefix: string;
  empty: string;
  action: { label: string; testId: string; run: (id: string) => void } | null;
}) {
  const { t } = useTranslation();
  return (
    <SortGroupTable
      testPrefix={prefix}
      testId={`${prefix}-table`}
      rows={rows}
      columns={[
        {
          key: "relationship",
          label: t("entityGraph.review.columnRelationship"),
          sortValue: (r) => r.relationship_id,
        },
        {
          key: "type",
          label: t("entityGraph.review.columnType"),
          sortValue: (r) => r.edge_type ?? r.reason ?? "",
        },
        {
          key: "score",
          label: t("entityGraph.review.columnScore"),
          sortValue: (r) => r.score ?? 0,
        },
      ]}
      headers={[{ col: "relationship" }, { col: "type" }, { col: "score" }, ""]}
      colSpan={4}
      rowKey={(r) => r.relationship_id}
      empty={empty}
      emptyTestId={`${prefix}-empty`}
      render={(r) => (
        <ListRow key={r.relationship_id} testId={`${prefix}-${r.relationship_id}`}>
          <Table.Td>
            <RelationshipCell item={r} />
          </Table.Td>
          <Table.Td>
            {r.edge_type !== null ? <Code>{r.edge_type}</Code> : <Text fz="sm">{r.reason}</Text>}
          </Table.Td>
          <Table.Td>
            <Text fz="sm">{r.score === null ? "" : `${percentOf(r.score)}%`}</Text>
          </Table.Td>
          <ListActions>
            {action && (
              <Button
                size="compact-xs"
                variant="subtle"
                data-testid={`${action.testId}-${r.relationship_id}`}
                onClick={() => action.run(r.relationship_id)}
              >
                {action.label}
              </Button>
            )}
          </ListActions>
        </ListRow>
      )}
    />
  );
}

/**
 * REQ-2281 (amended 2026-12-01): the Settings tab's thresholds of the entity relationship review,
 * an org setting: a guess scoring at or above the auto threshold is applied (logged, undoable),
 * one below the floor is not proposed. Read by anyone reaching the Entities domain, saved by the
 * org's administrators.
 */
export function EdgeThresholdsForm() {
  const { t } = useTranslation();
  const [held, setHeld] = useState<EdgeThresholds | null>(null);
  const [auto, setAuto] = useState<number | string>(0);
  const [floor, setFloor] = useState<number | string>(0);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const take = (th: EdgeThresholds) => {
    setHeld(th);
    setAuto(percentOf(th.auto_threshold) ?? 0);
    setFloor(percentOf(th.floor) ?? 0);
  };
  useEffect(() => {
    fetchEdgeThresholds()
      .then(take)
      .catch((e) => setProblem(String(e)));
  }, []);
  const save = async () => {
    setSaving(true);
    setProblem(null);
    setSaved(false);
    try {
      take(
        await saveEdgeThresholds({
          auto_threshold: Number(auto) / 100,
          floor: Number(floor) / 100,
        }),
      );
      setSaved(true);
    } catch (e) {
      setProblem(String(e));
    } finally {
      setSaving(false);
    }
  };
  if (held === null) return problem ? <Alert color="red">{problem}</Alert> : null;
  const readOnly = !held.can_edit;
  return (
    <PanelBody data-testid="entity-thresholds">
      <PanelSection
        title={t("entityGraph.thresholds.title")}
        description={t("entityGraph.thresholds.intro")}
      >
        <FormLayout>
          <FieldGroup>
            <FormField size="short" hint={t("entityGraph.thresholds.autoHelp")}>
              <NumberInput
                label={t("entityGraph.thresholds.autoLabel")}
                min={0}
                max={100}
                suffix="%"
                allowDecimal={false}
                value={auto}
                disabled={readOnly}
                onChange={setAuto}
                data-testid="entity-thresholds-auto"
              />
            </FormField>
            <FormField size="short" hint={t("entityGraph.thresholds.floorHelp")}>
              <NumberInput
                label={t("entityGraph.thresholds.floorLabel")}
                min={0}
                max={100}
                suffix="%"
                allowDecimal={false}
                value={floor}
                disabled={readOnly}
                onChange={setFloor}
                data-testid="entity-thresholds-floor"
              />
            </FormField>
          </FieldGroup>
        </FormLayout>
      </PanelSection>
      {saved && (
        <Alert color="green" data-testid="entity-thresholds-saved">
          {t("entityGraph.thresholds.saved")}
        </Alert>
      )}
      <FormLayout>
        {!readOnly && (
          <FormFooter
            onSave={save}
            saving={saving}
            problem={problem ?? undefined}
            saveProps={{ "data-testid": "entity-thresholds-save" }}
          />
        )}
      </FormLayout>
    </PanelBody>
  );
}
