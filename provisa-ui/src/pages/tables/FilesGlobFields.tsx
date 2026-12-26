// Copyright (c) 2026 Kenneth Stott
// Canary: 3a8e61f7-d50b-4c92-87e4-91b6d2f0c538
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The files glob of Register Table, on a source that lists files, and the choice it offers: a table
// per file, or the files combined in one. The two wrap together, beside each other at every width.

import { useTranslation } from "react-i18next";
import { Loader, SegmentedControl, TextInput } from "@mantine/core";
import type { ReactNode } from "react";
import { FieldGroup, FormField } from "../../components/form/FormLayout";
import type { useCombineFiles } from "./useCombineFiles";

export function FilesGlobFields({
  combine,
  hint,
  checking,
}: {
  combine: ReturnType<typeof useCombineFiles>;
  hint: ReactNode;
  /** The files the glob names are being read. */
  checking: boolean;
}) {
  const { t } = useTranslation();
  return (
    <FieldGroup>
      <FormField size="medium" hint={hint}>
        <TextInput
          label={t("combineFiles.globLabel")}
          placeholder={t("combineFiles.globPlaceholder")}
          value={combine.typedGlob}
          onChange={(e) => combine.setTypedGlob(e.currentTarget.value)}
          rightSection={
            checking ? (
              <Loader size="xs" data-testid="register-tables-file-glob-checking" />
            ) : undefined
          }
          data-testid="register-tables-file-glob"
        />
      </FormField>
      {combine.offeredChoice && (
        <FormField size="medium" afterLabel>
          <SegmentedControl
            aria-label={t("combineFiles.modeLabel")}
            value={combine.mode}
            onChange={(v) => combine.setMode(v as "perFile" | "combine")}
            data={[
              { value: "perFile", label: t("combineFiles.perFile") },
              { value: "combine", label: t("combineFiles.combine") },
            ]}
            data-testid="register-tables-combine-mode"
          />
        </FormField>
      )}
    </FieldGroup>
  );
}
