// Copyright (c) 2026 Kenneth Stott
// Canary: 1e7b3d58-a2c4-4f09-9d6e-5c8a0f4b2d71
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { Stack, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { EmbeddingEstimate } from "../../api/admin";
import { FormField } from "../../components/form/FormLayout";
import { useEmbeddingWords } from "../../components/embedding/useEmbeddingWords";
import { useReadEmbeddingEstimate } from "../../hooks/useReadEmbeddingEstimate";

/** Where the table being registered is read from. */
export interface EstimateWhere {
  sourceId: string;
  schemaName: string;
}

interface EmbeddingEstimateLineProps {
  where: EstimateWhere;
  table: string;
  /** Every column the person may tick: each is counted once, so a tick changes the sums at once. */
  candidates: string[];
  /** The columns ticked now. */
  ticked: string[];
  /** Whether the table is named: the form lists several. */
  named?: boolean;
}

type Read =
  | { state: "reading" }
  | { state: "read"; estimate: EmbeddingEstimate }
  | { state: "failed"; error: string };

/** REQ-2282 (amended 2026-12-12, ESTIMATE): what embedding the ticked columns of a table would
 * take: how many texts, about how long the first run takes, the cost when the model's price is set,
 * and the embedding service the text goes to. */
export function EmbeddingEstimateLine({
  where,
  table,
  candidates,
  ticked,
  named = false,
}: EmbeddingEstimateLineProps) {
  const { t, i18n } = useTranslation();
  const words = useEmbeddingWords();
  const readEstimate = useReadEmbeddingEstimate();
  const { sourceId, schemaName } = where;
  const asked = candidates.join("\n");
  // What was read, with the table and columns it was read for: a read of others is still reading.
  const key = [sourceId, schemaName, table, asked].join("\n");
  const [answer, setAnswer] = useState<{ key: string; read: Read } | null>(null);
  useEffect(() => {
    let live = true;
    const settle = (read: Read) => live && setAnswer({ key, read });
    readEstimate(sourceId, schemaName, table, asked.split("\n")).then(
      (estimate) => settle({ state: "read", estimate }),
      (e: unknown) =>
        settle({ state: "failed", error: e instanceof Error ? e.message : String(e) }),
    );
    return () => {
      live = false;
    };
  }, [readEstimate, sourceId, schemaName, table, asked, key]);
  const read: Read = answer?.key === key ? answer.read : { state: "reading" };

  const lines = ((): { text: string; testId: string; dimmed?: boolean }[] => {
    if (read.state === "reading")
      return [{ text: t("proseColumns.estimate.reading"), testId: "reading", dimmed: true }];
    if (read.state === "failed")
      return [{ text: t("proseColumns.estimate.failed", { error: read.error }), testId: "failed" }];
    const e = read.estimate;
    if (e.status === "no_model")
      return [{ text: t("proseColumns.estimate.noModel"), testId: "no-model" }];
    // Past no_model the org has a model, and its provider is the service.
    const service = words.serviceOf(e.service!, e.serviceHost);
    const sent = { text: t("proseColumns.estimate.service", { service }), testId: "service" };
    if (e.status === "not_read")
      return [{ text: t("proseColumns.estimate.notRead"), testId: "not-read" }, sent];
    const chosen = e.columns.filter((c) => ticked.includes(c.name));
    const texts = chosen.reduce((sum, c) => sum + c.texts, 0);
    const tokens = chosen.reduce((sum, c) => sum + c.tokens, 0);
    const atLeast = e.status === "more_than";
    const count =
      e.status === "estimated"
        ? t("proseColumns.estimate.textsEstimated", { texts: words.number(texts) })
        : atLeast
          ? t("proseColumns.estimate.textsMoreThan", {
              texts: words.number(texts),
              bound: words.number(e.bound!), // more_than states its bound
            })
          : t("proseColumns.estimate.texts", { texts: words.number(texts) });
    const perSecond = e.perSecond!; // a model's rate: measured, or the stated assumption
    const basis = e.rateMeasured
      ? t("proseColumns.estimate.rateMeasured", { model: e.model })
      : t("proseColumns.estimate.rateAssumed", { model: e.model });
    const time = t(atLeast ? "proseColumns.estimate.timeAtLeast" : "proseColumns.estimate.time", {
      duration: words.duration(texts / perSecond),
      rate: words.rateOf(perSecond),
      basis,
    });
    // Cents; an amount under a cent (a price a million tokens) to two significant digits.
    const usd = (n: number) =>
      new Intl.NumberFormat(
        i18n.language,
        n === 0 || n >= 0.01
          ? { style: "currency", currency: "USD" }
          : { style: "currency", currency: "USD", maximumSignificantDigits: 2 },
      ).format(n);
    const cost =
      e.pricePerMillionTokens === null
        ? t("proseColumns.estimate.noPrice", { model: e.model })
        : t(atLeast ? "proseColumns.estimate.costAtLeast" : "proseColumns.estimate.cost", {
            cost: usd((tokens * e.pricePerMillionTokens) / 1_000_000),
            tokens: words.number(tokens),
            price: usd(e.pricePerMillionTokens),
          });
    return [
      { text: count, testId: "texts" },
      { text: time, testId: "time", dimmed: !e.rateMeasured },
      { text: cost, testId: "cost" },
      sent,
    ];
  })();

  return (
    <FormField size="full" data-testid={`register-embed-estimate-${table}`}>
      <Stack gap={2}>
        {named && (
          <Text size="sm" fw={500}>
            {t("proseColumns.estimate.tableLabel", { table })}
          </Text>
        )}
        {lines.map((line) => (
          <Text
            key={line.testId}
            size="sm"
            c={line.dimmed ? "dimmed" : undefined}
            data-testid={`register-embed-estimate-${table}-${line.testId}`}
          >
            {line.text}
          </Text>
        ))}
      </Stack>
    </FormField>
  );
}
