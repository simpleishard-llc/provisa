// Copyright (c) 2026 Kenneth Stott
// Canary: a8f51d07-3b6e-4c92-8e04-c71b9d25f6a0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2371 (amended 2026-12-24): a run's suggested MDM mapping is reviewed and created: where a
// system's keys read two ways the person chooses, and a view is created only with counts of the
// SQL shown. A run with none shows nothing.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18n from "../../../i18n";
import { renderWithProviders } from "../../../test-utils/render";
import {
  acceptMdmMapping,
  chooseMdmReadings,
  fetchMdmMappings,
  previewMdmMapping,
} from "../../../api/admin";
import { notifySuccess } from "../../../lib/notifySuccess";
import { MdmMapping } from "../MdmMapping";
import { PREVIEW_BOTH, PREVIEW_ONE, SQL_BOTH, SQL_ONE, SUGGESTION } from "./mdmSuggestion";

vi.mock("../../../lib/viewDomains", () => ({ useViewDomains: () => new Set(["mdm"]) }));
vi.mock("../../../api/admin", async (original) => ({
  ...(await original<typeof import("../../../api/admin")>()),
  fetchMdmMappings: vi.fn(),
  chooseMdmReadings: vi.fn(),
  previewMdmMapping: vi.fn(),
  acceptMdmMapping: vi.fn(),
}));
vi.mock("../../../lib/notifySuccess", () => ({ notifySuccess: vi.fn() }));
// The editor's own behavior is its tests'; here it is its text.
vi.mock("../../CodeEditorField", () => ({
  CodeEditorField: (p: {
    label: string;
    value: string;
    error?: string;
    onChange: (v: string) => void;
  }) => (
    <>
      <textarea aria-label={p.label} value={p.value} onChange={(e) => p.onChange(e.target.value)} />
      {p.error && <p>{p.error}</p>}
    </>
  ),
}));

const create = () => screen.getByTestId("mdm-mapping-create");

async function review() {
  renderWithProviders(<MdmMapping runId={7} />);
  await userEvent.click(await screen.findByTestId("mdm-mapping-review-0"));
}

async function chooseStripe() {
  await userEvent.click(screen.getByTestId("mdm-mapping-pick-1"));
  await userEvent.click(
    await screen.findByRole("option", { name: /^stripe\.customers: id = cus_Q1/, hidden: true }),
  );
}

beforeEach(() => {
  vi.mocked(notifySuccess).mockReset();
  vi.mocked(fetchMdmMappings)
    .mockReset()
    .mockResolvedValue({ suggestions: [SUGGESTION], unread: [] });
  vi.mocked(chooseMdmReadings)
    .mockReset()
    .mockResolvedValue({ sql: SQL_BOTH, preview: PREVIEW_BOTH });
  vi.mocked(previewMdmMapping).mockReset().mockResolvedValue(PREVIEW_ONE);
  vi.mocked(acceptMdmMapping)
    .mockReset()
    .mockResolvedValue({ name: "xref_mdm_mapping", status: "created" });
});

describe("MdmMapping", () => {
  it("shows nothing where no table looks like an external MDM's", async () => {
    vi.mocked(fetchMdmMappings).mockResolvedValue({ suggestions: [], unread: [] });
    renderWithProviders(<MdmMapping runId={7} />);
    await waitFor(() => expect(fetchMdmMappings).toHaveBeenCalledWith(7, new Set(["mdm"])));
    expect(screen.queryByTestId("mdm-mapping-0")).toBeNull();
    expect(screen.queryByTestId("mdm-mapping-error")).toBeNull();
  });

  it("says why the tables could not be looked at", async () => {
    vi.mocked(fetchMdmMappings).mockRejectedValue(new Error("no answer"));
    renderWithProviders(<MdmMapping runId={7} />);
    expect(await screen.findByTestId("mdm-mapping-error")).toHaveTextContent("no answer");
  });

  it("names each table that could not be read, with why", async () => {
    vi.mocked(fetchMdmMappings).mockResolvedValue({
      suggestions: [],
      unread: [{ table: "mdm.gone", reason: "no connection" }],
    });
    renderWithProviders(<MdmMapping runId={7} />);
    expect(await screen.findByTestId("mdm-mapping-unread")).toHaveTextContent(
      "mdm.gone: no connection",
    );
  });

  it("shows the counts, the rows not applied and the systems left out", async () => {
    await review();
    const gives = screen.getByTestId("mdm-mapping-gives");
    expect(within(gives).getByText("salesforce.accounts")).toBeInTheDocument();
    expect(gives).toHaveTextContent(
      "no row has these keys: 2 (for example 001Hs00001, 001Hs00009)",
    );
    expect(screen.getByTestId("mdm-mapping-uncovered")).toHaveTextContent("jira: 31");
    expect(screen.getByTestId("mdm-mapping-checks")).toHaveTextContent(
      "Larkspur Labs and Larkspur Foods: differ",
    );
  });

  it("creates the view once a system read two ways is chosen", async () => {
    await review();
    expect(create()).toBeDisabled();
    await chooseStripe();
    await waitFor(() => expect(create()).toBeEnabled());
    const sent = vi.mocked(chooseMdmReadings).mock.calls[0][0];
    expect(sent.rules.map((r) => r.table_id)).toEqual([1, 2]);
    expect(screen.getByLabelText(/^SQL of the view/)).toHaveValue(SQL_BOTH);
    await userEvent.click(create());
    await waitFor(() =>
      expect(acceptMdmMapping).toHaveBeenCalledWith({
        name: "xref_mdm_mapping",
        domain_id: "mdm",
        sql: SQL_BOTH,
      }),
    );
    expect(await screen.findByTestId("mdm-mapping-0")).toHaveTextContent(
      "the view xref_mdm_mapping was created and marked as an MDM mapping",
    );
    expect(screen.queryByTestId("mdm-mapping-review-0")).toBeNull();
    expect(notifySuccess).toHaveBeenCalledOnce();
  });

  it("creates edited SQL only once it is counted", async () => {
    await review();
    await userEvent.type(screen.getByLabelText(/^SQL of the view/), " ");
    expect(create()).toBeDisabled();
    expect(screen.queryByTestId("mdm-mapping-gives")).toBeNull();
    await userEvent.click(screen.getByTestId("mdm-mapping-count"));
    await waitFor(() => expect(create()).toBeEnabled());
    expect(previewMdmMapping).toHaveBeenCalledWith("customer", `${SQL_ONE} `);
    expect(screen.getByTestId("mdm-mapping-gives")).toBeInTheDocument();
  });

  it("asks for the SQL when it is counted empty", async () => {
    await review();
    await userEvent.clear(screen.getByLabelText(/^SQL of the view/));
    await userEvent.click(screen.getByTestId("mdm-mapping-count"));
    expect(previewMdmMapping).not.toHaveBeenCalled();
    expect(await screen.findByText(i18n.t("common.required"))).toBeInTheDocument();
  });

  it("keeps the dialog and says why when the view is refused", async () => {
    vi.mocked(acceptMdmMapping).mockRejectedValue(new Error("name taken"));
    await review();
    await chooseStripe();
    await waitFor(() => expect(create()).toBeEnabled());
    await userEvent.click(create());
    expect(await screen.findByTestId("mdm-mapping-problem")).toHaveTextContent("name taken");
    expect(create()).toBeEnabled();
  });

  it("says a view that waits for approval is not created yet", async () => {
    vi.mocked(acceptMdmMapping).mockResolvedValue({ name: "xref_mdm_mapping", status: "queued" });
    await review();
    await chooseStripe();
    await waitFor(() => expect(create()).toBeEnabled());
    await userEvent.click(create());
    expect(await screen.findByTestId("mdm-mapping-0")).toHaveTextContent("waits for approval");
    expect(notifySuccess).not.toHaveBeenCalled();
  });
});
