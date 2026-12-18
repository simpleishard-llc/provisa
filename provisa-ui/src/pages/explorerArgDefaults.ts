// Copyright (c) 2026 Kenneth Stott
// Canary: 9470db43-fd92-4553-aadf-b0e0be52d632
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-478: a root field's `sample` is a percentage in (0, 100]. The explorer fills a ticked argument
// with its type's default, 1.5 for a Float, which samples about one row in seventy and reads as an
// empty answer on a small table; `sample` takes 50 instead (maintainer 2026-12-15).
// @ts-expect-error -- CJS fork, no type declarations
import { defaultValue } from "graphiql-explorer";
import type { GraphQLArgument, GraphQLInputType, ValueNode } from "graphql";

/** The percentage the explorer fills a root field's `sample` argument with. */
export const EXPLORER_DEFAULT_SAMPLE_PERCENT = "50";

/** The value the explorer fills a ticked argument with: `sample` its percentage, every other
 *  argument its type's default. */
export function explorerDefaultArgValue(
  _parentField: unknown,
  arg: GraphQLArgument,
  argType: GraphQLInputType,
): ValueNode {
  if (arg.name === "sample")
    return { kind: "FloatValue", value: EXPLORER_DEFAULT_SAMPLE_PERCENT } as ValueNode;
  return defaultValue(argType) as ValueNode;
}
