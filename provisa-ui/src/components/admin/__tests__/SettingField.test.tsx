// Copyright (c) 2026 Kenneth Stott
// Canary: 9c3e7a15-4d82-4b60-a1f9-6e0b5d2c8f47
// REQ-1913: catalog-driven settings field, card, pending-restart banner and panel.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import "../../../i18n";
import {
  SettingField,
  CatalogCard,
  PendingRestartBanner,
  SettingsCatalogPanel,
} from "../SettingField";
import { networkTransport } from "../settingGroups";
import { FormLayout } from "../../form/FormLayout";
import type { CatalogSetting, SettingsCatalog } from "../../../api/admin";
import * as api from "../../../api/admin";

vi.mock("../../../api/admin", async (orig) => ({
  ...(await orig<typeof import("../../../api/admin")>()),
  fetchSettingsCatalog: vi.fn(),
  updateSettingsCatalog: vi.fn(),
}));

function mk(over: Partial<CatalogSetting> & { key: string }): CatalogSetting {
  return {
    type: "int",
    value: 120,
    source: "stored",
    default: 120,
    stored: 120,
    env: null,
    config_key: null,
    restart_required: false,
    pending_restart: false,
    secret: false,
    editable: true,
    guard: null,
    updated_by: null,
    updated_at: null,
    min: 1,
    max: 3600,
    ...over,
  } as CatalogSetting;
}

const num = mk({ key: "limits.engine_query_timeout" });
const id = (k: string) => `setting-${k}`;

function wrap(ui: React.ReactElement) {
  // A setting is a field of a form: it is mounted in the layout every form uses.
  return render(
    <MantineProvider>
      <FormLayout>{ui}</FormLayout>
    </MantineProvider>,
  );
}
const noop = () => {};

describe("SettingField", () => {
  it("edits a number draft", () => {
    const onChange = vi.fn();
    wrap(
      <SettingField
        setting={num}
        draft="120"
        error=""
        cleared={false}
        onChange={onChange}
        onClear={noop}
      />,
    );
    const input = screen.getByTestId(id(num.key));
    expect(input).toHaveValue("120");
    fireEvent.change(input, { target: { value: "30" } });
    expect(onChange).toHaveBeenCalledWith("30");
  });

  it("shows a credential field's text again, masked, and edits it like any text", () => {
    // What was typed is what the field holds: a value, or a reference to a secret. It is not
    // a write-only secret: there is no set / not set, and the text comes back.
    const held = "${secret:kaggle_api_token}";
    const credential = mk({
      key: "kaggle.api_token",
      type: "str",
      credential: true,
      value: held,
      default: held,
      stored: null,
      min: undefined,
      max: undefined,
    });
    const onChange = vi.fn();
    wrap(
      <SettingField
        setting={credential}
        draft={held}
        error=""
        cleared={false}
        onChange={onChange}
        onClear={noop}
      />,
    );
    const input = screen.getByTestId(id(credential.key));
    expect(input).toHaveValue(held);
    expect(input).toHaveAttribute("type", "password");
    expect(screen.queryByTestId(`${id(credential.key)}-secret-state`)).toBeNull();
    fireEvent.change(input, { target: { value: "KGAT_typed" } });
    expect(onChange).toHaveBeenCalledWith("KGAT_typed");
  });

  it("shows the restart-required badge only for restart settings", () => {
    const { rerender } = wrap(
      <SettingField
        setting={num}
        draft="120"
        error=""
        cleared={false}
        onChange={noop}
        onClear={noop}
      />,
    );
    expect(screen.queryByTestId(`${id(num.key)}-restart`)).toBeNull();
    rerender(
      <MantineProvider>
        <FormLayout>
          <SettingField
            setting={{ ...num, restart_required: true }}
            draft="120"
            error=""
            cleared={false}
            onChange={noop}
            onClear={noop}
          />
        </FormLayout>
      </MantineProvider>,
    );
    expect(screen.getByTestId(`${id(num.key)}-restart`)).toBeInTheDocument();
  });

  it("names the source unless it is the stored value", () => {
    const { rerender } = wrap(
      <SettingField
        setting={num}
        draft="120"
        error=""
        cleared={false}
        onChange={noop}
        onClear={noop}
      />,
    );
    expect(screen.queryByTestId(`${id(num.key)}-source`)).toBeNull();
    rerender(
      <MantineProvider>
        <FormLayout>
          <SettingField
            setting={{ ...num, source: "env", stored: null }}
            draft="120"
            error=""
            cleared={false}
            onChange={noop}
            onClear={noop}
          />
        </FormLayout>
      </MantineProvider>,
    );
    expect(screen.getByTestId(`${id(num.key)}-source`)).toHaveTextContent(/environment/i);
  });

  it("renders a boolean as a checkbox", () => {
    const onChange = vi.fn();
    wrap(
      <SettingField
        setting={mk({ key: "relationships.auto_track_fk", type: "bool", value: true })}
        draft="true"
        error=""
        cleared={false}
        onChange={onChange}
        onClear={noop}
      />,
    );
    const box = screen.getByTestId(id("relationships.auto_track_fk"));
    expect(box).toBeChecked();
    fireEvent.click(box);
    expect(onChange).toHaveBeenCalledWith("false");
  });

  it("renders an enum as a select of its choices", () => {
    wrap(
      <SettingField
        setting={mk({
          key: "security.mode",
          type: "enum",
          choices: ["standard", "high"],
          value: "standard",
        })}
        draft="standard"
        error=""
        cleared={false}
        onChange={noop}
        onClear={noop}
      />,
    );
    expect(screen.getByTestId(id("security.mode"))).toHaveValue("standard");
  });

  it("shows a secret as set or not set and never echoes a value", () => {
    wrap(
      <SettingField
        setting={mk({
          key: "redis.password",
          type: "secret",
          secret: true,
          set: true,
          value: undefined,
          stored: undefined,
        })}
        draft=""
        error=""
        cleared={false}
        onChange={noop}
        onClear={noop}
      />,
    );
    expect(screen.getByTestId(`${id("redis.password")}-secret-state`)).toHaveTextContent(/set/i);
    expect(screen.getByTestId(id("redis.password"))).toHaveValue("");
    expect(screen.getByTestId(id("redis.password"))).toHaveAttribute("type", "password");
  });

  it("shows a non-editable setting read-only with its reason", () => {
    wrap(
      <SettingField
        setting={mk({
          key: "network.port",
          editable: false,
          readonly_reason: "locates_control_plane",
          value: 8000,
        })}
        draft="8000"
        error=""
        cleared={false}
        onChange={noop}
        onClear={noop}
      />,
    );
    expect(screen.getByTestId(id("network.port"))).toBeDisabled();
    expect(screen.getByTestId(`${id("network.port")}-reason`)).toHaveTextContent(/control plane/i);
  });

  it("shows an inline error and offers reset only when a value is stored", () => {
    const onClear = vi.fn();
    wrap(
      <SettingField
        setting={num}
        draft="0"
        error="Must be at least 1"
        cleared={false}
        onChange={noop}
        onClear={onClear}
      />,
    );
    expect(screen.getByTestId(`${id(num.key)}-error`)).toHaveTextContent("Must be at least 1");
    fireEvent.click(screen.getByTestId(`${id(num.key)}-reset`));
    expect(onClear).toHaveBeenCalled();
  });

  it("offers no reset when nothing is stored", () => {
    wrap(
      <SettingField
        setting={{ ...num, stored: null, source: "default" }}
        draft="120"
        error=""
        cleared={false}
        onChange={noop}
        onClear={noop}
      />,
    );
    expect(screen.queryByTestId(`${id(num.key)}-reset`)).toBeNull();
  });

  it("shows the running value for a restart setting whose stored value differs", () => {
    wrap(
      <SettingField
        setting={mk({
          key: "server.workers",
          restart_required: true,
          value: 2,
          stored: 4,
          pending_restart: true,
        })}
        draft="4"
        error=""
        cleared={false}
        onChange={noop}
        onClear={noop}
      />,
    );
    expect(screen.getByTestId(`${id("server.workers")}-running`)).toHaveTextContent("2");
  });
});

describe("CatalogCard", () => {
  it("starts open and folds by its header, as its groups do", () => {
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[num]} onSave={vi.fn()} />);
    // The header is the accordion's own button: reached by Tab, pressed by Enter or Space.
    const header = screen.getByTestId("settings-card-limits-toggle");
    expect(header.tagName).toBe("BUTTON");
    expect(header).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByTestId(id(num.key))).toBeVisible();
    fireEvent.click(header);
    expect(header).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(header);
    expect(header).toHaveAttribute("aria-expanded", "true");
  });

  it("flows an ungrouped card in the shared form layout; a number is a short field, a list a long one", () => {
    // jsdom does no layout: this proves the structure, not the row a field lands on at a width.
    const list = mk({ key: "limits.allowed_hosts", type: "list", value: ["a"], stored: ["a"] });
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[num, list]} onSave={vi.fn()} />);
    const grid = screen.getByTestId("settings-card-grid");
    expect(grid).toHaveClass("form-layout");
    expect(grid).toContainElement(screen.getByTestId(id(num.key)));
    expect(screen.getByTestId(`${id(list.key)}-field`)).toHaveClass("form-field--long");
    expect(screen.getByTestId(`${id(num.key)}-field`)).toHaveClass("form-field--short");
  });

  it("refuses bad numbers before calling save", async () => {
    const onSave = vi.fn();
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[num]} onSave={onSave} />);
    const input = screen.getByTestId(id(num.key));
    for (const bad of ["abc", "0", "5000", "1.5"]) {
      fireEvent.change(input, { target: { value: bad } });
      fireEvent.click(screen.getByRole("button", { name: /save/i }));
      expect(await screen.findByTestId(`${id(num.key)}-error`)).toBeInTheDocument();
    }
    expect(onSave).not.toHaveBeenCalled();
  });

  it("saves only changed settings, typed, with no confirmations", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    const other = mk({ key: "limits.retry_budget_secs", type: "float", value: 30, stored: 30 });
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[num, other]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(id(num.key)), { target: { value: "45" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave).toHaveBeenCalledWith({ "limits.engine_query_timeout": 45 }, []);
  });

  it("sends null for a reset setting", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[num]} onSave={onSave} />);
    fireEvent.click(screen.getByTestId(`${id(num.key)}-reset`));
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith({ "limits.engine_query_timeout": null }, []),
    );
  });

  it("parses list and map drafts", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    const list = mk({
      key: "udf.allowlist",
      type: "list",
      value: ["a"],
      stored: ["a"],
      min: undefined,
      max: undefined,
    });
    const map = mk({
      key: "x.map",
      type: "map",
      value: {},
      stored: {},
      min: undefined,
      max: undefined,
    });
    wrap(<CatalogCard cardId="c" title="C" settings={[list, map]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(id("udf.allowlist")), { target: { value: "a, b ,, c" } });
    fireEvent.change(screen.getByTestId(id("x.map")), { target: { value: '{"k":1}' } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave).toHaveBeenCalledWith(
      { "udf.allowlist": ["a", "b", "c"], "x.map": { k: 1 } },
      [],
    );
  });

  it("refuses an invalid map document", async () => {
    const onSave = vi.fn();
    const map = mk({
      key: "x.map",
      type: "map",
      value: {},
      stored: {},
      min: undefined,
      max: undefined,
    });
    wrap(<CatalogCard cardId="c" title="C" settings={[map]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(id("x.map")), { target: { value: "{nope" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    expect(await screen.findByTestId(`${id("x.map")}-error`)).toBeInTheDocument();
    expect(onSave).not.toHaveBeenCalled();
  });

  it("sends a secret only when a new value was typed", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    const secret = mk({
      key: "redis.password",
      type: "secret",
      secret: true,
      set: false,
      value: undefined,
      stored: undefined,
      min: undefined,
      max: undefined,
    });
    wrap(<CatalogCard cardId="c" title="C" settings={[secret]} onSave={onSave} />);
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith({}, []));
    fireEvent.change(screen.getByTestId(id("redis.password")), { target: { value: "s3cret" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() =>
      expect(onSave).toHaveBeenLastCalledWith({ "redis.password": "s3cret" }, []),
    );
  });

  it("asks for confirmation on a guarded setting and sends it in confirm", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    const guarded = mk({
      key: "network.port",
      guard: "confirm",
      value: 8000,
      stored: 8000,
      min: 1,
      max: 65535,
    });
    wrap(<CatalogCard cardId="c" title="Network" settings={[guarded]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(id("network.port")), { target: { value: "9000" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    const dialog = await screen.findByRole("dialog");
    expect(onSave).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: /confirm/i }));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith({ "network.port": 9000 }, ["network.port"]),
    );
  });

  // REQ-2171 (JSON FORM SETTINGS): the dialog states what turning a setting on costs, and what
  // turning it off loses; a reset, whose value the deployment decides, states both.
  describe("exact decimals in JSON", () => {
    const exact = (on: boolean) =>
      mk({
        key: "responses.exact_decimals",
        type: "bool",
        guard: "confirm",
        value: on,
        stored: on,
        default: false,
      });
    const key = "responses.exact_decimals";
    const said = () =>
      screen.getAllByTestId("setting-confirm-consequence").map((e) => e.textContent ?? "");

    it.each([
      [false, /sends every decimal as a string/],
      [true, /rounds past about 15 digits/],
    ])("turned from %s, the dialog states the consequence before it saves", async (on, text) => {
      const onSave = vi.fn().mockResolvedValue(undefined);
      wrap(<CatalogCard cardId="c" title="Responses" settings={[exact(on)]} onSave={onSave} />);
      fireEvent.click(screen.getByTestId(id(key)));
      fireEvent.click(screen.getByRole("button", { name: /save/i }));
      const dialog = await screen.findByRole("dialog");
      expect(said()).toHaveLength(1);
      expect(said()[0]).toMatch(text);
      expect(onSave).not.toHaveBeenCalled();
      fireEvent.click(within(dialog).getByRole("button", { name: /confirm/i }));
      await waitFor(() => expect(onSave).toHaveBeenCalledWith({ [key]: !on }, [key]));
    });

    it("reset, the dialog states both", async () => {
      const onSave = vi.fn().mockResolvedValue(undefined);
      wrap(<CatalogCard cardId="c" title="Responses" settings={[exact(true)]} onSave={onSave} />);
      fireEvent.click(screen.getByTestId(`${id(key)}-reset`));
      fireEvent.click(screen.getByRole("button", { name: /save/i }));
      await screen.findByRole("dialog");
      expect(said()).toHaveLength(2);
    });
  });

  it("shows a server reason on the field it names", async () => {
    const onSave = vi.fn().mockRejectedValue(
      Object.assign(new Error("x"), {
        code: "settings.invalid_value",
        params: { field: "limits.engine_query_timeout", reason: "above_max", max: 3600 },
      }),
    );
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[num]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(id(num.key)), { target: { value: "45" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    expect(await screen.findByTestId(`${id(num.key)}-error`)).toHaveTextContent("3600");
  });

  it("shows would_lock_out on the field", async () => {
    const onSave = vi.fn().mockRejectedValue(
      Object.assign(new Error("x"), {
        code: "settings.invalid_value",
        params: { field: "limits.engine_query_timeout", reason: "would_lock_out" },
      }),
    );
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[num]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(id(num.key)), { target: { value: "45" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    expect(await screen.findByTestId(`${id(num.key)}-error`)).toHaveTextContent(/lock/i);
  });
});

describe("map settings with map_keys", () => {
  const timeouts = mk({
    key: "limits.request_timeouts",
    type: "map",
    map_keys: ["graphql", "flight", "pgwire"],
    value: { graphql: 60, flight: 3600, pgwire: 300 },
    stored: { flight: 3600 },
    sources: { graphql: "default", flight: "stored", pgwire: "default" },
    min: 1,
    max: undefined,
  });
  const row = (k: string) => `setting-limits.request_timeouts.${k}`;

  it("renders one row per map key with the effective value and its source", () => {
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[timeouts]} onSave={vi.fn()} />);
    expect(screen.getByTestId(row("graphql"))).toHaveValue("");
    expect(screen.getByTestId(row("graphql"))).toHaveAttribute("placeholder", "60");
    expect(screen.getByTestId(row("flight"))).toHaveValue("3600");
    expect(screen.getByTestId(`${row("graphql")}-source`)).toHaveTextContent(/default/i);
    expect(screen.queryByTestId(`${row("flight")}-source`)).toBeNull();
  });

  it("sends a partial map: changed rows set, a cleared stored row as null, untouched rows not sent", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    const withTwo = {
      ...timeouts,
      stored: { flight: 3600, pgwire: 300 },
    };
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[withTwo]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(row("graphql")), { target: { value: "120" } });
    fireEvent.change(screen.getByTestId(row("flight")), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave).toHaveBeenCalledWith(
      { "limits.request_timeouts": { graphql: 120, flight: null } },
      [],
    );
  });

  it("clearing an unset row sends nothing for it", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[timeouts]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(row("graphql")), { target: { value: "7" } });
    fireEvent.change(screen.getByTestId(row("graphql")), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith({}, []));
  });

  it("validates each entry against min", async () => {
    const onSave = vi.fn();
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[timeouts]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(row("pgwire")), { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    expect(await screen.findByTestId(`${row("pgwire")}-error`)).toBeInTheDocument();
    expect(onSave).not.toHaveBeenCalled();
  });

  it("puts a server error for <key>.<map_key> on that row", async () => {
    const onSave = vi.fn().mockRejectedValue(
      Object.assign(new Error("x"), {
        params: { field: "limits.request_timeouts.pgwire", reason: "below_min", min: 1 },
      }),
    );
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[timeouts]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(row("pgwire")), { target: { value: "5" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    expect(await screen.findByTestId(`${row("pgwire")}-error`)).toHaveTextContent("1");
  });

  const toggle = () => screen.getByTestId("setting-limits.request_timeouts-toggle");

  it("keeps the rows in an expandable panel that starts collapsed", () => {
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[timeouts]} onSave={vi.fn()} />);
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
  });

  it("lays the rows out in the shared form layout inside the panel", () => {
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[timeouts]} onSave={vi.fn()} />);
    const grid = screen.getByTestId("setting-limits.request_timeouts-grid");
    for (const k of ["graphql", "flight", "pgwire"]) {
      expect(grid).toContainElement(screen.getByTestId(row(k)));
    }
    expect(grid).toHaveClass("form-layout");
  });

  it("opens the panel when one of its rows has an error", async () => {
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[timeouts]} onSave={vi.fn()} />);
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
    fireEvent.change(screen.getByTestId(row("pgwire")), { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    expect(await screen.findByTestId(`${row("pgwire")}-error`)).toBeInTheDocument();
    expect(toggle()).toHaveAttribute("aria-expanded", "true");
  });
});

describe("new server reasons", () => {
  it.each([
    "not_an_integer",
    "not_a_boolean",
    "not_a_string",
    "not_a_list",
    "not_a_map",
    "empty",
    "unknown_key",
    "not_editable",
  ])("has a text for %s", async (reason) => {
    const onSave = vi.fn().mockRejectedValue(
      Object.assign(new Error("raw server text"), {
        params: { field: "limits.engine_query_timeout", reason },
      }),
    );
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[num]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(id(num.key)), { target: { value: "45" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    const err = await screen.findByTestId(`${id(num.key)}-error`);
    expect(err.textContent).not.toMatch(/adminPage\.setting\.reason/);
    expect(err.textContent).not.toBe("raw server text");
  });
});

describe("unusable current value", () => {
  it("shows the setting's own error on the field", () => {
    wrap(
      <CatalogCard
        cardId="limits"
        title="Limits"
        settings={[
          mk({
            key: "limits.default_row_limit",
            value: null,
            stored: "abc",
            error: { field: "limits.default_row_limit", source: "stored", reason: "not_a_number" },
          }),
        ]}
        onSave={vi.fn()}
      />,
    );
    expect(screen.getByTestId(id("limits.default_row_limit"))).toHaveValue("abc");
    expect(screen.getByTestId(`${id("limits.default_row_limit")}-error`)).toBeInTheDocument();
  });

  it("has a text for not_encrypted", async () => {
    const onSave = vi.fn().mockRejectedValue(
      Object.assign(new Error("raw server text"), {
        params: { field: "limits.engine_query_timeout", reason: "not_encrypted" },
      }),
    );
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[num]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(id(num.key)), { target: { value: "45" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    const err = await screen.findByTestId(`${id(num.key)}-error`);
    expect(err.textContent).not.toMatch(/adminPage\.setting\.reason/);
    expect(err.textContent).not.toBe("raw server text");
  });
});

describe("new PUT reasons", () => {
  it.each([
    "port_in_use",
    "file_not_found",
    "invalid_tls_pair",
    "redis_tls_required",
    "cannot_decrypt",
    "retry_max_below_interval",
    "memory_below_thread_minimum",
  ])("has a text for %s and shows the other listener", async (reason) => {
    const onSave = vi.fn().mockRejectedValue(
      Object.assign(new Error("raw server text"), {
        params: { field: "limits.engine_query_timeout", reason, other: "server.grpc_port" },
      }),
    );
    wrap(<CatalogCard cardId="limits" title="Limits" settings={[num]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(id(num.key)), { target: { value: "45" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    const err = await screen.findByTestId(`${id(num.key)}-error`);
    expect(err.textContent).not.toMatch(/adminPage\.setting\.reason/);
    expect(err.textContent).not.toBe("raw server text");
    if (
      reason === "port_in_use" ||
      reason === "invalid_tls_pair" ||
      reason === "retry_max_below_interval" ||
      reason === "memory_below_thread_minimum"
    ) {
      expect(err.textContent).toContain("server.grpc_port");
    }
  });
});

describe("PendingRestartBanner", () => {
  it("lists the waiting settings and renders nothing when none wait", () => {
    const { rerender } = wrap(
      <PendingRestartBanner keys={["server.workers", "network.tls_cert"]} />,
    );
    const banner = screen.getByTestId("pending-restart-banner");
    expect(banner).toHaveTextContent("server.workers");
    expect(banner).toHaveTextContent("network.tls_cert");
    rerender(
      <MantineProvider>
        <PendingRestartBanner keys={[]} />
      </MantineProvider>,
    );
    expect(screen.queryByTestId("pending-restart-banner")).toBeNull();
  });
});

describe("network settings grouped by transport", () => {
  const network = [
    mk({ key: "server.hostname", type: "str", value: "h", stored: "h" }),
    mk({ key: "server.grpc_port", value: 50051, stored: 50051, min: 0, max: 65535 }),
    mk({ key: "server.flight_port", value: 8815, stored: 8815, min: 0, max: 65535 }),
    mk({ key: "tls.cert", type: "str", value: "/c.pem", stored: "/c.pem" }),
    mk({ key: "tls.grpc_cert", type: "str", value: "/gc.pem", stored: "/gc.pem" }),
    mk({ key: "tls.grpc_key", type: "str", value: "/gk.pem", stored: "/gk.pem" }),
  ];
  const toggle = (g: string) => screen.getByTestId(`settings-group-${g}-toggle`);
  const flow = (g: string) => screen.getByTestId(`settings-group-${g}-flow`);
  const card = (onSave = vi.fn()) =>
    wrap(
      <CatalogCard
        cardId="c"
        title="Network"
        settings={network}
        onSave={onSave}
        groupBy={networkTransport}
      />,
    );

  it("names the transport a network setting belongs to", () => {
    expect(networkTransport(network[0])).toBe("general");
    expect(networkTransport(network[1])).toBe("grpc");
    expect(networkTransport(network[2])).toBe("flight");
    expect(networkTransport(network[3])).toBe("general");
    expect(networkTransport(network[4])).toBe("grpc");
    expect(networkTransport(mk({ key: "server.airport_port" }))).toBe("airport");
    expect(networkTransport(mk({ key: "tls.pgwire_key" }))).toBe("pgwire");
    expect(networkTransport(mk({ key: "server.flight_compression" }))).toBe("flight");
  });

  it("groups a port-count setting with its transport", () => {
    expect(networkTransport(mk({ key: "server.minted_flight_ports" }))).toBe("minted_flight");
    expect(networkTransport(mk({ key: "server.minted_flight_port" }))).toBe("minted_flight");
  });

  it("puts each transport in its own expandable panel; only General and HTTP starts open", () => {
    card();
    expect(toggle("general")).toHaveAttribute("aria-expanded", "true");
    for (const g of ["grpc", "flight"]) {
      expect(toggle(g)).toHaveAttribute("aria-expanded", "false");
    }
    expect(toggle("grpc")).toHaveTextContent("gRPC");
    expect(toggle("flight")).toHaveTextContent("Arrow Flight");
    fireEvent.click(toggle("grpc"));
    expect(toggle("grpc")).toHaveAttribute("aria-expanded", "true");
    expect(toggle("flight")).toHaveAttribute("aria-expanded", "false");
  });

  it("flows the settings of a transport inside its panel", () => {
    card();
    for (const k of ["server.grpc_port", "tls.grpc_cert", "tls.grpc_key"]) {
      expect(flow("grpc")).toContainElement(screen.getByTestId(`setting-${k}`));
    }
    expect(flow("general")).toContainElement(screen.getByTestId("setting-server.hostname"));
    expect(flow("general")).toContainElement(screen.getByTestId("setting-tls.cert"));
    expect(flow("grpc")).not.toContainElement(screen.getByTestId("setting-server.flight_port"));
    // The panel is the shared form layout, so its rows follow the panel's own width.
    expect(flow("grpc")).toHaveClass("form-layout");
  });

  it("opens the panel of the transport whose setting has an error", async () => {
    card();
    fireEvent.change(screen.getByTestId("setting-server.grpc_port"), { target: { value: "-1" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    expect(await screen.findByTestId("setting-server.grpc_port-error")).toBeInTheDocument();
    expect(toggle("grpc")).toHaveAttribute("aria-expanded", "true");
    expect(toggle("flight")).toHaveAttribute("aria-expanded", "false");
  });

  it("still saves a changed setting from inside a panel", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    card(onSave);
    fireEvent.change(screen.getByTestId("setting-server.flight_port"), {
      target: { value: "9000" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith({ "server.flight_port": 9000 }, []));
  });
});

describe("SettingsCatalogPanel", () => {
  const fetchMock = api.fetchSettingsCatalog as unknown as ReturnType<typeof vi.fn>;
  const updateMock = api.updateSettingsCatalog as unknown as ReturnType<typeof vi.fn>;
  const catalog = (pending: string[] = []): SettingsCatalog => ({
    snapshot_ttl_seconds: 5,
    pending_restart: pending,
    cards: [
      { id: "limits", settings: [num] },
      {
        id: "concurrency",
        settings: [mk({ key: "server.workers", restart_required: true, value: 2, stored: 2 })],
      },
    ],
  });
  beforeEach(() => {
    fetchMock.mockReset();
    updateMock.mockReset();
  });

  it("renders the Public address field in Network and TLS > General and HTTP", async () => {
    // REQ-2135: the catalog the dev-mode caller of a local start is served (GET as anonymous).
    fetchMock.mockResolvedValue({
      snapshot_ttl_seconds: 5,
      pending_restart: [],
      cards: [
        {
          id: "network",
          settings: [
            mk({ key: "server.hostname", type: "str", value: "localhost", stored: null }),
            mk({
              key: "server.public_url",
              type: "str",
              value: null,
              stored: null,
              default: null,
              source: "default",
              min: undefined,
              max: undefined,
            }),
          ],
        },
      ],
    });
    wrap(<SettingsCatalogPanel />);
    const general = await screen.findByTestId("settings-group-general-flow");
    const field = screen.getByTestId("setting-server.public_url");
    expect(general).toContainElement(field);
    expect(field).toBeEnabled();
    const generalToggle = screen.getByTestId("settings-group-general-toggle");
    expect(generalToggle).toHaveTextContent("General and HTTP");
    // Open at first: the field is not behind a second fold.
    expect(generalToggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByTestId("catalog-card-network")).toHaveTextContent("Network and TLS");
    expect(within(general).getByText("Public address")).toBeInTheDocument();
  });

  it("groups the network card by transport", async () => {
    fetchMock.mockResolvedValue({
      snapshot_ttl_seconds: 5,
      pending_restart: [],
      cards: [
        { id: "limits", settings: [num] },
        { id: "network", settings: [mk({ key: "server.grpc_port", value: 50051, stored: 50051 })] },
      ],
    });
    wrap(<SettingsCatalogPanel />);
    expect(await screen.findByTestId("settings-group-grpc-toggle")).toBeInTheDocument();
    expect(screen.getByTestId("catalog-card-limits")).not.toContainElement(
      screen.getByTestId("settings-group-grpc-toggle"),
    );
  });

  // REQ-2282 (amended 2026-12-14, SEARCH STREAMS BY DATABASE): the operator's text search time limit.
  it("shows the text search time limit in the limits card and saves it", async () => {
    const limit = mk({
      key: "search.text_time_limit",
      type: "float",
      value: 30,
      stored: null,
      default: 30,
      source: "default",
      min: 1,
      max: undefined,
    });
    fetchMock.mockResolvedValue({
      snapshot_ttl_seconds: 5,
      pending_restart: [],
      cards: [{ id: "limits", settings: [limit] }],
    });
    updateMock.mockResolvedValue({ updated: ["search.text_time_limit"], pending_restart: [] });
    wrap(<SettingsCatalogPanel />);
    const card = await screen.findByTestId("catalog-card-limits");
    expect(within(card).getByText("Text search time limit")).toBeInTheDocument();
    fireEvent.change(within(card).getByTestId(id("search.text_time_limit")), {
      target: { value: "12" },
    });
    fireEvent.click(within(card).getByRole("button", { name: /save/i }));
    await waitFor(() =>
      expect(updateMock).toHaveBeenCalledWith({ "search.text_time_limit": 12 }, []),
    );
  });

  it("renders one card per catalog card plus the pending banner", async () => {
    fetchMock.mockResolvedValue(catalog(["server.workers"]));
    wrap(<SettingsCatalogPanel />);
    expect(await screen.findByTestId("catalog-card-limits")).toBeInTheDocument();
    expect(screen.getByTestId("catalog-card-concurrency")).toBeInTheDocument();
    expect(screen.getByTestId("pending-restart-banner")).toHaveTextContent("server.workers");
  });

  it("saves through the catalog API and re-reads it", async () => {
    fetchMock.mockResolvedValueOnce(catalog()).mockResolvedValueOnce(catalog(["server.workers"]));
    updateMock.mockResolvedValue({
      updated: ["server.workers"],
      pending_restart: ["server.workers"],
    });
    wrap(<SettingsCatalogPanel />);
    const input = await screen.findByTestId(id("server.workers"));
    fireEvent.change(input, { target: { value: "4" } });
    fireEvent.click(
      within(screen.getByTestId("catalog-card-concurrency")).getByRole("button", { name: /save/i }),
    );
    await waitFor(() => expect(updateMock).toHaveBeenCalledWith({ "server.workers": 4 }, []));
    expect(await screen.findByTestId("pending-restart-banner")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("shows a platform-administrator state on 403, not an empty page", async () => {
    fetchMock.mockRejectedValue(Object.assign(new Error("forbidden"), { status: 403 }));
    wrap(<SettingsCatalogPanel />);
    expect(await screen.findByTestId("catalog-forbidden")).toBeInTheDocument();
    expect(screen.queryByTestId("catalog-card-limits")).toBeNull();
  });

  it("shows other load failures as an error", async () => {
    fetchMock.mockRejectedValue(new Error("boom"));
    wrap(<SettingsCatalogPanel />);
    expect(await screen.findByTestId("catalog-error")).toHaveTextContent("boom");
  });
});

// REQ-2012: a list whose entries are rows of columns is shown and edited as a table.
describe("list settings with columns", () => {
  const prices = mk({
    key: "polly.model_prices",
    type: "list",
    value: ["claude-haiku-5-5 0.1 0.5 0.01 0.125", "openai/gpt-5.4-mini 0.75 4.5 0.075 0.75"],
    stored: null,
    source: "default",
    min: undefined,
    max: undefined,
    columns: ["model", "input", "output", "cache_read", "cache_write"],
  });
  const k = "setting-polly.model_prices";

  it("shows one row per entry under the column headers", () => {
    wrap(<CatalogCard cardId="mcp" title="MCP" settings={[prices]} onSave={vi.fn()} />);
    const table = screen.getByTestId(`${k}-table`);
    expect(
      within(table)
        .getAllByRole("columnheader")
        .map((h) => h.textContent),
    ).toEqual(["Model", "Input", "Output", "Cache read", "Cache write", ""]);
    expect((screen.getByTestId(`${k}-1-model`) as HTMLInputElement).value).toBe(
      "openai/gpt-5.4-mini",
    );
    expect((screen.getByTestId(`${k}-0-cache_write`) as HTMLInputElement).value).toBe("0.125");
  });

  it("saves an edited cell, an added row and a removed one as the list", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    wrap(<CatalogCard cardId="mcp" title="MCP" settings={[prices]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(`${k}-0-output`), { target: { value: "0.6" } });
    fireEvent.click(screen.getByTestId(`${k}-1-remove`));
    fireEvent.click(screen.getByTestId(`${k}-add`));
    const cells: [string, string][] = [
      ["model", "moonshotai/kimi-k3"],
      ["input", "0.73"],
      ["output", "10"],
      ["cache_read", "0.55"],
      ["cache_write", "0.73"],
    ];
    for (const [col, v] of cells) {
      fireEvent.change(screen.getByTestId(`${k}-1-${col}`), { target: { value: v } });
    }
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave).toHaveBeenCalledWith(
      {
        "polly.model_prices": [
          "claude-haiku-5-5 0.1 0.6 0.01 0.125",
          "moonshotai/kimi-k3 0.73 10 0.55 0.73",
        ],
      },
      [],
    );
  });

  it("shows the server's refusal of an entry on the table", async () => {
    const err = Object.assign(new Error("refused"), {
      params: {
        field: "polly.model_prices",
        reason: "price_entry_invalid",
        entry: "claude-haiku-5-5 cheap 0.5 0.01 0.125",
      },
    });
    const onSave = vi.fn().mockRejectedValue(err);
    wrap(<CatalogCard cardId="mcp" title="MCP" settings={[prices]} onSave={onSave} />);
    fireEvent.change(screen.getByTestId(`${k}-0-input`), { target: { value: "cheap" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    expect(await screen.findByTestId(`${k}-error`)).toHaveTextContent(
      "Each entry is a model id and four prices per million tokens: input, output, cache read, cache write (claude-haiku-5-5 cheap 0.5 0.01 0.125).",
    );
  });
});
