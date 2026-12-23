// Copyright (c) 2026 Kenneth Stott
// Canary: c57842ec-95fe-491e-9ebb-2891bb318b2d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376 (amended 2026-12-23): a query handed to an Explore page brings its domains into the
// navbar's selection, with an Undo that puts it back; none is brought in for a typed one, whose
// names outside the selection are listed with an action that adds each domain.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, waitFor } from "@testing-library/react";
import { Notifications, notifications } from "@mantine/notifications";
import { act, render, screen } from "../../test-utils/render";
import { DomainFilterProvider, useDomainFilter } from "../../context/DomainFilterContext";
import { ROLE_DOMAIN_KEYS } from "../../lib/domainFilterKeys";
import { getStoredJson, setStored } from "../../lib/browserStorage";
import { OutsideDomainsNote } from "../../components/explore/OutsideDomainsNote";
import type { NamedObject } from "../../lib/queryNames/names";
import { useBringDomains, useOutsideNames, type HandedNames } from "../useQueryDomains";

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ selectedRoles: [{ id: "analyst", domain_access: ["*"] }] }),
}));
vi.mock("../../api/admin", () => ({
  fetchSettings: () => Promise.resolve({ naming: { use_domains: true } }),
}));

const name = (text: string, ...domains: string[]): NamedObject => ({
  text,
  from: 0,
  to: 1,
  domains,
});

let handed: HandedNames | null;
let typed: NamedObject[];

function Probe() {
  const { checkedDomains, domainsPending } = useDomainFilter();
  useBringDomains(handed);
  return (
    <>
      <div data-testid="checked">{domainsPending ? "pending" : [...checkedDomains].join(",")}</div>
      <OutsideDomainsNote names={useOutsideNames(typed)} error={null} />
    </>
  );
}

const page = () => (
  <DomainFilterProvider>
    <Notifications />
    <Probe />
  </DomainFilterProvider>
);
const checked = () => screen.getByTestId("checked").textContent;
const stored = () => ({
  checked: getStoredJson<string[]>(ROLE_DOMAIN_KEYS.checked),
  known: getStoredJson<string[]>(ROLE_DOMAIN_KEYS.known),
  system: getStoredJson<string[]>(ROLE_DOMAIN_KEYS.chosenSystem) ?? [],
});

let answerDomains: () => void;

/** The page opened by a reader who selected ``selection``, of the domains the role reads. */
async function open(selection: string[]) {
  setStored(ROLE_DOMAIN_KEYS.known, JSON.stringify(["sales", "hr", "ontology"]));
  setStored(ROLE_DOMAIN_KEYS.checked, JSON.stringify(selection));
  const shown = render(page());
  answerDomains();
  await waitFor(() => expect(checked()).not.toBe("pending"));
  return shown;
}

beforeEach(() => {
  localStorage.clear();
  notifications.clean();
  handed = null;
  typed = [];
  let resolve: (r: unknown) => void = () => undefined;
  const answered = new Promise((r) => (resolve = r));
  answerDomains = () => resolve({ json: () => Promise.resolve(["sales", "hr", "ontology"]) });
  vi.stubGlobal(
    "fetch",
    vi.fn(() => answered),
  );
});

describe("a query handed to an Explore page", () => {
  it("adds the domains it names, a system one included, says which, and Undo puts back", async () => {
    const shown = await open(["sales"]);
    const before = stored();
    handed = { seq: 1, names: [name("on_terms", "ontology"), name("orders", "sales")] };
    shown.rerender(page());
    await waitFor(() => expect(checked()).toBe("sales,ontology"));
    expect(stored()).toEqual({ ...before, checked: ["sales", "ontology"], system: ["ontology"] });
    expect(await screen.findByTestId("domains-brought")).toHaveTextContent("ontology");
    fireEvent.click(screen.getByTestId("domains-brought-undo"));
    await waitFor(() => expect(checked()).toBe("sales"));
    expect(stored()).toEqual(before);
    // The hand-off is dealt with once: undone, it is not brought in again.
    shown.rerender(page());
    expect(checked()).toBe("sales");
  });

  it("brings in each hand-off's own", async () => {
    const shown = await open(["sales"]);
    handed = { seq: 1, names: [name("on_terms", "ontology")] };
    shown.rerender(page());
    await waitFor(() => expect(checked()).toBe("sales,ontology"));
    handed = { seq: 2, names: [name("staff", "hr")] };
    shown.rerender(page());
    await waitFor(() => expect(checked()).toBe("sales,ontology,hr"));
  });

  it("waits for the stored selection, and adds to it", async () => {
    handed = { seq: 1, names: [name("on_terms", "ontology")] };
    await open(["sales"]);
    await waitFor(() => expect(checked()).toBe("sales,ontology"));
  });

  it("adds no domain the role does not read", async () => {
    const shown = await open(["sales"]);
    handed = { seq: 1, names: [name("vault", "secret")] };
    shown.rerender(page());
    await act(async () => undefined);
    expect(checked()).toBe("sales");
    expect(screen.queryByTestId("domains-brought")).toBeNull();
  });

  it("leaves an empty selection, which narrows nothing, empty", async () => {
    const shown = await open([]);
    handed = { seq: 1, names: [name("on_terms", "ontology")] };
    shown.rerender(page());
    await act(async () => undefined);
    expect(checked()).toBe("");
    expect(screen.queryByTestId("domains-brought")).toBeNull();
  });
});

describe("a typed name outside the selection", () => {
  it("selects nothing until its domain is added", async () => {
    typed = [name("on_terms", "ontology"), name("orders", "sales")];
    await open(["sales"]);
    const note = await screen.findByTestId("outside-domain-ontology");
    expect(note).toHaveTextContent("on_terms");
    expect(checked()).toBe("sales");
    fireEvent.click(screen.getByTestId("outside-domain-add-ontology"));
    await waitFor(() => expect(checked()).toBe("sales,ontology"));
    expect(screen.queryByTestId("outside-domains")).toBeNull();
  });
});
