// Copyright (c) 2026 Kenneth Stott
// Canary: 4e9980d5-c37f-4abc-8c51-d4d733024fff
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { RelForm } from "./relationship-types";

/** What the add and edit forms save for a relationship. */
export function relationshipInput(form: RelForm) {
  const toTable = form.targetType === "table";
  const computed = form.targetType === "function";
  return {
    id: form.id,
    sourceTableId: form.sourceTableId,
    targetTableId: toTable ? form.targetTableId : "",
    sourceColumn: form.sourceColumn,
    targetColumn: toTable ? form.targetColumn : "",
    cardinality: computed ? "one-to-many" : form.cardinality,
    materialize: form.materialize,
    refreshInterval: parseInt(form.refreshInterval) || 300,
    targetFunctionName: computed ? form.targetFunctionName : null,
    functionArg: computed ? form.functionArg : null,
    alias: form.alias || null,
    graphqlAlias: form.graphqlAlias || null,
    disableCypher: form.disableCypher,
    sameEntity: form.sameEntity,
    // REQ-2371: a picked kind confirms it; none picked takes the suggested or stored kind.
    relationKind: form.relationKind || null,
    // REQ-1586: the junction declaration saves with the edge.
    viaTable: form.viaTable,
    viaSourceColumn: form.viaSourceColumn,
    viaTargetColumn: form.viaTargetColumn,
    viaTypeColumn: form.viaTypeColumn || null,
    viaTypeValue: form.viaTypeValue || null,
    viaLabelSource: form.viaLabelSource,
    // REQ-2099: the parameters the edge feeds save with it.
    parameters: form.parameters,
  };
}
