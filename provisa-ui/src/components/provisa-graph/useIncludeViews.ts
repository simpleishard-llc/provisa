// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 4c55b552-80ae-4419-b613-8a0804f6ed0e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-17, VIEWS IN GRAPHS): whether the context graphs draw views as they
// are, or only where a view computes a value (useIncludeChoice).

import { useIncludeChoice } from "./useIncludeChoice";

export const useIncludeViews = (): [boolean, (include: boolean) => void] =>
  useIncludeChoice("graph.includeViews", "provisa:graph-include-views");
