// Copyright (c) 2026 Kenneth Stott
// Canary: c8c64405-f023-4894-b5ed-a0bd250860a0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2386: a plain save on the Auth, Federation engine and cache-storage settings is confirmed by
// a green toast; a save that needs a restart says so inline, as a warning, and is not a toast.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MantineProvider } from "@mantine/core";
import "../../../i18n";
import * as api from "../../../api/admin";
import { AuthTab } from "../AuthTab";
import { FederationEngineTab } from "../FederationEngineTab";
import { MaterializedSettingsPanel } from "../CacheStorageTab";

vi.mock("../../../api/admin", async (orig) => ({
  ...(await orig<typeof import("../../../api/admin")>()),
  fetchAuthConfig: vi.fn(),
  setAuthConfig: vi.fn(),
  fetchFederationEngine: vi.fn(),
  setFederationEngine: vi.fn(),
  fetchCacheStorage: vi.fn(),
  setCacheStorage: vi.fn(),
}));
vi.mock("../settingsCards", async (orig) => ({
  ...(await orig<typeof import("../settingsCards")>()),
  FederationSettingsCards: () => null,
}));
// REQ-1922: no regions, so the federation page is the one engine form.
vi.mock("../useRegionEngines", () => ({ useRegionEngines: () => ({ status: "none" }) }));

const toast = vi.hoisted(() => ({ notifySuccess: vi.fn() }));
vi.mock("../../../lib/notifySuccess", () => toast);

const AUTH: api.AuthConfigState = {
  provider: "ldap",
  providers: [
    {
      key: "ldap",
      label: "LDAP",
      description: "Directory username and password.",
      config_fields: [
        { config_key: "server_url", label: "Server URL", type: "string", required: true },
      ],
    },
  ],
  config: { ldap: { server_url: "ldap://directory.example:389" } },
  secret_set: { ldap: {} },
  common: {
    default_role: "analyst",
    assignments_source: "claims",
    trust_upstream: false,
    allow_simple_auth: false,
    allow_registration: true,
  },
  restart_required_note: "restart",
};

const ENGINE: api.FederationEngineState = {
  current: "duckdb",
  persisted: "duckdb",
  env_pinned_engine: null,
  config: {},
  secret_set: {},
  engines: [
    {
      key: "duckdb",
      label: "DuckDB",
      description: "In-process.",
      config_fields: [],
      unavailable: null,
    },
  ],
  restart_required_note: "restart",
};

const STORAGE: api.CacheStorageState = {
  cache: { enabled: false, redis_url: "", default_ttl: null },
  materialized_views: { default_ttl: 300 },
  materialize: { store_url: "", default_store_url: "duckdb:///mv.db" },
  restart_required_note: "restart",
};

type Case = {
  name: string;
  ui: () => React.ReactElement;
  save: () => Promise<HTMLElement>;
  answer: (restart: boolean) => void;
  restartText: string;
};

const CASES: Case[] = [
  {
    name: "auth",
    ui: () => <AuthTab />,
    save: () => screen.findByTestId("auth-save-button"),
    answer: (restart) =>
      vi.mocked(api.setAuthConfig).mockResolvedValue({ success: true, restart_required: restart }),
    restartText: "Saved. Restart the service to apply.",
  },
  {
    name: "federation engine",
    ui: () => <FederationEngineTab />,
    save: () => screen.findByTestId("federation-engine-save-button"),
    answer: (restart) =>
      vi
        .mocked(api.setFederationEngine)
        .mockResolvedValue({ success: true, restart_required: restart } as never),
    restartText: "Saved. Restart the service to apply the new federation engine.",
  },
  {
    name: "cache storage",
    ui: () => <MaterializedSettingsPanel />,
    save: async () => {
      await userEvent.click(await screen.findByRole("button", { name: /settings/i }));
      return screen.findByTestId("cache-storage-save");
    },
    answer: (restart) =>
      vi
        .mocked(api.setCacheStorage)
        .mockResolvedValue({ success: true, updated: [], restart_required: restart }),
    restartText: "Saved. Restart the service to apply.",
  },
];

beforeEach(() => {
  toast.notifySuccess.mockReset();
  vi.mocked(api.fetchAuthConfig).mockReset().mockResolvedValue(AUTH);
  vi.mocked(api.setAuthConfig).mockReset();
  vi.mocked(api.fetchFederationEngine).mockReset().mockResolvedValue(ENGINE);
  vi.mocked(api.setFederationEngine).mockReset();
  vi.mocked(api.fetchCacheStorage).mockReset().mockResolvedValue(STORAGE);
  vi.mocked(api.setCacheStorage).mockReset();
});

describe("a settings save is confirmed by a toast, a restart by an inline warning", () => {
  it.each(CASES)("$name: a save that needs no restart is a toast", async (c) => {
    c.answer(false);
    render(<MantineProvider>{c.ui()}</MantineProvider>);
    await userEvent.click(await c.save());
    await waitFor(() => expect(toast.notifySuccess).toHaveBeenCalledWith("Saved."));
    expect(screen.queryByText("Saved.")).toBeNull();
  });

  it.each(CASES)("$name: a save that needs a restart says so inline", async (c) => {
    c.answer(true);
    render(<MantineProvider>{c.ui()}</MantineProvider>);
    await userEvent.click(await c.save());
    expect(await screen.findByText(c.restartText)).toBeInTheDocument();
    expect(toast.notifySuccess).not.toHaveBeenCalled();
  });
});
