// Copyright (c) 2026 Kenneth Stott
// Canary: 215c2556-5a60-4de6-a7a0-22439f27223f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { NumberInput, PasswordInput, TextInput } from "@mantine/core";
import { Select } from "../../components/Select";
import { useTranslation } from "react-i18next";
import type { Domain } from "../../types/admin";
import type { GovdataSubject } from "./govdataSubjects";
import { DATA_LAKE, HOST_PORT_ONLY, SIMPLE_RDBMS } from "./constants";
import { AuthUserPass } from "./AuthUserPass";
import { isMongoConnectionString } from "./mongoConnection";
import { IcebergCatalogFields } from "./IcebergCatalogFields";
import { ObjectStoreCredentialFields } from "./ObjectStoreCredentialFields";
import { CLOUD_FILE_TYPES, objectStoreOf } from "./objectStoreHints";
import { SourceFormFieldsExtended } from "./SourceFormFieldsExtended";
import type { Connector } from "../../api/connectors";
import { FieldGroup, FormField } from "../../components/form/FormLayout";
import { FileLocationFields } from "./FileLocationFields";
import { UPLOAD_TYPES, fileLocationOf } from "./sourceUpload";
import { AthenaFields } from "./AthenaFields";
import { SPARK, SPARK_CLUSTER } from "./spark";
import { SparkSourceCluster } from "../../components/spark/SparkClusterFields";
import type { OfHeldLog, WithHeldLog } from "./heldLog"; // REQ-2451
import { SourceUriField } from "./SourceUriField";

export interface SourceFormState extends WithHeldLog {
  id: string;
  type: string;
  host: string;
  port: number;
  database: string;
  username: string;
  password: string;
  gqlNamingConvention: string;
  cacheTtl: string;
  cacheEnabled: boolean;
  replicate: number | null; // REQ-826: null = Default
  region: string | null; // REQ-1921: the region its new tables start in; null = none
  loadProtected: boolean; // REQ-1141: scheduled-refresh-only load protection (source default)
  offPeakWindow: string; // REQ-1141: "HH:MM-HH:MM" maintenance window ("" = none)
  offPeakTz: string; // REQ-1141: IANA zone for the window
  changeSignal: string;
  sentinelPath: string; // REQ-1148: freshness sentinel marker URL ("" = none)
  freshnessGate: boolean; // REQ-860
  approvalHook: boolean; // REQ-204
  maxLiveConcurrency: string; // concurrent live reads cap ("" = no cap)
  path: string;
  allowedDomains: string;
  description: string;
  // REQ-2113: where a CSV or Parquet source's file is downloaded from ("" or absent = read in
  // place), and, for a new one, whether its table is set up with it as a draft and in which domain.
  downloadFrom?: string;
  registerTableFromFile?: boolean;
  tableDomainId?: string | null;
}

export interface CdcState {
  bootstrapServers: string;
  topicPrefix: string;
  schemaRegistryUrl: string;
  // REQ-1951: "none" | "basic" | "bearer" | "mtls"
  schemaRegistryAuth: string;
  schemaRegistryUsername: string;
  schemaRegistryPassword: string;
  schemaRegistryToken: string;
  schemaRegistryClientCert: string;
  schemaRegistryClientKey: string;
  schemaRegistryCa: string;
  consumerGroupId: string;
}

export interface SourceFormFieldsProps extends OfHeldLog {
  form: SourceFormState;
  setForm: (f: SourceFormState) => void;
  /** The connector the organization offers that this source is being made from, if any. */
  connector?: Connector | null;
  /** The connector a saved source was made from, whose fixed values it is held to. */
  heldBy?: Connector | null;
  authType: string;
  setAuthType: (v: string) => void;
  authFields: Record<string, string>;
  setAuthFields: (f: Record<string, string>) => void;
  editingSourceId: string | null;
  /** REQ-2400: the ids of the sources there are, which an id proposed from a URI is kept clear of. */
  takenSourceIds: ReadonlySet<string>;
  /** The short step that creates a source: only what it needs in order to exist -- how it is
   * reached and signed in to. Everything else starts at its default and is set in the edit
   * form the new source then opens in. */
  essential?: boolean;
  cdc: CdcState;
  setCdc: (v: CdcState) => void;
  domainsEnabled: boolean;
  domains: Domain[];
  spAuthType: string;
  setSpAuthType: (v: string) => void;
  spCertPath: string;
  setSpCertPath: (v: string) => void;
  spCertPassword: string;
  setSpCertPassword: (v: string) => void;
  spUsername: string;
  setSpUsername: (v: string) => void;
  spPassword: string;
  setSpPassword: (v: string) => void;
  splunkDisableSsl: boolean;
  setSplunkDisableSsl: (v: boolean) => void;
  splunkAuthMode: "token" | "userpass";
  setSplunkAuthMode: (v: "token" | "userpass") => void;
  filesTransport: string;
  setFilesTransport: (v: string) => void;
  filesAuthMode: "userpass" | "certificate";
  setFilesAuthMode: (v: "userpass" | "certificate") => void;
  filesCertPath: string;
  setFilesCertPath: (v: string) => void;
  filesCertPassword: string;
  setFilesCertPassword: (v: string) => void;
  govdataSubjects: string[];
  setGovdataSubjects: (v: string[]) => void;
  /** REQ-540: the subjects the server offers; null until it has answered. */
  govdataSubjectOptions: GovdataSubject[] | null;
  submitting: boolean;
  openapiSpecPath: string;
  setOpenapiSpecPath: (v: string) => void;
  openapiSpecInline: string;
  setOpenapiSpecInline: (v: string) => void;
  openapiSpecMode: "path" | "inline";
  setOpenapiSpecMode: (v: "path" | "inline") => void;
  openapiBaseUrl: string;
  setOpenapiBaseUrl: (v: string) => void;
  openapiCacheTtl: string;
  setOpenapiCacheTtl: (v: string) => void;
  openapiPreview: {
    queries: { operation_id: string }[];
    mutations: { operation_id: string }[];
    spec_description?: string;
  } | null;
  openapiPreviewing: boolean;
  openapiPreviewError: string | null;
  onOpenapiPreview: () => void;
  dbt: import("./dbt").DbtSourceForm; // REQ-2228
  gqlNamespace: string;
  setGqlNamespace: (v: string) => void;
  brandSetup: Record<string, string>;
  setBrandSetup: (v: Record<string, string>) => void;
  gqlCacheTtl: string;
  setGqlCacheTtl: (v: string) => void;
  grpcProtoPath: string;
  setGrpcProtoPath: (v: string) => void;
  grpcServerAddress: string;
  setGrpcServerAddress: (v: string) => void;
  grpcNamespace: string;
  setGrpcNamespace: (v: string) => void;
  grpcTls: boolean;
  setGrpcTls: (v: boolean) => void;
  grpcImportPaths: string;
  setGrpcImportPaths: (v: string) => void;
  grpcCacheTtl: string;
  setGrpcCacheTtl: (v: string) => void;
  // REQ-1739: websocket connection extras — federation_hints (use_ssl/subscribe_payload/
  // event_path/reconnect_interval), rides through federationHintsJson.
  wsUseSsl: boolean;
  setWsUseSsl: (v: boolean) => void;
  wsSubscribePayload: string;
  setWsSubscribePayload: (v: string) => void;
  wsEventPath: string;
  setWsEventPath: (v: string) => void;
  wsReconnectInterval: string;
  setWsReconnectInterval: (v: string) => void;
  // REQ-1739: rss connection extras — federation_hints (feed_url override/poll_interval/use_ssl).
  rssFeedUrl: string;
  setRssFeedUrl: (v: string) => void;
  rssPollInterval: string;
  setRssPollInterval: (v: string) => void;
  rssUseSsl: boolean;
  setRssUseSsl: (v: boolean) => void;
  // REQ-1780/1783: fires once KaggleFormSection has staged+registered its per-file csv/parquet
  // Sources/Tables server-side — the outer form has no createSource of its own to run for
  // "kaggle" (it is not a real SourceType), so this is how it learns to close/refresh instead.
  onKaggleSourcesRegistered?: (sourceIds: string[]) => void;
}

export function SourceFormFields(props: SourceFormFieldsProps) {
  const { form, setForm, authType, setAuthType, authFields, setAuthFields } = props;
  const { t } = useTranslation();
  // REQ-1997: a file source's location, wherever the form keeps it.
  const location = fileLocationOf(form);
  const isSimpleRdbms = SIMPLE_RDBMS.has(form.type);
  const isDataLake = DATA_LAKE.has(form.type);
  const isHostPortOnly = HOST_PORT_ONLY.has(form.type);

  return (
    <>
      {/* REQ-2400: one URI field, read into the detail fields below when it loses focus. */}
      {props.essential && <SourceUriField key={form.type} {...props} />}
      {!props.essential && (
        <FormField size="long">
          <TextInput
            label={t("sourceFormFields.description")}
            value={form.description}
            onChange={(e) => setForm({ ...form, description: e.currentTarget.value })}
            placeholder={t("sourceFormFields.descriptionPlaceholder")}
          />
        </FormField>
      )}
      {isSimpleRdbms && (
        <>
          <FieldGroup>
            <FormField
              size="medium"
              docs="sources/#mongodb"
              help={form.type === "mongodb" ? t("sourceFormFields.mongoHostHint") : undefined}
            >
              <TextInput
                label={t("sourceFormFields.host")}
                required
                value={form.host}
                onChange={(e) => {
                  const host = e.currentTarget.value;
                  // REQ-1985: a connection string carries its hosts, so the source has no port.
                  const uri = form.type === "mongodb" && isMongoConnectionString(host);
                  setForm({ ...form, host, port: uri ? 0 : form.port });
                }}
                placeholder="localhost"
              />
            </FormField>
            {!(form.type === "mongodb" && isMongoConnectionString(form.host)) && (
              <FormField size="short">
                <NumberInput
                  label={t("sourceFormFields.port")}
                  required
                  value={form.port}
                  onChange={(v) => setForm({ ...form, port: typeof v === "number" ? v : 0 })}
                  hideControls
                />
              </FormField>
            )}
          </FieldGroup>
          <FieldGroup>
            <FormField section="authentication" size="medium">
              <TextInput
                label={t("sourceFormFields.username")}
                value={form.username}
                onChange={(e) => setForm({ ...form, username: e.currentTarget.value })}
              />
            </FormField>
            <FormField section="authentication" size="medium">
              <PasswordInput
                label={t("sourceFormFields.password")}
                value={form.password}
                onChange={(e) => setForm({ ...form, password: e.currentTarget.value })}
              />
            </FormField>
          </FieldGroup>
          {
            // REQ-1740: TrinoDruidConnector.details() (trino_connectors.py) builds its Avatica
            // connection-url from Source.jdbc_url(host, port) alone — Druid's Avatica JDBC URL has
            // no database segment, and the connector never reads source.database. Rendering (and
            // requiring) it here was a dead, actively misleading input.
            form.type !== "druid" && (
              <FormField size="medium">
                <TextInput
                  label={t("sourceFormFields.database")}
                  required
                  value={form.database}
                  onChange={(e) => setForm({ ...form, database: e.currentTarget.value })}
                />
              </FormField>
            )
          }
        </>
      )}
      {form.type === SPARK && (
        // REQ-2272: the cluster as structured fields composing its one sc:// address, saved as the
        // `cluster` hint; left blank, the organisation's default cluster, which the fields name.
        <SparkSourceCluster
          value={authFields[SPARK_CLUSTER] ?? ""}
          onChange={(address) => setAuthFields({ ...authFields, [SPARK_CLUSTER]: address })}
        />
      )}
      {form.type === "hiveserver2" && (
        // REQ-1731: HiveDriver.configure() reads `auth_mechanism` from Source.federation_hints,
        // defaulting to PLAIN when unset (stock HS2's SASL PLAIN, works with any/no credentials).
        // GSSAPI (Kerberos) and LDAP are the other mechanisms impyla supports against a real HS2.
        <FormField section="authentication" size="medium">
          <Select
            label={t("sourceFormFields.authMechanism")}
            data={[
              { value: "PLAIN", label: t("sourceFormFields.authMechanismPlain") },
              { value: "LDAP", label: t("sourceFormFields.authMechanismLdap") },
              { value: "GSSAPI", label: t("sourceFormFields.authMechanismGssapi") },
            ]}
            value={authFields.auth_mechanism ?? "PLAIN"}
            onChange={(v) => setAuthFields({ ...authFields, auth_mechanism: v ?? "PLAIN" })}
            allowDeselect={false}
          />
        </FormField>
      )}
      {isHostPortOnly && (
        <>
          <FieldGroup>
            <FormField size="medium">
              <TextInput
                label={t("sourceFormFields.host")}
                required
                value={form.host}
                onChange={(e) => setForm({ ...form, host: e.currentTarget.value })}
                placeholder="localhost"
              />
            </FormField>
            <FormField size="short">
              <NumberInput
                label={t("sourceFormFields.port")}
                required
                value={form.port}
                onChange={(v) => setForm({ ...form, port: typeof v === "number" ? v : 0 })}
                hideControls
              />
            </FormField>
          </FieldGroup>
        </>
      )}
      {(form.type === "websocket" || form.type === "rss") && (
        <FormField size="medium">
          <TextInput
            label={t("sourceFormFields.pathOptional")}
            value={form.path}
            onChange={(e) => setForm({ ...form, path: e.currentTarget.value })}
            placeholder="/"
          />
        </FormField>
      )}
      {UPLOAD_TYPES.has(form.type) && (
        <FileLocationFields
          form={form}
          setForm={setForm}
          creating={props.editingSourceId === null}
        />
      )}
      {CLOUD_FILE_TYPES.has(form.type) && objectStoreOf(location) && (
        <ObjectStoreCredentialFields
          store={objectStoreOf(location)!}
          fields={authFields}
          setFields={setAuthFields}
        />
      )}
      {form.type === "snowflake" && (
        <>
          <FormField size="long">
            <TextInput
              label={t("sourceFormFields.accountUrl")}
              required
              value={form.host}
              onChange={(e) => setForm({ ...form, host: e.currentTarget.value })}
              placeholder="org-account.snowflakecomputing.com"
            />
          </FormField>
          <FormField size="medium">
            <TextInput
              label={t("sourceFormFields.database")}
              required
              value={form.database}
              onChange={(e) => setForm({ ...form, database: e.currentTarget.value })}
            />
          </FormField>
          <FormField size="medium">
            <TextInput
              label={t("sourceFormFields.warehouse")}
              value={authFields.warehouse ?? ""}
              onChange={(e) => setAuthFields({ ...authFields, warehouse: e.currentTarget.value })}
              placeholder="COMPUTE_WH"
            />
          </FormField>
          <FormField size="medium">
            <TextInput
              label={t("sourceFormFields.schema")}
              value={authFields.schema ?? ""}
              onChange={(e) => setAuthFields({ ...authFields, schema: e.currentTarget.value })}
              placeholder="optional"
            />
          </FormField>
          <FormField section="authentication" size="medium">
            <TextInput
              label={t("sourceFormFields.role")}
              value={authFields.role ?? ""}
              onChange={(e) => setAuthFields({ ...authFields, role: e.currentTarget.value })}
              placeholder="optional"
            />
          </FormField>
          <FormField section="authentication" size="medium">
            <Select
              label={t("sourceFormFields.authentication")}
              data={[
                { value: "password", label: t("sourceFormFields.usernamePassword") },
                { value: "key_pair", label: t("sourceFormFields.keyPair") },
                { value: "oauth", label: t("sourceFormFields.oauthToken") },
              ]}
              value={authType}
              onChange={(v) => {
                setAuthType(v ?? "");
                // warehouse/schema/role above are connection fields, not auth-type-specific — they
                // stay mounted across an auth-type switch, so resetting the whole bucket silently
                // wiped whatever the user had already typed there (same bug class as the Databricks
                // http_path field below).
                setAuthFields({
                  warehouse: authFields.warehouse,
                  schema: authFields.schema,
                  role: authFields.role,
                });
              }}
              allowDeselect={false}
            />
          </FormField>
          {authType === "password" && (
            <AuthUserPass authFields={authFields} setAuthFields={setAuthFields} />
          )}
          {authType === "key_pair" && (
            <>
              <FormField section="authentication" size="medium">
                <TextInput
                  label={t("sourceFormFields.username")}
                  required
                  value={authFields.username ?? ""}
                  onChange={(e) =>
                    setAuthFields({ ...authFields, username: e.currentTarget.value })
                  }
                />
              </FormField>
              <FormField section="authentication" size="long">
                <TextInput
                  label={t("sourceFormFields.privateKeyPath")}
                  required
                  value={authFields.private_key_path ?? ""}
                  onChange={(e) =>
                    setAuthFields({ ...authFields, private_key_path: e.currentTarget.value })
                  }
                  placeholder="/path/to/rsa_key.p8"
                />
              </FormField>
              <FormField section="authentication" size="medium">
                <PasswordInput
                  label={t("sourceFormFields.passphrase")}
                  value={authFields.passphrase ?? ""}
                  onChange={(e) =>
                    setAuthFields({ ...authFields, passphrase: e.currentTarget.value })
                  }
                  placeholder="optional"
                />
              </FormField>
            </>
          )}
          {authType === "oauth" && (
            <FormField section="authentication" size="long">
              <PasswordInput
                label={t("sourceFormFields.token")}
                required
                value={authFields.token ?? ""}
                onChange={(e) => setAuthFields({ ...authFields, token: e.currentTarget.value })}
                placeholder="${env:SNOWFLAKE_TOKEN}"
              />
            </FormField>
          )}
        </>
      )}
      {form.type === "athena" && (
        <AthenaFields form={form} setForm={setForm} fields={authFields} setFields={setAuthFields} />
      )}
      {form.type === "bigquery" && (
        <>
          <FormField size="medium">
            <TextInput
              label={t("sourceFormFields.projectId")}
              required
              value={form.database}
              onChange={(e) => setForm({ ...form, database: e.currentTarget.value })}
              placeholder="my-gcp-project"
            />
          </FormField>
          <FormField section="authentication" size="medium">
            <Select
              label={t("sourceFormFields.authentication")}
              data={[
                { value: "service_account", label: t("sourceFormFields.serviceAccountKey") },
                {
                  value: "application_default",
                  label: t("sourceFormFields.applicationDefaultCredentials"),
                },
              ]}
              value={authType}
              onChange={(v) => {
                setAuthType(v ?? "");
                setAuthFields({});
              }}
              allowDeselect={false}
            />
          </FormField>
          {authType === "service_account" && (
            <FormField section="authentication" size="long">
              <TextInput
                label={t("sourceFormFields.credentialsJsonPath")}
                required
                value={authFields.credentials_json ?? ""}
                onChange={(e) =>
                  setAuthFields({ ...authFields, credentials_json: e.currentTarget.value })
                }
                placeholder="/path/to/service-account.json"
              />
            </FormField>
          )}
        </>
      )}
      {form.type === "databricks" && (
        <>
          <FormField size="long">
            <TextInput
              label={t("sourceFormFields.workspaceUrl")}
              required
              value={form.host}
              onChange={(e) => setForm({ ...form, host: e.currentTarget.value })}
              placeholder="https://dbc-xxxxx.cloud.databricks.com"
            />
          </FormField>
          <FormField size="medium">
            <TextInput
              label={t("sourceFormFields.catalog")}
              required
              value={form.database}
              onChange={(e) => setForm({ ...form, database: e.currentTarget.value })}
              placeholder="main"
            />
          </FormField>
          <FormField size="long">
            <TextInput
              label={t("sourceFormFields.sqlWarehouseHttpPath")}
              required
              value={authFields.http_path ?? ""}
              onChange={(e) => setAuthFields({ ...authFields, http_path: e.currentTarget.value })}
              placeholder="/sql/1.0/warehouses/xxxxxxxxxxxxxxxx"
            />
          </FormField>
          <FormField section="authentication" size="medium">
            <Select
              label={t("sourceFormFields.authentication")}
              data={[
                { value: "token", label: t("sourceFormFields.personalAccessToken") },
                { value: "oauth", label: t("sourceFormFields.oauth2M2M") },
              ]}
              value={authType}
              onChange={(v) => {
                setAuthType(v ?? "");
                // http_path above is a connection field, not auth-type-specific — it stays mounted
                // across an auth-type switch, so resetting the whole bucket silently wiped whatever
                // the user had already typed there before picking an auth method.
                setAuthFields({ http_path: authFields.http_path });
              }}
              allowDeselect={false}
            />
          </FormField>
          {authType === "token" && (
            <FormField section="authentication" size="long">
              <PasswordInput
                label={t("sourceFormFields.accessToken")}
                required
                value={authFields.access_token ?? ""}
                onChange={(e) =>
                  setAuthFields({ ...authFields, access_token: e.currentTarget.value })
                }
                placeholder="${env:DATABRICKS_TOKEN}"
              />
            </FormField>
          )}
          {authType === "oauth" && (
            <>
              <FieldGroup>
                <FormField section="authentication" size="medium">
                  <TextInput
                    label={t("sourceFormFields.clientId")}
                    required
                    value={authFields.client_id ?? ""}
                    onChange={(e) =>
                      setAuthFields({ ...authFields, client_id: e.currentTarget.value })
                    }
                  />
                </FormField>
                <FormField section="authentication" size="medium">
                  <PasswordInput
                    label={t("sourceFormFields.clientSecret")}
                    required
                    value={authFields.client_secret ?? ""}
                    onChange={(e) =>
                      setAuthFields({ ...authFields, client_secret: e.currentTarget.value })
                    }
                  />
                </FormField>
              </FieldGroup>
              <FormField section="authentication" size="long">
                <TextInput
                  label={t("sourceFormFields.tokenUrl")}
                  required
                  value={authFields.token_url ?? ""}
                  onChange={(e) =>
                    setAuthFields({ ...authFields, token_url: e.currentTarget.value })
                  }
                />
              </FormField>
            </>
          )}
          <FormField
            size="long"
            hint={authFields.reach === "scan" ? t("sourceFormFields.readInPlaceHelp") : undefined}
          >
            <Select
              label={t("sourceFormFields.readPolicy")}
              data={[
                { value: "replica", label: t("sourceFormFields.readReplica") },
                { value: "scan", label: t("sourceFormFields.readInPlace") },
              ]}
              value={authFields.reach === "scan" ? "scan" : "replica"}
              // allowDeselect={false}: Mantine never hands back null here
              onChange={(v) => setAuthFields({ ...authFields, reach: v as string })}
              allowDeselect={false}
            />
          </FormField>
        </>
      )}
      {form.type === "redshift" && (
        <>
          <FieldGroup>
            <FormField size="medium">
              <TextInput
                label={t("sourceFormFields.host")}
                required
                value={form.host}
                onChange={(e) => setForm({ ...form, host: e.currentTarget.value })}
                placeholder="cluster.xxxxx.region.redshift.amazonaws.com"
              />
            </FormField>
            <FormField size="short">
              <NumberInput
                label={t("sourceFormFields.port")}
                required
                value={form.port}
                onChange={(v) => setForm({ ...form, port: typeof v === "number" ? v : 0 })}
                hideControls
              />
            </FormField>
          </FieldGroup>
          <FormField size="medium">
            <TextInput
              label={t("sourceFormFields.database")}
              required
              value={form.database}
              onChange={(e) => setForm({ ...form, database: e.currentTarget.value })}
              placeholder="dev"
            />
          </FormField>
          {
            // REQ-1740: an Authentication select ("Username/Password" vs "IAM Credentials") used
            // to render here, with the password mode binding to authFields (not form) — but the
            // submit path only ever sends coreForm's form.username/form.password, so redshift's
            // credentials were collected and then silently dropped regardless of which mode was
            // picked. The IAM mode was additionally dead on the backend: SQLAlchemyDriver
            // (executor/drivers/sqlalchemy_driver.py), the only driver redshift uses, has no IAM
            // auth path at all — connect() only ever builds a plain user/password URL. Removed the
            // selector/IAM entirely and bound directly to form.username/form.password, the same
            // way SIMPLE_RDBMS does — this also fixes the edit-load round-trip for free, since
            // form.username is already populated from the saved source (SourcesPage.tsx's
            // handleEdit), unlike authFields which nothing ever repopulated for redshift.
          }
          <FieldGroup>
            <FormField section="authentication" size="medium">
              <TextInput
                label={t("sourceFormFields.username")}
                value={form.username}
                onChange={(e) => setForm({ ...form, username: e.currentTarget.value })}
              />
            </FormField>
            <FormField section="authentication" size="medium">
              <PasswordInput
                label={t("sourceFormFields.password")}
                value={form.password}
                onChange={(e) => setForm({ ...form, password: e.currentTarget.value })}
              />
            </FormField>
          </FieldGroup>
        </>
      )}
      {form.type === "exasol" && (
        // host/port/username/password/database already rendered by isSimpleRdbms above
        // (provisa/executor/drivers/exasol.py's ExasolDriver.connect). This is the ONLY extra:
        // an optional TLS-fingerprint pin for a self-signed cert the truststore can't chain
        // (models.py's Source.jdbc_url, federation_hints["tls_fingerprint"]) — absent, the driver
        // validates against the truststore as usual.
        <>
          <FormField section="authentication" size="medium">
            <Select
              label={t("sourceFormFields.authentication")}
              data={[
                { value: "none", label: t("sourceFormFields.exasolTrustStoreDefault") },
                { value: "tls_fingerprint", label: t("sourceFormFields.exasolTlsFingerprintPin") },
              ]}
              value={authType}
              onChange={(v) => {
                setAuthType(v ?? "none");
                setAuthFields({});
              }}
              allowDeselect={false}
            />
          </FormField>
          {authType === "tls_fingerprint" && (
            <FormField section="authentication" size="long">
              <TextInput
                label={t("sourceFormFields.tlsFingerprint")}
                required
                value={authFields.tls_fingerprint ?? ""}
                onChange={(e) =>
                  setAuthFields({ ...authFields, tls_fingerprint: e.currentTarget.value })
                }
                placeholder="SHA-256 fingerprint, e.g. 3B:D5:...:9F"
              />
            </FormField>
          )}
        </>
      )}
      {form.type === "sqlserver" && (
        // host/port/username/password/database already rendered by isSimpleRdbms above
        // (provisa/executor/drivers/mssql.py). This is the ONLY extra: an optional flag trusting
        // a self-signed/internal-CA cert the truststore can't chain — common on internal/on-prem
        // deployments (models.py's Source.jdbc_url, federation_hints["trust_server_certificate"])
        // — absent, the driver validates against the truststore as usual (encrypt=true implies
        // trustServerCertificate=false by default).
        <FormField section="authentication" size="medium">
          <Select
            data-testid="sqlserver-cert-trust-select"
            label={t("sourceFormFields.sqlserverCertTrust")}
            data={[
              { value: "none", label: t("sourceFormFields.sqlserverTrustStoreDefault") },
              {
                value: "trust_server_certificate",
                label: t("sourceFormFields.sqlserverTrustServerCertificate"),
              },
            ]}
            value={authType}
            onChange={(v) => setAuthType(v ?? "none")}
            allowDeselect={false}
          />
        </FormField>
      )}
      {(form.type === "fabric" || form.type === "synapse") && (
        // T-SQL over TDS/ODBC (provisa/executor/drivers/mssql_warehouse.py's MssqlWarehouseDriver).
        // No username/password auth mode exists for this driver — it is Azure AD only: a service
        // principal (tenant_id/client_id/client_secret) pinned per-source in federation_hints, or,
        // absent, the ambient credential (az login / managed identity via DefaultAzureCredential).
        <>
          <FormField size="medium">
            <TextInput
              label={t("sourceFormFields.server")}
              required
              value={form.host}
              onChange={(e) => setForm({ ...form, host: e.currentTarget.value })}
              placeholder={
                form.type === "fabric"
                  ? "xxxxxxxx.datawarehouse.fabric.microsoft.com"
                  : "xxxxxxxx.sql.azuresynapse.net"
              }
            />
          </FormField>
          <FormField size="medium">
            <TextInput
              label={t("sourceFormFields.database")}
              required
              value={form.database}
              onChange={(e) => setForm({ ...form, database: e.currentTarget.value })}
            />
          </FormField>
          <FormField section="authentication" size="medium">
            <Select
              label={t("sourceFormFields.authentication")}
              data={[
                { value: "none", label: t("sourceFormFields.azureAmbientCredential") },
                { value: "service_principal", label: t("sourceFormFields.azureServicePrincipal") },
              ]}
              value={authType}
              onChange={(v) => {
                setAuthType(v ?? "none");
                setAuthFields({});
              }}
              allowDeselect={false}
            />
          </FormField>
          {authType === "service_principal" && (
            <>
              <FormField section="authentication" size="medium">
                <TextInput
                  label={t("sourceFormFields.tenantId")}
                  required
                  value={authFields.tenant_id ?? ""}
                  onChange={(e) =>
                    setAuthFields({ ...authFields, tenant_id: e.currentTarget.value })
                  }
                />
              </FormField>
              <FieldGroup>
                <FormField section="authentication" size="medium">
                  <TextInput
                    label={t("sourceFormFields.clientId")}
                    required
                    value={authFields.client_id ?? ""}
                    onChange={(e) =>
                      setAuthFields({ ...authFields, client_id: e.currentTarget.value })
                    }
                  />
                </FormField>
                <FormField section="authentication" size="medium">
                  <PasswordInput
                    label={t("sourceFormFields.clientSecret")}
                    required
                    value={authFields.client_secret ?? ""}
                    onChange={(e) =>
                      setAuthFields({ ...authFields, client_secret: e.currentTarget.value })
                    }
                  />
                </FormField>
              </FieldGroup>
            </>
          )}
        </>
      )}
      {form.type === "elasticsearch" && (
        <>
          <FieldGroup>
            <FormField size="long">
              <TextInput
                label={t("sourceFormFields.host")}
                required
                value={form.host}
                onChange={(e) => setForm({ ...form, host: e.currentTarget.value })}
                placeholder="https://localhost:9200"
              />
            </FormField>
            <FormField size="short">
              <NumberInput
                label={t("sourceFormFields.port")}
                required
                value={form.port}
                onChange={(v) => setForm({ ...form, port: typeof v === "number" ? v : 0 })}
                hideControls
              />
            </FormField>
          </FieldGroup>
          <FormField section="authentication" size="medium">
            <Select
              label={t("sourceFormFields.authentication")}
              data={[
                { value: "none", label: t("sourceFormFields.noAuth") },
                { value: "basic", label: t("sourceFormFields.basicAuth") },
                { value: "api_key", label: t("sourceFormFields.apiKey") },
                { value: "bearer", label: t("sourceFormFields.bearerToken") },
              ]}
              value={authType}
              onChange={(v) => {
                setAuthType(v ?? "");
                setAuthFields({});
              }}
              allowDeselect={false}
            />
          </FormField>
          {authType === "basic" && (
            <AuthUserPass authFields={authFields} setAuthFields={setAuthFields} />
          )}
          {authType === "api_key" && (
            <FormField section="authentication" size="long">
              <PasswordInput
                label={t("sourceFormFields.apiKeyBase64")}
                required
                value={authFields.api_key ?? ""}
                onChange={(e) => setAuthFields({ ...authFields, api_key: e.currentTarget.value })}
                placeholder="${env:ES_API_KEY}"
              />
            </FormField>
          )}
          {authType === "bearer" && (
            <FormField section="authentication" size="long">
              <PasswordInput
                label={t("sourceFormFields.token")}
                required
                value={authFields.token ?? ""}
                onChange={(e) => setAuthFields({ ...authFields, token: e.currentTarget.value })}
              />
            </FormField>
          )}
        </>
      )}
      {isDataLake && (
        <>
          {(form.type === "hive" || form.type === "hive_s3") && (
            <>
              <FormField size="long">
                <TextInput
                  label={t("sourceFormFields.metastoreUri")}
                  required
                  value={form.host}
                  onChange={(e) => setForm({ ...form, host: e.currentTarget.value })}
                  placeholder="thrift://hive-metastore:9083"
                />
              </FormField>
              <FormField size="long">
                <TextInput
                  label={t("sourceFormFields.warehousePath")}
                  required
                  value={form.database}
                  onChange={(e) => setForm({ ...form, database: e.currentTarget.value })}
                  placeholder="s3://bucket/warehouse"
                />
              </FormField>
            </>
          )}
          {(form.type === "delta_lake" || form.type === "iceberg") && (
            <>
              <FormField size="long">
                <TextInput
                  label={t("sourceFormFields.metastoreUri")}
                  value={form.host}
                  onChange={(e) => setForm({ ...form, host: e.currentTarget.value })}
                  placeholder="thrift://hive-metastore:9083 (optional)"
                />
              </FormField>
              <FormField size="long">
                <TextInput
                  label={t("sourceFormFields.warehousePath")}
                  required
                  value={form.path}
                  onChange={(e) => setForm({ ...form, path: e.currentTarget.value })}
                  placeholder="s3://bucket/warehouse/table"
                />
              </FormField>
              {form.type === "iceberg" && (
                <IcebergCatalogFields fields={authFields} setFields={setAuthFields} />
              )}
            </>
          )}
          {/* REQ-229: hive_s3 DECLARES S3 storage — TrinoHiveS3Connector always wires the native S3
              filesystem, so the "none"/hadoop-local option `hive` offers makes no sense here. */}
          <FormField section="authentication" size="medium">
            <Select
              label={t("sourceFormFields.storageAuthentication")}
              data={
                form.type === "hive_s3"
                  ? [{ value: "aws", label: t("sourceFormFields.awsS3AccessKey") }]
                  : [
                      { value: "none", label: t("sourceFormFields.noneInstanceRoleLocal") },
                      { value: "aws", label: t("sourceFormFields.awsS3AccessKey") },
                      { value: "azure", label: t("sourceFormFields.azureAdls") },
                      { value: "gcs", label: t("sourceFormFields.googleCloudStorage") },
                    ]
              }
              value={authType}
              onChange={(v) => {
                setAuthType(v ?? "");
                // A new storage credential starts empty; an Iceberg source's catalog is not storage
                // and is kept.
                setAuthFields(
                  Object.fromEntries(
                    Object.entries(authFields).filter(([k]) => k.startsWith("iceberg_")),
                  ),
                );
              }}
              allowDeselect={false}
            />
          </FormField>
          {authType === "aws" && (
            <>
              <FieldGroup>
                <FormField section="authentication" size="medium">
                  <TextInput
                    label={t("sourceFormFields.accessKeyId")}
                    required
                    value={authFields.access_key_id ?? ""}
                    onChange={(e) =>
                      setAuthFields({ ...authFields, access_key_id: e.currentTarget.value })
                    }
                    placeholder="${env:AWS_ACCESS_KEY_ID}"
                  />
                </FormField>
                <FormField section="authentication" size="medium">
                  <PasswordInput
                    label={t("sourceFormFields.secretAccessKey")}
                    required
                    value={authFields.secret_access_key ?? ""}
                    onChange={(e) =>
                      setAuthFields({ ...authFields, secret_access_key: e.currentTarget.value })
                    }
                    placeholder="${env:AWS_SECRET_ACCESS_KEY}"
                  />
                </FormField>
              </FieldGroup>
              <FormField size="medium">
                <TextInput
                  label={t("sourceFormFields.region")}
                  required={form.type === "hive_s3"}
                  // Was `authFields.region ?? "us-east-1"` — a DISPLAY-ONLY default that never
                  // actually entered authFields. Typing the exact string already shown ("us-east-1")
                  // is a same-value write: React's controlled-input reconciliation drops it, so
                  // onChange never fires and authFields.region stays unset. mappingJson then omits
                  // "region" entirely, _hive_s3_props (trino_connectors.py) raises "hive_s3 requires
                  // ... region in mapping", and that raise is swallowed by
                  // _register_source_on_engine's best-effort catch (schema_common.py) — the source
                  // record still gets created, but its Trino catalog never does, so the Register
                  // Table schema picker sits empty forever with no visible error. Live-traced this
                  // session (source-to-query-olap-lake.spec.ts's hive_s3 test). A placeholder can
                  // suggest a value; only real state can submit one.
                  value={authFields.region ?? ""}
                  onChange={(e) => setAuthFields({ ...authFields, region: e.currentTarget.value })}
                  placeholder={form.type === "hive_s3" ? "us-east-1" : "optional"}
                />
              </FormField>
              <FormField size="long">
                <TextInput
                  label={t("sourceFormFields.s3EndpointMinio")}
                  required={form.type === "hive_s3"}
                  value={authFields.endpoint ?? ""}
                  onChange={(e) =>
                    setAuthFields({ ...authFields, endpoint: e.currentTarget.value })
                  }
                  placeholder={
                    form.type === "hive_s3" ? "http://minio:9000" : "optional — for S3-compatible"
                  }
                />
              </FormField>
            </>
          )}
          {authType === "azure" && (
            <>
              <FormField size="medium">
                <TextInput
                  label={t("sourceFormFields.storageAccount")}
                  required
                  value={authFields.storage_account ?? ""}
                  onChange={(e) =>
                    setAuthFields({ ...authFields, storage_account: e.currentTarget.value })
                  }
                />
              </FormField>
              <FormField section="authentication" size="medium">
                <PasswordInput
                  label={t("sourceFormFields.accessKey")}
                  value={authFields.access_key ?? ""}
                  onChange={(e) =>
                    setAuthFields({ ...authFields, access_key: e.currentTarget.value })
                  }
                  placeholder="shared key (or use SAS)"
                />
              </FormField>
              <FormField section="authentication" size="long">
                <PasswordInput
                  label={t("sourceFormFields.sasToken")}
                  value={authFields.sas_token ?? ""}
                  onChange={(e) =>
                    setAuthFields({ ...authFields, sas_token: e.currentTarget.value })
                  }
                  placeholder="alternative to access key"
                />
              </FormField>
            </>
          )}
          {authType === "gcs" && (
            <FormField section="authentication" size="long">
              <TextInput
                label={t("sourceFormFields.credentialsJsonPath")}
                required
                value={authFields.credentials_json ?? ""}
                onChange={(e) =>
                  setAuthFields({ ...authFields, credentials_json: e.currentTarget.value })
                }
                placeholder="/path/to/service-account.json"
              />
            </FormField>
          )}
        </>
      )}
      <SourceFormFieldsExtended {...props} />
    </>
  );
}
