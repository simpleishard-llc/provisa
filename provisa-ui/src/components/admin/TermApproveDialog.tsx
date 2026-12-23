// Copyright (c) 2026 Kenneth Stott
// Canary: 2dff11f2-cc51-46a3-807f-e440cc0f784e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The question before a glossary term is approved: what approving it does, and the yes.

import { Button, Stack } from "@mantine/core";
import { BadgeCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import { FormFooter } from "../form/FormLayout";
import { ModalLayout } from "../modal/ModalLayout";
import { TermImpactPreview } from "./TermImpactPreview";

export function TermApproveDialog({
  term,
  onClose,
  onApprove,
}: {
  term: { id: number; name: string };
  onClose: () => void;
  onApprove: () => void;
}) {
  const { t } = useTranslation();
  return (
    <ModalLayout
      confirmation
      opened
      onClose={onClose}
      title={t("glossaryTab.impactTitle_approve", { term: term.name })}
      data-testid="glossary-approve-dialog"
    >
      <Stack gap="sm">
        <TermImpactPreview termId={term.id} action="approve" />
        <FormFooter
          onCancel={onClose}
          action={
            <Button
              color="teal"
              leftSection={<BadgeCheck size={14} />}
              onClick={onApprove}
              data-testid="glossary-approve-confirm"
            >
              {t("glossaryTab.approve")}
            </Button>
          }
        />
      </Stack>
    </ModalLayout>
  );
}
