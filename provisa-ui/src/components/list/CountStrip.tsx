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
// A flag pill (To review), after the statuses and set apart from them, is switched on and off by
// itself and combines with the status chosen; like a status it is not drawn at zero unless it is on
// (REQ-2277, amended 2026-12-24, ONE FILTER, THEN PILLS).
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
 *  one selected ("" for all), or several where a link or a kept choice names them. */
export interface CountStripStatusFilter<T> {
  of: (item: T) => string;
  values: readonly CountStripStatus[];
  active: string | readonly string[];
  onSelect: (status: string) => void;
}

/** A pill switched on and off by itself, beside whichever status is chosen. */
export interface CountStripFlag {
  /** Names the pill in its test id. */
  name: string;
  label: string;
  /** The rows the list shows with it on, under every other narrowing. */
  count: number;
  on: boolean;
  onChange: (on: boolean) => void;
}

export interface CountStripProps<T> {
  /** The rows the list holds under every narrowing but the status filter itself. */
  items: readonly T[];
  /** Only for a kind with a status. */
  status?: CountStripStatusFilter<T>;
  flag?: CountStripFlag;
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

export function CountStrip<T>({ items, status, flag, trend, testId }: CountStripProps<T>) {
  const { t } = useTranslation();
  const counts = new Map<string, number>();
  if (status)
    for (const item of items) {
      const s = status.of(item);
      counts.set(s, (counts.get(s) ?? 0) + 1);
    }
  const active = status === undefined ? [] : [status.active].flat().filter((s) => s !== "");
  /** Whether `s` is the one status chosen: a click on it then clears it. */
  const only = (s: string) => active.length === 1 && active[0] === s;
  return (
    <Group
      gap="xs"
      wrap="wrap"
      className="count-strip"
      role="group"
      aria-label={t("countStrip.label")}
      data-testid={testId}
    >
      {status ? (
        <>
          <Chip
            size="xs"
            checked={active.length === 0}
            onChange={() => status.onSelect("")}
            data-status=""
            wrapperProps={{ "data-testid": `${testId}-total` }}
          >
            {t("countStrip.all")}
            <Count n={items.length} />
          </Chip>
          {status.values
            .filter((s) => (counts.get(s.value) ?? 0) > 0 || active.includes(s.value))
            .map((s) => (
              <Chip
                key={s.value}
                size="xs"
                color={s.color}
                checked={active.includes(s.value)}
                onChange={() => status.onSelect(only(s.value) ? "" : s.value)}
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
      {flag && (flag.count > 0 || flag.on) && (
        <Chip
          size="xs"
          checked={flag.on}
          onChange={flag.onChange}
          wrapperProps={{
            "data-testid": `${testId}-${flag.name}`,
            style: { marginInlineStart: "0.5rem" },
          }}
        >
          {flag.label}
          <Count n={flag.count} />
        </Chip>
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
