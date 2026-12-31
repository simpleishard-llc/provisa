// Copyright (c) 2026 Kenneth Stott
// Canary: b1f6d20e-47a9-4c3b-9e58-d07c2a61f9b4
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
import { Alert, Button, Group, Stack, Table, Text, TextInput } from "@mantine/core";
import { PageLoading } from "../../components/PageLoading";
import {
  acceptAliases,
  declineAliases,
  fetchAliasReview,
  type AliasOption,
  type AliasReview,
  type AliasSuggestion,
} from "../../api/entities";
import { EntityLink } from "../../components/EntityLink";
import { Select } from "../../components/Select";
import { useRequiredFields } from "../../components/form/useRequiredFields";
import { FormField, FormLayout } from "../../components/form/FormLayout";
import { ListRow } from "../../components/list/ListTable";
import { PanelSection } from "../../components/list/PanelBody";
import { SortGroupTable } from "../../components/list/SortGroupTable";
import { useListSelection } from "../../components/list/listSelection";
import { notifySuccess } from "../../lib/notifySuccess";

const percentOf = (v: number) => Math.round(v * 100);

/** A suggestion's identity: one name of one entity. */
const keyOf = (s: AliasSuggestion) => JSON.stringify([s.entity, s.alias]);

/** The signals behind a score, as its title. */
const signalsText = (t: TFunction, option: AliasOption) =>
  Object.entries(option.signals)
    .map(([name, v]) => `${t(`entitiesPage.aliasReview.signal.${name}`)}: ${percentOf(v)}%`)
    .join(", ");

/** Each place a name was seen: the column's address with what found it there, or text. */
const seenText = (t: TFunction, s: AliasSuggestion) =>
  s.seen
    .map((at) =>
      at.kind === "mention"
        ? t("entitiesPage.aliasReview.seen.mention")
        : t(`entitiesPage.aliasReview.seen.${at.kind}`, {
            column: `${at.domain_id}.${at.table_name}.${at.column_name}`,
          }),
    )
    .join("; ");

/**
 * REQ-2281 rule 12: the Entities page's Alias review tab. Each name that may be another name of an
 * entity (a fuzzy-match candidate, a name found in text near a canonical one, an alias its columns
 * map to two names) waits here with its hybrid score, highest first, and the canonical name it
 * would stand for, picked where there are several. A steward accepts the rows selected, making
 * each an alias, or declines them with a reason, making each a name that never matches. Nothing is
 * applied before that.
 */
export function EntityAliasReview() {
  const { t } = useTranslation();
  const [review, setReview] = useState<AliasReview | null>(null);
  const [problem, setProblem] = useState("");
  const [picked, setPicked] = useState<Record<string, string>>({});
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const required = useRequiredFields({ reason });

  const load = () =>
    fetchAliasReview()
      .then((r) => {
        setReview(r);
        setPicked({});
      })
      .catch((e) => setProblem(String(e)));
  useEffect(() => {
    void load();
  }, []);

  const items = useMemo(() => review?.suggestions ?? [], [review]);
  const position = useMemo(() => new Map(items.map((s, n) => [keyOf(s), n])), [items]);
  const keys = useMemo(() => items.map(keyOf), [items]);
  const selection = useListSelection(keys);
  const selected = items.filter((s) => selection.selected.has(keyOf(s)));
  // The best-scored canonical name until the steward picks another.
  const optionOf = (s: AliasSuggestion): AliasOption =>
    s.options.find((o) => o.canonical === picked[keyOf(s)]) ?? s.options[0];

  const act = async (run: () => Promise<unknown>, done: string) => {
    setBusy(true);
    setProblem("");
    try {
      await run();
      selection.clear();
      setReason("");
      notifySuccess(done);
      await load();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const alert = problem && (
    <Alert color="red" data-testid="entity-alias-review-problem">
      {problem}
    </Alert>
  );
  if (review === null) return alert || <PageLoading message={t("entitiesPage.loading")} />;

  return (
    <Stack gap="md" mt="md" className="page-aux" data-testid="entity-alias-review">
      {alert}
      <PanelSection
        title={t("entitiesPage.aliasReview.title")}
        help={{ text: t("entitiesPage.aliasReview.help"), docs: "ontology/#alias-suggestions" }}
      >
        {!review.can_decide ? (
          <Text fz="sm" data-testid="entity-alias-review-readonly">
            {t("entitiesPage.aliasReview.stewardsOnly")}
          </Text>
        ) : (
          <>
            {selected.length > 0 && (
              <FormLayout data-testid="entity-alias-review-bulk">
                <FormField size="medium">
                  <TextInput
                    label={t("entitiesPage.aliasReview.reasonLabel")}
                    {...required.field("reason")}
                    value={reason}
                    onChange={(e) => setReason(e.currentTarget.value)}
                    data-testid="entity-alias-review-reason"
                  />
                </FormField>
                <Group gap="sm" role="toolbar">
                  <Text fz="sm" fw={600}>
                    {t("list.selectedCount", { count: selected.length })}
                  </Text>
                  <Button
                    data-changes="true"
                    size="xs"
                    disabled={busy}
                    data-testid="entity-alias-review-accept"
                    onClick={() =>
                      void act(
                        () =>
                          acceptAliases(
                            selected.map((s) => ({
                              entity: s.entity,
                              alias: s.alias,
                              canonical: optionOf(s).canonical,
                            })),
                          ),
                        t("entitiesPage.aliasReview.accepted", { count: selected.length }),
                      )
                    }
                  >
                    {t("entitiesPage.aliasReview.accept", { count: selected.length })}
                  </Button>
                  <Button
                    data-changes="true"
                    size="xs"
                    variant="light"
                    color="red"
                    disabled={busy}
                    data-testid="entity-alias-review-decline"
                    onClick={() => {
                      if (!required.validate()) return;
                      void act(
                        () =>
                          declineAliases(
                            selected.map((s) => ({ entity: s.entity, alias: s.alias })),
                            reason.trim(),
                          ),
                        t("entitiesPage.aliasReview.declined", { count: selected.length }),
                      );
                    }}
                  >
                    {t("entitiesPage.aliasReview.decline", { count: selected.length })}
                  </Button>
                </Group>
              </FormLayout>
            )}
            <SortGroupTable
              testPrefix="entity-alias-review"
              testId="entity-alias-review-table"
              rows={items}
              selection={selection}
              initialSortCol="score"
              columns={[
                {
                  key: "score",
                  label: t("entitiesPage.aliasReview.columnScore"),
                  sortValue: (s) => -optionOf(s).score,
                },
                {
                  key: "alias",
                  label: t("entitiesPage.aliasReview.columnAlias"),
                  sortValue: (s) => s.alias,
                },
                {
                  key: "canonical",
                  label: t("entitiesPage.aliasReview.columnCanonical"),
                  sortValue: (s) => optionOf(s).canonical,
                },
                {
                  key: "entity",
                  label: t("entitiesPage.panelLabel"),
                  sortValue: (s) => s.entity,
                },
                {
                  key: "seen",
                  label: t("entitiesPage.aliasReview.columnSeen"),
                  sortValue: (s) => seenText(t, s),
                },
              ]}
              headers={[
                { col: "score" },
                { col: "alias" },
                { col: "canonical" },
                { col: "entity" },
                { col: "seen" },
              ]}
              colSpan={5}
              rowKey={keyOf}
              empty={t("entitiesPage.aliasReview.empty")}
              emptyTestId="entity-alias-review-empty"
              render={(s) => {
                const key = keyOf(s);
                const n = position.get(key);
                const option = optionOf(s);
                return (
                  <ListRow key={key} itemKey={key} testId={`entity-alias-review-item-${n}`}>
                    <Table.Td>
                      <Text
                        fz="sm"
                        title={signalsText(t, option)}
                        data-testid={`entity-alias-review-score-${n}`}
                      >
                        {`${percentOf(option.score)}%`}
                      </Text>
                    </Table.Td>
                    <Table.Td>{s.alias}</Table.Td>
                    <Table.Td data-testid={`entity-alias-review-canonical-${n}`}>
                      {s.options.length > 1 ? (
                        <Select
                          size="xs"
                          aria-label={t("entitiesPage.aliasReview.canonicalFor", {
                            alias: s.alias,
                          })}
                          data={s.options.map((o) => ({
                            value: o.canonical,
                            label: `${o.canonical} (${percentOf(o.score)}%)`,
                          }))}
                          value={option.canonical}
                          allowDeselect={false}
                          onChange={(v) => v && setPicked((p) => ({ ...p, [key]: v }))}
                        />
                      ) : (
                        option.canonical
                      )}
                    </Table.Td>
                    <Table.Td>
                      <EntityLink kind="entity" id={s.entity}>
                        {s.entity}
                      </EntityLink>
                    </Table.Td>
                    <Table.Td>
                      <Text fz="sm" data-testid={`entity-alias-review-seen-${n}`}>
                        {seenText(t, s)}
                      </Text>
                    </Table.Td>
                  </ListRow>
                );
              }}
            />
            {review.hidden_count > 0 && (
              <Text fz="xs" c="dimmed" data-testid="entity-alias-review-hidden">
                {t("entitiesPage.aliasReview.hidden", { count: review.hidden_count })}
              </Text>
            )}
          </>
        )}
      </PanelSection>
    </Stack>
  );
}
