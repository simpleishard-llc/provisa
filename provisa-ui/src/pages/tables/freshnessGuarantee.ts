// Copyright (c) 2026 Kenneth Stott
// Canary: 7ff551f1-99c3-4804-a77f-22bc2f539c76
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { TFunction } from "i18next";
import type { RegisteredTable, Source } from "../../types/admin";

/** The change signals a read can check a copy's freshness by; a pushed change has no such check. */
const READ_TIME_SIGNALS = new Set(["ttl", "probe", "ttl_probe"]);

/** The table's own guarantee, else what its source's setting gives it, as a line of text. */
export function freshnessGuaranteeText(
  t: TFunction,
  own: boolean | null,
  source: Source | undefined,
): string {
  if (own !== null) return t(own ? "landingScope.guaranteeOn" : "landingScope.guaranteeOff");
  return t(
    source?.freshnessGate === true
      ? "landingScope.guaranteeSourceOn"
      : "landingScope.guaranteeSourceOff",
  );
}

/** Whether the setting is offered: it does something for the table's change signal, or the table
 *  states a value of its own, which must be seen to be changed. */
export function offersFreshnessGuarantee(
  table: Pick<RegisteredTable, "changeSignal" | "freshnessGate">,
  source: Source | undefined,
): boolean {
  const signal = table.changeSignal ?? source?.changeSignal;
  return (signal != null && READ_TIME_SIGNALS.has(signal)) || table.freshnessGate != null;
}
