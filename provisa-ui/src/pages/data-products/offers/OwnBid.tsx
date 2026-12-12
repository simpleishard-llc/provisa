// Copyright (c) 2026 Kenneth Stott
// Canary: 1eac8bb9-12d9-4e23-82b0-91049f97d9e6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2340: what came of the reader's own bid for an offer. One declined because the offer's role
// is too broad offers a role request prefilled with the offer's columns.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Anchor, Text } from "@mantine/core";
import { narrowerRoleOfBid, ROLE_TOO_BROAD } from "../../../api/accessRequests";
import type { Bid } from "../../../api/dataProductOffers";
import { narrowerTarget, type AccessTarget } from "../../../components/requests/accessTarget";
import { declineReasonText } from "../../../components/requests/reasonText";
import { RequestAccessModal } from "../../../components/requests/RequestAccessModal";

export function OwnBid({ bid, testId }: { bid: Bid; testId: string }) {
  const { t } = useTranslation();
  const [target, setTarget] = useState<AccessTarget | null>(null);
  const [error, setError] = useState<string | null>(null);
  const open = () =>
    narrowerRoleOfBid(bid.id).then(
      (draft) => setTarget(narrowerTarget(draft, bid.id)),
      (e: unknown) => setError(e instanceof Error ? e.message : String(e)),
    );
  return (
    <Text size="xs" component="div" data-testid={testId}>
      {t("accessRequests.yourRequest", { status: t(`dataProductOffers.status_${bid.status}`) })}{" "}
      {bid.decline_reason &&
        t("dataProductOffers.declinedBecause", {
          reason: declineReasonText(t, bid.decline_reason),
        })}{" "}
      {bid.decline_reason === ROLE_TOO_BROAD && (
        <Anchor
          component="button"
          type="button"
          size="xs"
          onClick={open}
          data-testid={`${testId}-narrower`}
        >
          {t("accessRequests.narrower")}
        </Anchor>
      )}
      {error && (
        <Text size="xs" c="red" data-testid={`${testId}-error`}>
          {error}
        </Text>
      )}
      <RequestAccessModal target={target} onClose={() => setTarget(null)} />
    </Text>
  );
}
