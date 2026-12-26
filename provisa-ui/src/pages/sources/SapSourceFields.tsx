// Copyright (c) 2026 Kenneth Stott
// Canary: 3bfe1d60-6dd4-4576-af10-85c4cfd159fd
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1923, REQ-2192 (amended 2026-11-30): the SAP source's form. It asks for what SAP adds to the
// OData source -- the system's address, its client, and SAP's auth (basic, an API key, or OAuth
// client credentials) -- lists the services the system's catalog service offers so the steward
// picks one, which fills the service URL, and then shows the OData source's own fields (the
// service URL, the page bound, Detect, each table's settings) for the brand.

import { Alert, Button, PasswordInput, TextInput } from "@mantine/core";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Select } from "../../components/Select";
import { FieldGroup, FormField } from "../../components/form/FormLayout";
import { useSapServices, type SapService } from "../../hooks/useSapServices";
import { ODataSourceFields } from "./ODataSourceFields";
import { credentialField } from "./odataSource";
import { SAP, SAP_API_KEY_HEADER, SAP_AUTH_TYPES } from "./sapSource";
import type { SourceFormFieldsProps } from "./SourceFormFields";

type Props = Pick<SourceFormFieldsProps, "form" | "setForm" | "authType" | "setAuthType"> & {
  /** The source's settings beside its connection (the form's authFields). */
  fields: Record<string, string>;
  setFields: (fields: Record<string, string>) => void;
};

export function SapSourceFields(props: Props) {
  const { form, setForm, authType, setAuthType, fields, setFields } = props;
  const { t } = useTranslation();
  const { list, loading } = useSapServices();
  const [services, setServices] = useState<SapService[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const field = (name: string) => fields[name] ?? "";
  const setField = (name: string, value: string) => {
    setServices(null); // another system, client or credential lists other services
    setFields({ ...fields, [name]: value });
  };
  const listServices = async () => {
    setListError(null);
    try {
      setServices(
        await list({
          systemUrl: field("system_url"),
          sapClient: field("sap_client"),
          authType,
          username: field("username"),
          password: field("password"),
          token: field("token"),
          header: field("header"),
          tokenUrl: field("token_url"),
          clientId: field("client_id"),
          clientSecret: field("client_secret"),
        }),
      );
    } catch (e) {
      setListError(e instanceof Error ? e.message : String(e));
    }
  };
  return (
    <>
      <FieldGroup>
        <FormField size="long" hint={t("sapSourceFields.systemUrlHint")}>
          <TextInput
            label={t("sapSourceFields.systemUrl")}
            value={field("system_url")}
            onChange={(e) => setField("system_url", e.currentTarget.value)}
            placeholder="https://sandbox.api.sap.com/s4hanacloud"
            data-testid="sap-source-system-url-input"
          />
        </FormField>
        <FormField size="short" hint={t("sapSourceFields.sapClientHint")}>
          <TextInput
            label={t("sapSourceFields.sapClient")}
            value={field("sap_client")}
            onChange={(e) => setField("sap_client", e.currentTarget.value)}
            placeholder="100"
            data-testid="sap-source-client-input"
          />
        </FormField>
      </FieldGroup>
      <FieldGroup>
        <FormField section="authentication" size="medium">
          <Select
            label={t("odataSourceFields.authentication")}
            value={authType}
            onChange={(v) => {
              setServices(null);
              setAuthType(v ?? SAP_AUTH_TYPES[0]);
            }}
            data={SAP_AUTH_TYPES.map((a) => ({
              value: a,
              label: t(`sapSourceFields.authName.${a}`),
            }))}
            allowDeselect={false}
            data-testid="sap-source-auth-select"
          />
        </FormField>
        {authType === "basic" && (
          <FormField section="authentication" size="medium">
            <TextInput
              required
              label={t("odataSourceFields.username")}
              value={field("username")}
              onChange={(e) => setField("username", e.currentTarget.value)}
              data-testid="sap-source-username-input"
            />
          </FormField>
        )}
        {authType === "oauth2_client_credentials" && (
          <>
            <FormField section="authentication" size="long">
              <TextInput
                required
                label={t("sapSourceFields.tokenUrl")}
                value={field("token_url")}
                onChange={(e) => setField("token_url", e.currentTarget.value)}
                data-testid="sap-source-token-url-input"
              />
            </FormField>
            <FormField section="authentication" size="medium">
              <TextInput
                required
                label={t("sapSourceFields.clientId")}
                value={field("client_id")}
                onChange={(e) => setField("client_id", e.currentTarget.value)}
                data-testid="sap-source-client-id-input"
              />
            </FormField>
          </>
        )}
        <FormField
          section="authentication"
          size="medium"
          hint={t("odataSourceFields.credentialHint")}
        >
          <PasswordInput
            required
            label={t(`sapSourceFields.credential.${authType}`, { header: SAP_API_KEY_HEADER })}
            value={field(credentialField(authType))}
            onChange={(e) => setField(credentialField(authType), e.currentTarget.value)}
            data-testid="sap-source-credential-input"
          />
        </FormField>
      </FieldGroup>
      <div>
        <Button
          data-changes="false"
          variant="light"
          loading={loading}
          disabled={!field("system_url").trim()}
          onClick={listServices}
          data-testid="sap-source-list-services"
        >
          {t("sapSourceFields.listServices")}
        </Button>
      </div>
      {listError && (
        <Alert color="red" data-testid="sap-source-list-error">
          {listError}
        </Alert>
      )}
      {services !== null && (
        <FormField size="long" hint={t("sapSourceFields.serviceHint")}>
          <Select
            label={t("sapSourceFields.service")}
            value={services.find((s) => s.url === form.path)?.url ?? null}
            onChange={(url) => url && setForm({ ...form, path: url })}
            data={services.map((s) => ({ value: s.url, label: `${s.name} — ${s.title}` }))}
            searchable
            nothingFoundMessage={t("sapSourceFields.noServices")}
            data-testid="sap-source-service-select"
          />
        </FormField>
      )}
      <ODataSourceFields {...props} brand={SAP} />
    </>
  );
}

/** An OData source's fields, or a brand's (SAP's) where its form is a brand of the OData source. */
export function ODataFormFields(props: Props) {
  return props.form.type === SAP ? (
    <SapSourceFields {...props} />
  ) : (
    <ODataSourceFields {...props} />
  );
}
