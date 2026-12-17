// REQ-2174 (amended 2026-12-17, VIEWS IN GRAPHS): whether the context graphs draw views as they
// are, or only where a view computes a value (useIncludeChoice).

import { useIncludeChoice } from "./useIncludeChoice";

export const useIncludeViews = (): [boolean, (include: boolean) => void] =>
  useIncludeChoice("graph.includeViews", "provisa:graph-include-views");
