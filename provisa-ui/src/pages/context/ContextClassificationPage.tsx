// Copyright (c) 2026 Kenneth Stott
// Canary: 06c86f89-820b-46d2-b78e-9f667ba9fd99
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { ClassificationKindsTab } from "../../components/admin/ClassificationKindsTab";

/** REQ-2259: the Classification page of the Context group -- the kinds and where each was
 * detected. REQ-2147 (amended 2026-11-25): a holder of sensitive_data adds a custom kind here
 * ("+ Kind") and changes or deletes one in its panel (?kind=<id>); decisions are made in the table
 * editor. ClassificationKindsTab draws the page's header (its filter and actions, no title), list
 * and panel. */
export function ContextClassificationPage() {
  return (
    <div className="page page-sticky-head">
      <ClassificationKindsTab detections />
    </div>
  );
}
