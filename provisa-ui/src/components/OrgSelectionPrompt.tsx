// Copyright (c) 2026 Kenneth Stott
// Canary: 0fe5bb75-3b16-49c0-bad8-b22b5eb80b75
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { Button, Stack, Text } from "@mantine/core";
import { ModalLayout } from "./modal/ModalLayout";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { isIdentityPath } from "../lib/identityPaths";
import { orgSelectionRequired, subscribeOrgSelection } from "../lib/orgSelection";

/**
 * REQ-1935: the answer to a request refused because it named no org.
 *
 * No org is implied for anyone, a platform operator included, so a session with none selected is
 * refused by the server on every data surface. Rather than each page showing that refusal as its
 * own error, this asks for the one thing that resolves it: an org. It offers the orgs the user
 * belongs to -- naming any other is refused too (REQ-1327). A user who belongs to none has nothing
 * to select: their answer is the onboarding page (REQ-1266: create an org, or join one with an
 * invite), which this must not cover. Nor the sign-in page, where nothing asks for an org yet: it
 * is asked for on the way out of it.
 */
export function OrgSelectionPrompt() {
  const { t } = useTranslation();
  const { orgMemberships, selectOrg } = useAuth();
  const { pathname } = useLocation();
  const [required, setRequired] = useState(orgSelectionRequired);

  useEffect(() => subscribeOrgSelection(setRequired), []);

  return (
    <ModalLayout
      opened={required && orgMemberships.length > 0 && !isIdentityPath(pathname)}
      onClose={() => {
        /* not dismissible: every data request is refused until an org is selected */
      }}
      title={t("orgSelectionPrompt.title")}
      centered
      closeOnClickOutside={false}
      closeOnEscape={false}
      withCloseButton={false}
      data-testid="org-selection-prompt"
    >
      <Text mb="md">{t("orgSelectionPrompt.description")}</Text>
      <Stack gap="xs">
        {orgMemberships.map((m) => (
          <Button
            key={m.org_id}
            onClick={() => void selectOrg(m.org_id)}
            data-testid={`org-selection-option-${m.org_id}`}
          >
            {m.org_name}
          </Button>
        ))}
      </Stack>
    </ModalLayout>
  );
}
