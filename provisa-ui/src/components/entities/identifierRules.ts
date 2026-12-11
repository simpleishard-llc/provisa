// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 6658cb1c-ea2d-4730-945b-b0da0214d11a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): which identifier kinds have rules the requirement states (only lei
// and email_address: normalize.IDENTIFIER_KIND_RULES), which kinds a set of role choices compares,
// and the required-field state of the kinds whose rules the entity must declare.

import {
  IDENTIFIER_KIND_RULES,
  type GroundingRoleChoice,
} from "../../api/entities";
import { useRequiredFields } from "../form/useRequiredFields";
import { cleanChoice } from "./groundingChoice";

/** Whether the requirement states rules for identifier kind ``kind``. */
export const hasStatedRules = (kind: string) => Object.hasOwn(IDENTIFIER_KIND_RULES, kind);

/** The identifier kinds a set of grounding role choices compares, sorted. */
export function chosenKinds(choices: (GroundingRoleChoice | null)[]): string[] {
  return [
    ...new Set(
      choices.flatMap((c) => {
        if (c === null) return [];
        const clean = cleanChoice(c);
        return clean.role === "identifier" && clean.key_space !== null ? [clean.key_space] : [];
      }),
    ),
  ].sort();
}

/** The required-field state of the rules of ``kinds``: one field per kind the requirement states
 * no rules for, empty until a rule is picked. */
export function useKindRulesRequired(kinds: string[], rules: Record<string, string[]>) {
  return useRequiredFields<string>(
    Object.fromEntries(kinds.filter((k) => !hasStatedRules(k)).map((k) => [k, rules[k] ?? []])),
  );
}
