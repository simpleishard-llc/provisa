// Copyright (c) 2027 Kenneth Stott
// Canary: be8d31cd-508a-4cab-968d-d8151c6da946
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { EVERYONES_CHOICES, fetchQueryChoices, type QueryChoice } from "../api/queryChoices";

/** REQ-603: the choice a question box is set to, API until it is changed, and those its role has.
 *  A role without the choice made under another is asked with SQL / Cypher, which the server
 *  answers it with too. `onError` is told why the choices could not be read. */
export function useQueryChoice(role: string | null, onError: (reason: string) => void) {
  const [chosen, setChosen] = useState<QueryChoice>("api");
  const [read, setRead] = useState<{ role: string; options: QueryChoice[] } | null>(null);
  useEffect(() => {
    if (!role) return undefined;
    let current = true;
    fetchQueryChoices(role).then(
      (options) => {
        if (current) setRead({ role, options });
      },
      (e: unknown) => {
        if (current) onError(e instanceof Error ? e.message : String(e));
      },
    );
    return () => {
      current = false;
    };
  }, [role, onError]);
  const options = read !== null && read.role === role ? read.options : EVERYONES_CHOICES;
  const value: QueryChoice = options.includes(chosen) ? chosen : "sql_cypher";
  return { value, options, onChange: setChosen };
}
