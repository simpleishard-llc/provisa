// Copyright (c) 2026 Kenneth Stott
// Canary: 96eb52ec-777f-4684-8c4d-b6e00a0a8bbc
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2340: asking for access from the Requests page: a new role, alone or with any of the columns
// other domains list to the reader.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@mantine/core";
import { RequestAccessModal } from "../../components/requests/RequestAccessModal";
import { listedColumns } from "../../components/requests/accessTarget";
import { useListedNames } from "../../hooks/useAdminQueries";

export function RequestAccessButton({ onSent }: { onSent: () => void }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button size="xs" onClick={() => setOpen(true)} data-testid="request-access-open">
        {t("accessRequests.open")}
      </Button>
      {open && <FromCatalog onClose={() => setOpen(false)} onSent={onSent} />}
    </>
  );
}

/** The form over every listed column: the catalog is read once the form is asked for. */
function FromCatalog({ onClose, onSent }: { onClose: () => void; onSent: () => void }) {
  const listed = useListedNames();
  return (
    <RequestAccessModal
      target={{ options: listedColumns(listed), columns: [] }}
      onClose={onClose}
      onSent={onSent}
    />
  );
}
