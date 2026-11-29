// Copyright (c) 2026 Kenneth Stott
// Canary: 27af268d-1b73-4ce0-89fd-0bb2c35f80d9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * REQ-2365: the org's default read roles, the roles a new column's list starts with beside the
 * registering role. Org-scoped. Saving it changes the columns registered after it, never a column
 * already registered. Domains tab, beside the other org settings.
 */

import { Card, Title } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { useRoles } from "../../hooks/useAdminQueries";
import { forgetDefaultReadRoles } from "../../hooks/useDefaultReadRoles";
import { FormField, FormLayout } from "../form/FormLayout";
import { MultiSelect } from "../MultiSelect";
import { SaveRow } from "./settingsCards";
import { useSettingsBlocks } from "./useSettingsBlocks";

export function DefaultReadRolesCard() {
  const { t } = useTranslation();
  const { settings, setSettings, save, saving, msg } = useSettingsBlocks(["columns"]);
  const { roles, loading } = useRoles();
  if (!settings) return null;

  const saveAndRefresh = async () => {
    await save();
    // The role list cells compare each list with the setting: they read it again as saved.
    forgetDefaultReadRoles();
  };

  return (
    <Card withBorder padding="md" data-testid="default-read-roles-settings">
      <Title order={4} mb="sm">
        {t("adminPage.defaultReadRolesTitle")}
      </Title>
      <FormLayout>
        <FormField
          help={t("adminPage.defaultReadRolesHint")}
          docs="access-model/#read-constraints-and-grants"
          size="long"
        >
          <MultiSelect
            label={t("adminPage.defaultReadRoles")}
            options={roles.map((r) => ({ id: r.id, label: r.id }))}
            value={settings.columns.default_read_roles}
            onChange={(v) => setSettings({ ...settings, columns: { default_read_roles: v } })}
            loading={loading}
          />
        </FormField>
      </FormLayout>
      <SaveRow save={saveAndRefresh} saving={saving} msg={msg} />
    </Card>
  );
}
