// Copyright (c) 2026 Kenneth Stott
// Canary: e633de74-fd11-4131-a8f1-3de7b8aefb21
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

import type { HeldSizeDraft } from "./numericSizeDrafts";
import { useState } from "react";
import { Checkbox, Group, NumberInput, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { NUMERIC_MAX_PRECISION, isNumericSize, numericSize, numericType } from "../../irTypes";

/**
 * A numeric column's precision and scale (REQ-1961). With both set the column is exact and its
 * type is `numeric(p,s)`; with both empty it declares no size and is read as an approximate
 * number. The type changes only when the two fields together say one or the other.
 * `inKey`: the column is part of a key, which needs its size (REQ-826).
 * `measured`: the size was measured from the data and not declared (REQ-826); the checkbox
 * declares it as it stands.
 * `draft`: a size typed in part, held by the list the column is in, so it is there again when its
 * row leaves the page shown and comes back (REQ-2367).
 */
export function NumericSizeInputs({
  dataType,
  onChange,
  disabled = false,
  inKey = false,
  measured,
  draft,
  testId,
}: {
  dataType: string;
  onChange: (dataType: string) => void;
  disabled?: boolean;
  inKey?: boolean;
  measured?: { declared: boolean; onDeclare: (declared: boolean) => void };
  draft?: HeldSizeDraft;
  testId?: string;
}) {
  const { t } = useTranslation();
  const declared = numericSize(dataType);
  const held = draft?.held;
  const [precision, setPrecision] = useState<number | "">(
    held ? held.precision : declared ? declared.precision : "",
  );
  const [scale, setScale] = useState<number | "">(
    held ? held.scale : declared ? declared.scale : "",
  );

  const settle = (p: number | "", s: number | "") => {
    setPrecision(p);
    setScale(s);
    const whole = (p === "" && s === "") || (p !== "" && s !== "" && isNumericSize(p, s));
    draft?.hold(whole ? null : { precision: p, scale: s });
    if (p === "" && s === "") onChange(numericType(null));
    else if (p !== "" && s !== "" && isNumericSize(p, s))
      onChange(numericType({ precision: p, scale: s }));
  };
  const empty = precision === "" && scale === "";
  const valid = precision !== "" && scale !== "" && isNumericSize(precision, scale);
  const missing = empty ? inKey : !valid;
  const asNumber = (v: number | string): number | "" => (typeof v === "number" ? v : "");

  return (
    <div data-testid={testId}>
      <Group gap={4} wrap="nowrap" mt={4}>
        <NumberInput
          aria-label={t("tableEditForm.numericPrecision")}
          placeholder={t("tableEditForm.numericPrecision")}
          value={precision}
          onChange={(v) => settle(asNumber(v), scale)}
          min={1}
          max={NUMERIC_MAX_PRECISION}
          allowDecimal={false}
          hideControls
          disabled={disabled}
          error={missing}
          size="xs"
          w={86}
        />
        <NumberInput
          aria-label={t("tableEditForm.numericScale")}
          placeholder={t("tableEditForm.numericScale")}
          value={scale}
          onChange={(v) => settle(precision, asNumber(v))}
          min={0}
          max={NUMERIC_MAX_PRECISION}
          allowDecimal={false}
          hideControls
          disabled={disabled}
          error={missing}
          size="xs"
          w={86}
        />
      </Group>
      <Text size="xs" c={missing ? "red" : "dimmed"} mt={2}>
        {empty
          ? t(inKey ? "tableEditForm.numericSizeKey" : "tableEditForm.numericSizeNone")
          : valid
            ? t(
                measured && !measured.declared
                  ? "tableEditForm.numericSizeMeasured"
                  : "tableEditForm.numericSizeExact",
              )
            : t("tableEditForm.numericSizeInvalid", { max: NUMERIC_MAX_PRECISION })}
      </Text>
      {measured && valid && (
        <Checkbox
          size="xs"
          mt={4}
          label={t("tableEditForm.numericSizeDeclare")}
          checked={measured.declared}
          onChange={(e) => measured.onDeclare(e.currentTarget.checked)}
          disabled={disabled}
        />
      )}
    </div>
  );
}
