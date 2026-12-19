// Copyright (c) 2026 Kenneth Stott
// Canary: 0bc039bb-9408-4260-b9d8-5e9f26df781e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13 (amended 2026-12-19): a time is shown relative to now ("21h ago"), in the
// reader's language, with the exact time on hover. This is the one place the UI formats a time;
// relativeTimeGuard.test.ts fails a screen that formats one by hand.

import { Tooltip } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { exactTime, millis, relativeTime, type TimeValue } from "./timeWords";

interface RelativeTimeProps {
  value: TimeValue;
  testId?: string;
}

/** `value` relative to now, with the exact time on hover. */
export function RelativeTime({ value, testId }: RelativeTimeProps) {
  const { i18n } = useTranslation();
  const ms = millis(value);
  return (
    <Tooltip label={exactTime(ms, i18n.language)} withArrow openDelay={300}>
      <time
        dateTime={typeof value === "string" ? value : new Date(ms).toISOString()}
        data-testid={testId}
        style={{ whiteSpace: "nowrap" }}
      >
        {relativeTime(ms, i18n.language)}
      </time>
    </Tooltip>
  );
}
