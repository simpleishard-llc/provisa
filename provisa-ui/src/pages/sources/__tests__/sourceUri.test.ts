// Copyright (c) 2026 Kenneth Stott
// Canary: 9e3a51c7-2b80-4f6d-a4c9-58d1e07b2f36
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2400 (amended 2026-12-18, a single URI field): one parser reads a connection-string
// source's URI into its create form, driven by what each type states of its URI.

import { describe, it, expect } from "vitest";
import { freeSourceId, hasSourceUri, parseSourceUri, sourceUriExample } from "../sourceUri";

const NONE = new Set<string>();

/** The patch a URI reads into, failing the test when it is refused. */
function patchOf(type: string, text: string, taken: ReadonlySet<string> = NONE) {
  const result = parseSourceUri(type, text, taken);
  if ("refused" in result) throw new Error(`refused: ${result.refused.key}`);
  return result.patch;
}

/** The message key a URI is refused with. */
function refusalOf(type: string, text: string) {
  const result = parseSourceUri(type, text, NONE);
  if (!("refused" in result)) throw new Error("not refused");
  return result.refused;
}

describe("parseSourceUri", () => {
  it("reads a PostgreSQL URI into the host, port, database and sign-in", () => {
    expect(patchOf("postgresql", "postgresql://bench:s3cret@db.example.com:35891/tlc")).toEqual({
      form: {
        host: "db.example.com",
        port: 35891,
        database: "tlc",
        username: "bench",
        password: "s3cret",
      },
      authFields: {},
      authType: undefined,
      id: "tlc",
    });
  });

  it("gives a port the URI leaves out the type's default", () => {
    expect(patchOf("postgresql", "postgres://u:p@localhost/sales").form.port).toBe(5432);
    expect(patchOf("mysql", "mysql://u:p@localhost/shop").form.port).toBe(3306);
    expect(patchOf("sqlserver", "mssql://sa:pw@h/master").form.port).toBe(1433);
  });

  it("reads the schemes drivers spell the type with", () => {
    expect(patchOf("postgresql", "postgresql+psycopg://u:p@h/d").form.host).toBe("h");
    expect(patchOf("postgresql", "jdbc:postgresql://h:5433/d").form.port).toBe(5433);
    expect(patchOf("cockroachdb", "postgresql://root@h:26257/defaultdb").form.database).toBe(
      "defaultdb",
    );
    expect(patchOf("mariadb", "mysql://u:p@h/shop").form.database).toBe("shop");
  });

  it("decodes an escaped sign-in", () => {
    expect(patchOf("postgresql", "postgresql://a%40b:p%2Fw%3A@h/d").form).toMatchObject({
      username: "a@b",
      password: "p/w:",
    });
  });

  it("reads a bracketed IPv6 host", () => {
    expect(patchOf("postgresql", "postgresql://u@[::1]:6543/d").form).toMatchObject({
      host: "::1",
      port: 6543,
    });
  });

  it("leaves a sign-in or database the URI does not state to its field", () => {
    const { form } = patchOf("postgresql", "postgresql://warehouse.internal:5432");
    expect(form).toEqual({ host: "warehouse.internal", port: 5432 });
  });

  it("reads a Redis database index", () => {
    expect(patchOf("redis", "redis://:pw@cache:6380/2").form).toMatchObject({
      host: "cache",
      port: 6380,
      database: "2",
      password: "pw",
    });
  });

  it("keeps a MongoDB connection string as the host, its sign-in apart, with no port (REQ-1985)", () => {
    const patch = patchOf(
      "mongodb",
      "mongodb+srv://app:pw@cluster0.example.net/shop?retryWrites=true",
    );
    expect(patch.form).toEqual({
      host: "mongodb+srv://cluster0.example.net/shop?retryWrites=true",
      port: 0,
      database: "shop",
      username: "app",
      password: "pw",
    });
    expect(patch.id).toBe("shop");
  });

  it("reads a Snowflake URI's schema, warehouse and role into its hints and its sign-in", () => {
    const patch = patchOf(
      "snowflake",
      "snowflake://ana:pw@org-acct/SALES/PUBLIC?warehouse=COMPUTE_WH&role=ANALYST",
    );
    expect(patch.form).toEqual({ host: "org-acct", database: "SALES" });
    expect(patch.authFields).toEqual({
      schema: "PUBLIC",
      warehouse: "COMPUTE_WH",
      role: "ANALYST",
      username: "ana",
      password: "pw",
    });
    expect(patch.authType).toBe("password");
  });
});

describe("the proposed id", () => {
  it("is the database name", () => {
    expect(patchOf("mysql", "mysql://u:p@h/shop").id).toBe("shop");
  });

  it("is the host's first name when the URI names no database", () => {
    expect(patchOf("postgresql", "postgresql://u:p@warehouse.internal:5432").id).toBe("warehouse");
  });

  it("holds a database name that is no source id to the id's rule", () => {
    expect(patchOf("postgresql", "postgresql://u:p@h/2024%20sales").id).toBe("sales");
  });

  it("takes the first free suffix when another source holds it", () => {
    expect(patchOf("postgresql", "postgresql://u:p@h/tlc", new Set(["tlc", "tlc-2"])).id).toBe(
      "tlc-3",
    );
  });

  it("keeps a free name", () => {
    expect(freeSourceId("sales", new Set(["tlc"]))).toBe("sales");
  });
});

describe("a URI that cannot be read whole is refused, saying what is wrong", () => {
  it("text that is no URI", () => {
    expect(refusalOf("postgresql", "tlc-pg").key).toBe("uriNotUri");
  });

  it("another type's scheme, naming it and the type's own", () => {
    expect(refusalOf("postgresql", "mysql://u:p@h/shop")).toEqual({
      key: "uriScheme",
      values: { scheme: "mysql://", type: "PostgreSQL", schemes: "postgresql://, postgres://" },
    });
  });

  it("no host", () => {
    expect(refusalOf("postgresql", "postgresql://").key).toBe("uriNoHost");
    expect(refusalOf("postgresql", "postgresql://u:p@/d").key).toBe("uriNoHost");
  });

  it("a port that is no port", () => {
    expect(refusalOf("postgresql", "postgresql://h:99999/d").values).toEqual({ port: "99999" });
    expect(refusalOf("postgresql", "postgresql://h:abc/d").key).toBe("uriPort");
  });

  it("an option the type does not take, naming it", () => {
    expect(refusalOf("postgresql", "postgresql://h/d?sslmode=require")).toEqual({
      key: "uriNoOptions",
      values: { type: "PostgreSQL", option: "sslmode" },
    });
    expect(refusalOf("snowflake", "snowflake://a/db?colour=red")).toMatchObject({
      key: "uriOption",
      values: { option: "colour", options: "warehouse, role" },
    });
  });

  it("a path part the type has no field for", () => {
    expect(refusalOf("postgresql", "postgresql://h/d/public")).toMatchObject({
      key: "uriPathExtra",
      values: { extra: "public" },
    });
  });

  it("a port the type does not take", () => {
    expect(refusalOf("snowflake", "snowflake://acct:443/db").key).toBe("uriNoPort");
  });

  it("a malformed escape", () => {
    expect(refusalOf("postgresql", "postgresql://u:%zz@h/d").key).toBe("uriEscape");
  });

  it("a fragment", () => {
    expect(refusalOf("postgresql", "postgresql://h/d#x").key).toBe("uriFragment");
  });
});

describe("which types have a URI", () => {
  const WITH_URI = [
    "postgresql",
    "cockroachdb",
    "yugabytedb",
    "greenplum",
    "redshift",
    "mysql",
    "mariadb",
    "singlestore",
    "tidb",
    "sqlserver",
    "oracle",
    "saphana",
    "hiveserver2",
    "clickhouse",
    "trino",
    "redis",
    "mongodb",
    "snowflake",
  ];

  it.each(WITH_URI)("%s reads its own example URI", (type) => {
    expect(hasSourceUri(type)).toBe(true);
    expect(patchOf(type, sourceUriExample(type)).form.database).toBe("database");
  });

  it.each(["csv", "parquet", "cassandra", "openapi", "kafka"])("%s has none", (type) => {
    expect(hasSourceUri(type)).toBe(false);
  });
});
