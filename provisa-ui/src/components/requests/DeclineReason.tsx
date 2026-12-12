// Copyright (c) 2026 Kenneth Stott
// Canary: 7f96cb07-65d1-4444-ac0f-5cd81f3ef507
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2340: why a request is declined. The standard reason, the role is too broad, offers the
// requester a prefilled request for a narrower role; any other reason is written out.

import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Checkbox, Textarea } from "@mantine/core";
import { ROLE_TOO_BROAD } from "../../api/accessRequests";
import { FormChecks, FormField } from "../form/FormLayout";

export function DeclineReason({
  value,
  onChange,
  offerTooBroad,
  label,
  error,
  testId,
}: {
  value: string;
  onChange: (reason: string) => void;
  /** The request is for a role's access, so its role can be too broad. */
  offerTooBroad: boolean;
  label: string;
  error?: ReactNode;
  testId: string;
}) {
  const { t } = useTranslation();
  const tooBroad = offerTooBroad && value === ROLE_TOO_BROAD;
  return (
    <>
      {offerTooBroad && (
        <FormChecks>
          <FormField
            size="long"
            help={t("accessRequests.tooBroadHint")}
            docs="data-products/#role-and-column-requests"
          >
            <Checkbox
              label={t("accessRequests.why_role_too_broad")}
              checked={tooBroad}
              onChange={(e) => onChange(e.currentTarget.checked ? ROLE_TOO_BROAD : "")}
              data-testid={`${testId}-too-broad`}
            />
          </FormField>
        </FormChecks>
      )}
      {!tooBroad && (
        <FormField size="full">
          <Textarea
            label={label}
            required
            error={error}
            autosize
            minRows={2}
            value={value}
            onChange={(e) => onChange(e.currentTarget.value)}
            data-testid={testId}
          />
        </FormField>
      )}
    </>
  );
}
