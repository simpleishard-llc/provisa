// Copyright (c) 2026 Kenneth Stott
// Canary: ad79ee3a-3616-426d-bc31-5321297f13b8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import type { TextEmbedding } from "../../hooks/useTextEmbeddings";

const MINUTE = 60;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** REQ-2282: where a column's embedding stands, in the reader's words: the same ones on the
 * Scheduled Tasks page and on the table's own page. */
export function useEmbeddingWords() {
  const { t, i18n } = useTranslation();
  const locale = i18n.language;
  const number = (n: number, digits = 0) =>
    new Intl.NumberFormat(locale, { maximumFractionDigits: digits }).format(n);
  const unit = (value: number, name: string) =>
    new Intl.NumberFormat(locale, {
      style: "unit",
      unit: name,
      unitDisplay: "long",
      maximumFractionDigits: 0,
    }).format(value);

  const duration = (seconds: number) =>
    seconds < MINUTE
      ? unit(Math.max(1, seconds), "second")
      : seconds < HOUR
        ? unit(seconds / MINUTE, "minute")
        : seconds < DAY
          ? unit(seconds / HOUR, "hour")
          : unit(seconds / DAY, "day");

  /** "1,200 of 5,000 texts"; null before a first run has counted them. */
  const counted = (e: TextEmbedding) =>
    e.texts === null || e.embedded === null
      ? null
      : t("textEmbedding.counted", { embedded: number(e.embedded), texts: number(e.texts) });

  /** "120 texts a second", or a minute where fewer than one a second. */
  const rateOf = (perSecond: number) =>
    perSecond < 1
      ? t("textEmbedding.perMinute", { rate: number(perSecond * MINUTE, 1) })
      : t("textEmbedding.perSecond", { rate: number(perSecond, perSecond < 10 ? 1 : 0) });

  /** How fast a run under way goes and how long it has left, or how fast the last one went. */
  const pace = (e: TextEmbedding) => {
    if (e.perSecond === null) return null;
    const rate = rateOf(e.perSecond);
    return e.secondsLeft === null || e.secondsLeft === 0
      ? rate
      : t("textEmbedding.paceLeft", { rate, left: duration(e.secondsLeft) });
  };

  const refused = (e: TextEmbedding) =>
    e.refused === null || e.refused === 0
      ? null
      : t("textEmbedding.refused", { refused: number(e.refused) });

  const state = (e: TextEmbedding) => t(`textEmbedding.state.${e.state}`);

  const finishedAt = (e: TextEmbedding) =>
    e.finishedAt === null ? null : new Date(e.finishedAt).toLocaleString(locale);

  /** What the last finished run did; null before one has. */
  const changes = (e: TextEmbedding) =>
    e.added === null || e.changed === null || e.removed === null
      ? null
      : t("textEmbedding.changes", {
          added: number(e.added),
          changed: number(e.changed),
          removed: number(e.removed),
        });

  /** A model's service, with its address where it is the org's own. */
  const serviceOf = (name: string, host: string | null) =>
    host === null ? name : t("textEmbedding.serviceAt", { service: name, host });

  /** The model's service, with its address where it is the org's own. */
  const service = (e: TextEmbedding) =>
    e.service === null ? null : serviceOf(e.service, e.serviceHost);

  /** Why it stopped, or what keeps the column from being embedded; null where nothing does. */
  const problem = (e: TextEmbedding) =>
    e.state === "no_key" ? t("textEmbedding.needsKey") : e.error;

  return {
    counted,
    pace,
    refused,
    state,
    finishedAt,
    changes,
    service,
    problem,
    number,
    duration,
    rateOf,
    serviceOf,
  };
}
