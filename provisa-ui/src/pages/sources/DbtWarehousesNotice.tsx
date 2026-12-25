// Copyright (c) 2026 Kenneth Stott
// Canary: e27a5c90-6f41-4d3b-8b72-c95d01f8a346
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Alert, Anchor, List } from "@mantine/core";
import { useTranslation } from "react-i18next";

export interface DbtWarehousesCreated {
  dbtSource: string;
  /** The ids of the warehouse sources made with it. */
  warehouses: string[];
}

/** REQ-2234: a dbt source saved opens its own setup; the warehouse sources created beside it are
 *  named here, each with a link to its setup. Renders nothing when none was created. */
export function DbtWarehousesNotice({
  created,
  onOpen,
  onClose,
}: {
  created: DbtWarehousesCreated | null;
  onOpen: (sourceId: string) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  if (created === null) return null;
  return (
    <Alert
      color="blue"
      mb="md"
      withCloseButton
      closeButtonLabel={t("detailInList.dismiss")}
      onClose={onClose}
      title={t("dbtFormSection.warehousesCreated", { source: created.dbtSource })}
      data-testid="dbt-warehouses-created"
    >
      {t("dbtFormSection.warehousesCreatedOpen")}
      <List size="sm" mt="xs">
        {created.warehouses.map((id) => (
          <List.Item key={id}>
            <Anchor
              component="button"
              type="button"
              size="sm"
              onClick={() => onOpen(id)}
              data-testid={`dbt-warehouse-created-${id}`}
            >
              {id}
            </Anchor>
          </List.Item>
        ))}
      </List>
    </Alert>
  );
}
