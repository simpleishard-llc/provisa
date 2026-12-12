// Copyright (c) 2026 Kenneth Stott
// Canary: 4114661c-0154-44da-b912-1f4f3e8e1c40
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A card whose settings read fails says so in the page's own place (PageErrorBoundary): it does
// not disappear, or show its setting at a default, as if the read had answered.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import type { ReactElement } from "react";
import { render, screen } from "../../../test-utils/render";

vi.mock("../../../api/admin", async (orig) => ({
  ...(await orig<typeof import("../../../api/admin")>()),
  fetchSettings: vi.fn(),
}));

import { fetchSettings } from "../../../api/admin";
import { PageErrorBoundary } from "../../PageErrorBoundary";
import { ConfigFileSection, DomainModeCard, OrgProcessingCards } from "../settingsCards";

describe("a failed settings read is shown", () => {
  beforeEach(() => {
    vi.mocked(fetchSettings).mockReset();
    vi.mocked(fetchSettings).mockRejectedValue(new Error("Settings fetch failed (500)"));
    // React and the boundary both log the error the card throws.
    vi.spyOn(console, "error").mockImplementation(() => {});
  });
  afterEach(() => vi.restoreAllMocks());

  it.each<[string, ReactElement]>([
    ["a card on useSettingsBlocks", <OrgProcessingCards />],
    ["the domain mode card", <DomainModeCard />],
    ["the configuration file section", <ConfigFileSection />],
  ])("by %s", async (_name, card) => {
    render(<PageErrorBoundary>{card}</PageErrorBoundary>);
    expect(await screen.findByTestId("page-error-message")).toHaveTextContent(
      "Settings fetch failed (500)",
    );
  });

  it("and the domain mode switch cannot be moved before the read answers", () => {
    vi.mocked(fetchSettings).mockReturnValue(new Promise(() => {}));
    render(<DomainModeCard />);
    expect(screen.getByTestId("use-domains-switch")).toBeDisabled();
  });
});
