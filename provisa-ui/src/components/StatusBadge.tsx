// Copyright (c) 2026 Kenneth Stott
// Canary: 2038d2f0-fac6-4c74-8b88-182cd2b3009a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13 (row pattern): the one status badge every screen draws. A status is named by
// its page in its own words; its colour comes from its tone, so the same kind of state looks the
// same everywhere. A badge may carry a count (how many objects are in that status). The guard
// (__tests__/statusBadgeGuard.test.ts) fails a screen that draws a status as a raw Mantine Badge.

import { Badge } from "@mantine/core";
import { Tip } from "./Tip";

/** What a status means to the reader, which sets its colour. */
export type StatusTone = "ok" | "pending" | "warn" | "error" | "off" | "info";

const TONE_COLOUR: Readonly<Record<StatusTone, string>> = {
  ok: "green",
  pending: "yellow",
  warn: "orange",
  error: "red",
  off: "gray",
  info: "blue",
};

/** A status, named by ``label`` in its tone's colour; ``count``, where given, beside it; ``help``,
 * where given, behind it as a tip. ``status`` is the raw value, kept on the badge as data-status. */
export function StatusBadge({
  status,
  label,
  tone,
  count,
  help,
  testId,
}: {
  status: string;
  label: string;
  tone: StatusTone;
  count?: number;
  help?: string;
  testId?: string;
}) {
  const badge = (
    <Badge
      size="xs"
      variant="light"
      color={TONE_COLOUR[tone]}
      data-status={status}
      data-tone={tone}
      data-testid={testId}
    >
      {count === undefined ? (
        label
      ) : (
        <>
          <span data-count={count} style={{ fontWeight: 700 }}>
            {count}
          </span>{" "}
          {label}
        </>
      )}
    </Badge>
  );
  return help ? <Tip text={help}>{badge}</Tip> : badge;
}
