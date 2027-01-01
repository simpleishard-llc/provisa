// Copyright (c) 2026 Kenneth Stott
// Canary: f1f8ce31-0179-43ef-ae09-d2a23c973181
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2192: the OData fields of the source form -- the service URL, its auth and the page bound,
// then each table's capability settings (the columns a filter is sent on, and whether the service
// takes $top and $skip), which Detect ticks from small real requests per table against the
// service, saying why each failed check failed, and its write settings (whether it takes an
// insert, an update and a delete) once a save has seeded them. Nothing is saved until the form is.
// A brand's form (SAP, SapSourceFields) asks for its own auth and client, and renders these fields
// with its brand: they then leave the auth out and Detect sends the brand's client.

import {
  Alert,
  Button,
  Checkbox,
  Code,
  List,
  NumberInput,
  PasswordInput,
  Text,
  TextInput,
} from "@mantine/core";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Select } from "../../components/Select";
import { MultiSelect } from "../../components/MultiSelect";
import { FieldGroup, FormChecks, FormEntry, FormField } from "../../components/form/FormLayout";
import { useRequiredFields } from "../../components/form/useRequiredFields";
import {
  useDetectODataSource,
  type ODataSourceCheck,
  type ODataSourceDetection,
} from "../../hooks/useODataSource";
import type { SourceFormFieldsProps } from "./SourceFormFields";
import {
  capabilitiesOf,
  credentialField,
  maxPagesOf,
  ODATA_AUTH_TYPES,
  ODATA_WRITES,
  withMaxPages,
  withODataCapabilities,
  withODataWrites,
  writesOf,
  type ODataCapability,
  type ODataWrites,
} from "./odataSource";

type Props = Pick<SourceFormFieldsProps, "form" | "setForm" | "authType" | "setAuthType"> & {
  /** The source's settings beside its connection (the form's authFields). */
  fields: Record<string, string>;
  setFields: (fields: Record<string, string>) => void;
  /** The brand whose form renders these fields (sap), which asks for its own auth; none for a
   * plain OData source. */
  brand?: string;
};

export function ODataSourceFields({
  form,
  setForm,
  authType,
  setAuthType,
  fields: authFields,
  setFields: setAuthFields,
  brand,
}: Props) {
  const { t } = useTranslation();
  const { detect, loading: detecting } = useDetectODataSource();
  const [detection, setDetection] = useState<ODataSourceDetection | null>(null);
  const [detectError, setDetectError] = useState<string | null>(null);
  // REQ-1968: Detect needs the service URL; pressing it without one marks the field.
  const required = useRequiredFields({ uri: form.path });
  const capabilities = capabilitiesOf(authFields);
  const writes = writesOf(authFields);
  const field = (name: string) => authFields[name] ?? "";
  const setField = (name: string, value: string) => {
    setDetection(null); // a changed service or credential is a different service to the checks
    setAuthFields({ ...authFields, [name]: value });
  };
  const setCapability = (table: string, next: ODataCapability) =>
    setAuthFields(withODataCapabilities(authFields, { ...capabilities, [table]: next }));
  const setWrites = (table: string, next: ODataWrites) =>
    setAuthFields(withODataWrites(authFields, { ...writes, [table]: next }));
  const runDetect = async () => {
    setDetectError(null);
    if (!required.validate()) return;
    try {
      const found = await detect({
        uri: form.path,
        authType,
        username: field("username"),
        password: field("password"),
        token: field("token"),
        header: field("header"),
        tokenUrl: field("token_url"),
        clientId: field("client_id"),
        clientSecret: field("client_secret"),
        brand: brand ?? "",
        sapClient: field("sap_client"),
      });
      setDetection(found);
      // Detect ticks what passed and leaves the rest unticked; the steward may change any box.
      const next = Object.fromEntries(found.tables.map((d) => [d.table, d.capability]));
      setAuthFields(withODataCapabilities(authFields, { ...capabilities, ...next }));
    } catch (e) {
      setDetectError(e instanceof Error ? e.message : String(e));
    }
  };
  const detected = new Map((detection?.tables ?? []).map((d) => [d.table, d]));
  // Every table a save or a Detect gave settings for (a Detect gives each table it checked one).
  const tables = Object.keys(capabilities).sort();
  const checkLabel = (check: ODataSourceCheck) =>
    t(`odataSourceFields.checkName.${check.capability}`, { column: check.column });
  return (
    <>
      <FormField size="long" hint={t("odataSourceFields.uriHint")}>
        <TextInput
          {...required.field("uri")}
          label={t("odataSourceFields.uri")}
          value={form.path}
          onChange={(e) => {
            setDetection(null);
            setForm({ ...form, path: e.currentTarget.value });
          }}
          placeholder="https://services.example.com/odata/v4/Sales"
          data-testid="odata-source-uri-input"
        />
      </FormField>
      {brand === undefined && (
        <FieldGroup>
          <FormField section="authentication" size="medium">
            <Select
              label={t("odataSourceFields.authentication")}
              value={authType}
              onChange={(v) => {
                setDetection(null);
                setAuthType(v ?? "none");
              }}
              data={ODATA_AUTH_TYPES.map((a) => ({
                value: a,
                label: t(`odataSourceFields.authName.${a}`),
              }))}
              allowDeselect={false}
              data-testid="odata-source-auth-select"
            />
          </FormField>
          {authType === "header" && (
            <FormField section="authentication" size="medium">
              <TextInput
                required
                label={t("odataSourceFields.header")}
                value={field("header")}
                onChange={(e) => setField("header", e.currentTarget.value)}
                data-testid="odata-source-header-input"
              />
            </FormField>
          )}
          {authType === "basic" && (
            <FormField section="authentication" size="medium">
              <TextInput
                required
                label={t("odataSourceFields.username")}
                value={field("username")}
                onChange={(e) => setField("username", e.currentTarget.value)}
                data-testid="odata-source-username-input"
              />
            </FormField>
          )}
          {authType !== "none" && (
            <FormField
              section="authentication"
              size="medium"
              hint={t("odataSourceFields.credentialHint")}
            >
              <PasswordInput
                required
                label={t(
                  authType === "basic" ? "odataSourceFields.password" : "odataSourceFields.token",
                )}
                value={field(credentialField(authType))}
                onChange={(e) => setField(credentialField(authType), e.currentTarget.value)}
                data-testid="odata-source-credential-input"
              />
            </FormField>
          )}
        </FieldGroup>
      )}
      <FormField size="medium" hint={t("odataSourceFields.maxPagesHint")}>
        <NumberInput
          label={t("odataSourceFields.maxPages")}
          min={1}
          allowDecimal={false}
          value={maxPagesOf(authFields)}
          onChange={(v) => setAuthFields(withMaxPages(authFields, String(v)))}
          data-testid="odata-source-max-pages-input"
        />
      </FormField>
      <div>
        <Button
          data-changes="false"
          variant="light"
          loading={detecting}
          onClick={runDetect}
          data-testid="odata-source-detect"
        >
          {t("odataSourceFields.detect")}
        </Button>
      </div>
      {detectError && (
        <Alert color="red" data-testid="odata-source-detect-error">
          {detectError}
        </Alert>
      )}
      {tables.length === 0 && (
        <Text size="sm" c="dimmed" data-testid="odata-source-no-tables">
          {t("odataSourceFields.noTables")}
        </Text>
      )}
      {tables.map((table) => {
        const setting = capabilities[table];
        const found = detected.get(table);
        const columns = [
          ...new Set([
            ...(found?.checks ?? []).flatMap((c) => (c.column ? [c.column] : [])),
            ...setting.filterable,
          ]),
        ];
        return (
          <FormEntry key={table} data-testid={`odata-source-table-${table}`}>
            {/* The service's entity set, by its name there: no registered table to link yet. */}
            <Code fw={600}>{table}</Code>
            <FieldGroup row>
              <FormField size="long">
                <MultiSelect
                  label={t("odataSourceFields.filterable")}
                  options={columns.map((c) => ({ id: c, label: c }))}
                  value={setting.filterable}
                  onChange={(filterable) => setCapability(table, { ...setting, filterable })}
                />
              </FormField>
            </FieldGroup>
            <FormChecks>
              {(["top", "skip"] as const).map((option) => (
                <FormField key={option} size="short">
                  <Checkbox
                    label={t(`odataSourceFields.checkName.${option}`)}
                    checked={setting[option]}
                    onChange={(e) =>
                      setCapability(table, { ...setting, [option]: e.currentTarget.checked })
                    }
                    data-testid={`odata-source-${option}-${table}`}
                  />
                </FormField>
              ))}
            </FormChecks>
            {table in writes && (
              <FormChecks>
                {ODATA_WRITES.map((op) => (
                  <FormField key={op} size="short">
                    <Checkbox
                      label={t(`odataSourceFields.writeName.${op}`)}
                      checked={writes[table][op]}
                      onChange={(e) =>
                        setWrites(table, { ...writes[table], [op]: e.currentTarget.checked })
                      }
                      data-testid={`odata-source-write-${op}-${table}`}
                    />
                  </FormField>
                ))}
              </FormChecks>
            )}
            {found && !found.paging && (
              <Alert color="orange" variant="light" data-testid={`odata-source-no-paging-${table}`}>
                {t("odataSourceFields.noPaging")}
              </Alert>
            )}
            {found && (
              <List size="sm" data-testid={`odata-source-checks-${table}`}>
                {found.checks.map((check) => (
                  <List.Item
                    key={`${check.capability}-${check.column ?? ""}`}
                    data-testid={`odata-source-check-${table}-${check.capability}${check.column ? `-${check.column}` : ""}`}
                  >
                    {check.passed
                      ? t("odataSourceFields.checkPassed", { check: checkLabel(check) })
                      : t("odataSourceFields.checkFailed", {
                          check: checkLabel(check),
                          reason: check.reason,
                        })}
                  </List.Item>
                ))}
              </List>
            )}
          </FormEntry>
        );
      })}
    </>
  );
}
