// Copyright (c) 2026 Kenneth Stott
// Canary: 9d3659c4-9828-4a0c-b7a7-947f120dcbb3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2192: an OData source is its service URL, its auth and its page bound, with each table's
// capability settings. Detect sends small real requests per table, ticks what passed, says why
// each failed check failed, and saves nothing; the steward may change any setting.

import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, renderInForm, screen, waitFor, within } from "../../../test-utils/render";
import { ODataSourceFields } from "../ODataSourceFields";
import { odataMappingJson, odataSeed } from "../odataSource";
import type { SourceFormState } from "../SourceFormFields";

const detect = vi.fn();
vi.mock("../../../hooks/useODataSource", () => ({
  useDetectODataSource: () => ({ detect, loading: false }),
}));

const pass = (capability: string, column: string | null = null) => ({
  capability,
  column,
  passed: true,
  reason: "",
});
const fail = (capability: string, reason: string, column: string | null = null) => ({
  capability,
  column,
  passed: false,
  reason,
});

const DETECTION = {
  version: "4.0",
  tables: [
    {
      table: "Orders",
      checks: [
        pass("top"),
        fail("skip", "$skip=1 answered the first row again"),
        pass("select"),
        fail("orderby", "the service answered 400: the query option $orderby is not supported"),
        pass("count"),
        pass("filter", "OrderID"),
        fail("filter", "$filter=Note ne 'note 1' was not applied", "Note"),
        fail("nextlink", "the service answered all 12 rows in one page"),
      ],
      capability: { filterable: ["OrderID"], top: true, skip: false },
      paging: false,
    },
    {
      table: "Customers",
      checks: [pass("top"), pass("skip"), pass("filter", "CustomerID")],
      capability: { filterable: ["CustomerID"], top: true, skip: true },
      paging: true,
    },
  ],
};

const onFields = vi.fn();
/** The settings the form last held (its auth stays none in these). */
const held = () => onFields.mock.lastCall?.[0] as Record<string, string>;

function Harness({ seed = {} }: { seed?: Record<string, string> }) {
  const [form, setForm] = useState({ id: "sales", path: "" } as SourceFormState);
  const [fields, setFields] = useState<Record<string, string>>(seed);
  const [authType, setAuthType] = useState("none");
  return (
    <ODataSourceFields
      form={form}
      setForm={setForm}
      authType={authType}
      setAuthType={setAuthType}
      fields={fields}
      setFields={(f) => {
        onFields(f);
        setFields(f);
      }}
    />
  );
}

const checkbox = (testId: string) => screen.getByTestId(testId) as HTMLInputElement;

describe("the OData fields", () => {
  it("Detect ticks what passed per table and says why each failed check failed", async () => {
    detect.mockResolvedValue(DETECTION);
    renderInForm(<Harness />);
    // REQ-1968: Detect without a service URL marks the field and sends nothing.
    fireEvent.click(screen.getByTestId("odata-source-detect"));
    expect(detect).not.toHaveBeenCalled();
    expect(screen.getByTestId("odata-source-uri-input")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByTestId("odata-source-no-tables")).toBeTruthy();
    fireEvent.change(screen.getByTestId("odata-source-uri-input"), {
      target: { value: "https://svc.example.com/odata" },
    });
    // Nothing is checked until Detect is pressed.
    expect(detect).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("odata-source-detect"));
    await waitFor(() => expect(screen.getByTestId("odata-source-checks-Orders")).toBeTruthy());
    expect(detect).toHaveBeenCalledWith({
      uri: "https://svc.example.com/odata",
      authType: "none",
      username: "",
      password: "",
      token: "",
      header: "",
      tokenUrl: "",
      clientId: "",
      clientSecret: "",
      brand: "",
      sapClient: "",
    });
    expect(checkbox("odata-source-top-Orders").checked).toBe(true);
    expect(checkbox("odata-source-skip-Orders").checked).toBe(false);
    expect(checkbox("odata-source-skip-Customers").checked).toBe(true);
    const orders = screen.getByTestId("odata-source-table-Orders");
    expect(within(orders).getByText("OrderID")).toBeTruthy(); // the ticked filter column
    expect(screen.getByTestId("odata-source-check-Orders-orderby")).toHaveTextContent(
      "$orderby: failed (the service answered 400: the query option $orderby is not supported)",
    );
    expect(screen.getByTestId("odata-source-check-Orders-filter-Note")).toHaveTextContent(
      "$filter on Note: failed ($filter=Note ne 'note 1' was not applied)",
    );
    expect(screen.getByTestId("odata-source-check-Orders-count")).toHaveTextContent(
      "$count: passed",
    );
    // A table with no working paging says so; one that pages does not.
    expect(screen.getByTestId("odata-source-no-paging-Orders")).toBeTruthy();
    expect(screen.queryByTestId("odata-source-no-paging-Customers")).toBeNull();
    expect(JSON.parse(odataMappingJson("none", held()))).toEqual({
      capabilities: {
        Orders: { filterable: ["OrderID"], top: true, skip: false },
        Customers: { filterable: ["CustomerID"], top: true, skip: true },
      },
    });
  });

  it("lets the steward override a setting Detect gave", async () => {
    detect.mockResolvedValue(DETECTION);
    renderInForm(<Harness />);
    fireEvent.change(screen.getByTestId("odata-source-uri-input"), {
      target: { value: "https://svc.example.com/odata" },
    });
    fireEvent.click(screen.getByTestId("odata-source-detect"));
    await waitFor(() => expect(screen.getByTestId("odata-source-skip-Orders")).toBeTruthy());
    fireEvent.click(screen.getByTestId("odata-source-skip-Orders"));
    expect(checkbox("odata-source-skip-Orders").checked).toBe(true);
    const mapping = JSON.parse(odataMappingJson("none", held()));
    expect(mapping.capabilities.Orders).toEqual({ filterable: ["OrderID"], top: true, skip: true });
  });

  it("shows a Detect the service refused as its error", async () => {
    detect.mockRejectedValue(new Error("https://x/: no OData service answers there"));
    renderInForm(<Harness />);
    fireEvent.change(screen.getByTestId("odata-source-uri-input"), {
      target: { value: "https://x/" },
    });
    fireEvent.click(screen.getByTestId("odata-source-detect"));
    expect(await screen.findByTestId("odata-source-detect-error")).toHaveTextContent(
      "no OData service answers there",
    );
  });

  it("opens a saved source's settings again as its mapping keeps them", () => {
    const mapping = JSON.stringify({
      auth: { type: "bearer", token: "${secret:SALES}" },
      capabilities: { Orders: { filterable: ["OrderID"], top: true, skip: true } },
      max_pages: 20,
    });
    const seed = odataSeed(mapping);
    expect(seed.authType).toBe("bearer");
    expect(JSON.parse(odataMappingJson(seed.authType, seed.authFields))).toEqual(
      JSON.parse(mapping),
    );
    renderInForm(<Harness seed={seed.authFields} />);
    expect(checkbox("odata-source-skip-Orders").checked).toBe(true);
    expect(screen.getByTestId("odata-source-max-pages-input")).toHaveValue("20");
    // A table's checks show only after a Detect.
    expect(screen.queryByTestId("odata-source-checks-Orders")).toBeNull();
  });
});
