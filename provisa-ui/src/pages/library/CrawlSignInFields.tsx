// Copyright (c) 2026 Kenneth Stott
// Canary: 6c575cc9-3e6a-4e98-99b2-fc0ef578fe3e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2389 (amended 2026-12-18): a crawl's sign-in, shown only for the transports that sign in
// here. onedrive:// and sharepoint:// sign in as a files source does on onedrive:// (a tenant, a
// client and its secret); gdrive:// with a service account key, acting as a Workspace user when
// the domain delegated to it, or an OAuth client and its refresh token (CloudDriveFields). Every
// credential is a secret reference typed in the open, such as ${secret:NAME}: the crawl stores
// the reference, never the credential, so there is no password field to hide it in.

import { TextInput } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { Select } from "../../components/Select";
import { FieldGroup, FormField } from "../../components/form/FormLayout";
import { GDRIVE_OAUTH, GDRIVE_SERVICE_ACCOUNT, type SignInFields, type SignInKind } from "./crawl";

const DOCS = "admin/#tags-library-sections-and-objects";
const SECRET = "${secret:NAME}";

export function CrawlSignInFields({
  kind,
  fields,
  setFields,
}: {
  kind: SignInKind;
  fields: SignInFields;
  setFields: (f: SignInFields) => void;
}) {
  const { t } = useTranslation();
  if (kind === null) return null;
  const set = (patch: Partial<SignInFields>) => setFields({ ...fields, ...patch });
  const secretHelp = t("referenceLibrary.secretRefHelp");
  const client = (
    <FormField docs={DOCS} size="medium">
      <TextInput
        required
        label={t("sourceFormFieldsExtended.clientId")}
        data-testid="reflib-add-signin-client"
        value={fields.client}
        onChange={(e) => set({ client: e.currentTarget.value })}
        autoComplete="off"
      />
    </FormField>
  );
  const secret = (
    <FormField docs={DOCS} help={secretHelp} size="medium">
      <TextInput
        required
        label={t("sourceFormFieldsExtended.clientSecret")}
        data-testid="reflib-add-signin-secret"
        placeholder={SECRET}
        value={fields.secret}
        onChange={(e) => set({ secret: e.currentTarget.value })}
        autoComplete="off"
        spellCheck={false}
      />
    </FormField>
  );
  if (kind === "microsoft") {
    return (
      <FieldGroup>
        <FormField docs={DOCS} size="medium">
          <TextInput
            required
            label={t("sourceFormFieldsExtended.tenantId")}
            data-testid="reflib-add-signin-tenant"
            value={fields.tenant}
            onChange={(e) => set({ tenant: e.currentTarget.value })}
            autoComplete="off"
          />
        </FormField>
        {client}
        {secret}
      </FieldGroup>
    );
  }
  return (
    <>
      <FormField docs={DOCS} size="medium">
        <Select
          label={t("sourceFormFieldsExtended.authMethod")}
          data-testid="reflib-add-signin-gdrive-auth"
          value={fields.gdriveAuth}
          onChange={(v) =>
            setFields({
              ...fields,
              gdriveAuth: v === GDRIVE_OAUTH ? GDRIVE_OAUTH : GDRIVE_SERVICE_ACCOUNT,
            })
          }
          data={[
            {
              value: GDRIVE_SERVICE_ACCOUNT,
              label: t("sourceFormFieldsExtended.gdriveAuth_service_account"),
            },
            { value: GDRIVE_OAUTH, label: t("sourceFormFieldsExtended.gdriveAuth_oauth") },
          ]}
          allowDeselect={false}
        />
      </FormField>
      {fields.gdriveAuth === GDRIVE_OAUTH ? (
        <FieldGroup>
          {client}
          {secret}
          <FormField docs={DOCS} help={secretHelp} size="medium">
            <TextInput
              required
              label={t("sourceFormFieldsExtended.gdriveRefreshToken")}
              data-testid="reflib-add-signin-refresh"
              placeholder={SECRET}
              value={fields.refresh}
              onChange={(e) => set({ refresh: e.currentTarget.value })}
              autoComplete="off"
              spellCheck={false}
            />
          </FormField>
        </FieldGroup>
      ) : (
        <FieldGroup>
          <FormField docs={DOCS} help={secretHelp} size="long">
            <TextInput
              required
              label={t("sourceFormFieldsExtended.gdriveServiceAccountKey")}
              data-testid="reflib-add-signin-key"
              placeholder={SECRET}
              value={fields.key}
              onChange={(e) => set({ key: e.currentTarget.value })}
              autoComplete="off"
              spellCheck={false}
            />
          </FormField>
          <FormField
            docs={DOCS}
            help={t("sourceFormFieldsExtended.gdriveSubjectHint")}
            size="medium"
          >
            <TextInput
              label={t("sourceFormFieldsExtended.gdriveSubject")}
              data-testid="reflib-add-signin-subject"
              value={fields.subject}
              onChange={(e) => set({ subject: e.currentTarget.value })}
              autoComplete="off"
            />
          </FormField>
        </FieldGroup>
      )}
    </>
  );
}
