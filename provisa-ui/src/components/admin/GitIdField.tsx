// Copyright (c) 2026 Kenneth Stott
// Canary: 590e9eca-a690-46fa-ae3d-4f027871ad42
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1551: a person's username on the organization's git host. Only a person with one is asked
// there to review the changes that touch the domains they steward.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, TextInput } from "@mantine/core";
import { FieldGroup, FormField, FormLayout } from "../form/FormLayout";
import { fetchGitId, setGitId } from "../../api/admin";

/** Mounted afresh for each person (keyed by the caller), so no value is carried over. */
export function GitIdField({ userId }: { userId: string }) {
  const { t } = useTranslation();
  // null until read: the field takes no edit it would then overwrite.
  const [saved, setSaved] = useState<string | null>(null);
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);

  const show = (gitId: string | null) => {
    setSaved(gitId ?? "");
    setValue(gitId ?? "");
  };
  const report = (e: unknown) => setError(e instanceof Error ? e.message : String(e));

  useEffect(() => {
    fetchGitId(userId).then(show).catch(report);
  }, [userId]);

  const save = async () => {
    setError(null);
    try {
      show(await setGitId(userId, value.trim() || null));
    } catch (e) {
      report(e);
    }
  };

  return (
    <FormLayout data-testid="git-id-field">
      {error && (
        <Alert color="red" data-testid="git-id-error">
          {error}
        </Alert>
      )}
      <FieldGroup row>
        <FormField size="medium" hint={t("teamPage.gitId.hint")}>
          <TextInput
            label={t("teamPage.gitId.label")}
            value={value}
            disabled={saved === null}
            onChange={(e) => setValue(e.currentTarget.value)}
            data-testid="git-id-input"
          />
        </FormField>
        <Button
          onClick={() => void save()}
          disabled={saved === null || value.trim() === saved}
          data-testid="git-id-save"
        >
          {t("teamPage.gitId.save")}
        </Button>
      </FieldGroup>
    </FormLayout>
  );
}
