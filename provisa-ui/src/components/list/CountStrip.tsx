// Copyright (c) 2026 Kenneth Stott
// Canary: 8b1d1b46-9bbd-48af-b2a1-101dd4d851fa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 12: the count strip above every management list. It always shows the total of the
// rows the list holds under its other narrowings (the search, the domains in view). A kind with a
// status shows one chip per status with its count; a click on a chip filters the list to that
// status, held in the URL (statusFilter.ts `useStatusFilter`) so a link shows the list as it was
// shared, and the filter is a narrowing like any other (`statusNarrowing`), so a detail it hides says why (rule 9).
// An optional trend line is a small SVG the strip draws itself: no chart library.
// A status no row has shows no chip, unless it is the one selected (REQ-2277, amended 2026-12-20:
// a selection is never hidden from under the reader); it comes back when its count rises.
// The strip sits on its filter box's line (FilterLine, amended 2026-12-22).
// countStripGuard holds every management list to it, filterLineGuard every strip to its line.

import { Chip, Group, Text } from "@mantine/core";
import type { MantineColor } from "@mantine/core";
import { useTranslation } from "react-i18next";

/** One status of a kind, as its chip shows it. */
export interface CountStripStatus {
  value: string;
  label: string;
  color?: MantineColor;
}

/** The status of a kind that has one: how a row's status is read, its statuses in order, and the
 *  one selected ("" for all). */
export interface CountStripStatusFilter<T> {
  of: (item: T) => string;
  values: readonly CountStripStatus[];
  active: string;
  onSelect: (status: string) => void;
}

export interface CountStripProps<T> {
  /** The rows the list holds under every narrowing but the status filter itself. */
  items: readonly T[];
  /** Only for a kind with a status. */
  status?: CountStripStatusFilter<T>;
  /** Earlier totals, oldest first; drawn as a line from two points up. */
  trend?: readonly number[];
  testId: string;
}

const TREND_W = 64;
const TREND_H = 16;

/** The trend line's points in a TREND_W × TREND_H box, the highest value at the top. */
function trendPoints(values: readonly number[]): string {
  const lo = Math.min(...values);
  const span = Math.max(...values) - lo;
  const step = TREND_W / (values.length - 1);
  return values
    .map((v, i) => {
      const y = span === 0 ? TREND_H / 2 : TREND_H - ((v - lo) / span) * TREND_H;
      return `${+(i * step).toFixed(2)},${+y.toFixed(2)}`;
    })
    .join(" ");
}

function Count({ n }: { n: number }) {
  return (
    <Text span fw={600} ml={6} fz="xs">
      {n}
    </Text>
  );
}

export function CountStrip<T>({ items, status, trend, testId }: CountStripProps<T>) {
  const { t } = useTranslation();
  const counts = new Map<string, number>();
  if (status)
    for (const item of items) {
      const s = status.of(item);
      counts.set(s, (counts.get(s) ?? 0) + 1);
    }
  return (
    <Group
      gap="xs"
      wrap="nowrap"
      className="count-strip"
      role="group"
      aria-label={t("countStrip.label")}
      data-testid={testId}
    >
      {status ? (
        <>
          <Chip
            size="xs"
            checked={status.active === ""}
            onChange={() => status.onSelect("")}
            data-status=""
            wrapperProps={{ "data-testid": `${testId}-total` }}
          >
            {t("countStrip.all")}
            <Count n={items.length} />
          </Chip>
          {status.values
            .filter((s) => (counts.get(s.value) ?? 0) > 0 || status.active === s.value)
            .map((s) => (
              <Chip
                key={s.value}
                size="xs"
                color={s.color}
                checked={status.active === s.value}
                onChange={() => status.onSelect(status.active === s.value ? "" : s.value)}
                data-status={s.value}
                wrapperProps={{ "data-testid": `${testId}-${s.value}` }}
              >
                {s.label}
                <Count n={counts.get(s.value) ?? 0} />
              </Chip>
            ))}
        </>
      ) : (
        <Text size="sm" c="dimmed" data-testid={`${testId}-total`}>
          {t("countStrip.all")}
          <Count n={items.length} />
        </Text>
      )}
      {trend && trend.length >= 2 && (
        <svg
          width={TREND_W}
          height={TREND_H}
          viewBox={`0 0 ${TREND_W} ${TREND_H}`}
          role="img"
          aria-label={t("countStrip.trend")}
          data-testid={`${testId}-trend`}
          style={{ overflow: "visible" }}
        >
          <polyline
            points={trendPoints(trend)}
            fill="none"
            stroke="currentColor"
            strokeWidth={1.5}
            strokeLinejoin="round"
          />
        </svg>
      )}
    </Group>
  );
}
