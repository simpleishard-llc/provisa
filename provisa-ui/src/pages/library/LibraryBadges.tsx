// Copyright (c) 2026 Kenneth Stott
// Canary: 8ab3e6d1-27c4-49f0-b1a6-3e5d90c7f218
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2185: the badges the Library page's list and panel both show.

import { Badge, Group } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { entityName } from "../../components/entityName";
import type { LibraryDocument } from "../../api/referenceLibrary";
import { WHOLE_ORG } from "../../components/admin/referenceScope";
import { indexLabel, readerLabel } from "./libraryParts";
import { StatusBadge } from "../../components/StatusBadge";
import { Tip } from "../../components/Tip";

export function ReaderBadges({ domains }: { domains: string[] }) {
  const { t } = useTranslation();
  return (
    <Group gap={4} wrap="wrap">
      {domains.map((d) => (
        <Badge key={d} size="xs" variant="light" color={d === WHOLE_ORG ? "grape" : "blue"}>
          {d === WHOLE_ORG ? readerLabel(d, t) : entityName("domain", d)}
        </Badge>
      ))}
    </Group>
  );
}

/** A document's status: proposed (waiting for review) or kept. */
export function DocumentStatusBadge({ status }: { status: LibraryDocument["status"] }) {
  const { t } = useTranslation();
  return status === "proposed" ? (
    <StatusBadge status={status} tone="pending" label={t("referenceLibrary.statusProposed")} />
  ) : (
    <StatusBadge status={status} tone="ok" label={t("referenceLibrary.statusKept")} />
  );
}

/** A document's index status: indexing with its progress where known, ready, or failed. */
export function IndexBadge({ doc, testId }: { doc: LibraryDocument; testId?: string }) {
  const { t } = useTranslation();
  if (doc.index_status === "ready") {
    return (
      <Badge size="xs" variant="light" color="green" data-testid={testId}>
        {indexLabel(doc, t)}
      </Badge>
    );
  }
  if (doc.index_status === "failed") {
    return (
      <Tip text={doc.index_error ?? ""}>
        <Badge size="xs" variant="light" color="red" data-testid={testId}>
          {indexLabel(doc, t)}
        </Badge>
      </Tip>
    );
  }
  return (
    <Badge size="xs" variant="light" color="blue" data-testid={testId}>
      {indexLabel(doc, t)}
    </Badge>
  );
}
