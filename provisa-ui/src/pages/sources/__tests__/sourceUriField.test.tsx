// Copyright (c) 2026 Kenneth Stott
// Canary: e71b4c28-9d35-4a6f-b812-0c5d3f9a6e47
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2400 (amended 2026-12-18, a single URI field): a connection-string source's create form
// offers one URI field beside its detail fields. When it loses focus the URI is read into the
// detail fields and the id is proposed from the database, unless the user typed one. The detail
// fields stay editable. A URI that does not read is refused with what is wrong, and nothing of it
// is applied.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { MutationResult, Source } from "../../../types/admin";

vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  fetchSettings: vi.fn().mockResolvedValue({
    redirect: { enabled: false, threshold: 10000, default_format: "json", ttl: 3600 },
    sampling: { default_sample_size: 1000 },
    cache: { default_ttl: 300 },
    naming: { domain_prefix: false, convention: "none" },
  }),
  fetchSourceReach: vi.fn().mockResolvedValue(null),
}));

vi.mock("../../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../context/AuthContext")>()),
  useAuth: () => ({
    role: "admin",
    selectedRoles: ["admin"],
    capabilities: ["admin"],
    domainAccess: ["*"],
  }),
}));

const ok: MutationResult = { success: true, message: "" };
const SOURCES = [
  {
    id: "tlc",
    type: "postgresql",
    host: "old-db",
    port: 5432,
    database: "tlc",
    username: "svc",
    path: "",
    cacheEnabled: true,
    cacheTtl: 120,
    changeSignal: "ttl",
    mappingJson: null,
    passwordRef: null,
    description: "",
    allowedDomains: [],
    setupOutcomes: { tables: null, relationships: null, query: null, decidedAt: null },
  } as unknown as Source,
];

vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useSources: () => ({ sources: SOURCES, loading: false, refetch: vi.fn() }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
  useCreateSource: () => ({ createSource: vi.fn().mockResolvedValue(ok) }),
  useUpdateSourceCache: () => ({ updateSourceCache: vi.fn().mockResolvedValue(ok) }),
  useUpdateSourceLoadProtection: () => ({
    updateSourceLoadProtection: vi.fn().mockResolvedValue(ok),
  }),
  useUpdateSourceAllowedDomains: () => ({
    updateSourceAllowedDomains: vi.fn().mockResolvedValue(ok),
  }),
  useAvailableSchemas: () => ({ schemas: ["public"], loading: false }),
  useAvailableTables: () => ({ tables: [], loading: false }),
}));

import { SourcesPage } from "../../SourcesPage";
import { forgetSourceKinds } from "../sourceKind";

beforeEach(() => {
  forgetSourceKinds();
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    if (String(url).includes("/admin/source-kinds/")) {
      return new Response(
        JSON.stringify({ cache_ttl_required: false, sentinel_path: true, tables_land: false }),
      );
    }
    return new Response(JSON.stringify({}));
  });
});

const panel = () => screen.getByTestId("sources-split-panel");
const field = (label: RegExp) => within(panel()).getByLabelText(label) as HTMLInputElement;
const uriField = () => screen.getByTestId("source-uri-input") as HTMLInputElement;
const idField = () => screen.getByTestId("sources-id-input") as HTMLInputElement;

/** "+ Source", then a type from the picker it opens. */
async function addSource(type: string): Promise<void> {
  render(<SourcesPage />);
  await userEvent.click(await screen.findByTestId("sources-add-toggle"));
  await userEvent.click((await screen.findAllByTestId(`source-type-option-${type}`))[0]);
  await screen.findByTestId("sources-submit");
}

/** Pastes `uri` into the URI field, then leaves it. */
async function enterUri(uri: string): Promise<void> {
  await userEvent.click(uriField());
  await userEvent.paste(uri);
  await userEvent.tab();
}

describe("the URI field of the create form", () => {
  it("fills the detail fields when it loses focus, and proposes a free id from the database", async () => {
    await addSource("postgresql");
    await enterUri("postgresql://bench:s3cret@db.example.com:35891/tlc");
    expect(field(/^Host/)).toHaveValue("db.example.com");
    expect(field(/^Port/)).toHaveValue("35891");
    expect(field(/^Database/)).toHaveValue("tlc");
    expect(field(/^Username/)).toHaveValue("bench");
    expect(field(/^Password/)).toHaveValue("s3cret");
    // "tlc" is another source's id.
    expect(idField()).toHaveValue("tlc-2");
  });

  it("does not read the URI before it loses focus", async () => {
    await addSource("postgresql");
    await userEvent.click(uriField());
    await userEvent.paste("postgresql://u:p@db.example.com/sales");
    expect(field(/^Host/)).toHaveValue("");
    expect(idField()).toHaveValue("");
  });

  it("keeps an id the user typed", async () => {
    await addSource("postgresql");
    await userEvent.type(idField(), "my-sales");
    await enterUri("postgresql://u:p@db.example.com/sales");
    expect(idField()).toHaveValue("my-sales");
    expect(field(/^Database/)).toHaveValue("sales");
  });

  it("proposes again from a changed URI while the id is still its own proposal", async () => {
    await addSource("postgresql");
    await enterUri("postgresql://u:p@db.example.com/sales");
    expect(idField()).toHaveValue("sales");
    await userEvent.clear(uriField());
    await enterUri("postgresql://u:p@db.example.com/orders");
    expect(idField()).toHaveValue("orders");
  });

  it("leaves the detail fields editable", async () => {
    await addSource("postgresql");
    await enterUri("postgresql://u:p@db.example.com/sales");
    await userEvent.clear(field(/^Host/));
    await userEvent.type(field(/^Host/), "replica.example.com");
    expect(field(/^Host/)).toHaveValue("replica.example.com");
  });

  it("refuses a URI that does not read, saying what is wrong, and applies nothing of it", async () => {
    await addSource("postgresql");
    await enterUri("mysql://u:p@db.example.com/shop");
    expect(
      await within(panel()).findByText(
        "mysql:// is not a PostgreSQL URI: a PostgreSQL URI starts with postgresql://, postgres://.",
      ),
    ).toBeInTheDocument();
    expect(field(/^Host/)).toHaveValue("");
    expect(field(/^Database/)).toHaveValue("");
    expect(idField()).toHaveValue("");
  });

  it("refuses an option the type does not take, naming it, and applies nothing", async () => {
    await addSource("postgresql");
    await enterUri("postgresql://u:p@db.example.com/sales?sslmode=require");
    expect(
      await within(panel()).findByText("A PostgreSQL source takes no options: remove sslmode."),
    ).toBeInTheDocument();
    expect(field(/^Host/)).toHaveValue("");
    expect(field(/^Username/)).toHaveValue("");
  });

  it("serves another connection-string type the same way, with its default port", async () => {
    await addSource("mysql");
    await enterUri("mysql://shop:pw@mysql.internal/shop");
    expect(field(/^Host/)).toHaveValue("mysql.internal");
    expect(field(/^Port/)).toHaveValue("3306");
    expect(idField()).toHaveValue("shop");
  });

  it("is not shown for a type with no standard URI", async () => {
    await addSource("csv");
    expect(screen.queryByTestId("source-uri-input")).toBeNull();
  });
});
