// Copyright (c) 2026 Kenneth Stott
// Canary: f9ad14e0-78e2-416b-bac5-b48b4ba9e7ed
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { describe, expect, it } from "vitest";
import { supportedLngs } from "../../i18n";
import { numberSeparators } from "../numberSeparators";

describe.each([...supportedLngs])("numberSeparators in %s", (language) => {
  it("gives a number input the language's own two separators, never the same one", () => {
    const parts = new Intl.NumberFormat(language).formatToParts(10000000.5);
    const of = (type: string) => parts.find((p) => p.type === type)?.value;
    const { thousandSeparator, decimalSeparator, allowedDecimalSeparators } =
      numberSeparators(language);
    expect(thousandSeparator).toBe(of("group"));
    expect(decimalSeparator).toBe(of("decimal"));
    expect(thousandSeparator).not.toBe(decimalSeparator);
    // A typed or pasted group separator is never read as a decimal point.
    expect(allowedDecimalSeparators).toEqual([decimalSeparator]);
  });
});

describe("numberSeparators", () => {
  it("groups by a point and marks decimals by a comma where the language does", () => {
    for (const language of ["de", "es", "it", "nl", "pt"]) {
      expect(numberSeparators(language)).toMatchObject({
        thousandSeparator: ".",
        decimalSeparator: ",",
      });
    }
  });

  it("groups Hindi figures in lakhs, as the language writes them", () => {
    expect(numberSeparators("hi").thousandsGroupStyle).toBe("lakh");
    expect(numberSeparators("en").thousandsGroupStyle).toBe("thousand");
  });
});
