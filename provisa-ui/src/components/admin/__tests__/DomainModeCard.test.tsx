// Copyright (c) 2026 Kenneth Stott
// Canary: a503a4ff-fdcd-4fe9-9dbf-00891ce6d47b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2400: a fresh install runs with domains off, and Admin > Domains has the switch that turns
// them on. Moving the switch opens a confirmation that states what changes; only its confirm applies
// the mode. The mode changes only while the org has no catalog (REQ-1919): the switch deletes
// nothing, and when the server refuses it, the card shows the refusal, which counts what exists.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "../../../test-utils/render";
import { DomainModeCard } from "../settingsCards";
import * as api from "../../../api/admin";

vi.mock("../../../api/admin", async (orig) => ({
  ...(await orig<typeof import("../../../api/admin")>()),
  fetchSettings: vi.fn(),
  setDomainPolicy: vi.fn(),
}));

type Settings = Awaited<ReturnType<typeof api.fetchSettings>>;
const settings = (use_domains: boolean | null) =>
  ({ naming: { use_domains, default_domain: "default" } }) as unknown as Settings;

async function renderCard(use_domains: boolean | null, onApplied = vi.fn()) {
  vi.mocked(api.fetchSettings).mockResolvedValue(settings(use_domains));
  render(<DomainModeCard onApplied={onApplied} />);
  await waitFor(() => expect(api.fetchSettings).toHaveBeenCalled());
  const toggle = screen.getByTestId("use-domains-switch") as HTMLInputElement;
  await waitFor(() => expect(toggle.checked).toBe(use_domains === true));
  return { toggle, onApplied };
}

describe("DomainModeCard", () => {
  beforeEach(() => {
    vi.mocked(api.fetchSettings).mockReset();
    vi.mocked(api.setDomainPolicy).mockReset();
  });

  it("shows domains off on an install that runs without them", async () => {
    const { toggle } = await renderCard(false);
    expect(toggle).toHaveAttribute("type", "checkbox");
    expect(screen.getByText("Use domains")).toBeInTheDocument();
  });

  it("reads a deployment that never set the policy as off", async () => {
    await renderCard(null);
  });

  it("turns domains on only after the confirmation states what changes", async () => {
    vi.mocked(api.setDomainPolicy).mockResolvedValue({ success: true, use_domains: true });
    const { toggle, onApplied } = await renderCard(false);

    fireEvent.click(toggle);

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Turn domains on?");
    expect(dialog).toHaveTextContent("names its domain");
    expect(dialog).toHaveTextContent("each role reaches only the domains it lists");
    expect(dialog).toHaveTextContent("Nothing is deleted.");
    expect(api.setDomainPolicy).not.toHaveBeenCalled();

    vi.mocked(api.fetchSettings).mockResolvedValue(settings(true));
    fireEvent.click(screen.getByTestId("domain-mode-confirm-confirm"));

    await waitFor(() =>
      expect(api.setDomainPolicy).toHaveBeenCalledWith({
        use_domains: true,
        default_domain: "default",
      }),
    );
    await waitFor(() => expect(onApplied).toHaveBeenCalled());
    await waitFor(() => expect(toggle.checked).toBe(true));
    expect(screen.queryByTestId("domain-policy-refused")).toBeNull();
  });

  it("changes nothing when the confirmation is cancelled", async () => {
    const { toggle, onApplied } = await renderCard(false);

    fireEvent.click(toggle);
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.setDomainPolicy).not.toHaveBeenCalled();
    expect(onApplied).not.toHaveBeenCalled();
    expect(toggle.checked).toBe(false);
  });

  it("states what turning domains off changes", async () => {
    vi.mocked(api.setDomainPolicy).mockResolvedValue({ success: true, use_domains: false });
    const { toggle } = await renderCard(true);

    fireEvent.click(toggle);

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Turn domains off?");
    expect(dialog).toHaveTextContent("stored under one default domain");
    fireEvent.click(screen.getByTestId("domain-mode-confirm-confirm"));
    await waitFor(() =>
      expect(api.setDomainPolicy).toHaveBeenCalledWith({
        use_domains: false,
        default_domain: "default",
      }),
    );
  });

  it("shows the server's refusal when the org has a catalog", async () => {
    const refusal =
      "The domain policy cannot change while this organization has a catalog: 3 table(s), 1 source(s), 2 domain(s). Delete them first.";
    vi.mocked(api.setDomainPolicy).mockRejectedValue(new Error(refusal));
    const { toggle, onApplied } = await renderCard(false);

    fireEvent.click(toggle);
    fireEvent.click(await screen.findByTestId("domain-mode-confirm-confirm"));

    expect(await screen.findByTestId("domain-policy-refused")).toHaveTextContent(refusal);
    expect(onApplied).not.toHaveBeenCalled();
    expect(toggle.checked).toBe(false);
  });
});
