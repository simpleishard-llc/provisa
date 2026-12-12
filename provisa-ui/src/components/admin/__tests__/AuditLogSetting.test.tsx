// Copyright (c) 2026 Kenneth Stott
// Canary: 7d2e9b14-63a8-4f50-b1c7-e94a0d5f2c38
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-596 / REQ-1386 (amended 2026-12-11): the query audit log is an operator setting, shown on
// the settings page's security card as a tick, on by default; turning it off is confirmed.

import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import "../../../i18n";
import { CatalogCard } from "../SettingField";
import { FormLayout } from "../../form/FormLayout";
import type { CatalogSetting } from "../../../api/admin";

const KEY = "audit.query_log";

const auditLog = {
  key: KEY,
  type: "bool",
  value: true,
  source: "default",
  default: true,
  stored: null,
  env: "PROVISA_AUDIT_QUERY_LOG",
  config_key: null,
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
        <CatalogCard cardId="security" title="Security" settings={[auditLog]} onSave={onSave} />
      </FormLayout>
    </MantineProvider>,
  );
}

describe("the query audit log setting", () => {
  it("is a named tick, on by default", () => {
    renderCard(vi.fn());
    const tick = screen.getByTestId(`setting-${KEY}`);
    expect(tick).toBeChecked();
    expect(screen.getByText("Query audit log")).toBeInTheDocument();
  });

  it("is turned off only once the change is confirmed", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    renderCard(onSave);
    fireEvent.click(screen.getByTestId(`setting-${KEY}`));
    expect(screen.getByTestId(`setting-${KEY}`)).not.toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    const dialog = await screen.findByRole("dialog");
    expect(onSave).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: /confirm/i }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith({ [KEY]: false }, [KEY]));
  });
});
