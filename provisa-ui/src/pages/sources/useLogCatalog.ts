// Copyright (c) 2026 Kenneth Stott
// Canary: c5908e2b-4f1d-4ab7-86e3-07d2f9a16b38
//
// This source code is licensed under the Business Source License 1.1

import { useEffect, useState } from "react";
import { fetchLogFormats, type LogFormat, type LogPreset } from "./logs";

export interface LogCatalog {
  formats: LogFormat[] | null;
  presets: LogPreset[];
  formatsError: string | null;
}

/** The formats and the presets the server knows. */
export function useLogCatalog(): LogCatalog {
  const [catalog, setCatalog] = useState<LogCatalog>({
    formats: null,
    presets: [],
    formatsError: null,
  });
  useEffect(() => {
    let live = true;
    fetchLogFormats().then(
      (found) => live && setCatalog({ ...found, formatsError: null }),
      (failed: Error) =>
        live && setCatalog({ formats: null, presets: [], formatsError: failed.message }),
    );
    return () => {
      live = false;
    };
  }, []);
  return catalog;
}
