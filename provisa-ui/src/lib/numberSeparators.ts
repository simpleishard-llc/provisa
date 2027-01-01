// Copyright (c) 2026 Kenneth Stott
// Canary: b3f2ded1-fb29-4240-947a-3153e950c1e5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";

/** How a number input groups digits and marks decimals: the props Mantine's NumberInput takes. */
export interface NumberSeparators {
  thousandSeparator: string;
  decimalSeparator: string;
  allowedDecimalSeparators: string[];
  thousandsGroupStyle: "thousand" | "lakh";
}

/** The language's own digit-group and decimal separators, both from one place, so a number input
 * never gets a thousands separator whose default decimal separator is the same character (a
 * language that groups by a point marks decimals by a comma). Only the language's decimal
 * separator marks decimals: NumberInput otherwise takes both "." and "," as one, so a group
 * separator typed or pasted (12,345.5 in English, 12.345,5 in German) would become a decimal
 * point. Hindi groups in lakhs. */
export function numberSeparators(language: string): NumberSeparators {
  const parts = new Intl.NumberFormat(language).formatToParts(10000000.5);
  const of = (type: Intl.NumberFormatPartTypes): string => {
    const part = parts.find((p) => p.type === type);
    if (part === undefined) throw new Error(`${language} writes no ${type} separator`);
    return part.value;
  };
  // Lakh grouping writes ten million as 1,00,00,000: its integer groups after the first are two
  // digits wide.
  const groups = parts.filter((p) => p.type === "integer").map((p) => p.value.length);
  const decimalSeparator = of("decimal");
  return {
    thousandSeparator: of("group"),
    decimalSeparator,
    allowedDecimalSeparators: [decimalSeparator],
    thousandsGroupStyle: groups.length > 3 && groups[1] === 2 ? "lakh" : "thousand",
  };
}

/** The page language's separators for a number input: spread onto every NumberInput that groups. */
export function useNumberSeparators(): NumberSeparators {
  const { i18n } = useTranslation();
  return numberSeparators(i18n.language);
}
