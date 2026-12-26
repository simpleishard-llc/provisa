// Copyright (c) 2026 Kenneth Stott
// Canary: b6b07d6b-8fdc-4147-920f-3b077153e06d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2457 rule 4: the question put before a secret saved for one host is sent to another. Mounted
// once in the shell, above Polly, so it is the same for a save from a page and one of Polly's.

import { useEffect, useRef, useState } from "react";
import { Button, Stack, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import {
  codeSourceOf,
  setHostAsker,
  shownDestinations,
  type OtherHostUse,
} from "../lib/secretHostConfirm";
import { WRAP } from "./chatWrap";
import { FormFooter } from "./form/FormLayout";
import { ModalLayout } from "./modal/ModalLayout";

export function SecretHostConfirm() {
  const { t } = useTranslation();
  const [uses, setUses] = useState<OtherHostUse[] | null>(null);
  const answer = useRef<((ok: boolean) => void) | null>(null);
  const settle = (ok: boolean) => {
    setUses(null);
    answer.current?.(ok);
    answer.current = null;
  };
  useEffect(
    () =>
      setHostAsker(
        (asked) =>
          new Promise((resolve) => {
            // A question still open when another save asks is answered no: one is shown at a time.
            answer.current?.(false);
            answer.current = resolve;
            setUses(asked);
          }),
      ),
    [],
  );
  return (
    <ModalLayout
      confirmation
      opened={uses !== null}
      onClose={() => settle(false)}
      title={t("chatCredentials.otherHostTitle")}
      polly
      data-testid="secret-host-confirm"
    >
      <Stack gap="xs">
        {uses?.map((use) => {
          const codeOf = (source: string) => t("chatCredentials.codeOf", { source });
          const saved = shownDestinations(use.saved_for, codeOf) || t("chatCredentials.nothingYet");
          const used = shownDestinations(use.used_for, codeOf);
          const toCode = use.used_for.some((d) => codeSourceOf(d) !== null);
          return (
            <Text size="sm" key={use.name} style={WRAP} data-testid="secret-host-confirm-use">
              {t(toCode ? "chatCredentials.otherHostCode" : "chatCredentials.otherHost", {
                name: use.name,
                saved,
                used,
              })}
            </Text>
          );
        })}
      </Stack>
      <FormFooter
        onCancel={() => settle(false)}
        action={
          <Button
            onClick={() => settle(true)}
            data-changes="true"
            data-testid="secret-host-confirm-yes"
          >
            {t("chatCredentials.otherHostConfirm")}
          </Button>
        }
      />
    </ModalLayout>
  );
}
