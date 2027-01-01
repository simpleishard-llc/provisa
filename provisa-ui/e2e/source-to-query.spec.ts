// Copyright (c) 2026 Kenneth Stott
// Canary: b3aa630c-b223-4716-be3d-bb17006a16fb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1671: a source configured through the UI serves a query — per source type, on a live
// instance. Three screens, no API shortcuts: the Sources form creates the source, the Register
// Table form registers a table on it, and the SQL page runs a SELECT against the registered name
// and shows the rows the seed put in the source. The containers come from demo/sources/<name>
// (see demo-source-containers.ts), so the seed and the expected rows are defined once for the
// demo flag and this test.
//
// Why this exists: the integration harness drives createSource/registerTable as GraphQL mutations
// and proves the pipeline; nothing before this drove the forms. The Neo4j form had no path to a
// table at all until REQ-1670, and no test could have said so.

import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { test, expect } from "./coverage";
import {
  E2E_HOST_PORTS,
  removeDemoSources,
  startDemoSources,
  type DemoSource,
} from "./demo-source-containers";
import {
  E2E_CASSANDRA_PORT,
  E2E_ES_PORT,
  E2E_MONGO_PORT,
  E2E_NEO4J_HTTP_PORT,
  E2E_PROMETHEUS_PORT,
  E2E_REDIS_PORT,
  E2E_SPARQL_PORT,
  E2E_SPLUNK_PORT,
} from "./demo-source-containers";
import {
  expectDiscoveredColumns,
  createDomain,
  existingSourcePath,
  openRegisterForm,
  openSourcesForm,
  pickSchemaAndTable,
  registerOfferedTable,
  runSqlOnPage,
  submitRegisterAndExpectListed,
  setSourceCacheTtl,
  submitSourceAndExpectListed,
  FORM_FIELD,
  retireTestSourcesTables,
} from "./source-to-query-helpers";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

// mysql/trino-as-a-source (REQ-1732) need real containers this file's other cases don't — scoped
// to their own describe block's beforeAll/afterAll (below) rather than the shared
// demo-source-containers.ts DEMO_SOURCES list, so every other test in this file doesn't pay their
// boot cost.
const PROVISION = path.join(ROOT, "demo", "sources", "provision.py");
const PYTHON = path.join(ROOT, ".venv", "bin", "python");
const EXTRA_PREFIX = "provisa-s2q-extra";
const E2E_MYSQL_PORT = E2E_HOST_PORTS.sourceToQuery.mysql;
const E2E_TRINO_SOURCE_PORT = E2E_HOST_PORTS.sourceToQuery.trino;

function provisionExtraSources(cmd: "up" | "down"): void {
  const env = {
    ...process.env,
    PROVISA_DEMO_MYSQL_PORT: String(E2E_MYSQL_PORT),
    PROVISA_DEMO_TRINO_PORT: String(E2E_TRINO_SOURCE_PORT),
  };
  execFileSync(PYTHON, [PROVISION, cmd, "--prefix", EXTRA_PREFIX, "mysql", "trino"], {
    stdio: "pipe",
    env,
  });
}

/** The enclosing describe's cases read demo source `name`: up before the first of them, removed after
 * the last, so one demo source is up at a time. Held up together for the whole file, the eight took
 * about 4 GB of the 16 GB runner through every later case, eight of which read no container at all
 * (run 51940763419: 11.3 GB used, 7.2 GB once they were gone). */
function readsDemoSource(name: DemoSource): void {
  test.beforeAll(() => {
    // Splunk's first start is the slowest: about three minutes to a healthy container.
    test.setTimeout(900000);
    startDemoSources([name]);
  });
  test.afterAll(() => {
    test.setTimeout(300000);
    removeDemoSources([name]);
  });
}

// What one case may take: it adds a source, registers a table and queries it, up to three saves
// that each build the whole model, with that build's role warm-up running beside the pages the case
// opens next. The cases walk the same steps, so they share one budget (Splunk's slow server has its
// own). The trino case took 99 s on a fast runner (run 51322970400) and passed 180 s, still typing
// its SQL, on one half as fast (run 51834042768: npm install 28 s against 15 s).
const CASE_BUDGET_MS = 300000;

test.describe("source to query through the UI (REQ-1671)", () => {
  // Each test's tables are retired when the test ends, also after a failure and before its demo
  // source goes down (an outer afterEach runs before an inner afterAll), and its source is
  // kept (REQ-2248): left to the next describe's afterAll, all of this block's were handled
  // inside that one hook's budget.
  test.afterEach(async () => {
    await retireTestSourcesTables();
  });

  test.describe("neo4j", () => {
    readsDemoSource("neo4j");

    test("neo4j: add the source, register a Cypher table, query it on the SQL page", async ({
      page,
    }) => {
      test.setTimeout(CASE_BUDGET_MS);
      const stamp = Date.now();
      const sourceId = `e2e_neo4j_${stamp}`;
      const tableName = `adopter_${stamp}`;

      // 1. Sources form
      await openSourcesForm(page);
      await page.getByTestId("sources-id-input").fill(sourceId);
      await page.getByTestId("sources-type-select").selectOption("neo4j");
      await page.getByTestId("neo4j-host-input").fill("localhost");
      await page.getByTestId("neo4j-port-input").fill(String(E2E_NEO4J_HTTP_PORT));
      await page.getByTestId("neo4j-database-input").fill("neo4j");
      // REQ-1907: the native engine serves this source from a replica — it needs a landing clock.
      await setSourceCacheTtl(page, 300);
      await submitSourceAndExpectListed(page, sourceId);

      // 2. Register Table form: name + Cypher, preview, submit
      await openRegisterForm(page, sourceId);
      await expect(page.getByTestId("register-table-schema-select")).toHaveCount(0);
      await page.getByTestId("register-table-neo4j-table-name").fill(tableName);
      await page
        .getByTestId("register-table-neo4j-cypher")
        .fill(
          "MATCH (a:Adopter) RETURN a.adopter_id AS adopter_id, a.name AS name, a.city AS city " +
            "ORDER BY a.adopter_id",
        );
      await page.getByTestId("register-table-neo4j-preview").click();
      await expect(page.getByTestId("register-table-neo4j-preview-rows")).toBeVisible({
        timeout: 60000,
      });
      // A column's data type and primary key are on the Type and keys tab of the column editor.
      await page.getByTestId("column-tab-type").click();
      await expect(page.getByTestId("register-table-col-datatype-adopter_id")).toHaveValue(
        "integer",
      );
      await expect(page.getByTestId("register-table-col-datatype-name")).toHaveValue("text");
      const registered = await submitRegisterAndExpectListed(page, sourceId);

      // 3. SQL page: the seed graph (demo/sources/neo4j/seed.cypher) comes back through the table
      const rows = await runSqlOnPage(
        page,
        `SELECT adopter_id, name, city FROM pet_store.${registered} ORDER BY adopter_id`,
      );
      expect(rows).toHaveLength(8);
      expect(rows[0]).toEqual(["1", "Sara Kim", "Portland"]);
      expect(rows[7]).toEqual(["8", "Mark Torres", "Tacoma"]);
    });
  });

  test.describe("mongodb", () => {
    readsDemoSource("mongodb");

    test("mongodb: add the source, register a collection, query it on the SQL page", async ({
      page,
    }) => {
      test.setTimeout(CASE_BUDGET_MS);
      const stamp = Date.now();
      const sourceId = `e2e_mongodb_${stamp}`;
      const tableName = "product_reviews";

      // 1. Sources form (host/port/database are the shared RDBMS-style inputs)
      await openSourcesForm(page);
      await page.getByTestId("sources-id-input").fill(sourceId);
      await page.getByTestId("sources-type-select").selectOption("mongodb");
      await page.getByLabel(/^Host/).and(page.locator(FORM_FIELD)).fill("localhost");
      await page.getByLabel(/^Port/).and(page.locator(FORM_FIELD)).fill(String(E2E_MONGO_PORT));
      await page.getByLabel(/^Database/).and(page.locator(FORM_FIELD)).fill("provisa");
      // REQ-1907: the native engine serves this source from a replica — it needs a landing clock.
      await setSourceCacheTtl(page, 300);
      await submitSourceAndExpectListed(page, sourceId);

      // 2. Register Table form: the engine's introspection lists the collection as a table
      await openRegisterForm(page, sourceId);
      await pickSchemaAndTable(page, "provisa", tableName);
      // Columns and their types come from the engine's view of the collection (db/mongo-init.js
      // seeds the _schema collection the connector types them from).
      await expectDiscoveredColumns(page, ["reviewer"], 60000);
      await expectDiscoveredColumns(page, ["rating"]);
      const registered = await submitRegisterAndExpectListed(page, sourceId);

      // 3. SQL page: the ten reviews db/mongo-init.js seeds
      const rows = await runSqlOnPage(
        page,
        `SELECT product_id, reviewer, rating FROM pet_store.${registered} ORDER BY reviewer`,
      );
      expect(rows).toHaveLength(10);
      expect(rows[0]).toEqual(["1", "alice", "5"]);
      expect(rows[9]).toEqual(["7", "jack", "1"]);
    });
  });

  test.describe("elasticsearch", () => {
    readsDemoSource("elasticsearch");

    test("elasticsearch: add the source, register an index, query it on the SQL page", async ({
      page,
    }) => {
      test.setTimeout(CASE_BUDGET_MS);
      const stamp = Date.now();
      const sourceId = `e2e_es_${stamp}`;
      const tableName = "support_tickets";

      // 1. Sources form — read over HTTP by the native engine (REQ-1672)
      await openSourcesForm(page);
      await page.getByTestId("sources-id-input").fill(sourceId);
      await page.getByTestId("sources-type-select").selectOption("elasticsearch");
      await page.getByLabel(/^Host/).and(page.locator(FORM_FIELD)).fill("localhost");
      await page.getByLabel(/^Port/).and(page.locator(FORM_FIELD)).fill(String(E2E_ES_PORT));
      // REQ-1907: the native engine serves this source from a replica — it needs a landing clock.
      await setSourceCacheTtl(page, 300);
      await submitSourceAndExpectListed(page, sourceId);

      // 2. Register Table form — the live indices list under "default"; columns come from the mapping
      await openRegisterForm(page, sourceId);
      await pickSchemaAndTable(page, "default", tableName);
      await expectDiscoveredColumns(page, ["ticket_id"], 60000);
      await expectDiscoveredColumns(page, ["status"]);
      const registered = await submitRegisterAndExpectListed(page, sourceId);

      // 3. SQL page: the six tickets demo/sources/elasticsearch/prime.py loads
      const rows = await runSqlOnPage(
        page,
        `SELECT ticket_id, status, priority FROM pet_store.${registered} ORDER BY ticket_id`,
      );
      expect(rows).toHaveLength(6);
      expect(rows[0]).toEqual(["T-1001", "open", "2"]);
      expect(rows[5]).toEqual(["T-1006", "open", "2"]);
    });

    test("elasticsearch: register a native search with an argument, query it on the SQL page", async ({
      page,
    }) => {
      test.setTimeout(CASE_BUDGET_MS);
      const stamp = Date.now();
      const sourceId = `e2e_es_search_${stamp}`;
      const tableName = `ticket_search_${stamp}`;

      // 1. Sources form, as for an index table
      await openSourcesForm(page);
      await page.getByTestId("sources-id-input").fill(sourceId);
      await page.getByTestId("sources-type-select").selectOption("elasticsearch");
      await page.getByLabel(/^Host/).and(page.locator(FORM_FIELD)).fill("localhost");
      await page.getByLabel(/^Port/).and(page.locator(FORM_FIELD)).fill(String(E2E_ES_PORT));
      await setSourceCacheTtl(page, 300);
      await submitSourceAndExpectListed(page, sourceId);

      // 2. Register Table form: Search mode, the native search, its argument and a sample, preview
      await openRegisterForm(page, sourceId);
      await page
        .getByTestId("register-table-elasticsearch-mode")
        .getByText("Search", { exact: true })
        .click();
      await page.getByTestId("register-table-elasticsearch-table-name").fill(tableName);
      await page.getByTestId("register-table-elasticsearch-pipeline").fill(
        JSON.stringify({
          index: "support_tickets",
          query: { match: { subject: "{{word}}" } },
          highlight: { fields: { subject: {} } },
        }),
      );
      await page.getByTestId("register-table-pipeline-arg-add").click();
      const arg = page.getByTestId("register-table-pipeline-arg-0");
      await arg.getByRole("textbox", { name: "Parameter" }).fill("word");
      await arg.getByRole("textbox", { name: "Sample value" }).fill("adoption");
      await arg.getByRole("switch", { name: "word is required" }).check({ force: true });
      await page.getByTestId("register-table-elasticsearch-preview").click();
      await expect(page.getByTestId("register-table-elasticsearch-preview-rows")).toBeVisible({
        timeout: 60000,
      });
      // The columns are the mapping's fields the hits hold, with the hit's id, score and highlight.
      await expectDiscoveredColumns(page, ["ticket_id"], 60000);
      await expectDiscoveredColumns(page, ["highlight_subject"]);
      const registered = await submitRegisterAndExpectListed(page, sourceId);

      // 3. SQL page: the argument is an equality on its parameter column
      const rows = await runSqlOnPage(
        page,
        `SELECT ticket_id, status FROM pet_store.${registered} WHERE _nf_word = 'adoption' ` +
          "ORDER BY ticket_id",
      );
      expect(rows).toEqual([
        ["T-1001", "open"],
        ["T-1005", "closed"],
      ]);
    });
  });

  test.describe("redis", () => {
    readsDemoSource("redis");

    test("redis: add the source, register a key prefix, query it on the SQL page", async ({
      page,
    }) => {
      test.setTimeout(CASE_BUDGET_MS);
      const stamp = Date.now();
      const sourceId = `e2e_redis_${stamp}`;
      const tableName = "support_agent";

      // 1. Sources form — read natively over redis-py (REQ-1675)
      await openSourcesForm(page);
      await page.getByTestId("sources-id-input").fill(sourceId);
      await page.getByTestId("sources-type-select").selectOption("redis");
      await page.getByLabel(/^Host/).and(page.locator(FORM_FIELD)).fill("localhost");
      await page.getByLabel(/^Port/).and(page.locator(FORM_FIELD)).fill(String(E2E_REDIS_PORT));
      await page.getByLabel(/^Database/).and(page.locator(FORM_FIELD)).fill("0"); // the form requires one; Redis's db index
      // REQ-1907: the native engine serves this source from a replica — it needs a landing clock.
      await setSourceCacheTtl(page, 300);
      await submitSourceAndExpectListed(page, sourceId);

      // 2. Register Table form — the key prefixes list under "default"; columns are the hash fields
      await openRegisterForm(page, sourceId);
      await pickSchemaAndTable(page, "default", tableName);
      await expectDiscoveredColumns(page, ["name"], 60000);
      await expectDiscoveredColumns(page, ["team"]);
      const registered = await submitRegisterAndExpectListed(page, sourceId);

      // 3. SQL page: the five agents demo/sources/redis/prime.py writes
      const rows = await runSqlOnPage(
        page,
        `SELECT agent_id, name, team FROM pet_store.${registered} ORDER BY agent_id`,
      );
      expect(rows).toHaveLength(5);
      expect(rows[0]).toEqual(["1", "Ann Lee", "tier1"]);
      expect(rows[4]).toEqual(["5", "Eli Stone", "escalations"]);
    });
  });

  test.describe("cassandra", () => {
    readsDemoSource("cassandra");

    test("cassandra: add the source, register a keyspace table, query it on the SQL page", async ({
      page,
    }) => {
      test.setTimeout(CASE_BUDGET_MS);
      const stamp = Date.now();
      const sourceId = `e2e_cassandra_${stamp}`;
      const tableName = "intake_events";

      // 1. Sources form — read natively over CQL (REQ-1676)
      await openSourcesForm(page);
      await page.getByTestId("sources-id-input").fill(sourceId);
      await page.getByTestId("sources-type-select").selectOption("cassandra");
      await page.getByLabel(/^Host/).and(page.locator(FORM_FIELD)).fill("localhost");
      await page.getByLabel(/^Port/).and(page.locator(FORM_FIELD)).fill(String(E2E_CASSANDRA_PORT));
      await page.getByLabel(/^Database/).and(page.locator(FORM_FIELD)).fill("shelter_ops"); // the form requires one; the keyspace
      // REQ-1907: the native engine serves this source from a replica — it needs a landing clock.
      await setSourceCacheTtl(page, 300);
      await submitSourceAndExpectListed(page, sourceId);

      // 2. Register Table form — keyspaces are the schemas; columns come from the cluster metadata
      await openRegisterForm(page, sourceId);
      await pickSchemaAndTable(page, "shelter_ops", tableName);
      await expectDiscoveredColumns(page, ["event_id"], 60000);
      await expectDiscoveredColumns(page, ["animal_name"]);
      const registered = await submitRegisterAndExpectListed(page, sourceId);

      // 3. SQL page: the seven events demo/sources/cassandra/prime.py writes
      const rows = await runSqlOnPage(
        page,
        `SELECT event_id, event_type, animal_name FROM pet_store.${registered} ORDER BY event_id`,
      );
      expect(rows).toHaveLength(7);
      expect(rows[0]).toEqual(["1", "intake", "Buddy"]);
      expect(rows[6]).toEqual(["7", "adoption", "Mittens"]);
    });
  });

  test.describe("sparql", () => {
    readsDemoSource("sparql");

    test("sparql: add the source, register a SELECT projection, query it on the SQL page", async ({
      page,
    }) => {
      test.setTimeout(CASE_BUDGET_MS);
      const stamp = Date.now();
      const sourceId = `e2e_sparql_${stamp}`;
      const tableName = `volunteer_${stamp}`;

      // 1. Sources form — the endpoint URL is the source (REQ-1683)
      await openSourcesForm(page);
      await page.getByTestId("sources-id-input").fill(sourceId);
      await page.getByTestId("sources-type-select").selectOption("sparql");
      await page
        .getByTestId("sparql-endpoint-input")
        .fill(`http://localhost:${E2E_SPARQL_PORT}/provisa/query`);
      // REQ-1907: the native engine serves this source from a replica — it needs a landing clock.
      await setSourceCacheTtl(page, 300);
      await submitSourceAndExpectListed(page, sourceId);

      // 2. Register Table form: name + SPARQL, preview, submit
      await openRegisterForm(page, sourceId);
      await expect(page.getByTestId("register-table-schema-select")).toHaveCount(0);
      await page.getByTestId("register-table-sparql-table-name").fill(tableName);
      await page
        .getByTestId("register-table-sparql-query")
        .fill(
          "PREFIX s: <http://provisa.dev/shelter#> SELECT ?volunteer_id ?name ?program " +
            "WHERE { ?v a s:Volunteer ; s:id ?volunteer_id ; s:name ?name ; s:program ?program } " +
            "ORDER BY ?volunteer_id",
        );
      await page.getByTestId("register-table-sparql-preview").click();
      await expect(page.getByTestId("register-table-sparql-preview-rows")).toBeVisible({
        timeout: 60000,
      });
      // A column's data type and primary key are on the Type and keys tab of the column editor.
      await page.getByTestId("column-tab-type").click();
      await expect(page.getByTestId("register-table-col-datatype-name")).toHaveValue("text");
      const registered = await submitRegisterAndExpectListed(page, sourceId);

      // 3. SQL page: the six volunteers demo/sources/sparql/prime.py loads
      const rows = await runSqlOnPage(
        page,
        `SELECT volunteer_id, name, program FROM pet_store.${registered} ORDER BY volunteer_id`,
      );
      expect(rows).toHaveLength(6);
      expect(rows[0]).toEqual(["V-01", "Grace Hall", "adoption"]);
      expect(rows[5]).toEqual(["V-06", "Noah Bryce", "fostering"]);
    });
  });

  test.describe("prometheus", () => {
    readsDemoSource("prometheus");

    test("prometheus: add the source, register a metric, query it on the SQL page", async ({
      page,
    }) => {
      test.setTimeout(CASE_BUDGET_MS);
      const stamp = Date.now();
      const sourceId = `e2e_prometheus_${stamp}`;
      const tableName = "up";

      // 1. Sources form — the server URL is the source (REQ-1689)
      await openSourcesForm(page);
      await page.getByTestId("sources-id-input").fill(sourceId);
      await page.getByTestId("sources-type-select").selectOption("prometheus");
      await page.getByTestId("prometheus-url-input").fill(`http://localhost:${E2E_PROMETHEUS_PORT}`);
      // REQ-1907: the native engine serves this source from a replica — it needs a landing clock.
      await setSourceCacheTtl(page, 300);
      await submitSourceAndExpectListed(page, sourceId);

      // 2. Register Table form — the metrics list under "default"; columns come from the labels
      await openRegisterForm(page, sourceId);
      await pickSchemaAndTable(page, "default", tableName);
      await expectDiscoveredColumns(page, ["job"], 60000);
      await expectDiscoveredColumns(page, ["value"]);
      const registered = await submitRegisterAndExpectListed(page, sourceId);

      // 3. SQL page: the server scrapes itself, so `up` has one series, job="prometheus", value 1.
      // Sample counts grow with time; the assertion is per series.
      const rows = await runSqlOnPage(
        page,
        `SELECT job, CAST(MAX(value) AS INTEGER) AS healthy FROM pet_store.${registered} GROUP BY job ORDER BY job`,
      );
      expect(rows).toEqual([["prometheus", "1"]]);
    });
  });

  test.describe("splunk", () => {
    readsDemoSource("splunk");

    test("splunk: add the source, register a data model, query it on the SQL page", async ({
      page,
    }) => {
      // A full Splunk init under amd64 emulation, then the Calcite pgwire bundle's JVM boot on the
      // first Register Table introspection, then Splunk's eventually-consistent data-model
      // summaries — none of which fits the 300s the other cases use.
      test.setTimeout(900000);
      const stamp = Date.now();
      const sourceId = `e2e_splunk_${stamp}`;
      const tableName = "shelter_alerts";

      // 1. Sources form — host/port and the container's own admin account (demo/sources/splunk/
      // compose.yml fixes both values, so no fixture has to hand them over), plus SSL validation off
      // for its self-signed certificate (REQ-724); the checkbox is what puts disable_ssl_validation
      // in the mapping. The password typed here is persisted as a reference into the org's secret
      // vault (REQ-1695) — the whole reason this case can drive the form at all.
      await openSourcesForm(page);
      await page.getByTestId("sources-id-input").fill(sourceId);
      await page.getByTestId("sources-type-select").selectOption("splunk");
      await page.getByTestId("splunk-host-input").fill("localhost");
      await page.getByTestId("splunk-port-input").fill(String(E2E_SPLUNK_PORT));
      await page.getByTestId("splunk-auth-mode-select").click();
      await page.getByRole("option", { name: "Username / Password" }).click();
      await page.getByTestId("splunk-username-input").fill("admin");
      await page.getByTestId("splunk-password-input").fill("Provisa_2026!");
      await page.getByTestId("splunk-disable-ssl-checkbox").check();
      await submitSourceAndExpectListed(page, sourceId);

      // 2. Register Table form — on the native engine the source is reached by ATTACHing the
      // connector's bundled Calcite pgwire server (REQ-1690), so the schema is the sql-normalized
      // source id and the tables are Splunk's Data Models.
      await openRegisterForm(page, sourceId);
      await pickSchemaAndTable(page, sourceId, tableName);
      await expectDiscoveredColumns(page, ["alert_id"], 120000);
      await expectDiscoveredColumns(page, ["animal_name"]);
      const registered = await submitRegisterAndExpectListed(page, sourceId);

      // 3. SQL page: the seven alert events demo/sources/splunk/prime.py sends over HEC, read live
      // out of Splunk through the attached endpoint.
      const rows = await runSqlOnPage(
        page,
        `SELECT alert_type, COUNT(*) AS alerts FROM pet_store.${registered} ` +
          `GROUP BY alert_type ORDER BY alert_type`,
      );
      expect(rows).toEqual([
        ["adoption_hold", "1"],
        ["intake", "2"],
        ["medical", "2"],
        ["transfer", "2"],
      ]);
    });
  });

  test("files: add the source, register a CSV table, query it on the SQL page", async ({
    page,
  }) => {
    test.setTimeout(CASE_BUDGET_MS);
    const stamp = Date.now();
    const sourceId = `e2e_files_${stamp}`;
    const tableName = "widgets";
    const schemaName = sourceId.replace(/-/g, "_"); // pgwire_replica.schema_name() convention
    const fixtureDir = path.resolve(ROOT, "provisa-ui/e2e/fixtures/files");

    // 1. Sources form — local file:// transport (default), path is an absolute directory glob
    await openSourcesForm(page);
    await page.getByTestId("sources-id-input").fill(sourceId);
    await page.getByTestId("sources-type-select").selectOption("files");
    // Transport defaults to file:// (SourcesPage.tsx); the Mantine Select shows its label, not the
    // raw value, so match the value prefix rather than an exact string.
    await expect(page.getByTestId("files-transport-select")).toHaveValue(/^file:\/\//);
    await page.getByTestId("files-path-input").fill(`${fixtureDir}/**`);
    await submitSourceAndExpectListed(page, sourceId);

    // 2. Register Table form — DuckDB's native files connector lists each <table>.csv as a table
    await openRegisterForm(page, sourceId);
    await pickSchemaAndTable(page, schemaName, tableName);
    await expectDiscoveredColumns(page, ["widget_name"], 60000);
    await expectDiscoveredColumns(page, ["price"]);
    const registered = await submitRegisterAndExpectListed(page, sourceId);

    // 3. SQL page: the fixture CSV's rows (provisa-ui/e2e/fixtures/files/widgets.csv)
    const rows = await runSqlOnPage(
      page,
      `SELECT widget_id, widget_name, price FROM pet_store.${registered} ORDER BY widget_id`,
    );
    expect(rows).toEqual([
      ["1", "sprocket", "9.99"],
      ["2", "cog", "4.5"],
      ["3", "gear", "12.75"],
    ]);
  });

  // SharePoint is the one case with no container to seed: the source is a real Microsoft 365 site,
  // reached read-only with the certificate-auth app registration in the root .env (playwright.config
  // loads it into process.env). On this lane the engine is DuckDB, which reaches SharePoint through
  // the connector's bundled Calcite pgwire server (REQ-1690) rather than any engine-native
  // connector, so this case is the UI-level proof of that path.
  //
  // The site's built-in `Documents` library is the only list that exists on every SharePoint site,
  // so it is what gets registered — and the test never writes to the tenant. The library may hold
  // zero documents, so the query asserts the shape of the result, not a row count.
  test("sharepoint: add the source, register a list, query it on the SQL page", async ({
    page,
  }) => {
    test.skip(
      !process.env.SP_SITE_URL,
      "no live SharePoint credentials: set the SP_* block in the root .env",
    );
    test.setTimeout(CASE_BUDGET_MS);
    const stamp = Date.now();
    const sourceId = `e2e_sharepoint_${stamp}`;
    const tableName = "documents";
    // The Calcite pgwire server runs with its bundle directory as cwd, so a relative
    // SP_CERT_PATH (.env authors it as ./sharepoint.pfx) has to be resolved here (REQ-1693).
    const certPath = path.resolve(
      path.dirname(fileURLToPath(import.meta.url)),
      "..",
      "..",
      process.env.SP_CERT_PATH!,
    );

    // 1. Sources form — site URL + tenant, then the certificate-auth fields
    await openSourcesForm(page);
    await page.getByTestId("sources-id-input").fill(sourceId);
    await page.getByTestId("sources-type-select").selectOption("sharepoint");
    await page.getByTestId("sharepoint-site-url-input").fill(process.env.SP_SITE_URL!);
    await page.getByTestId("sharepoint-tenant-id-input").fill(process.env.SP_TENANT_ID!);
    await page.getByTestId("sharepoint-auth-type-select").click();
    await page.getByRole("option", { name: "Certificate", exact: true }).click();
    await page.getByTestId("sharepoint-client-id-input").fill(process.env.SP_CLIENT_ID!);
    await page.getByTestId("sharepoint-cert-path-input").fill(certPath);
    await page
      .getByTestId("sharepoint-cert-password-input")
      .fill(process.env.SP_CERT_PASSWORD ?? "");
    await submitSourceAndExpectListed(page, sourceId);

    // 2. Register Table form — the connector exposes the site's lists as tables under a schema
    // named for the sql-normalized source id (pgwire_replica.schema_name).
    await openRegisterForm(page, sourceId);
    await pickSchemaAndTable(page, sourceId, tableName);
    await expectDiscoveredColumns(page, ["id"], 120000);
    await expectDiscoveredColumns(page, ["title"]);
    const registered = await submitRegisterAndExpectListed(page, sourceId);

    // 3. SQL page — a live read of the document library. The library's contents are the tenant's
    // and may legitimately be empty, so the aggregate's SHAPE is the assertion: one row, one cell,
    // a non-negative integer that only a completed round trip to SharePoint can produce.
    const rows = await runSqlOnPage(
      page,
      `SELECT COUNT(*) AS document_count FROM pet_store.${registered}`,
    );
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveLength(1);
    expect(Number(rows[0][0])).toBeGreaterThanOrEqual(0);
  });

  // REQ-1726: sqlite is baked into the demo config (inquiries-sqlite, pet-store-sqlite) and queried
  // by dozens of other specs, but nothing had ever driven the Sources form to CREATE one — the form
  // itself was unproven. Points at the same physical file the baked-in inquiries-sqlite source
  // already reads, under a fresh source_id, so this is a genuine second live registration of the
  // same file rather than a rename of the existing one.
  test("sqlite: add the source, register a table, query it on the SQL page", async ({ page }) => {
    test.setTimeout(CASE_BUDGET_MS);
    const stamp = Date.now();
    const sourceId = `e2e_sqlite_${stamp}`;

    // 1. Sources form — a file path, not host/port
    await openSourcesForm(page);
    await page.getByTestId("sources-id-input").fill(sourceId);
    await page.getByTestId("sources-type-select").selectOption("sqlite");
    await page.getByLabel(/SQLite File Path/).fill("./demo/files/inquiries.sqlite");
    await submitSourceAndExpectListed(page, sourceId);

    // 2. Register Table form — sqlite's one physical schema is "main"
    await openRegisterForm(page, sourceId);
    await pickSchemaAndTable(page, "main", "users");
    await expectDiscoveredColumns(page, ["name"], 60000);
    await expectDiscoveredColumns(page, ["email"]);
    const registered = await submitRegisterAndExpectListed(page, sourceId);

    // 3. SQL page — the 13 users demo/files/inquiries.sqlite seeds
    const rows = await runSqlOnPage(
      page,
      `SELECT id, name, email FROM pet_store.${registered} ORDER BY id`,
    );
    expect(rows).toHaveLength(13);
    expect(rows[0]).toEqual(["1", "Alice Nguyen", "alice@example.com"]);
    expect(rows[9]).toEqual(["10", "Jay Singh", "jay@example.com"]);
  });

  // REQ-1732: csv/parquet as their OWN registrable SourceType (distinct from the `files` directory
  // crawler, already covered above) had zero coverage at any tier. Each source maps to exactly ONE
  // DuckDB view named after the source id (DuckDBCsvConnector/DuckDBParquetConnector's `view_ddl` —
  // no ATTACH, so no nested schema/table hierarchy) — "main" is a fixed placeholder schema and the
  // table name IS the source id (native_schemas/native_tables' csv/parquet branch, introspect.py).
  test("csv: add the source, register its one table, query it on the SQL page", async ({
    page,
  }) => {
    test.setTimeout(CASE_BUDGET_MS);
    const stamp = Date.now();
    const sourceId = `e2e_csv_${stamp}`;

    await openSourcesForm(page);
    await page.getByTestId("sources-id-input").fill(sourceId);
    await page.getByTestId("sources-type-select").selectOption("csv");
    await page.getByLabel(/CSV File Path/).fill("./demo/files/customers.csv");
    // The create form sets a single-file source's table up as a draft by default (REQ-2113);
    // this test registers it through the Register Table form instead.
    await page.getByTestId("source-draft-table").uncheck();
    await submitSourceAndExpectListed(page, sourceId);

    await openRegisterForm(page, sourceId);
    await pickSchemaAndTable(page, "main", sourceId);
    await expectDiscoveredColumns(page, ["email"], 60000);
    const registered = await submitRegisterAndExpectListed(page, sourceId);

    const rows = await runSqlOnPage(
      page,
      `SELECT id, first_name, email FROM pet_store.${registered} ORDER BY id`,
    );
    expect(rows).toHaveLength(15);
    expect(rows[0]).toEqual(["1", "Alice", "alice@example.com"]);
  });

  test("parquet: add the source, register its one table, query it on the SQL page", async ({
    page,
  }) => {
    test.setTimeout(CASE_BUDGET_MS);
    const stamp = Date.now();
    const sourceId = `e2e_parquet_${stamp}`;

    await openSourcesForm(page);
    await page.getByTestId("sources-id-input").fill(sourceId);
    await page.getByTestId("sources-type-select").selectOption("parquet");
    await page.getByLabel(/Parquet File Path/).fill("./demo/files/products.parquet");
    // The create form sets a single-file source's table up as a draft by default (REQ-2113);
    // this test registers it through the Register Table form instead.
    await page.getByTestId("source-draft-table").uncheck();
    await submitSourceAndExpectListed(page, sourceId);

    await openRegisterForm(page, sourceId);
    await pickSchemaAndTable(page, "main", sourceId);
    await expectDiscoveredColumns(page, ["sku"], 60000);
    const registered = await submitRegisterAndExpectListed(page, sourceId);

    const rows = await runSqlOnPage(
      page,
      `SELECT id, sku, name, price FROM pet_store.${registered} ORDER BY id`,
    );
    expect(rows).toHaveLength(15);
    expect(rows[0]).toEqual(["1", "WIDGET-A", "Widget Alpha", "9.99"]);
  });

  // REQ-1727: graphql_remote is baked in (graphql-demo) and queried everywhere, but the Sources
  // form's own create+introspect flow (POST /admin/sources/graphql-remote)
  // had never been driven. Points at the same live graphql-demo mock the baked-in source reads
  // (fetched from it rather than hardcoded, so this survives the e2e harness reassigning ports). A
  // distinct namespace keeps the registered table from colliding with graphql-demo's own —
  // registration qualifies every table name as `namespace__field` (graphql_remote/mapper.py).
  test("graphql_remote: add the source, register one of its tables, query it on the SQL page", async ({
    page,
  }) => {
    test.setTimeout(CASE_BUDGET_MS);
    const stamp = Date.now();
    const sourceId = `e2e_gql_${stamp}`;
    const namespace = `e2e_gql_${stamp}`;
    const endpoint = await existingSourcePath(page, "graphql-demo");

    // 1. Sources form — adds the source and reads its schema. No table is registered by it
    // (REQ-308): every table the schema maps to is on offer to Register Table.
    await openSourcesForm(page);
    await page.getByTestId("sources-id-input").fill(sourceId);
    await page.getByTestId("sources-type-select").selectOption("graphql");
    await page.getByTestId("graphql-endpoint-input").fill(endpoint);
    await page.getByTestId("graphql-namespace-input").fill(namespace);
    // REQ-1907: the native engine serves this source from a replica — it needs a landing clock.
    await setSourceCacheTtl(page, 300);
    await submitSourceAndExpectListed(page, sourceId);

    // 2. Register the one table wanted, with the columns wanted.
    const breedTable = await registerOfferedTable(page, sourceId, "graphql", "animal_breed", [
      "name",
      "species",
      "care_level",
      "avg_lifespan_years",
      "typical_habitat",
      "description",
    ]);

    // 3. SQL page — the 6 breeds demo/graphql_server/server.py seeds (schema is always "graphql",
    // regardless of the SQL-plane domain — graphql_remote_router.py hardcodes it).
    const rows = await runSqlOnPage(
      page,
      `SELECT name, species FROM graphql.${breedTable} ORDER BY name`,
    );
    expect(rows).toHaveLength(6);
    expect(rows.map((r) => r[0])).toEqual([
      "African Lion",
      "Barbary Lion",
      "Golden Retriever",
      "Holland Lop",
      "Maine Coon",
      "Siamese",
    ]);
  });

  // REQ-1728: openapi is baked in (petstore-api) and queried everywhere, but the Sources form's own
  // spec-driven create step (POST /admin/openapi/register) had never been driven. Adding the source
  // registers no table (REQ-316), so this exercises the ordinary Register Table form afterward, the
  // same as sqlite/mongodb above.
  test("openapi: add the source, register an operation, query it on the SQL page", async ({
    page,
  }) => {
    test.setTimeout(CASE_BUDGET_MS);
    const stamp = Date.now();
    const sourceId = `e2e_openapi_${stamp}`;
    // petstore-api's own `path` already IS the full spec URL (…/openapi.json); base_url is that
    // minus the spec filename (config/provisa-install.yaml: path = base_url + "/openapi.json").
    const specUrl = await existingSourcePath(page, "petstore-api");
    const baseUrl = specUrl.replace(/\/openapi\.json$/, "");
    // The spec is loaded once, by the create step. Saving the edit form loads it again (and
    // rebuilds the model twice), which took this case past its bound on a slow runner (run
    // 51126095508: about 198 s), so the landing clock below is not set through that form.
    let registrations = 0;
    page.on("request", (req) => {
      if (req.method() === "POST" && new URL(req.url()).pathname === "/admin/openapi/register")
        registrations += 1;
    });

    // 1. Sources form — spec path/URL + base URL, no separate table step at this point
    await openSourcesForm(page);
    await page.getByTestId("sources-id-input").fill(sourceId);
    await page.getByTestId("sources-type-select").selectOption("openapi");
    await page.getByTestId("openapi-spec-path-input").fill(specUrl);
    await page.getByTestId("openapi-base-url-input").fill(baseUrl);
    await submitSourceAndExpectListed(page, sourceId);
    // REQ-1907: the native engine serves this source from a replica — it needs a landing clock,
    // set by the same mutation the edit form's Load and timeliness section saves it with.
    const ttl = await page.request.post("/admin/graphql", {
      data: {
        query:
          "mutation($id: String!) { updateSourceCache(sourceId: $id, cacheEnabled: true, cacheTtl: 300) { success message } }",
        variables: { id: sourceId },
      },
    });
    expect(ttl.ok(), await ttl.text()).toBeTruthy();
    const ttlResult = (await ttl.json()).data.updateSourceCache;
    expect(ttlResult.success, ttlResult.message).toBeTruthy();
    expect(registrations).toBe(1);

    // 2. Register Table form — pick one operation as a table, same picker every other type uses.
    // The shipped petstore-api already has getInventory in pet-store, and a table's SQL address is
    // its own within its domain (REQ-1933): this copy registers into a domain of its own.
    const domain = `e2e-openapi-${stamp}`;
    await createDomain(page, domain);
    await openRegisterForm(page, sourceId, domain);
    // REQ-1729: the picker lists raw OpenAPI operationIds (camelCase), not the snake_cased
    // table name registration later normalizes them to.
    await pickSchemaAndTable(page, "openapi", "getInventory");
    const registered = await submitRegisterAndExpectListed(page, sourceId);

    // 3. SQL page — the mock's inventory endpoint returns a real, non-empty status/count mapping
    const rows = await runSqlOnPage(
      page,
      `SELECT * FROM ${domain.replace(/-/g, "_")}.${registered}`,
    );
    expect(rows.length).toBeGreaterThan(0);
  });
});

// REQ-1732: mysql and trino-as-a-source had zero e2e coverage at any tier. Own describe block so
// their containers (provisionExtraSources above) are started/stopped once for these two tests
// only, not paid by every other test in this file.
test.describe("source to query through the UI, extra RDBMS coverage (REQ-1732)", () => {
  test.beforeAll(() => {
    provisionExtraSources("up");
  });

  test.afterAll(async () => {
    try {
      await retireTestSourcesTables();
    } finally {
      provisionExtraSources("down");
    }
  });

  // mysql itself had zero coverage — mariadb/tidb (MySQL wire-compatible siblings) were already
  // tested, mysql was not.
  test("mysql: add the source, register a table, query it on the SQL page", async ({ page }) => {
    test.setTimeout(CASE_BUDGET_MS);
    const stamp = Date.now();
    const sourceId = `e2e_mysql_${stamp}`;

    await openSourcesForm(page);
    await page.getByTestId("sources-id-input").fill(sourceId);
    await page.getByTestId("sources-type-select").selectOption("mysql");
    await page.getByLabel(/^Host/).and(page.locator(FORM_FIELD)).fill("localhost");
    await page.getByLabel(/^Port/).and(page.locator(FORM_FIELD)).fill(String(E2E_MYSQL_PORT));
    await page.getByLabel(/^Username/).fill("root");
    await page.getByLabel(/^Password/).fill("provisa");
    await page.getByLabel(/^Database/).and(page.locator(FORM_FIELD)).fill("provisa_demo");
    // REQ-1907: the native engine serves this source from a replica — it needs a landing clock.
    await setSourceCacheTtl(page, 300);
    await submitSourceAndExpectListed(page, sourceId);

    await openRegisterForm(page, sourceId);
    await pickSchemaAndTable(page, "provisa_demo", "widgets");
    await expectDiscoveredColumns(page, ["name"], 60000);
    const registered = await submitRegisterAndExpectListed(page, sourceId);

    const rows = await runSqlOnPage(
      page,
      `SELECT id, name FROM pet_store.${registered} ORDER BY id`,
    );
    expect(rows).toHaveLength(3);
    expect(rows[0]).toEqual(["1", "Widget A"]);
    expect(rows[2]).toEqual(["3", "Widget C"]);
  });

  // trino-as-a-SOURCE (Provisa reads a remote Trino coordinator directly, via the DIRECT driver —
  // executor/drivers/registry.py's `_make_trino`) is a completely different thing from trino-as-
  // ENGINE (the federation backend most other e2e specs run against). Registered under whichever
  // engine this test's own backend runs (DuckDB, per the module doc's zero-config default) — no
  // engine has a live ATTACH connector for "read another Trino as a source," so this exercises the
  // native_schemas/native_tables/native_columns trino branches (introspect.py) that make its
  // schema/table/column picker work pre-registration at all. `tpch` is Trino's own built-in
  // synthetic-data connector (demo/sources/trino/catalog/tpch.properties) — zero seed step needed.
  test("trino-as-a-source: add the source, register a tpch table, query it on the SQL page", async ({
    page,
  }) => {
    test.setTimeout(CASE_BUDGET_MS);
    const stamp = Date.now();
    const sourceId = `e2e_trino_src_${stamp}`;

    await openSourcesForm(page);
    await page.getByTestId("sources-id-input").fill(sourceId);
    await page.getByTestId("sources-type-select").selectOption("trino");
    await page.getByLabel(/^Host/).and(page.locator(FORM_FIELD)).fill("localhost");
    await page.getByLabel(/^Port/).and(page.locator(FORM_FIELD)).fill(String(E2E_TRINO_SOURCE_PORT));
    await page.getByLabel(/^Username/).fill("provisa");
    await page.getByLabel(/^Database/).and(page.locator(FORM_FIELD)).fill("tpch");
    // REQ-1907: the native engine serves this source from a replica — it needs a landing clock.
    await setSourceCacheTtl(page, 300);
    await submitSourceAndExpectListed(page, sourceId);

    await openRegisterForm(page, sourceId);
    await pickSchemaAndTable(page, "tiny", "nation");
    await expectDiscoveredColumns(page, ["name"], 60000);
    const registered = await submitRegisterAndExpectListed(page, sourceId);

    const rows = await runSqlOnPage(
      page,
      `SELECT nationkey, name FROM pet_store.${registered} ORDER BY nationkey LIMIT 5`,
    );
    expect(rows).toHaveLength(5);
    expect(rows[0]).toEqual(["0", "ALGERIA"]);
    expect(rows[4]).toEqual(["4", "EGYPT"]);
  });
});
