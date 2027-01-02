// Copyright (c) 2026 Kenneth Stott
// Canary: 7a6d736f-6e5c-4dc3-bb23-c656194cbcc3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03, GOLDEN RECORDS ARE A CHOSEN MATERIALIZED VIEW): an entity's page
// lists each materialized view its records were adopted as, with who made it, when and its
// refresh, and offers adopting them in a domain the caller may author a view in.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { EntityDetail, GoldenRecords } from "../../../api/entities";

vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["table_registration"], role: { id: "steward" } }),
}));
const api = vi.hoisted(() => ({
  fetchGoldenRecords: vi.fn(),
  adoptGoldenRecords: vi.fn(),
  fetchGoldenTags: vi.fn(),
}));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));
const toast = vi.hoisted(() => ({ notifySuccess: vi.fn() }));
vi.mock("../../../lib/notifySuccess", () => toast);

import { GoldenRecordsSection } from "../GoldenRecordsSection";

const entity = (built: string | null) =>
  ({
    name: "party",
    scan: { state: "built", refreshed_at: built, built_at: built, domains: [], error: null },
  }) as unknown as EntityDetail;
const BUILT = entity("2026-12-12T09:00:00+00:00");
const NONE: GoldenRecords = {
  views: [],
  hidden_count: 0,
  domains: ["crm"],
  request_domains: [],
  built: true,
};
const ADOPTED: GoldenRecords = {
  views: [
    {
      table_id: 7,
      domain_id: "crm",
      table_name: "golden_party",
      made_by: "ann",
      made_at: "2026-12-12T10:00:00+00:00",
      refresh_interval: 900,
      relationships: [
        {
          id: "entity-golden:party:golden_party:crm:customers",
          name: "IS_GOLDEN_PARTY",
          source: "customers",
          target: "golden_party",
        },
        {
          id: "entity-golden:party:golden_party",
          name: "HAS_GOLDEN_PARTY",
          source: "party",
          target: "golden_party",
        },
      ],
      kept: [],
      kept_hidden: 0,
    },
  ],
  hidden_count: 2,
  domains: ["crm"],
  request_domains: [],
  built: true,
};

describe("GoldenRecordsSection", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.fetchGoldenTags.mockResolvedValue({ tags: [] });
  });

  it("lists the tags adopting puts on the columns, and leaves off those taken off", async () => {
    // REQ-1375 (amended 2026-12-30)
    api.fetchGoldenRecords.mockResolvedValue(NONE);
    api.adoptGoldenRecords.mockResolvedValue({ request: null });
    api.fetchGoldenTags.mockResolvedValue({
      tags: [
        { column: "email", tagId: "pii", sources: ["crm.public.customers.email"], hidden: 0 },
        { column: "lei", tagId: "identifier", sources: [], hidden: 0 },
      ],
    });
    render(<GoldenRecordsSection entity={BUILT} />);
    await userEvent.click(await screen.findByTestId("entity-golden-adopt"));
    expect(
      await screen.findByLabelText("identifier on lei, as its entity defines it"),
    ).toBeChecked();
    expect(api.fetchGoldenTags).toHaveBeenCalledWith("party", "crm");
    await userEvent.click(screen.getByLabelText("pii on email, from crm.public.customers.email"));
    await userEvent.click(screen.getByTestId("golden-save"));
    await waitFor(() =>
      expect(api.adoptGoldenRecords).toHaveBeenCalledWith(
        "party",
        expect.objectContaining({ declined_tags: [{ column: "email", tag_id: "pii" }] }),
      ),
    );
  });

  it("lists each adopted view with who made it, when and its refresh, and counts the rest", async () => {
    api.fetchGoldenRecords.mockResolvedValue(ADOPTED);
    render(<GoldenRecordsSection entity={BUILT} />);
    const item = await screen.findByTestId("entity-golden-7");
    expect(item).toHaveTextContent("crm.golden_party");
    expect(item).toHaveTextContent("ann");
    expect(item).toHaveTextContent(new Date("2026-12-12T10:00:00+00:00").toLocaleString());
    expect(item).toHaveTextContent("900");
    expect(screen.getByTestId("entity-golden-hidden")).toHaveTextContent("2");
  });

  it("names the relationships made with each view", async () => {
    api.fetchGoldenRecords.mockResolvedValue(ADOPTED);
    render(<GoldenRecordsSection entity={BUILT} />);
    const made = await screen.findByTestId("entity-golden-related-7");
    expect(made).toHaveTextContent("customers → IS_GOLDEN_PARTY → golden_party");
    expect(made).toHaveTextContent("party → HAS_GOLDEN_PARTY → golden_party");
  });

  it("names each column kept for what uses it, and what does", async () => {
    const kept = [{ column: "fax", used_by: ["fax_book"], others: 2 }];
    api.fetchGoldenRecords.mockResolvedValue({
      ...ADOPTED,
      views: [{ ...ADOPTED.views[0], kept }],
    });
    render(<GoldenRecordsSection entity={BUILT} />);
    const said = await screen.findByTestId("entity-golden-kept-7-fax");
    expect(said).toHaveTextContent("fax");
    expect(said).toHaveTextContent("fax_book");
    expect(said).toHaveTextContent("2");
  });

  it("counts the kept columns the caller is not served", async () => {
    api.fetchGoldenRecords.mockResolvedValue({
      ...ADOPTED,
      views: [{ ...ADOPTED.views[0], kept_hidden: 3 }],
    });
    render(<GoldenRecordsSection entity={BUILT} />);
    expect(await screen.findByTestId("entity-golden-kept-hidden-7")).toHaveTextContent("3");
  });

  it("adopts the records in the chosen domain and lists the view made", async () => {
    api.fetchGoldenRecords.mockResolvedValueOnce(NONE).mockResolvedValue(ADOPTED);
    api.adoptGoldenRecords.mockResolvedValue({ request: null });
    render(<GoldenRecordsSection entity={BUILT} />);
    await userEvent.click(await screen.findByTestId("entity-golden-adopt"));
    // The name starts as the entity's, so what the table holds is what it is called.
    const name = await screen.findByTestId("golden-name");
    expect(name).toHaveValue("golden_party");
    // It is the person's to change, and required: nothing is sent without it.
    await userEvent.clear(name);
    await userEvent.click(screen.getByTestId("golden-save"));
    expect(api.adoptGoldenRecords).not.toHaveBeenCalled();
    await userEvent.type(name, "best_party");
    await userEvent.click(screen.getByTestId("golden-save"));
    await waitFor(() =>
      expect(api.adoptGoldenRecords).toHaveBeenCalledWith("party", {
        domain_id: "crm",
        table_name: "best_party",
        refresh_interval: 300,
        declined_tags: [],
      }),
    );
    expect(await screen.findByTestId("entity-golden-7")).toBeInTheDocument();
  });

  it("says before the save that adopting becomes a request, and after it that one was sent", async () => {
    // REQ-2516: the domain is one where the caller may not materialize the records.
    api.fetchGoldenRecords.mockResolvedValue({ ...NONE, request_domains: ["crm"] });
    api.adoptGoldenRecords.mockResolvedValue({
      request: {
        code: "schema.creation_request_queued",
        message: "",
        params: { id: 12, capability: "materialize_view" },
      },
    });
    render(<GoldenRecordsSection entity={BUILT} />);
    await userEvent.click(await screen.findByTestId("entity-golden-adopt"));
    expect(await screen.findByTestId("materialize-request-notice")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("golden-save"));
    await waitFor(() =>
      expect(toast.notifySuccess).toHaveBeenLastCalledWith(expect.stringContaining("#12")),
    );
  });

  it("suggests a name the server takes for an entity named in words", async () => {
    api.fetchGoldenRecords.mockResolvedValue(NONE);
    render(<GoldenRecordsSection entity={{ ...BUILT, name: "Pet Owner" }} />);
    await userEvent.click(await screen.findByTestId("entity-golden-adopt"));
    expect(await screen.findByTestId("golden-name")).toHaveValue("golden_pet_owner");
  });

  it("says why an adoption was refused and keeps the form", async () => {
    api.fetchGoldenRecords.mockResolvedValue(NONE);
    api.adoptGoldenRecords.mockRejectedValue(new Error("The name 'x' is already taken"));
    render(<GoldenRecordsSection entity={BUILT} />);
    await userEvent.click(await screen.findByTestId("entity-golden-adopt"));
    await userEvent.clear(await screen.findByTestId("golden-name"));
    await userEvent.type(screen.getByTestId("golden-name"), "x");
    await userEvent.click(screen.getByTestId("golden-save"));
    expect(await screen.findByText("The name 'x' is already taken")).toBeInTheDocument();
    expect(screen.getByTestId("golden-form")).toBeInTheDocument();
  });

  it("offers the records of an entity this server has not refreshed since it started", async () => {
    api.fetchGoldenRecords.mockResolvedValue(NONE);
    render(<GoldenRecordsSection entity={entity(null)} />);
    expect(await screen.findByTestId("entity-golden-adopt")).toBeInTheDocument();
    expect(screen.getByTestId("entity-golden-empty")).not.toHaveTextContent(/refresh/i);
  });

  it("offers nothing before the entity is built, or to a caller with no domain to adopt in", async () => {
    api.fetchGoldenRecords.mockResolvedValue({ ...NONE, built: false });
    const first = render(<GoldenRecordsSection entity={entity(null)} />);
    expect(await screen.findByTestId("entity-golden-empty")).toHaveTextContent(/refresh/i);
    expect(screen.queryByTestId("entity-golden-adopt")).toBeNull();
    first.unmount();
    api.fetchGoldenRecords.mockResolvedValue({ ...NONE, domains: [] });
    render(<GoldenRecordsSection entity={BUILT} />);
    await screen.findByTestId("entity-golden-empty");
    expect(screen.queryByTestId("entity-golden-adopt")).toBeNull();
  });
});
