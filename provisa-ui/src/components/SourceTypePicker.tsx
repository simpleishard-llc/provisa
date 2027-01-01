// Copyright (c) 2026 Kenneth Stott
// Canary: 7d4710c2-c345-438f-893e-6f33b502539f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1938: the source-type picker. The add-source form's type list is the same grouped list the
// select shows (its reach labels and gating included), laid out as a fluid set of category columns
// that fill the dialog's width, with a search box and category chips that filter in place.
import { useMemo, useRef, useState } from "react";
import { Chip, Group, Stack, Text, TextInput, UnstyledButton } from "@mantine/core";
import { ModalLayout } from "./modal/ModalLayout";
import { useTranslation } from "react-i18next";
import { Ban, Copy, Radio, Zap } from "lucide-react";
import { SourceLogo } from "./SourceLogo";
import { Tip } from "./Tip";
import { getStoredJson, setStored } from "../lib/browserStorage";

export interface PickerItem {
  value: string;
  label: string;
  disabled?: boolean;
  /** The plain name, shown with ``reach`` as an icon; ``label`` carries the select's text suffix. */
  name?: string;
  reach?: {
    tag: "live" | "liveDev" | "liveDevIdentity" | "push" | "pull" | "unreachable";
    liveEngines: string[];
  };
  /** A connector's own image (a data: URI), shown in place of the type's logo. */
  icon?: string;
  /** A connector's own line saying what it is. */
  description?: string;
}

export interface PickerGroup {
  group: string;
  items: PickerItem[];
}

const RECENT_KEY = "provisa.sourceTypePicker.recent";

/** The groups whose heading carries a line saying what is in them. Every group's heading is its
 * category id's label (sourceTypePicker.categories); the id itself is the group's key. */
const SUBTITLED: ReadonlySet<string> = new Set(["Code"]);
const RECENT_MAX = 6;

// Other names a reader may type for a source type.
const ALIASES: Record<string, string> = {
  postgresql: "postgres pg",
  sqlserver: "mssql microsoft azure sql",
  bigquery: "google gcp",
  athena: "aws amazon s3 glue presto trino",
  redshift: "amazon aws",
  synapse: "microsoft azure",
  fabric: "microsoft onelake",
  cassandra: "apache",
  kafka: "apache",
  druid: "apache",
  pinot: "apache",
  hive: "apache",
  hiveserver2: "apache hive",
  google_sheets: "spreadsheet",
  // REQ-1923: what a person looking for their mail types.
  google_workspace: "gmail google mail email calendar tasks g suite gsuite",
  microsoft_365: "exchange outlook office 365 o365 microsoft mail email calendar tasks to do",
  openapi: "rest swagger",
  elasticsearch: "opensearch",
  saphana: "sap hana",
  // The Code Resolvers group: what a person looking to run their own logic types.
  python: "code resolver",
  node: "javascript code resolver",
  spark: "apache pyspark spark connect cluster", // REQ-2272
};

function readRecent(): string[] {
  const parsed = getStoredJson<unknown>(RECENT_KEY);
  return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === "string") : [];
}

function writeRecent(value: string): void {
  try {
    const next = [value, ...readRecent().filter((v) => v !== value)].slice(0, RECENT_MAX);
    setStored(RECENT_KEY, JSON.stringify(next));
  } catch {
    // Same: remembering the pick is a convenience and never blocks it.
  }
}

function matches(item: PickerItem, query: string): boolean {
  if (!query) return true;
  const hay =
    `${item.label} ${item.value} ${ALIASES[item.value] ?? ""} ${item.description ?? ""}`.toLowerCase();
  return query
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((term) => hay.includes(term));
}

interface PickerProps {
  opened: boolean;
  onClose: () => void;
  groups: PickerGroup[];
  value: string;
  onPick: (value: string) => void;
}

export function SourceTypePicker(props: PickerProps) {
  const { t } = useTranslation();
  return (
    <ModalLayout
      opened={props.opened}
      onClose={props.onClose}
      size="90%"
      // The list scrolls on its own, under the search box, the chips and the legend.
      fill
      title={t("sourceTypePicker.title")}
      closeButtonProps={{ "data-testid": "source-type-picker-close" } as object}
      data-testid="source-type-picker"
    >
      {/* Mounted only while open, so every opening starts with an empty search and "All". */}
      {props.opened && <PickerBody {...props} />}
    </ModalLayout>
  );
}

function PickerBody({ onClose, groups, value, onPick }: PickerProps) {
  const { t } = useTranslation();
  const reachText = (r: NonNullable<PickerItem["reach"]>) =>
    r.tag === "live"
      ? t("sourceTypePicker.reachLive")
      : r.tag === "liveDev"
        ? t("sourceTypePicker.reachLiveDev")
        : r.tag === "liveDevIdentity"
          ? t("sourceTypePicker.reachLiveDevIdentity")
          : r.tag === "push"
            ? t("sourceTypePicker.reachPush")
            : r.tag === "pull"
              ? t("sourceTypePicker.reachPull")
              : r.liveEngines.length
                ? t("sourceTypePicker.reachLiveOn", { engines: r.liveEngines.join(", ") })
                : t("sourceTypePicker.reachNone");
  const anyLiveDev = groups.some((g) => g.items.some((i) => i.reach?.tag === "liveDev"));
  const anyLiveDevIdentity = groups.some((g) =>
    g.items.some((i) => i.reach?.tag === "liveDevIdentity"),
  );
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState<string>("__all__");
  const [recent] = useState<string[]>(readRecent);
  const bodyRef = useRef<HTMLDivElement>(null);

  const categoryOf = useMemo(() => {
    const out: Record<string, string> = {};
    for (const g of groups) for (const i of g.items) out[i.value] = g.group;
    return out;
  }, [groups]);

  const visible = useMemo(
    () =>
      groups
        .filter((g) => category === "__all__" || g.group === category)
        .map((g) => ({ ...g, items: g.items.filter((i) => matches(i, query)) }))
        .filter((g) => g.items.length > 0),
    [groups, category, query],
  );

  const recentItems = useMemo(() => {
    if (query || category !== "__all__") return [];
    const byValue: Record<string, PickerItem> = {};
    for (const g of groups) for (const i of g.items) byValue[i.value] = i;
    return recent.map((v) => byValue[v]).filter((i): i is PickerItem => !!i && !i.disabled);
  }, [recent, groups, query, category]);

  const pick = (item: PickerItem) => {
    if (item.disabled) return;
    writeRecent(item.value);
    onPick(item.value);
    onClose();
  };

  // Up/Down move between rows in reading order; Enter picks (the rows are buttons).
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    const rows = Array.from(
      bodyRef.current?.querySelectorAll<HTMLButtonElement>(
        "button[data-picker-row]:not([disabled])",
      ) ?? [],
    );
    if (rows.length === 0) return;
    e.preventDefault();
    const at = rows.indexOf(document.activeElement as HTMLButtonElement);
    const next = e.key === "ArrowDown" ? Math.min(at + 1, rows.length - 1) : Math.max(at - 1, 0);
    rows[at === -1 ? 0 : next].focus();
  };

  const row = (item: PickerItem, group: string) => (
    <Tip
      key={`${group}:${item.value}`}
      text={`${item.name ?? item.label}${
        item.reach
          ? ` — ${reachText(item.reach)}`
          : item.description
            ? ` — ${item.description}`
            : ""
      }`}
    >
      <UnstyledButton
        data-picker-row
        data-testid={`source-type-option-${item.value}`}
        disabled={item.disabled}
        onClick={() => pick(item)}
        aria-current={item.value === value ? "true" : undefined}
        style={{
          display: "flex",
          alignItems: "center",
          gap: 8,
          width: "100%",
          padding: "4px 8px",
          borderRadius: 6,
          opacity: item.disabled ? 0.45 : 1,
          cursor: item.disabled ? "not-allowed" : "pointer",
          background: item.value === value ? "var(--mantine-color-blue-light)" : undefined,
        }}
        className="source-type-picker-row"
      >
        {item.icon ? (
          <img
            src={item.icon}
            alt=""
            aria-hidden="true"
            width={20}
            height={20}
            data-testid={`source-icon-${item.value}`}
            style={{ flexShrink: 0 }}
          />
        ) : (
          <SourceLogo
            type={item.value}
            label={item.name ?? item.label}
            category={categoryOf[item.value] ?? group}
          />
        )}
        <div style={{ flex: 1, minWidth: 0 }}>
          {/* A long name wraps to a second line rather than being cut off. */}
          <Text size="sm" lineClamp={2} data-testid={`source-name-${item.value}`}>
            {item.name ?? item.label}
          </Text>
          {item.description && (
            <Text size="xs" c="dimmed" truncate data-testid={`source-description-${item.value}`}>
              {item.description}
            </Text>
          )}
        </div>
        {item.reach && <ReachIcon reach={item.reach} label={reachText(item.reach)} />}
      </UnstyledButton>
    </Tip>
  );

  return (
    <Stack gap="sm" onKeyDown={onKeyDown} style={{ flex: "1 1 auto", minHeight: 0 }}>
      <TextInput
        data-autofocus
        value={query}
        onChange={(e) => setQuery(e.currentTarget.value)}
        placeholder={t("sourceTypePicker.searchPlaceholder")}
        aria-label={t("sourceTypePicker.searchPlaceholder")}
        type="search"
        data-testid="source-type-picker-search"
      />
      <Chip.Group multiple={false} value={category} onChange={(v) => setCategory(v as string)}>
        <Group gap={6}>
          <Chip size="xs" value="__all__" data-testid="source-type-picker-cat-all">
            {t("sourceTypePicker.all")} ({groups.reduce((n, g) => n + g.items.length, 0)})
          </Chip>
          {groups.map((g) => (
            <Chip
              size="xs"
              key={g.group}
              value={g.group}
              // Beside a wide Polly the dialog is narrower than a long name, which then wraps.
              maw="100%"
              styles={{ label: { maxWidth: "100%", height: "auto", whiteSpace: "normal" } }}
              data-testid={`source-type-picker-cat-${g.group}`}
            >
              {t(`sourceTypePicker.categories.${g.group}`)} ({g.items.length})
            </Chip>
          ))}
        </Group>
      </Chip.Group>
      <Group gap={14} data-testid="source-type-picker-legend">
        <Group gap={4}>
          <Zap size={13} aria-hidden="true" color="var(--mantine-color-green-6)" />
          <Text size="xs" c="dimmed">
            {t("sourceTypePicker.reachLive")}
          </Text>
        </Group>
        {/* REQ-2267: shown only on an engine that attaches some type in dev mode alone. */}
        {anyLiveDev && (
          <Group gap={4} data-testid="source-type-picker-legend-liveDev">
            <Zap size={13} aria-hidden="true" color="var(--mantine-color-yellow-7)" />
            <Text size="xs" c="dimmed">
              {t("sourceTypePicker.reachLiveDev")}
            </Text>
          </Group>
        )}
        {anyLiveDevIdentity && (
          <Group gap={4} data-testid="source-type-picker-legend-liveDevIdentity">
            <Zap size={13} aria-hidden="true" color="var(--mantine-color-yellow-7)" />
            <Text size="xs" c="dimmed">
              {t("sourceTypePicker.reachLiveDevIdentity")}
            </Text>
          </Group>
        )}
        {/* REQ-2492: LIVE, PUSH and PULL, the three reaches. */}
        <Group gap={4}>
          <Radio size={13} aria-hidden="true" color="var(--mantine-color-violet-6)" />
          <Text size="xs" c="dimmed">
            {t("sourceTypePicker.reachPush")}
          </Text>
        </Group>
        <Group gap={4}>
          <Copy size={13} aria-hidden="true" color="var(--mantine-color-blue-6)" />
          <Text size="xs" c="dimmed">
            {t("sourceTypePicker.reachPull")}
          </Text>
        </Group>
      </Group>
      <div
        ref={bodyRef}
        style={{ flex: "1 1 auto", minHeight: 0, overflowY: "auto" }}
        data-testid="source-type-picker-body"
      >
        {recentItems.length > 0 && (
          <div style={{ marginBottom: 12 }}>
            <Text size="xs" fw={700} c="dimmed" tt="uppercase" mb={4}>
              {t("sourceTypePicker.recent")}
            </Text>
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fill, minmax(min(200px, 100%), 1fr))",
                gap: 2,
              }}
            >
              {recentItems.map((i) => row(i, "recent"))}
            </div>
          </div>
        )}
        {visible.length === 0 ? (
          <Text size="sm" c="dimmed" data-testid="source-type-picker-empty">
            {t("sourceTypePicker.noMatch")}
          </Text>
        ) : (
          // The groups flow in CSS columns: the count follows the dialog's width, the heights
          // balance, and a group (break-inside: avoid) never splits; order runs down, then across.
          <div style={{ columnWidth: 210, columnGap: 24 }} data-testid="source-type-picker-columns">
            {visible.map((g) => (
              <section
                key={g.group}
                style={{ breakInside: "avoid", marginBottom: 12 }}
                data-testid={`source-type-picker-section-${g.group}`}
              >
                <Text
                  size="xs"
                  fw={700}
                  c="dimmed"
                  tt="uppercase"
                  mb={SUBTITLED.has(g.group) ? 0 : 4}
                >
                  {t(`sourceTypePicker.categories.${g.group}`)}
                </Text>
                {SUBTITLED.has(g.group) && (
                  <Text size="xs" c="dimmed" mb={4}>
                    {t(`sourceTypePicker.categorySubtitles.${g.group}`)}
                  </Text>
                )}
                {g.items.map((i) => row(i, g.group))}
              </section>
            ))}
          </div>
        )}
      </div>
    </Stack>
  );
}

// REQ-1938: how the current engine reaches a type, as a small icon (its text is the tooltip and
// the accessible name): live in place, live in dev mode alone, pushed by its own process, pulled
// into a refreshed copy (REQ-2492), or not from this engine.
function ReachIcon({ reach, label }: { reach: NonNullable<PickerItem["reach"]>; label: string }) {
  const common = { size: 13, "aria-label": label, role: "img" } as const;
  const testId = `source-reach-${reach.tag}`;
  if (reach.tag === "live")
    return <Zap {...common} data-testid={testId} color="var(--mantine-color-green-6)" />;
  // REQ-2267: live in dev mode, its built sources copied.
  if (reach.tag === "liveDev" || reach.tag === "liveDevIdentity")
    return <Zap {...common} data-testid={testId} color="var(--mantine-color-yellow-7)" />;
  // REQ-2492: written by its own process.
  if (reach.tag === "push")
    return <Radio {...common} data-testid={testId} color="var(--mantine-color-violet-6)" />;
  if (reach.tag === "pull")
    return <Copy {...common} data-testid={testId} color="var(--mantine-color-blue-6)" />;
  return <Ban {...common} data-testid={testId} color="var(--mantine-color-gray-6)" />;
}
