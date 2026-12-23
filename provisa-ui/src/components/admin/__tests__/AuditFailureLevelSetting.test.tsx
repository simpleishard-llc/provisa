// Copyright (c) 2026 Kenneth Stott
// Canary: b3a7c5d1-82f4-4e69-9d0b-71c6e4f2a835
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2410: what a query does when its audit record cannot be saved is a choice on the security
// card, each level by its name in the reader's language; changing it is confirmed.

import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import i18n from "../../../i18n";
import { CatalogCard } from "../SettingField";
import { FormLayout } from "../../form/FormLayout";
import type { CatalogSetting } from "../../../api/admin";

const KEY = "audit.failure_level";

const level = {
  key: KEY,
  type: "enum",
  choices: ["best_effort", "guaranteed"],
  value: "best_effort",
  source: "default",
  default: "best_effort",
  stored: null,
  env: "PROVISA_AUDIT_FAILURE_LEVEL",
  config_key: KEY,
  restart_required: false,
  pending_restart: false,
  secret: false,
  editable: true,
  guard: "confirm",
  updated_by: null,
  updated_at: null,
} as unknown as CatalogSetting;

function renderCard(onSave: (v: Record<string, unknown>, c: string[]) => Promise<unknown>) {
  return render(
    <MantineProvider>
      <FormLayout>
        <CatalogCard cardId="security" title="Security" settings={[level]} onSave={onSave} />
      </FormLayout>
    </MantineProvider>,
  );
}

async function choose(label: string) {
  fireEvent.click(screen.getByTestId(`setting-${KEY}`));
  fireEvent.click(await screen.findByRole("option", { name: label, hidden: true }));
  fireEvent.click(screen.getByRole("button", { name: /save/i }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: /confirm/i }));
}

describe("the audit failure level setting", () => {
  it("shows the level by name and saves another once confirmed", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    renderCard(onSave);
    expect(screen.getByTestId(`setting-${KEY}`)).toHaveValue("Best effort");
    await choose("Guaranteed");
    await waitFor(() => expect(onSave).toHaveBeenCalledWith({ [KEY]: "guaranteed" }, [KEY]));
  });

  it("says why high security refuses Best effort", async () => {
    const refused = Object.assign(new Error("refused"), {
      params: { field: KEY, reason: "high_security_audit", other: "security.mode" },
    });
    renderCard(vi.fn().mockRejectedValue(refused));
    await choose("Guaranteed");
    expect(
      await screen.findByText("High security mode runs at the Guaranteed audit level."),
    ).toBeInTheDocument();
  });

  it.each(["de", "es", "fr", "he", "hi", "it", "ja", "nl", "pt", "ru", "zh", "zh-HK"])(
    "names both levels in %s",
    async (lng) => {
      await i18n.loadLanguages(lng);
      for (const choice of ["best_effort", "guaranteed"]) {
        const key = `settings.${KEY}.choices.${choice}`;
        expect(i18n.exists(key, { lng, fallbackLng: [] })).toBe(true);
        expect(i18n.getFixedT(lng)(key)).not.toBe(i18n.getFixedT("en")(key));
      }
    },
  );
});
