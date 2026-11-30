// Copyright (c) 2026 Kenneth Stott
// Canary: 4a1d8f05-c3b7-4e29-9f60-2b7e5d0c8a13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 4: the one trace and span details dialog, drawn once by the shell and open while
// the URL names a trace or a span (`?telemetry=`). A results grid opens it by setting the
// parameter, so a page showing several grids still shows one dialog, and the link reopens it.

import { useDialogParam } from "../modal/useDialogParam";
import { TELEMETRY_PARAM, telemetryOfParam } from "./traceDetails";
import { TraceDetailsModal } from "./TraceDetailsModal";

export function TraceDetailsHost() {
  const dialog = useDialogParam(TELEMETRY_PARAM);
  const shown = telemetryOfParam(dialog.value);
  if (shown === null) return null;
  return <TraceDetailsModal kind={shown.kind} id={shown.id} onClose={() => dialog.close()} />;
}
