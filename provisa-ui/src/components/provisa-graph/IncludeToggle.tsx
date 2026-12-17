// REQ-2174 (amended 2026-12-05 and 2026-12-17): a graph's Include checkbox -- parameterized
// tables, views -- and how many it left out, so nothing is silently missing.

import { Checkbox, Group, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";

export function IncludeToggle({
  testId,
  what,
  label,
  hiddenLabel,
  include,
  onChange,
  hidden,
}: {
  testId: string;
  /** What it includes, in its test ids: ``<testId>-include-<what>``, ``<testId>-<what>-hidden``. */
  what: string;
  /** The checkbox's label key. */
  label: string;
  /** The key saying how many were left out, given ``n``. */
  hiddenLabel: string;
  include: boolean;
  onChange: (include: boolean) => void;
  /** How many the graph left out. */
  hidden: number;
}) {
  const { t } = useTranslation();
  return (
    <Group gap="xs" h={30} align="center" wrap="nowrap">
      <Checkbox
        size="xs"
        label={t(label)}
        checked={include}
        onChange={(e) => onChange(e.currentTarget.checked)}
        data-testid={`${testId}-include-${what}`}
      />
      {!include && hidden > 0 && (
        <Text size="xs" c="dimmed" data-testid={`${testId}-${what}-hidden`}>
          {t(hiddenLabel, { n: hidden })}
        </Text>
      )}
    </Group>
  );
}
