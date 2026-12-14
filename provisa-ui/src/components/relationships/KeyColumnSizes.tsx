// Copyright (c) 2026 Kenneth Stott
// Canary: fe341345-111b-4d79-97b3-1ee8e1533e9d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import { Input } from "@mantine/core";
import { isUnsizedNumeric, numericType } from "../../irTypes";
import { NumericSizeInputs } from "../../pages/tables/NumericSizeInputs";
import type { ListedTable } from "../../types/admin";
import { FormField } from "../form/FormLayout";
import { unsizedColumns, type KeyEnd } from "./keySizes";
import type { KeySizes } from "./relationship-types";

/** REQ-826: the precision and scale of each column of a relationship's end that is numeric and
 *  declares none, given where the key is declared. Nothing when every column has a size. */
export function KeyColumnSizes({
  tables,
  end,
  sizes,
  onChange,
}: {
  tables: ListedTable[];
  end: KeyEnd;
  /** The sizes given so far. */
  sizes: KeySizes;
  onChange: (sizes: KeySizes) => void;
}) {
  const { t } = useTranslation();
  return unsizedColumns(tables, end).map((column) => {
    const given = sizes[end.table]?.[column] ?? numericType(null);
    const give = (type: string) => {
      const { [column]: _replaced, ...others } = sizes[end.table] ?? {};
      onChange({
        ...sizes,
        [end.table]: isUnsizedNumeric(type, null) ? others : { ...others, [column]: type },
      });
    };
    return (
      <FormField size="medium" key={`${end.table}.${column}`}>
        <Input.Wrapper
          label={t("addRelationshipForm.keySizeLabel", { column: `${end.table}.${column}` })}
          labelElement="div"
        >
          <NumericSizeInputs
            dataType={given}
            onChange={give}
            inKey
            testId={`rel-key-size-${end.table}-${column}`}
          />
        </Input.Wrapper>
      </FormField>
    );
  });
}
