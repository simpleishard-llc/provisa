// Copyright (c) 2026 Kenneth Stott
// Canary: 904c5404-a694-4f1c-801e-7fcb2c7719fa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-20, ENTITIES IS A DOMAIN YOU CAN VIEW, superseding REQ-2277's ENTITIES
// IS NEVER A SELECTION): the domain filter narrows by Entities like every other domain, so an
// entity hub or values table hides while Entities is unchecked and rule 9 offers to add it.

import { describe, expect, it, vi } from "vitest";
import type { TFunction } from "i18next";
import { domainNarrowing } from "../leftOut";

const t = ((key: string, opts: { domains: string }) =>
  `${key}:${opts.domains}`) as unknown as TFunction;
const HUB = { domains: ["entities"] };

describe("domainNarrowing over the Entities domain", () => {
  it("hides an entities table while Entities is not in view", () => {
    const n = domainNarrowing(
      t,
      new Set(["banksecrecy"]),
      () => {},
      (i: typeof HUB) => i.domains,
    );
    expect(n!.hides(HUB)).toBe(true);
    expect(n!.reason(HUB)).toBe("detailInList.byDomain:entities");
    expect(n!.action(HUB)).toBe("detailInList.addDomain:entities");
  });

  it("shows an entities table while Entities is in view", () => {
    const n = domainNarrowing(
      t,
      new Set(["banksecrecy", "entities"]),
      () => {},
      (i: typeof HUB) => i.domains,
    );
    expect(n!.hides(HUB)).toBe(false);
  });

  it("adds Entities to the view when brought in", () => {
    const add = vi.fn();
    domainNarrowing(t, new Set(["banksecrecy"]), add, (i: typeof HUB) => i.domains)!.bringIn(HUB);
    expect(add).toHaveBeenCalledWith("entities");
  });
});
