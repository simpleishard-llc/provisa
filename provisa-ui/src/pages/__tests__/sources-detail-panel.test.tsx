// Copyright (c) 2026 Kenneth Stott
// Canary: 8f50ab9d-0750-42bc-85dd-687949473530
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Sources page shows a source's detail in a panel at the right of the list, one at a time,
// as the Tables page does: a row selects, another row swaps, the row or the panel's close
// closes. A source's actions are in the panel's head. "+ Source" asks only what a source needs
// in order to exist; once saved, the new source is selected and its panel opens on registering
// its tables (REQ-2234), then on its detail, read: its edit form opens on Edit.

import { beforeEach, describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../test-utils/render";
import { sourceFormAnswer } from "../../test-utils/sourceForm";
import userEvent from "@testing-library/user-event";
import type { MutationResult, Source } from "../../types/admin";
import { expectFilterFindsEveryCell } from "../../test-utils/listFilter";

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchSettings: vi.fn().mockResolvedValue({
    redirect: { enabled: false, threshold: 10000, default_format: "json", ttl: 3600 },
    sampling: { default_sample_size: 1000 },
    cache: { default_ttl: 300 },
    naming: { domain_prefix: false, convention: "none" },
  }),
  fetchSourceReach: vi.fn().mockResolvedValue(null),
}));

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({
    role: "admin",
    selectedRoles: ["admin"],
    capabilities: ["admin"],
    domainAccess: ["*"],
  }),
}));

const ok: MutationResult = { success: true, message: "" };
const source = (over: Partial<Source>): Source =>
  ({
    id: "sales-pg",
    type: "postgresql",
    host: "db",
    port: 5432,
    database: "sales",
    username: "svc",
    path: "",
    cacheEnabled: true,
    cacheTtl: null,
    changeSignal: "ttl",
    mappingJson: null,
    passwordRef: "pw",
    allowedDomains: [],
    ...over,
    setupOutcomes: { tables: null, relationships: null, query: null, decidedAt: null },
  }) as unknown as Source;

let SOURCES: Source[] = [];
const createSource = vi.fn();
const refetch = vi.fn();

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useSources: () => ({ sources: SOURCES, loading: false, refetch }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
  useCreateSource: () => ({ createSource }),
  useUpdateSourceCache: () => ({ updateSourceCache: vi.fn().mockResolvedValue(ok) }),
  useUpdateSourceReplicate: () => ({ updateSourceReplicate: vi.fn().mockResolvedValue(ok) }),
  useUpdateSourceLoadProtection: () => ({
    updateSourceLoadProtection: vi.fn().mockResolvedValue(ok),
  }),
  useUpdateSourceNaming: () => ({ updateSourceNaming: vi.fn().mockResolvedValue(ok) }),
  useUpdateSourceAllowedDomains: () => ({
    updateSourceAllowedDomains: vi.fn().mockResolvedValue(ok),
  }),
  // REQ-2234: what the new source's Register tables step lists.
  useAvailableSchemas: () => ({ schemas: ["public"], loading: false }),
  useAvailableTables: () => ({
    tables: [
      { name: "accounts", comment: null },
      { name: "audit_blobs", comment: null },
    ],
    loading: false,
  }),
}));

// One reader for every render, as the real hook's is (useCallback): the step reads again when it
// changes.
const readColumns = async (_source: string, _schema: string, table: string) =>
  table === "accounts"
    ? [
        {
          name: "id",
          dataType: "integer",
          comment: null,
          nativeFilterType: null,
          isPrimaryKey: true,
        },
      ]
    : [{ name: "body", dataType: "", comment: null, nativeFilterType: null, isPrimaryKey: false }];
vi.mock("../../hooks/useAvailableColumnsMetadataLazy", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAvailableColumnsMetadataLazy")>()),
  useReadColumns: () => readColumns,
}));

vi.mock("../../components/SchemaDiscovery", () => ({
  SchemaDiscovery: (props: { sourceId: string }) => (
    <div data-testid="discovery-stub">discovering {props.sourceId}</div>
  ),
}));

import { SourcesPage } from "../SourcesPage";
import { forgetSourceKinds } from "../sources/sourceKind";

const MAIL_KINDS = ["microsoft_365", "google_workspace"];
const panel = () => screen.queryByTestId("sources-split-panel");

beforeEach(() => {
  SOURCES = [
    source({}),
    source({ id: "events", type: "kafka", host: "broker", port: 9092, database: "" }),
  ];
  createSource.mockReset().mockResolvedValue(ok);
  refetch.mockReset().mockResolvedValue({ data: { sources: SOURCES } });
  forgetSourceKinds();
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const asked = String(url);
    if (asked.includes("/admin/logs/held")) return sourceFormAnswer(asked);
    if (asked.includes("/admin/source-kinds/")) {
      const kind = decodeURIComponent(asked.split("/admin/source-kinds/")[1]);
      const mail = MAIL_KINDS.includes(kind);
      return new Response(
        JSON.stringify({ cache_ttl_required: mail, sentinel_path: !mail, tables_land: mail }),
      );
    }
    return new Response(JSON.stringify({ configured: true, organisation_mailboxes: true }));
  });
});

// Maintainer 2026-12-15: the Sources page draws no title; its (?) is at the foot of the section's
// list, as the Explore pages have it.
describe("the Sources page title", () => {
  it("is not drawn: the header holds the filter and + Source", async () => {
    render(<SourcesPage />);
    expect(await screen.findByTestId("sources-add-toggle")).toBeInTheDocument();
    expect(screen.queryByTestId("page-title")).toBeNull();
  });
});

describe("the Sources list's search", () => {
  it("lists the sources matching every word of the search, or either side of or", async () => {
    SOURCES = [
      ...SOURCES,
      source({ id: "shop-api", type: "openapi", host: "", port: 0, database: "" }),
    ];
    render(<SourcesPage />);
    await screen.findByTestId("sources-row-shop-api");
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "kafka or sales" } });
    await waitFor(() => expect(screen.queryByTestId("sources-row-shop-api")).toBeNull());
    expect(screen.getByTestId("sources-row-sales-pg")).toBeInTheDocument();
    expect(screen.getByTestId("sources-row-events")).toBeInTheDocument();
  });

  it("finds each source by every text its row shows", async () => {
    SOURCES = [
      source({ cacheTtl: 120 }),
      source({
        id: "events",
        type: "kafka",
        host: "broker",
        port: 9092,
        database: "stream",
        cacheEnabled: false,
        withdrawn: true,
        gqlNamingConvention: "snake_case",
      }),
    ];
    render(<SourcesPage />);
    await screen.findByTestId("sources-row-events");
    await expectFilterFindsEveryCell(screen.getByTestId("filter-input"), () =>
      screen.getByTestId("sources-list"),
    );
  });

  it("says nothing matches when the search empties the list", async () => {
    render(<SourcesPage />);
    await screen.findByTestId("sources-row-events");
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "no-such-source" } });
    expect(await screen.findByTestId("sources-empty")).toHaveTextContent(
      "No sources match the filter.",
    );
  });
});

// REQ-1921: a withdrawn source is marked in the list, and its panel offers Put back.
describe("a withdrawn source", () => {
  it("is marked Withdrawn in the list, and only it", async () => {
    SOURCES = [source({}), source({ id: "events", type: "kafka", withdrawn: true })];
    render(<SourcesPage />);
    const row = await screen.findByTestId("sources-row-events");
    expect(within(row).getByTestId("sources-withdrawn-events")).toHaveTextContent("Withdrawn");
    expect(screen.queryByTestId("sources-withdrawn-sales-pg")).toBeNull();
    await userEvent.click(row);
    expect(await screen.findByTestId("source-detail-put-back")).toBeInTheDocument();
    expect(screen.queryByTestId("source-detail-withdraw")).toBeNull();
  });
});

describe("a source's detail is a panel at the right of the list", () => {
  it("shows nothing until a row is chosen, then that source, one at a time", async () => {
    render(<SourcesPage />);
    await screen.findByTestId("sources-row-sales-pg");
    expect(panel()).toBeNull();

    await userEvent.click(screen.getByTestId("sources-row-sales-pg"));
    expect(screen.getByTestId("sources-split-title")).toHaveTextContent("sales-pg");
    expect(screen.getByTestId("sources-row-sales-pg")).toHaveClass("row-selected");
    // Nothing is shown under the row any more.
    expect(screen.getByTestId("sources-list").querySelector(".list-detail")).toBeNull();

    await userEvent.click(screen.getByTestId("sources-row-events"));
    expect(screen.getByTestId("sources-split-title")).toHaveTextContent("events");
    expect(screen.getByTestId("sources-row-sales-pg")).not.toHaveClass("row-selected");
  });

  it("closes by its own close, by Escape, and by the row again", async () => {
    render(<SourcesPage />);
    const row = await screen.findByTestId("sources-row-sales-pg");
    await userEvent.click(row);
    await userEvent.click(screen.getByTestId("sources-split-close"));
    expect(panel()).toBeNull();

    await userEvent.click(row);
    await userEvent.keyboard("{Escape}");
    expect(panel()).toBeNull();

    await userEvent.click(row);
    await userEvent.click(row);
    expect(panel()).toBeNull();
  });

  it("puts the source's actions in the panel's head, with the ids they had on its row", async () => {
    render(<SourcesPage />);
    // Not on the row: the list is what gives way when the panel opens.
    await screen.findByTestId("sources-row-events");
    expect(screen.queryByTestId("sources-discover-events")).toBeNull();
    await userEvent.click(screen.getByTestId("sources-row-events"));
    const head = within(panel()!);
    expect(head.getByTestId("sources-discover-events")).toBeInTheDocument();
    expect(head.getByTestId("source-detail-edit")).toBeInTheDocument();
    expect(head.getByTestId("source-detail-delete")).toBeInTheDocument();
  });

  it("opens schema discovery inside the panel, with a way back to the source", async () => {
    render(<SourcesPage />);
    await userEvent.click(await screen.findByTestId("sources-row-events"));
    await userEvent.click(screen.getByTestId("sources-discover-events"));
    expect(within(panel()!).getByTestId("discovery-stub")).toHaveTextContent("events");
    await userEvent.click(screen.getByTestId("sources-working-back"));
    expect(screen.queryByTestId("discovery-stub")).toBeNull();
    expect(screen.getByTestId("source-detail-edit")).toBeInTheDocument(); // the source again
  });

  it("does not close on Escape while a source is being edited", async () => {
    render(<SourcesPage />);
    await userEvent.click(await screen.findByTestId("sources-row-sales-pg"));
    await userEvent.click(screen.getByTestId("source-detail-edit"));
    await screen.findByTestId("sources-edit-submit");
    await userEvent.keyboard("{Escape}");
    expect(screen.getByTestId("sources-edit-submit")).toBeInTheDocument();
  });
});

/** "+ Source", then a type from the picker it opens: the create form, with that type. */
async function openCreate(type = "postgresql"): Promise<void> {
  await userEvent.click(await screen.findByTestId("sources-add-toggle"));
  // An option may be listed under more than one heading of the picker; any one picks the type.
  await userEvent.click((await screen.findAllByTestId(`source-type-option-${type}`))[0]);
}

describe("+ Source asks only what a source needs in order to exist", () => {
  it("opens the type picker first; a choice opens the form with that type, none opens nothing", async () => {
    render(<SourcesPage />);
    await userEvent.click(await screen.findByTestId("sources-add-toggle"));
    expect(await screen.findByTestId("source-type-picker")).toBeInTheDocument();
    expect(screen.queryByTestId("sources-id-input")).toBeNull();
    await userEvent.click(await screen.findByTestId("source-type-picker-close"));
    await waitFor(() => expect(screen.queryByTestId("source-type-picker-search")).toBeNull());
    expect(screen.queryByTestId("sources-id-input")).toBeNull();
    await openCreate("mysql");
    expect(await screen.findByTestId("sources-id-input")).toBeInTheDocument();
    expect(screen.getByTestId("sources-type-select")).toHaveValue("mysql");
  });

  it("asks a database source for its name, its type and how it is reached", async () => {
    render(<SourcesPage />);
    await openCreate();
    const step = within(panel()!);
    expect(step.getByTestId("sources-id-input")).toBeInTheDocument();
    expect(step.getByTestId("sources-type-select")).toBeInTheDocument();
    expect(step.getByLabelText(/^Host/)).toBeInTheDocument();
    expect(step.getByLabelText(/^Database/)).toBeInTheDocument();
    // What a source can exist without is set afterwards, in its edit form.
    expect(step.queryByLabelText("Description")).toBeNull();
    expect(step.queryByTestId("source-region-select")).toBeNull();
    expect(step.queryByTestId("source-load-management-panel")).toBeNull();
  });

  it("selects the source it created and opens its detail read, the rest at defaults in its edit form", async () => {
    render(<SourcesPage />);
    await openCreate();
    await userEvent.type(screen.getByTestId("sources-id-input"), "crm");
    await userEvent.type(within(panel()!).getByLabelText(/^Host/), "db2");
    await userEvent.type(within(panel()!).getByLabelText(/^Database/), "crm");
    // The list as the server has it once the source exists.
    const made = source({ id: "crm", host: "db2", database: "crm" });
    refetch.mockImplementation(async () => {
      SOURCES = [...SOURCES, made];
      return { data: { sources: SOURCES } };
    });
    await userEvent.click(screen.getByTestId("sources-submit"));
    await waitFor(() => expect(createSource).toHaveBeenCalled());
    expect(createSource.mock.calls[0][0]).toMatchObject({ id: "crm", type: "postgresql" });
    // REQ-2234: the panel opens first on the source's setup; Finish later leaves it for the read.
    await userEvent.click(await screen.findByTestId("source-setup-finish-later"));
    // Its detail, read: the source is saved, so nothing is offered to save.
    const read = await within(panel()!).findByTestId("source-read");
    expect(screen.getByTestId("sources-split-title")).toHaveTextContent("crm");
    expect(screen.queryByTestId("sources-edit-submit")).toBeNull();
    expect(read.querySelectorAll("input, select, textarea")).toHaveLength(0);
    // Edit, asked for: the whole form, with what the short step did not ask.
    await userEvent.click(within(panel()!).getByTestId("source-detail-edit"));
    await screen.findByTestId("sources-edit-submit");
    expect(within(panel()!).getByLabelText("Description")).toHaveValue("");
    await userEvent.click(screen.getByTestId("source-section-load"));
    expect(within(panel()!).getByTestId("source-load-management-panel")).toBeInTheDocument();
  });
});

describe("once a source is saved, its panel opens on registering its tables", () => {
  async function create() {
    render(<SourcesPage />);
    await openCreate();
    await userEvent.type(screen.getByTestId("sources-id-input"), "crm");
    await userEvent.type(within(panel()!).getByLabelText(/^Host/), "db2");
    await userEvent.type(within(panel()!).getByLabelText(/^Database/), "crm");
    const made = source({ id: "crm", host: "db2", database: "crm" });
    refetch.mockImplementation(async () => {
      SOURCES = [...SOURCES, made];
      return { data: { sources: SOURCES } };
    });
    await userEvent.click(screen.getByTestId("sources-submit"));
  }

  it("is Register Table with the source chosen, its tables offered, those needing no input picked", async () => {
    await create();
    const step = within(panel()!);
    expect(await step.findByTestId("register-table-source-select")).toHaveValue("crm");
    // The same form as the Tables page's: one Tables field, no switch between one and several.
    expect(step.queryByRole("radio")).toBeNull();
    const tablesField = step.getByRole("combobox", { name: "Tables" });
    await waitFor(() =>
      expect(step.getByTestId("register-many-tables-submit")).toHaveTextContent("Register 1 table"),
    );
    expect(screen.getByText("accounts", { selector: ".mantine-Pill-label" })).toBeInTheDocument();
    await userEvent.click(tablesField);
    const blobs = screen.getByRole("option", { name: /^audit_blobs/, hidden: true });
    expect(blobs).toHaveAttribute("data-combobox-disabled");
    expect(screen.getByTestId("option-action-audit_blobs")).toHaveTextContent("Register");
    await userEvent.hover(screen.getByTestId("option-not-held-audit_blobs"));
    await waitFor(() =>
      expect(
        screen.getAllByRole("tooltip", { hidden: true }).map((tip) => tip.textContent),
      ).toContain("Needs input: no type was found for body. Register it on its own."),
    );
    // A step in the source's own panel, not a dialog over the page.
    expect(panel()).toContainElement(screen.getByTestId("register-tables-field"));
    // REQ-2234: its choices are the panel's command bar: the form's Register, then Finish later.
    // It cannot be skipped, and has no Cancel.
    const head = within(screen.getByTestId("sources-split-actions"));
    expect(head.getByTestId("register-many-tables-submit")).toBeInTheDocument();
    expect(head.getByTestId("source-setup-finish-later")).toBeInTheDocument();
    expect(screen.queryByTestId("source-setup-skip")).toBeNull();
    expect(screen.queryByTestId("register-table-cancel")).toBeNull();
  });
});

// REQ-2234 (amended 2026-11-27): a source type declares whether its tables are registered through
// the setup flow; those whose tables Provisa itself produces show only their own tabs.
describe("a source's setup strip", () => {
  it("is on an ordinary source's detail", async () => {
    render(<SourcesPage />);
    await userEvent.click(await screen.findByTestId("sources-row-sales-pg"));
    expect(await within(panel()!).findByTestId("source-setup-step")).toBeInTheDocument();
  });

  it.each(["data_profiler", "great_expectations", "soda"])(
    "is not on a %s source's detail, which keeps its own tabs",
    async (type) => {
      SOURCES = [source({}), source({ id: "dq", type, host: "", port: 0, database: "" })];
      render(<SourcesPage />);
      await userEvent.click(await screen.findByTestId("sources-row-dq"));
      expect(screen.getByTestId("sources-split-title")).toHaveTextContent("dq");
      expect(within(panel()!).getByTestId("source-detail-edit")).toBeInTheDocument();
      expect(within(panel()!).getByTestId("source-section-overview")).toBeInTheDocument();
      expect(within(panel()!).queryByTestId("source-setup-step")).toBeNull();
      expect(screen.queryByText("Register tables")).toBeNull();
    },
  );
});

describe("while a form is open in the panel", () => {
  it("hides the page's + Source: the panel has its own close", async () => {
    render(<SourcesPage />);
    await openCreate();
    expect(screen.queryByTestId("sources-add-toggle")).toBeNull();
    await userEvent.click(screen.getByTestId("sources-split-close"));
    expect(await screen.findByTestId("sources-add-toggle")).toBeInTheDocument();
  });

  it("has its Save and Cancel in the panel's head, and no row at its foot", async () => {
    render(<SourcesPage />);
    await openCreate();
    const head = screen.getByTestId("sources-split-panel").querySelector(".form-footer--head");
    expect(head).not.toBeNull();
    expect(within(head as HTMLElement).getByTestId("sources-submit")).toBeInTheDocument();
    expect(within(head as HTMLElement).getByTestId("sources-cancel")).toBeInTheDocument();
    expect(document.querySelectorAll('[data-testid="sources-submit"]')).toHaveLength(1);
  });
});

describe("a remote schema's refresh in the panel's head", () => {
  it("is an icon named by its hint, which says so while the refresh runs", async () => {
    SOURCES = [source({ id: "shop-api", type: "openapi", host: "", port: 0, database: "" })];
    let finish: (r: Response) => void = () => {};
    const fetchSpy = vi.mocked(globalThis.fetch);
    const answered = fetchSpy.getMockImplementation();
    fetchSpy.mockImplementation(async (url, init) =>
      String(url).includes("/admin/openapi/refresh/")
        ? new Promise<Response>((resolve) => (finish = resolve))
        : answered!(url, init),
    );
    render(<SourcesPage />);
    await userEvent.click(await screen.findByTestId("sources-row-shop-api"));
    const refresh = screen.getByTestId("sources-refresh-schema-shop-api");
    // No text of its own: an icon, named, in the head's one style.
    expect(refresh).toHaveTextContent("");
    expect(refresh).toHaveAccessibleName("Refresh Schema");
    expect(refresh).toHaveAttribute("data-variant", "subtle");
    expect(refresh.querySelector("svg.lucide-refresh-cw")).not.toBeNull();
    await userEvent.hover(refresh);
    expect(await screen.findByRole("tooltip")).toHaveTextContent("Refresh Schema");

    await userEvent.click(refresh);
    // Running: the icon is busy and its hint says so, held open -- pressing the icon closed the
    // hint, and a busy icon is disabled, so pointing at it would show nothing. Its name stays.
    await waitFor(() => expect(refresh).toHaveAttribute("data-loading", "true"));
    expect(refresh).toHaveAccessibleName("Refresh Schema");
    await waitFor(() => expect(screen.getByRole("tooltip")).toHaveTextContent("Refreshing..."));

    finish(new Response(JSON.stringify({})));
    await waitFor(() => expect(refresh).not.toHaveAttribute("data-loading"));
    // Done: the hint is no longer held; pointing at the icon again shows its name.
    await userEvent.unhover(refresh);
    await userEvent.hover(refresh);
    await waitFor(() => expect(screen.getByRole("tooltip")).toHaveTextContent("Refresh Schema"));
  });
});

// REQ-2277 rule 12: the count strip above the Sources list counts its sources by status, and a
// status chip narrows the list to that status.
describe("the Sources count strip", () => {
  beforeEach(() => {
    SOURCES = [
      source({}),
      source({ id: "events", type: "kafka", withdrawn: true }),
      source({ id: "shop-api", type: "openapi", host: "", port: 0, database: "" }),
    ];
  });

  it("counts all sources, the active and the withdrawn", async () => {
    render(<SourcesPage />);
    const strip = await screen.findByTestId("sources-counts");
    expect(within(strip).getByTestId("sources-counts-total")).toHaveTextContent("All3");
    expect(within(strip).getByTestId("sources-counts-active")).toHaveTextContent("Active2");
    expect(within(strip).getByTestId("sources-counts-withdrawn")).toHaveTextContent("Withdrawn1");
  });

  it("lists only the withdrawn sources once its chip is clicked, and all again on All", async () => {
    render(<SourcesPage />);
    await screen.findByTestId("sources-row-shop-api");
    await userEvent.click(screen.getByRole("checkbox", { name: /Withdrawn/ }));
    await waitFor(() => expect(screen.queryByTestId("sources-row-shop-api")).toBeNull());
    expect(screen.queryByTestId("sources-row-sales-pg")).toBeNull();
    expect(screen.getByTestId("sources-row-events")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: /All/ }));
    expect(await screen.findByTestId("sources-row-shop-api")).toBeInTheDocument();
  });

  it("opens narrowed to the status a link names, counting under the search", async () => {
    render(<SourcesPage />, { initialEntries: ["/sources?status=active&search=sales"] });
    await screen.findByTestId("sources-row-sales-pg");
    expect(screen.queryByTestId("sources-row-events")).toBeNull();
    expect(screen.queryByTestId("sources-row-shop-api")).toBeNull();
    // "sales" is the database of the withdrawn "events" too: counted, though its status hides it.
    expect(screen.getByTestId("sources-counts-total")).toHaveTextContent("All2");
    expect(screen.getByTestId("sources-counts-withdrawn")).toHaveTextContent("Withdrawn1");
    expect(screen.getByRole("checkbox", { name: /Active/ })).toBeChecked();
  });
});
