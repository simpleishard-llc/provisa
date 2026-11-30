// Copyright (c) 2026 Kenneth Stott
// Canary: cd3cb28a-83a8-4b39-b4b2-571de88e20bd
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1923, REQ-2192 (amended 2026-11-30): the SAP source's form adds to the OData form only what
// SAP needs -- the system's address, its client and SAP's auth -- lists the services the system's
// catalog offers so the steward picks one, and is saved as an OData source whose hints name the
// brand.

import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, renderInForm, screen, waitFor } from "../../../test-utils/render";
import { SapSourceFields } from "../SapSourceFields";
import { SAP, SAP_AUTH_TYPES, sapHints, sapMappingJson, sapSeed } from "../sapSource";
import { BRAND_AUTH, BRAND_CARRIER, SOURCE_TYPES } from "../constants";
import { backendType, sourceTypeLabel } from "../sourceHelpers";
import type { SourceFormState } from "../SourceFormFields";

const list = vi.fn();
vi.mock("../../../hooks/useSapServices", () => ({
  useSapServices: () => ({ list, loading: false }),
}));
const detect = vi.fn();
vi.mock("../../../hooks/useODataSource", () => ({
  useDetectODataSource: () => ({ detect, loading: false }),
}));

const SYSTEM = "https://sandbox.api.sap.com/s4hanacloud";
const ORDERS_URL = `${SYSTEM}/sap/opu/odata/sap/API_SALES_ORDER_SRV`;
const SERVICES = [
  {
    id: "API_SALES_ORDER_SRV_0001",
    name: "API_SALES_ORDER_SRV",
    version: 1,
    title: "Sales Order (A2X)",
    description: "Sales orders",
    url: ORDERS_URL,
  },
  {
    id: "API_PRODUCT_SRV_0001",
    name: "API_PRODUCT_SRV",
    version: 1,
    title: "Product Master (A2X)",
    description: "Products",
    url: `${SYSTEM}/sap/opu/odata/sap/API_PRODUCT_SRV`,
  },
];

const onForm = vi.fn();
const onFields = vi.fn();
/** What the form last held. */
const held = {
  get form() {
    return onForm.mock.lastCall?.[0] as SourceFormState | undefined;
  },
  get fields() {
    return (onFields.mock.lastCall?.[0] ?? {}) as Record<string, string>;
  },
};

function Harness({ seed = {}, auth = "header" }: { seed?: Record<string, string>; auth?: string }) {
  const [form, setForm] = useState({ id: "s4", path: "", type: SAP } as SourceFormState);
  const [fields, setFields] = useState<Record<string, string>>(seed);
  const [authType, setAuthType] = useState(auth);
  return (
    <SapSourceFields
      form={form}
      setForm={(f) => {
        onForm(f);
        setForm(f);
      }}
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

const type = (testId: string, value: string) =>
  fireEvent.change(screen.getByTestId(testId), { target: { value } });

describe("the SAP source type", () => {
  it("is offered as SAP, carried by the OData source, its auth a choice on its form", () => {
    expect(SOURCE_TYPES.find((s) => s.value === SAP)).toMatchObject({ label: "SAP" });
    expect(BRAND_CARRIER[SAP]).toBe("odata");
    expect(backendType(SAP)).toBe("odata");
    expect(BRAND_AUTH[SAP]).toBe("choice");
    expect(SAP_AUTH_TYPES).toEqual(["basic", "oauth2_client_credentials", "header"]);
    expect(sourceTypeLabel("odata", JSON.stringify(sapHints()))).toBe("SAP");
  });
});

describe("the SAP fields", () => {
  it("lists the catalog's services and fills the service URL with the one picked", async () => {
    list.mockResolvedValue(SERVICES);
    renderInForm(<Harness />);
    expect(screen.getByTestId("sap-source-list-services")).toBeDisabled();
    type("sap-source-system-url-input", SYSTEM);
    type("sap-source-client-input", "100");
    type("sap-source-credential-input", "${secret:SAP_KEY}");
    fireEvent.click(screen.getByTestId("sap-source-list-services"));
    await waitFor(() => expect(list).toHaveBeenCalled());
    expect(list).toHaveBeenCalledWith({
      systemUrl: SYSTEM,
      sapClient: "100",
      authType: "header",
      username: "",
      password: "",
      token: "${secret:SAP_KEY}",
      header: "",
      tokenUrl: "",
      clientId: "",
      clientSecret: "",
    });
    const select = await screen.findByTestId("sap-source-service-select");
    fireEvent.click(select);
    fireEvent.click(await screen.findByText("API_SALES_ORDER_SRV — Sales Order (A2X)"));
    await waitFor(() => expect(held.form?.path).toBe(ORDERS_URL));
    expect(screen.getByTestId("odata-source-uri-input")).toHaveValue(ORDERS_URL);
  });

  it("shows a catalog the system refused as its error", async () => {
    list.mockRejectedValue(new Error("SAP: the catalog service answered 401: Logon failed"));
    renderInForm(<Harness />);
    type("sap-source-system-url-input", SYSTEM);
    fireEvent.click(screen.getByTestId("sap-source-list-services"));
    expect(await screen.findByTestId("sap-source-list-error")).toHaveTextContent("Logon failed");
  });

  it("leaves the generic auth out and sends the brand and client with Detect", async () => {
    detect.mockResolvedValue({ version: "2.0", tables: [] });
    renderInForm(<Harness />);
    expect(screen.queryByTestId("odata-source-auth-select")).toBeNull();
    type("sap-source-client-input", "100");
    type("odata-source-uri-input", ORDERS_URL);
    fireEvent.click(screen.getByTestId("odata-source-detect"));
    await waitFor(() => expect(detect).toHaveBeenCalled());
    expect(detect.mock.lastCall?.[0]).toMatchObject({
      uri: ORDERS_URL,
      authType: "header",
      brand: SAP,
      sapClient: "100",
    });
  });

  it("asks for the client's token URL, id and secret for OAuth", () => {
    renderInForm(<Harness auth="oauth2_client_credentials" />);
    type("sap-source-token-url-input", "https://auth.example.com/oauth/token");
    type("sap-source-client-id-input", "sb-client");
    type("sap-source-credential-input", "${secret:SAP_CLIENT}");
    expect(JSON.parse(sapMappingJson("oauth2_client_credentials", held.fields)).auth).toEqual({
      type: "oauth2_client_credentials",
      token_url: "https://auth.example.com/oauth/token",
      client_id: "sb-client",
      client_secret: "${secret:SAP_CLIENT}",
    });
  });
});

describe("the SAP source's mapping", () => {
  it("is the OData source's with its system, its client and the key in APIKey", () => {
    const fields = {
      system_url: SYSTEM,
      sap_client: "100",
      token: "${secret:SAP_KEY}",
    };
    expect(JSON.parse(sapMappingJson("header", fields))).toEqual({
      auth: { type: "header", header: "APIKey", token: "${secret:SAP_KEY}" },
      system_url: SYSTEM,
      sap_client: "100",
    });
    expect(sapHints()).toEqual({ brand: SAP });
  });

  it("opens a saved source again, its writes ticked as kept and changeable", () => {
    const mapping = JSON.stringify({
      auth: { type: "basic", username: "COMM_USER", password: "${secret:SAP_PW}" },
      system_url: SYSTEM,
      sap_client: "100",
      capabilities: { A_SalesOrder: { filterable: ["SalesOrder"], top: true, skip: true } },
      writes: { A_SalesOrder: { insert: true, update: true, delete: false } },
      max_pages: 100,
    });
    const seed = sapSeed(mapping);
    expect(seed.authType).toBe("basic");
    expect(JSON.parse(sapMappingJson(seed.authType, seed.authFields))).toEqual(JSON.parse(mapping));
    renderInForm(<Harness seed={seed.authFields} auth="basic" />);
    expect(screen.getByTestId("sap-source-system-url-input")).toHaveValue(SYSTEM);
    const del = screen.getByTestId("odata-source-write-delete-A_SalesOrder") as HTMLInputElement;
    expect(del.checked).toBe(false);
    fireEvent.click(del);
    expect(JSON.parse(sapMappingJson("basic", held.fields)).writes.A_SalesOrder).toEqual({
      insert: true,
      update: true,
      delete: true,
    });
  });
});
