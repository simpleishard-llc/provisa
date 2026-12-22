// Copyright (c) 2026 Kenneth Stott
// Canary: 32a37f56-844b-4805-9f6b-06ccbbe02078
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Group, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { QueryTiming } from "../query-timing";

/** REQ-2441: a run's time as the explorers show it: the browser's round trip, labelled as such,
 *  and the server's own prep, query, audit and stats times for that request beside it. */
function useQueryTimingWords(timing: QueryTiming): {
  roundTrip: string;
  server: string | null;
} {
  const { t } = useTranslation();
  const ms = (value: number) => value.toFixed(1);
  const server = timing.server;
  return {
    roundTrip: t("queryPage.roundTripMs", { ms: Math.round(timing.roundTripMs) }),
    server:
      server === null
        ? null
        : t("queryPage.serverPhasesMs", {
            prep: ms(server.prep_ms),
            query: ms(server.query_ms),
            audit: ms(server.audit_ms),
            stats: ms(server.stats_ms),
          }),
  };
}

/** REQ-2441: the last run's round trip and the server's phases for it, in the toolbar. */
export function RunTimings({ timing }: { timing: QueryTiming }) {
  const words = useQueryTimingWords(timing);
  return (
    <Group gap={8} ml="auto" wrap="nowrap" data-testid="query-timings">
      <Text className="query-elapsed" size="xs" data-testid="query-round-trip">
        {words.roundTrip}
      </Text>
      {words.server !== null && (
        <Text
          className="query-server-timings"
          size="xs"
          c="dimmed"
          data-testid="query-server-timings"
        >
          {words.server}
        </Text>
      )}
    </Group>
  );
}

/** REQ-2441: the same, written on one line after what it follows (the table view's row count). */
export function InlineRunTimings({ timing }: { timing: QueryTiming }) {
  const words = useQueryTimingWords(timing);
  return (
    <span className="response-table-elapsed">
      {" · "}
      {words.roundTrip}
      {words.server !== null && ` · ${words.server}`}
    </span>
  );
}
