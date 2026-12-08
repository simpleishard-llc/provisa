// Copyright (c) 2026 Kenneth Stott
// Canary: 1d4cd848-554b-4e57-8b71-7cc4736b39f2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2385: accepting an antonym_value finding writes the ordinary value ref; an
// orphaned_value_ref finding's fix unbinds the value.

import { describe, expect, it, vi } from "vitest";
import type { TFunction } from "i18next";
import i18n from "../../../i18n";
import type { GlossaryFinding } from "../../../api/glossary";
import { bindGlossaryTermValue, unbindGlossaryTermValue } from "../../../api/glossary";
import { valueFindingFix } from "../termFindings";

vi.mock("../../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/glossary")>()),
  bindGlossaryTermValue: vi.fn(async () => undefined),
  unbindGlossaryTermValue: vi.fn(async () => undefined),
}));

const t = i18n.t.bind(i18n) as TFunction;
const act = async (fn: () => Promise<void>) => fn();

const finding = (kind: GlossaryFinding["kind"], code: string, value: string): GlossaryFinding => ({
  kind,
  code,
  message: kind,
  params: {
    column: "erp.public.accounts.status",
    table_id: "11",
    column_name: "status",
    value,
  },
});

describe("valueFindingFix", () => {
  it("accepts an antonym value by binding the term to it", async () => {
    const fix = valueFindingFix(
      finding("antonym_value", "glossary.finding.antonym_value", "inactive"),
      7,
      act,
      t,
    );
    expect(fix.testId).toBe("glossary-finding-fix-bind-value");
    expect(fix.label).toBe("Bind to 'inactive'");
    fix.run();
    await vi.waitFor(() =>
      expect(vi.mocked(bindGlossaryTermValue)).toHaveBeenCalledWith(7, {
        table_id: 11,
        column_name: "status",
        value: "inactive",
      }),
    );
    expect(vi.mocked(unbindGlossaryTermValue)).not.toHaveBeenCalled();
  });

  it("unbinds an orphaned value", async () => {
    const fix = valueFindingFix(
      finding("orphaned_value_ref", "glossary.finding.orphaned_value_ref_dropped", "open"),
      7,
      act,
      t,
    );
    expect(fix.testId).toBe("glossary-finding-fix-unbind-value");
    expect(fix.label).toBe("Unbind 'open'");
    fix.run();
    await vi.waitFor(() =>
      expect(vi.mocked(unbindGlossaryTermValue)).toHaveBeenCalledWith(7, {
        table_id: 11,
        column_name: "status",
        value: "open",
      }),
    );
  });
});
