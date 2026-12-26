// Copyright (c) 2026 Kenneth Stott
// Canary: 5e8b2c74-d193-4a6f-8e05-7f1a9c36b0d8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * REQ-2234: Register tables is the one place a table is made. What the Discover and Map table
 * buttons of a source's panel did is a table defined here: a named collection, keyspace and table
 * or topic, the keys of a pattern, the indices of a pattern, a metric over a range; its columns
 * read from the source or written by hand, each picked, typed, renamed, described, keyed or
 * removed before the table goes on to its settings.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";

const api = vi.hoisted(() => ({ discoverSourceSchema: vi.fn(), defineSourceTable: vi.fn() }));
vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  discoverSourceSchema: api.discoverSourceSchema,
  defineSourceTable: api.defineSourceTable,
  fetchIrTypes: () => Promise.resolve(["text", "integer", "double", "timestamp"]),
}));
vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useAvailableSchemas: () => ({ schemas: ["default"], loading: false }),
  useAvailableTables: () => ({ tables: [] as { name: string }[], loading: false }),
}));
vi.mock("../../../hooks/useNameSuggestions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useNameSuggestions")>()),
  useSuggestColumnAliases: () => async (names: string[]) => names.map(() => null),
}));

const { RegisterTableForm } = await import("../RegisterTableForm");

const SOURCES = ["mongodb", "cassandra", "kafka", "redis", "elasticsearch", "prometheus"].map(
  (type) => ({ id: `my-${type}`, type, database: type === "mongodb" ? "shop" : "" }),
);

async function define(type: string) {
  const onContinue = vi.fn();
  const setError = vi.fn();
  render(
    <RegisterTableForm
      sources={SOURCES.map((s) => ({ ...s, allowedDomains: [] })) as never}
      domainHints={["sales"]}
      domainAccess={["*"]}
      checkedDomains={new Set<string>()}
      domainsEnabled
      tables={[]}
      roles={[{ id: "analyst" } as never]}
      suggestTableAlias={vi.fn().mockResolvedValue("")}
      onContinue={onContinue}
      onCancel={() => {}}
      onProductsRegistered={vi.fn()}
      onRegisteredMany={vi.fn()}
      setError={setError}
      initialSourceId={`my-${type}`}
    />,
  );
  const user = userEvent.setup();
  await user.click(
    within(await screen.findByTestId(`register-table-${type}-mode`)).getByText("Defined here"),
  );
  await user.selectOptions(screen.getByTestId("register-table-domain-select"), "sales");
  const proceed = async () => {
    fireEvent.click(screen.getByTestId("register-table-submit"));
    await waitFor(() => expect(onContinue).toHaveBeenCalledTimes(1));
    return onContinue.mock.calls[0][0].input;
  };
  return { user, onContinue, setError, proceed };
}

const fill = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByRole("textbox", { name: label }), { target: { value } });
const cell = (label: string, row: number) =>
  screen.getAllByRole("textbox", { name: label, exact: true } as never)[row];
const type = (label: string, row: number, value: string) =>
  fireEvent.change(cell(label, row), { target: { value } });
const reads = (...columns: [name: string, type: string, path?: string][]) =>
  api.discoverSourceSchema.mockResolvedValue({
    columns: columns.map(([name, dataType, path]) => ({
      name,
      type: dataType,
      description: "",
      source_path: path ?? "",
    })),
  });
async function readColumns() {
  fireEvent.click(screen.getByTestId("discover-schema-btn"));
  await screen.findAllByRole("button", { name: /^Remove column/ });
}
function addColumn(row: number, name: string, path?: string) {
  fireEvent.click(screen.getByTestId("add-column-btn"));
  type("Name", row, name);
  if (path !== undefined) type("Source Path", row, path);
}

beforeEach(() => {
  api.discoverSourceSchema.mockReset();
  api.defineSourceTable.mockReset().mockResolvedValue(undefined);
});

describe("a table defined in Register tables", () => {
  it("is a MongoDB collection by name, its columns read from a sample and edited", async () => {
    reads(["_id", "text", "_id"], ["city", "text", "address.city"], ["junk", "text", "junk"]);
    const { proceed } = await define("mongodb");
    fill(/^Collection/, "users");
    await readColumns();
    expect(api.discoverSourceSchema).toHaveBeenCalledWith("my-mongodb", { collection: "users" });

    fireEvent.click(screen.getByTestId("discover-col-pk-_id"));
    type("Alias", 1, "town");
    type("Description", 1, "Where they live");
    fireEvent.click(screen.getByRole("checkbox", { name: "Select column junk" }));
    addColumn(3, "age", "profile.age");
    addColumn(4, "gone");
    fireEvent.click(screen.getByRole("button", { name: "Remove column gone" }));

    const input = await proceed();
    expect(input).toMatchObject({ sourceId: "my-mongodb", schemaName: "shop", tableName: "users" });
    expect(input.columns).toMatchObject([
      { name: "_id", isPrimaryKey: true, visibleTo: ["analyst"] },
      { name: "city", alias: "town", description: "Where they live", path: "address.city" },
      { name: "age", path: "profile.age" },
    ]);
    // Its source names it: nothing is written to the source's mapping.
    expect(api.defineSourceTable).not.toHaveBeenCalled();
  });

  it("gives a column the type chosen for it", async () => {
    const { user, proceed } = await define("mongodb");
    fill(/^Collection/, "users");
    addColumn(0, "age");
    await user.click(
      screen
        .getAllByRole("textbox", { name: "Type" })
        .concat(screen.queryAllByRole("combobox", { name: "Type" }))[0],
    );
    await user.click(await screen.findByRole("option", { name: "integer" }));
    expect((await proceed()).columns).toMatchObject([{ name: "age", dataType: "integer" }]);
  });

  it("is a Cassandra table of a keyspace, by name", async () => {
    reads(["user_id", "text"], ["at", "timestamp"]);
    const { proceed } = await define("cassandra");
    fill(/^Keyspace/, "analytics");
    fill(/^Table/, "events");
    await readColumns();
    expect(api.discoverSourceSchema).toHaveBeenCalledWith("my-cassandra", {
      keyspace: "analytics",
      table: "events",
    });
    const input = await proceed();
    expect(input).toMatchObject({ schemaName: "analytics", tableName: "events" });
    expect(input.columns.map((c: { name: string }) => c.name)).toEqual(["user_id", "at"]);
  });

  it("is a Kafka topic, its columns from a Schema Registry or a broker's messages", async () => {
    reads(["id", "text"], ["value", "text"]);
    const { proceed } = await define("kafka");
    fill(/^Topic/, "orders");
    fireEvent.change(screen.getByTestId("discover-kafka-registry-url"), {
      target: { value: "http://registry:8081" },
    });
    fireEvent.change(screen.getByTestId("discover-kafka-bootstrap-servers"), {
      target: { value: "broker:9092" },
    });
    await readColumns();
    expect(api.discoverSourceSchema).toHaveBeenCalledWith("my-kafka", {
      topic: "orders",
      schema_registry_url: "http://registry:8081",
      bootstrap_servers: "broker:9092",
    });
    fireEvent.click(screen.getByTestId("discover-col-pk-id"));
    const input = await proceed();
    // A Kafka source's one table is named after it.
    expect(input).toMatchObject({ schemaName: "default", tableName: "my-kafka" });
    expect(input.columns).toMatchObject([{ name: "id", isPrimaryKey: true }, { name: "value" }]);
  });

  it("is the Redis keys of a pattern: a key column and the hash's fields", async () => {
    const { proceed } = await define("redis");
    // Its values have no schema to read.
    expect(screen.queryByTestId("discover-schema-btn")).toBeNull();
    fill(/^Table name/, "sessions");
    fill(/^Key Pattern/, "user:*:session");
    fill(/^Key Column/, "session_key");
    addColumn(0, "started", "started_at");
    const input = await proceed();
    expect(api.defineSourceTable).toHaveBeenCalledWith("my-redis", {
      name: "sessions",
      key_pattern: "user:*:session",
      key_column: "session_key",
      value_type: "hash",
      columns: [{ name: "started", data_type: "text", path: "started_at" }],
    });
    expect(input).toMatchObject({ schemaName: "default", tableName: "sessions" });
    expect(input.columns.map((c: { name: string }) => c.name)).toEqual(["session_key", "started"]);
    // The field is in the source's mapping: Redis serves no column at a path.
    expect(input.columns[1].path).toBeUndefined();
  });

  it("is the Elasticsearch indices of a pattern, under a name of its own", async () => {
    reads(["at", "timestamp", "@timestamp"], ["method", "text", "request.method"]);
    const { proceed } = await define("elasticsearch");
    fill(/^Table name/, "requests");
    fill(/^Index Pattern/, "logs-*");
    await readColumns();
    expect(api.discoverSourceSchema).toHaveBeenCalledWith("my-elasticsearch", { index: "logs-*" });
    const input = await proceed();
    expect(api.defineSourceTable).toHaveBeenCalledWith("my-elasticsearch", {
      name: "requests",
      index: "logs-*",
      columns: [
        { name: "at", data_type: "timestamp", path: "@timestamp" },
        { name: "method", data_type: "text", path: "request.method" },
      ],
    });
    expect(input).toMatchObject({ schemaName: "default", tableName: "requests" });
    expect(input.columns).toMatchObject([{ path: "@timestamp" }, { path: "request.method" }]);
  });

  it("is a Prometheus metric over a range, with the labels picked", async () => {
    reads(["timestamp", "timestamp"], ["value", "double"], ["method", "text"], ["pod", "text"]);
    const { proceed } = await define("prometheus");
    fill(/^Table name/, "latency");
    fill(/^Metric Name/, "http_seconds");
    fill(/^Value Column/, "seconds");
    fill(/^Default Time Range/, "24h");
    await readColumns();
    expect(screen.getByTestId("defined-row-columns")).toHaveTextContent("timestamp, seconds");
    fireEvent.click(screen.getByRole("checkbox", { name: "Select column pod" }));
    const input = await proceed();
    expect(api.defineSourceTable).toHaveBeenCalledWith("my-prometheus", {
      name: "latency",
      metric: "http_seconds",
      value_column: "seconds",
      default_range: "24h",
      columns: [{ name: "method", data_type: "text", path: undefined }],
    });
    expect(input.columns).toMatchObject([
      { name: "timestamp", dataType: "timestamp" },
      { name: "seconds", dataType: "double" },
      { name: "method" },
    ]);
  });

  it("goes no further when its source refuses it, and says why", async () => {
    api.defineSourceTable.mockRejectedValue(new Error("This engine reads Redis another way."));
    const { onContinue, setError } = await define("redis");
    fill(/^Table name/, "sessions");
    fill(/^Key Pattern/, "s:*");
    fill(/^Key Column/, "key");
    fireEvent.click(screen.getByTestId("register-table-submit"));
    await waitFor(() =>
      expect(setError).toHaveBeenLastCalledWith("This engine reads Redis another way."),
    );
    expect(onContinue).not.toHaveBeenCalled();
  });

  it("marks what it cannot be registered without", async () => {
    const { onContinue } = await define("redis");
    fireEvent.click(screen.getByTestId("register-table-submit"));
    await waitFor(() =>
      expect(screen.getByRole("textbox", { name: /^Key Pattern/ })).toHaveAttribute(
        "aria-invalid",
        "true",
      ),
    );
    expect(onContinue).not.toHaveBeenCalled();
    expect(api.defineSourceTable).not.toHaveBeenCalled();
  });

  it("says when a source has no columns to read, and shows its refusal", async () => {
    reads();
    await define("mongodb");
    fireEvent.click(screen.getByTestId("discover-schema-btn"));
    expect(await screen.findByTestId("schema-discovery-error")).toHaveTextContent(
      "No columns discovered",
    );
    api.discoverSourceSchema.mockRejectedValue(new Error("server unreachable"));
    fireEvent.click(screen.getByTestId("discover-schema-btn"));
    await waitFor(() =>
      expect(screen.getByTestId("schema-discovery-error")).toHaveTextContent("server unreachable"),
    );
  });
});
