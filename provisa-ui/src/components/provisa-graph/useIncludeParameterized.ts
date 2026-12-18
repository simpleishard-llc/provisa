// Copyright (c) 2026 Kenneth Stott
// Canary: a6e0036d-3ee4-4942-904d-ec823cb4d0b2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-05, PARAMETERIZED TABLES IN GRAPHS): whether the context and data graphs
// draw parameterized tables (useIncludeChoice).

import { useIncludeChoice } from "./useIncludeChoice";

export const useIncludeParameterized = (): [boolean, (include: boolean) => void] =>
  useIncludeChoice("graph.includeParameterized", "provisa:graph-include-parameterized");
