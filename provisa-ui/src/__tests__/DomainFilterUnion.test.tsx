// Copyright (c) 2026 Kenneth Stott
// Canary: 7a5ba058-bc14-435d-a7d7-376f0952cf03
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1319: the domain filter must span EVERY active role, not an arbitrary one.
//
// The class of defect: a user holds several roles at once, the code picks `roles[0]`, and which
// role wins is an accident of list order. The symptom was silent and looked like missing data —
// a user holding analyst (pet-store, shelter) plus org_admin (*) saw two domains and lost meta and
// ops, with no error anywhere. Every test below holds the role SET fixed and varies only its ORDER
// or its size, because order-independence is the property that was actually broken.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { ApolloLink, gql } from "@apollo/client";
import { lastValueFrom } from "rxjs";
import { act, render, screen, waitFor } from "../test-utils/render";
import { DomainFilterProvider, useDomainFilter } from "../context/DomainFilterContext";
import { setStored } from "../lib/browserStorage";
import { CHECKED_DOMAINS_KEY, KNOWN_DOMAINS_KEY } from "../lib/domainFilterKeys";
import type { Role, Capability } from "../types/auth";

vi.mock("../context/AuthContext", () => ({ useAuth: vi.fn() }));
vi.mock("../api/admin", () => ({ fetchSettings: vi.fn() }));

import { useAuth } from "../context/AuthContext";
import { fetchSettings } from "../api/admin";

const mockUseAuth = vi.mocked(useAuth);
const mockFetchSettings = vi.mocked(fetchSettings);

const ANALYST: Role = {
  id: "analyst",
  description: "What analyst is for.",
  capabilities: ["query_development"] as Capability[],
  effectiveCapabilities: ["query_development"] as Capability[],
  demonstrated: [],
  domain_access: ["pet-store", "shelter"],
};
const ORG_ADMIN: Role = {
  id: "org_admin",
  description: "What org_admin is for.",
  capabilities: ["user_management"] as Capability[],
  effectiveCapabilities: ["user_management"] as Capability[],
  demonstrated: [],
  domain_access: ["*"],
};
const OPS: Role = {
  id: "ops",
  description: "What ops is for.",
  capabilities: ["usage"] as Capability[],
  effectiveCapabilities: ["usage"] as Capability[],
  demonstrated: [],
  domain_access: ["ops"],
};
// REQ-1327: reaches shelter by its domain_access, but no table there is one it reads.
const KENNEL: Role = {
  id: "kennel",
  description: "What kennel is for.",
  capabilities: ["query_development"] as Capability[],
  effectiveCapabilities: ["query_development"] as Capability[],
  demonstrated: [],
  domain_access: ["pet-store", "shelter"],
};
const LOADER: Role = {
  id: "loader",
  description: "What loader is for.",
  capabilities: ["usage"] as Capability[],
  effectiveCapabilities: ["usage"] as Capability[],
  demonstrated: [],
  domain_access: ["*"],
};

// Every domain the server knows about — what a wildcard role is entitled to.
const ALL_DOMAINS = ["meta", "ontology", "ops", "shelter", "pet-store"];
// What /data/domains answers each role: its flattened domain_access (REQ-1132).
const SERVED: Record<string, string[]> = {
  org_admin: ALL_DOMAINS,
  analyst: ["meta", "ontology", "pet-store", "shelter"],
  ops: ["ops", "shelter"],
  // `*` is every data domain: this wildcard role holds no system capability.
  loader: ["pet-store", "shelter"],
  // REQ-1327: the server lists only domains holding a table the role reads.
  kennel: ["pet-store"],
};

function Probe() {
  const { domains, checkedDomains, ensureDomainChecked, toggleDomain, selectDomains } =
    useDomainFilter();
  return (
    <>
      <button onClick={() => ensureDomainChecked("archive")}>reveal archive</button>
      <button onClick={() => toggleDomain("meta")}>toggle meta</button>
      <button onClick={() => selectDomains(["shelter", "ops", "payroll"])}>open favorite</button>
      <div data-testid="domains">{[...domains].sort().join(",")}</div>
      <div data-testid="checked">{[...checkedDomains].sort().join(",")}</div>
    </>
  );
}

function renderWith(selectedRoles: Role[]) {
  mockUseAuth.mockReturnValue({ selectedRoles } as unknown as ReturnType<typeof useAuth>);
  return render(
    <DomainFilterProvider>
      <Probe />
    </DomainFilterProvider>,
  );
}

async function domainsShown(): Promise<string[]> {
  const el = await screen.findByTestId("domains");
  await waitFor(() => expect(el.textContent).not.toBe(""));
  return el.textContent!.split(",");
}

async function checkedShown(): Promise<string[]> {
  const el = await screen.findByTestId("checked");
  await waitFor(() => expect(el.textContent).not.toBe(""));
  return el.textContent!.split(",");
}

beforeEach(() => {
  localStorage.clear();
  // @ts-expect-error -- jsdom has no fetch; the provider asks /data/domains as each role
  global.fetch = vi.fn((_url: string, init: { headers: Record<string, string> }) =>
    Promise.resolve({ json: () => Promise.resolve(SERVED[init.headers["X-Provisa-Role"]]) }),
  );
  mockFetchSettings.mockResolvedValue({ naming: { use_domains: true } } as never);
});

afterEach(() => {
  vi.clearAllMocks();
});

describe("DomainFilterContext domain resolution", () => {
  it("gives a wildcard role the whole catalog", async () => {
    renderWith([ORG_ADMIN]);
    expect(await domainsShown()).toEqual([...ALL_DOMAINS].sort());
  });

  it("gives a named-domain role its domains and the system domains the server names", async () => {
    renderWith([ANALYST]);
    expect(await domainsShown()).toEqual(["meta", "ontology", "pet-store", "shelter"]);
  });

  it("asks the server as that role, not from a list of its own", async () => {
    renderWith([ANALYST]);
    await domainsShown();
    expect(global.fetch).toHaveBeenCalledWith("/data/domains", {
      headers: { "X-Provisa-Role": "analyst" },
    });
  });

  // REQ-2277 (amended 2026-12-18): a system domain is never selected by default, a newly seen one
  // included; what the user unchecked stays unchecked.
  it("leaves a system domain a returning user has not seen unchecked, keeping what they unchecked", async () => {
    setStored(CHECKED_DOMAINS_KEY, JSON.stringify(["pet-store"]));
    setStored(KNOWN_DOMAINS_KEY, JSON.stringify(["pet-store", "shelter"]));
    renderWith([ANALYST]);
    expect(await checkedShown()).toEqual(["pet-store"]);
  });

  it("a wildcard role anywhere in the set means the whole catalog", async () => {
    // The reported regression: analyst sorts first, so `roles[0]` collapsed the filter to its two
    // domains and meta + ops vanished even though org_admin entitled the user to them.
    renderWith([ANALYST, ORG_ADMIN]);
    expect(await domainsShown()).toEqual([...ALL_DOMAINS].sort());
  });

  it("does not depend on role order", async () => {
    const { unmount } = renderWith([ANALYST, ORG_ADMIN]);
    const analystFirst = await domainsShown();
    unmount();
    localStorage.clear();
    renderWith([ORG_ADMIN, ANALYST]);
    expect(await domainsShown()).toEqual(analystFirst);
  });

  it("keeps a system domain another role holds beside a wildcard role", async () => {
    renderWith([LOADER, OPS]);
    expect(await domainsShown()).toEqual(["ops", "pet-store", "shelter"]);
  });

  it("unions the named domains of several non-wildcard roles", async () => {
    renderWith([ANALYST, OPS]);
    expect(await domainsShown()).toEqual(["meta", "ontology", "ops", "pet-store", "shelter"]);
  });

  it("lists only the domains the server says hold a table the role reads", async () => {
    // REQ-1327: kennel's domain_access names shelter, but it reads no table there, so the picker
    // does not offer it. The picker shows the server's answer, never the role's domain_access.
    renderWith([KENNEL]);
    expect(await domainsShown()).toEqual(["pet-store"]);
  });

  it("adding a role never removes a domain the user already had", async () => {
    // The monotonicity the union guarantees and `roles[0]` did not: acquiring a second role must
    // only ever widen what the user can see.
    const { unmount } = renderWith([ANALYST]);
    const before = await domainsShown();
    unmount();
    localStorage.clear();
    renderWith([ANALYST, OPS]);
    const after = await domainsShown();
    for (const d of before) expect(after).toContain(d);
  });
});

// #402: a domain gets its first table after the menu was read, so a write has it read again. The
// write goes through the app client's own link chain, as every save in the admin UI does.
describe("DomainFilterContext after a write to the model", () => {
  const REGISTER = gql`
    mutation Register {
      register
    }
  `;

  /** Each role is served `served` from here on; a write through the client is answered. */
  function serve(served: Record<string, string[]>) {
    // @ts-expect-error -- jsdom has no fetch
    global.fetch = vi.fn((url: string, init: { headers: Record<string, string> }) =>
      Promise.resolve(
        String(url).includes("/data/domains")
          ? { json: () => Promise.resolve(served[init.headers["X-Provisa-Role"]]) }
          : new Response(JSON.stringify({ data: { register: true } }), {
              headers: { "content-type": "application/json" },
            }),
      ),
    );
  }
  async function write() {
    const { client } = await import("../apolloClient");
    await act(async () => {
      await lastValueFrom(ApolloLink.execute(client.link, { query: REGISTER }, { client }));
    });
  }

  it("lists and checks a domain that got its first table, keeping what the user unchecked", async () => {
    setStored(CHECKED_DOMAINS_KEY, JSON.stringify(["pet-store"]));
    setStored(KNOWN_DOMAINS_KEY, JSON.stringify(["pet-store", "shelter"]));
    renderWith([LOADER]);
    expect(await domainsShown()).toEqual(["pet-store", "shelter"]);
    serve({ loader: ["pet-store", "shelter", "tlc"] });
    await write();
    await waitFor(() =>
      expect(screen.getByTestId("domains")).toHaveTextContent("pet-store,shelter,tlc"),
    );
    expect(await checkedShown()).toEqual(["pet-store", "tlc"]);
  });

  it("drops a domain that lost its last table", async () => {
    renderWith([LOADER]);
    expect(await domainsShown()).toEqual(["pet-store", "shelter"]);
    serve({ loader: ["pet-store"] });
    await write();
    await waitFor(() => expect(screen.getByTestId("domains").textContent).toBe("pet-store"));
    expect(await checkedShown()).toEqual(["pet-store"]);
  });

  it("keeps a domain the user just brought into view, which holds no table yet", async () => {
    renderWith([LOADER]);
    await domainsShown();
    await act(async () => screen.getByText("reveal archive").click());
    expect(await checkedShown()).toEqual(["archive", "pet-store", "shelter"]);
    serve({ loader: ["pet-store", "shelter", "tlc"] });
    await write();
    await waitFor(() =>
      expect(screen.getByTestId("checked")).toHaveTextContent("archive,pet-store,shelter,tlc"),
    );
  });
});

// REQ-2277 (amended 2026-12-18): in the navbar domain filter a system domain is never selected by
// default -- not on a first visit, not when first seen, not when the stored selection is restored.
// Only the user selects it, and then it stays selected. Business domains keep their default.
describe("DomainFilterContext system domains unselected by default", () => {
  it("checks only the business domains on a first visit", async () => {
    renderWith([ORG_ADMIN]);
    expect(await domainsShown()).toEqual([...ALL_DOMAINS].sort());
    expect(await checkedShown()).toEqual(["pet-store", "shelter"]);
  });

  it("leaves a system domain a new role reveals unchecked, and checks a new business domain", async () => {
    const { unmount } = renderWith([KENNEL]);
    expect(await checkedShown()).toEqual(["pet-store"]);
    unmount();
    renderWith([KENNEL, OPS]);
    await waitFor(() =>
      expect(screen.getByTestId("domains")).toHaveTextContent("ops,pet-store,shelter"),
    );
    expect(await checkedShown()).toEqual(["pet-store", "shelter"]);
  });

  it("does not restore a stored system domain the user never selected", async () => {
    // A selection saved before the amendment holds every domain, the system ones by default.
    setStored(CHECKED_DOMAINS_KEY, JSON.stringify(ALL_DOMAINS));
    setStored(KNOWN_DOMAINS_KEY, JSON.stringify(ALL_DOMAINS));
    renderWith([ORG_ADMIN]);
    await domainsShown();
    await waitFor(() =>
      expect(screen.getByTestId("checked").textContent).toBe("pet-store,shelter"),
    );
  });

  it("keeps a system domain the user checked across reloads, role changes and rereads", async () => {
    const { unmount } = renderWith([ORG_ADMIN]);
    expect(await checkedShown()).toEqual(["pet-store", "shelter"]);
    await act(async () => screen.getByText("toggle meta").click());
    expect(await checkedShown()).toEqual(["meta", "pet-store", "shelter"]);
    unmount();
    const reload = renderWith([ORG_ADMIN]);
    await domainsShown();
    await waitFor(() =>
      expect(screen.getByTestId("checked").textContent).toBe("meta,pet-store,shelter"),
    );
    reload.unmount();
    renderWith([ANALYST]);
    await waitFor(() =>
      expect(screen.getByTestId("domains").textContent).toBe("meta,ontology,pet-store,shelter"),
    );
    await waitFor(() =>
      expect(screen.getByTestId("checked").textContent).toBe("meta,pet-store,shelter"),
    );
  });

  it("unchecks a system domain the user cleared, and leaves it unchecked on reload", async () => {
    const { unmount } = renderWith([ORG_ADMIN]);
    await checkedShown();
    await act(async () => screen.getByText("toggle meta").click());
    expect(await checkedShown()).toEqual(["meta", "pet-store", "shelter"]);
    await act(async () => screen.getByText("toggle meta").click());
    expect(await checkedShown()).toEqual(["pet-store", "shelter"]);
    unmount();
    renderWith([ORG_ADMIN]);
    await domainsShown();
    await waitFor(() =>
      expect(screen.getByTestId("checked").textContent).toBe("pet-store,shelter"),
    );
  });
});

// REQ-2425 (amended 2026-12-25): a diagram favorite's ticked domains replace the selection.
describe("a favorite's domains replace the selection", () => {
  it("ticks exactly its own among those the roles read, and stays so afterwards", async () => {
    const { unmount } = renderWith([ORG_ADMIN]);
    await domainsShown();
    await act(async () => screen.getByText("open favorite").click());
    // `ops` is a system domain, ticked as the reader would; `payroll` is no domain of the roles'.
    expect(await checkedShown()).toEqual(["ops", "shelter"]);
    unmount();
    renderWith([ORG_ADMIN]);
    expect(await checkedShown()).toEqual(["ops", "shelter"]);
  });
});
