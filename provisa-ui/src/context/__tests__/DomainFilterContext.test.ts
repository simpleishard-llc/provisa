// Copyright (c) 2026 Kenneth Stott
// Canary: 1b6ac6c3-a496-4550-a64b-766568c5093e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// A freshly-created view's domain must become visible without a reload: mergeCheckedDomains defaults
// any newly-appeared business domain to checked while preserving domains the user explicitly
// unchecked. REQ-2277 (amended 2026-12-18): a system domain is never checked by default.

import { beforeEach, describe, it, expect } from "vitest";
import { mergeCheckedDomains, restoreCheckedDomains } from "../DomainFilterContext";
import {
  CHECKED_DOMAINS_KEY,
  CHOSEN_SYSTEM_DOMAINS_KEY,
  KNOWN_DOMAINS_KEY,
  ROLE_DOMAIN_KEYS,
} from "../../lib/domainFilterKeys";
import { storageKey as scopedKey } from "../../lib/browserStorage";

describe("mergeCheckedDomains", () => {
  it("checks every business domain when there is no persisted state", () => {
    expect(mergeCheckedDomains(["a", "b"], null, null, [])).toEqual(new Set(["a", "b"]));
    expect(mergeCheckedDomains(["a", "b"], ["a"], null, [])).toEqual(new Set(["a", "b"]));
  });

  it("checks no system domain on a first visit", () => {
    expect(mergeCheckedDomains(["sales", "meta", "ops"], null, null, [])).toEqual(
      new Set(["sales"]),
    );
  });

  it("leaves a newly-appeared system domain unchecked", () => {
    expect(mergeCheckedDomains(["sales", "ontology"], ["sales"], ["sales"], [])).toEqual(
      new Set(["sales"]),
    );
  });

  it("does not restore a saved system domain the user never selected", () => {
    expect(
      mergeCheckedDomains(["sales", "meta"], ["sales", "meta"], ["sales", "meta"], []),
    ).toEqual(new Set(["sales"]));
  });

  it("checks a system domain the user selected, first visit or not", () => {
    expect(mergeCheckedDomains(["sales", "meta"], null, null, ["meta"])).toEqual(
      new Set(["sales", "meta"]),
    );
    expect(mergeCheckedDomains(["sales", "meta"], ["sales"], ["sales"], ["meta"])).toEqual(
      new Set(["sales", "meta"]),
    );
    // A chosen system domain that is not available is not checked.
    expect(mergeCheckedDomains(["sales"], ["sales"], ["sales"], ["meta"])).toEqual(
      new Set(["sales"]),
    );
  });

  it("defaults a newly-appeared domain to checked", () => {
    // sales was known+checked; the just-created view's domain 'marketing' is new → auto-checked.
    const merged = mergeCheckedDomains(["sales", "marketing"], ["sales"], ["sales"], []);
    expect(merged).toEqual(new Set(["sales", "marketing"]));
  });

  it("keeps a domain the user explicitly unchecked unchecked", () => {
    // 'hr' is known but not in the checked set → user turned it off; stays off.
    const merged = mergeCheckedDomains(["sales", "hr"], ["sales"], ["sales", "hr"], []);
    expect(merged).toEqual(new Set(["sales"]));
  });

  it("drops persisted domains no longer available", () => {
    const merged = mergeCheckedDomains(["sales"], ["sales", "gone"], ["sales", "gone"], []);
    expect(merged).toEqual(new Set(["sales"]));
  });

  it("checks a new domain even when others were unchecked", () => {
    const merged = mergeCheckedDomains(
      ["sales", "hr", "marketing"],
      ["sales"],
      ["sales", "hr"],
      [],
    );
    // hr stays off (known+unchecked); marketing is new → on.
    expect(merged).toEqual(new Set(["sales", "marketing"]));
  });
});

// One browser, two demos: the pet store left its domains in localStorage; the weblogs demo
// declares "shop". Each page load restores the filter from what the last one saved.
describe("restoreCheckedDomains across page loads", () => {
  const PET_STORE = ["pet-store", "shelter", "kennel", "vet"];
  const WEBLOGS = ["shop", "kennel", "vet", "default"];

  beforeEach(() => {
    localStorage.clear();
    localStorage.setItem(scopedKey(CHECKED_DOMAINS_KEY), JSON.stringify(PET_STORE));
    localStorage.setItem(scopedKey(KNOWN_DOMAINS_KEY), JSON.stringify(PET_STORE));
  });

  it("keeps a new demo's domain checked on every load, not only the first", () => {
    expect(restoreCheckedDomains(WEBLOGS, ROLE_DOMAIN_KEYS)).toEqual(new Set(WEBLOGS));
    // The reload: shop is known now, and must still be checked -- it was never unchecked.
    expect(restoreCheckedDomains(WEBLOGS, ROLE_DOMAIN_KEYS)).toEqual(new Set(WEBLOGS));
  });

  it("still keeps a domain the user unchecked unchecked across loads", () => {
    restoreCheckedDomains(WEBLOGS, ROLE_DOMAIN_KEYS);
    const unchecked = WEBLOGS.filter((d) => d !== "vet");
    localStorage.setItem(scopedKey(CHECKED_DOMAINS_KEY), JSON.stringify(unchecked)); // toggleDomain("vet")
    expect(restoreCheckedDomains(WEBLOGS, ROLE_DOMAIN_KEYS)).toEqual(new Set(unchecked));
    expect(restoreCheckedDomains(WEBLOGS, ROLE_DOMAIN_KEYS)).toEqual(new Set(unchecked));
  });

  it("checks the first demo's domains again when it comes back", () => {
    restoreCheckedDomains(WEBLOGS, ROLE_DOMAIN_KEYS);
    expect(restoreCheckedDomains(PET_STORE, ROLE_DOMAIN_KEYS)).toEqual(new Set(PET_STORE));
  });
});

// REQ-2281 (amended 2026-12-20, ENTITIES IS A DOMAIN YOU CAN VIEW, superseding REQ-2277's ENTITIES
// IS NEVER A SELECTION): Entities is selected like a system domain -- never by default, checked
// while the reader selected it.
describe("the Entities domain in the selection", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it("is never checked by default", () => {
    expect(mergeCheckedDomains(["sales", "entities"], null, null, [])).toEqual(new Set(["sales"]));
    expect(mergeCheckedDomains(["sales", "entities"], ["sales"], ["sales"], [])).toEqual(
      new Set(["sales"]),
    );
  });

  it("is checked while the reader selected it", () => {
    expect(mergeCheckedDomains(["sales", "entities"], ["sales"], ["sales"], ["entities"])).toEqual(
      new Set(["sales", "entities"]),
    );
  });

  it("is restored on the next load when the reader selected it", () => {
    localStorage.setItem(scopedKey(CHECKED_DOMAINS_KEY), JSON.stringify(["sales", "entities"]));
    localStorage.setItem(scopedKey(KNOWN_DOMAINS_KEY), JSON.stringify(["sales", "entities"]));
    localStorage.setItem(scopedKey(CHOSEN_SYSTEM_DOMAINS_KEY), JSON.stringify(["entities"]));
    expect(restoreCheckedDomains(["sales", "entities"], ROLE_DOMAIN_KEYS)).toEqual(
      new Set(["sales", "entities"]),
    );
  });
});
