// Copyright (c) 2026 Kenneth Stott
// Canary: d90f5b27-3a1e-4c68-8b74-2e6a9c1d5f30
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2371 (LOOKUP DRAWS DOTTED): the graph's key to a line style that means something: a dotted
// line is a lookup relationship. Drawn only while a lookup is on the canvas.

import { useTranslation } from "react-i18next";

export function EdgeKindLegend({ drawsLookup }: { drawsLookup: boolean }) {
  const { t } = useTranslation();
  if (!drawsLookup) return null;
  return (
    <div
      className="pg-legend gf-edge-legend"
      role="list"
      aria-label={t("graphFrame.edgeLegend")}
      data-testid="edge-kind-legend"
    >
      <span className="pg-legend-item" role="listitem" data-testid="edge-kind-legend-lookup">
        <svg width={22} height={8} aria-hidden="true">
          <line
            x1={1}
            y1={4}
            x2={21}
            y2={4}
            stroke="currentColor"
            strokeWidth={1.5}
            strokeLinecap="round"
            strokeDasharray="1 4"
          />
        </svg>
        {t("graphFrame.edgeLegendLookup")}
      </span>
    </div>
  );
}
