// Copyright (c) 2026 Kenneth Stott
// Canary: a278679c-d7df-42c6-b878-473ad090f74a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: an agent's page is a layout, not code. One component per widget of the layout's list
// (provisa/agents/contract.py, WIDGETS), drawn in rows at whole, half or third width. The page, the
// Chat view's results and the live view beside the agent's form all draw these.

import { useEffect, useState, type ReactNode } from "react";
import {
  Alert,
  Badge,
  Box,
  Button,
  Group,
  Paper,
  SegmentedControl,
  Stack,
  Text,
  Title,
} from "@mantine/core";
import { useTranslation } from "react-i18next";
import type {
  AgentAskValue,
  AgentBlock,
  AgentOffer,
  AgentPageLayout,
  AgentValue,
} from "../../api/agents";
import { fetchNlExamples } from "../../api/admin";
import { ChatPlan } from "../../components/ChatPlan";
import { CollapsibleItem, Collapsibles } from "../../components/collapsible/Collapsible";
import { RelativeTime } from "../../components/RelativeTime";
import { useAuth } from "../../context/AuthContext";
import type { AgentEstimate, AgentResultValue, ResultsVersion } from "../../hooks/useMcpChat";
import { ChartPickers } from "../nl/ChartPickers";
import { AnswerChart } from "../nl/AnswerChart";
import { HowAnswered } from "../nl/HowAnswered";
import { ResultTable } from "../nl/ResultTable";
import { TOP_LIMIT, chartColumns, chartShape, opensAsChart, type ChartShape } from "../nl/answer";
import "../nl/nl.css";
import "./agents.css";
import { madeFor, readable } from "./agentPage";
import {
  DomainsBlock,
  GuidanceBlock,
  QuestionBox,
  RoleBlock,
  SettingBlock,
  drawnInBox,
} from "./AskBlocks";
import { QueriesOf } from "./QueriesBlock";
import { Written } from "./Written";

/** What the blocks of one page draw and act on. */
export interface AgentBlocksOf {
  offer: AgentOffer;
  page: AgentPageLayout;
  ask: AgentAskValue[];
  /** The results shown; null before there are any. */
  version: ResultsVersion | null;
  /** The question they answered and the plan followed for it. */
  made: ReturnType<typeof madeFor>;
  /** The results the last update changed, until the person has seen them. */
  changed: ReadonlySet<string>;
  onSeen: (result: string) => void;
  /** Nothing can be asked now: an answer is being made, or the page is only shown. */
  held: boolean;
  onAsk: (question: string) => void;
  onSetting: (name: string, value: AgentValue) => void;
  /** The domains asked within; null, every one the agent offers. */
  domains: string[] | null;
  onDomains: (domains: string[]) => void;
  /** The conversation, as a block draws it. */
  conversation: (place: "page" | "follow_up") => ReactNode;
  /** The questions to start from, made once for the page (useSuggestions) and read by every view. */
  suggestions: Suggestions;
}

export interface BlockProps {
  block: AgentBlock;
  of: AgentBlocksOf;
}

/** What the shipped agent's results are called (provisa/agents/ask_your_data.py). */
const SHIPPED: Readonly<Record<string, string>> = {
  answer: "nlPage.answer",
  summary: "agents.summary",
};

/** A result in its card, marked while the person has not seen what changed in it. */
function ResultCard({
  block,
  of,
  children,
}: BlockProps & { children: (result: AgentResultValue) => ReactNode }) {
  const { t } = useTranslation();
  const name = String(block.parameters.result);
  const result = of.version?.results[name];
  const changed = of.changed.has(name);
  // The shipped agent's results are named in the reader's language, as its page is.
  const title = of.offer.shipped && name in SHIPPED ? t(SHIPPED[name]) : readable(name);
  return (
    <Paper
      component="section"
      withBorder
      radius="md"
      p="md"
      className="agent-result"
      aria-label={title}
      data-testid={`agent-result-${name}`}
      data-changed={changed ? "" : undefined}
      onPointerEnter={changed ? () => of.onSeen(name) : undefined}
      onFocus={changed ? () => of.onSeen(name) : undefined}
    >
      <Group gap="xs" mb="xs">
        <Text component="h3" fw={600} size="sm" m={0}>
          {title}
        </Text>
        {changed && (
          <Badge size="sm" variant="light" data-testid={`agent-changed-${name}`}>
            {t("agents.changed")}
          </Badge>
        )}
      </Group>
      {result ? (
        children(result)
      ) : (
        <Text size="sm" c="dimmed">
          {t("agents.nothingYet")}
        </Text>
      )}
    </Paper>
  );
}

function HeadingBlock({ block }: BlockProps) {
  return (
    <Title order={2} size="h3" m={0}>
      {String(block.parameters.text)}
    </Title>
  );
}

/** The domains a question is asked within: those chosen for it, else those the person keeps as
 *  their setting, else every one the agent offers them. */
// eslint-disable-next-line react-refresh/only-export-components -- read by the Chat view too
export function askedWithin({
  offer,
  page,
  domains,
}: Pick<AgentBlocksOf, "offer" | "page" | "domains">): string[] {
  const kept = page.settings.find((s) => s.name === "domains" && s.type === "domains");
  return domains ?? (kept?.value as string[] | undefined) ?? offer.domains;
}

export interface Suggestions {
  questions: string[];
  /** Why the model wrote none; null when it did, or when they are the agent's written ones. */
  error: string | null;
}

/** Questions to start from for a page laid out as `layout`: the agent's written ones, or ones made
 *  from the model, as its suggested questions block says. A page asks for them once, however many
 *  of its views show them: each is a call to the model. */
// eslint-disable-next-line react-refresh/only-export-components -- read by the Chat view too
export function useSuggestions(
  offer: AgentOffer,
  layout: AgentBlock[],
  /** The domains a question is asked within, which its examples are too (REQ-2253). */
  within: string[],
): Suggestions {
  const suggested = layout.find((b) => b.widget === "suggested_questions");
  // A page with no such block shows the agent's written questions (AgentOpen).
  const source = (suggested?.parameters.source ?? "written") as "written" | "model";
  const { i18n } = useTranslation();
  const { actingRoles } = useAuth();
  const language = i18n.resolvedLanguage!;
  const [made, setMade] = useState<Suggestions>({
    questions: [],
    error: null,
  });
  const domains = within.join("\n");
  useEffect(() => {
    if (source !== "model" || actingRoles === null) return;
    let live = true;
    fetchNlExamples(actingRoles, new Set(domains.split("\n")), language).then(
      (questions) => live && setMade({ questions, error: null }),
      (e) => live && setMade({ questions: [], error: e instanceof Error ? e.message : String(e) }),
    );
    return () => {
      live = false;
    };
  }, [source, actingRoles, domains, language]);
  return source === "model" ? made : { questions: offer.suggestedQuestions, error: null };
}

function SuggestedQuestions({ of }: BlockProps) {
  const { t } = useTranslation();
  const { questions, error } = of.suggestions;
  if (error !== null)
    return (
      <Text size="sm" c="dimmed" role="status">
        {error}
      </Text>
    );
  if (questions.length === 0) return null;
  return (
    <Group gap="xs" data-testid="agent-suggestions">
      <Text size="sm" c="dimmed">
        {t("agents.try")}
      </Text>
      {questions.map((q) => (
        <Button
          key={q}
          variant="default"
          size="compact-sm"
          radius="xl"
          fw={400}
          maw="100%"
          disabled={of.held}
          onClick={() => of.onAsk(q)}
        >
          {q}
        </Button>
      ))}
    </Group>
  );
}

/** What was run for a result, in a reader's words: a command by its name, else the tool. */
function ranFor({ made_by }: AgentResultValue): string | null {
  if (!made_by) return null;
  return made_by.command ?? made_by.tool.replaceAll("_", " ");
}

/** The route an answer took, by the server's own names of it (its audit log's). */
const ROUTE_KEYS: Readonly<Record<string, string>> = {
  direct: "nlPage.routeDirect",
  engine: "nlPage.routeEngine",
  cache: "nlPage.routeCache",
};

/** What was asked, with how many rows answered it, how long that took and by which route. An
 *  answer whose steps do not say how long they took has when it was made. */
function AnswerHeading({ block, of }: BlockProps) {
  const { t, i18n } = useTranslation();
  const { version } = of;
  if (version === null) return null;
  const results = Object.values(version.results);
  // One step may have given several results.
  const made = [
    ...new Map(results.flatMap(({ made_by: m }) => (m ? [[m.call, m] as const] : []))).values(),
  ];
  const timed = made.flatMap((m) => (m.detail?.elapsed_ms != null ? [m.detail.elapsed_ms] : []));
  const took = new Intl.NumberFormat(i18n.language, { style: "unit", unit: "millisecond" });
  const routes = made.flatMap((m) => m.detail?.route?.split(",") ?? []);
  const by =
    routes.length > 0
      ? routes.map((r) => (r in ROUTE_KEYS ? t(ROUTE_KEYS[r]) : r))
      : results.map(ranFor).filter((r) => r !== null);
  const facts = [
    block.parameters.rows === true &&
      made.length > 0 &&
      t("nlPage.rowCount", { count: made.reduce((n, m) => n + m.total_rows, 0) }),
    block.parameters.time === true &&
      timed.length > 0 &&
      took.format(timed.reduce((n, ms) => n + ms, 0)),
    block.parameters.route === true && [...new Set(by)].join(", "),
  ].filter(Boolean);
  const question = of.made?.question ?? version.shows;
  return (
    <Stack gap={2} data-testid="agent-answer-heading">
      <Group gap="sm" align="baseline">
        <Text component="h3" fw={600} m={0} data-testid="agent-answer-title">
          {question.charAt(0).toLocaleUpperCase() + question.slice(1)}
        </Text>
        <Text size="sm" c="dimmed" data-testid="agent-answer-facts">
          {facts.join(" · ")}
          {block.parameters.time === true && timed.length === 0 && (
            <>
              {facts.length > 0 && " · "}
              <RelativeTime value={version.at} />
            </>
          )}
        </Text>
      </Group>
      {/* What the results now show, in words, where the question does not say it. */}
      {question !== version.shows && (
        <Text size="sm" fw={600} data-testid="agent-answer-shows">
          {version.shows}
        </Text>
      )}
    </Stack>
  );
}

function TextBlock(props: BlockProps) {
  return <ResultCard {...props}>{(r) => <Written text={r.value as string} />}</ResultCard>;
}

type RowsResult = Extract<AgentResultValue, { type: "rows" }>;

function PartOfRows({ result }: { result: AgentResultValue }) {
  const { t } = useTranslation();
  if (!result.made_by?.truncated) return null;
  return (
    <Text size="xs" c="dimmed" mt={4} data-testid="agent-rows-part">
      {t("agents.partOfRows", {
        shown: (result as RowsResult).value.length,
        total: result.made_by.total_rows,
      })}
    </Text>
  );
}

function TableBlock(props: BlockProps) {
  return (
    <ResultCard {...props}>
      {(r) => (
        <>
          <ResultTable result={{ columns: (r as RowsResult).columns, rows: r.value }} />
          <PartOfRows result={r} />
        </>
      )}
    </ResultCard>
  );
}

/** Rows as a chart. `tableSwitch`: the reader has a table of them too, which is what rows a chart
 *  does not suit open as; without it they are a chart wherever one can be drawn. */
function RowsChart({ result, tableSwitch }: { result: RowsResult; tableSwitch: boolean }) {
  const { t } = useTranslation();
  const [chosen, setChosen] = useState<ChartShape | null>(null);
  // The reader's choice is of these columns: other ones open as they suit.
  const [view, setView] = useState<{ of: string; as: "chart" | "table" } | null>(null);
  const rows = { columns: result.columns, rows: result.value };
  const columns = chartColumns(rows);
  const of = result.columns.join("\n");
  const suits = columns !== null && (!tableSwitch || opensAsChart(rows, columns));
  const as =
    columns === null
      ? "table"
      : view !== null && view.of === of
        ? view.as
        : suits
          ? "chart"
          : "table";
  // The reader's choice stands while an update still has its columns.
  const holds =
    chosen !== null &&
    columns !== null &&
    columns.measures.includes(chosen.measure) &&
    columns.categories.includes(chosen.category);
  const shape = columns === null ? null : holds ? chosen : chartShape(columns);
  const switched = tableSwitch && rows.rows.length > 0;
  return (
    <Stack gap="sm">
      {(switched || columns === null) && (
        <Group gap="xs" justify="flex-end">
          {columns === null && rows.rows.length > 0 && (
            <Text size="xs" c="dimmed" data-testid="agent-no-chart">
              {t("nlPage.chartNeeds")}
            </Text>
          )}
          {switched && (
            <SegmentedControl
              size="xs"
              aria-label={t("nlPage.answerView")}
              value={as}
              onChange={(v) => setView({ of, as: v as "chart" | "table" })}
              data={[
                { value: "chart", label: t("nlPage.chart"), disabled: columns === null },
                { value: "table", label: t("nlPage.table") },
              ]}
              data-testid="agent-answer-view"
            />
          )}
        </Group>
      )}
      {as === "chart" && columns !== null && shape !== null ? (
        <>
          <ChartPickers columns={columns} shape={shape} onChange={setChosen} />
          <AnswerChart rows={rows.rows} type="bar" {...shape} limit={TOP_LIMIT} />
        </>
      ) : (
        <ResultTable result={rows} />
      )}
      <PartOfRows result={result} />
    </Stack>
  );
}

function ChartBlock(props: BlockProps) {
  return (
    <ResultCard {...props}>
      {(r) => (
        <RowsChart
          result={r as RowsResult}
          tableSwitch={props.block.parameters.table_switch === true}
        />
      )}
    </ResultCard>
  );
}

function EstimatesBlock(props: BlockProps) {
  const { t, i18n } = useTranslation();
  const { range, basis } = props.block.parameters;
  const written = (n: number) => new Intl.NumberFormat(i18n.language).format(n);
  return (
    <ResultCard {...props}>
      {(r) => (
        <Stack component="dl" gap="sm" m={0}>
          {(r.value as AgentEstimate[]).map((e) => (
            <div key={e.name}>
              <Text component="dt" size="sm" c="dimmed">
                {readable(e.name)}
              </Text>
              <Box component="dd" m={0}>
                <Text fw={600}>
                  {written(e.value)} {e.unit}
                </Text>
                {range === true && e.low !== null && e.high !== null && (
                  <Text size="xs" c="dimmed">
                    {t("agents.range", { low: written(e.low), high: written(e.high) })}
                  </Text>
                )}
                {basis === true && e.basis !== null && (
                  <Text size="xs" c="dimmed">
                    {t("agents.basis", { basis: e.basis })}
                  </Text>
                )}
              </Box>
            </div>
          ))}
        </Stack>
      )}
    </ResultCard>
  );
}

/** A part of the answer that opens and closes, as its block says it starts. */
function Folded({
  block,
  of,
  title,
  children,
}: BlockProps & { title: string; children: ReactNode }) {
  return (
    <Collapsibles id={`agents.${of.offer.name}`}>
      <CollapsibleItem
        value={block.widget}
        title={title}
        defaultOpen={block.parameters.expanded === true}
        testId={`agent-${block.widget}`}
      >
        {children}
      </CollapsibleItem>
    </Collapsibles>
  );
}

/** The queries the results came from (REQ-2427), in the languages its block names. */
function QueriesBlock({ block, of }: BlockProps) {
  const { t } = useTranslation();
  if (of.version === null) return null;
  return (
    <Folded block={block} of={of} title={t("nlPage.queries")}>
      <QueriesOf block={block} version={of.version} />
    </Folded>
  );
}

/** How it was answered: the generator's own account of a query it wrote, and in a line each what
 *  any other result came from. */
function ExplanationBlock({ block, of }: BlockProps) {
  const { t } = useTranslation();
  if (of.version === null) return null;
  const results = Object.entries(of.version.results);
  const accounts = new Map(
    results.flatMap(([, { made_by: m }]) => (m?.detail?.how ? [[m.call, m.detail.how]] : [])),
  );
  const how = [...accounts.values()];
  const others = results.filter(([, r]) => !r.made_by?.detail?.how);
  return (
    <Folded block={block} of={of} title={t("agents.how")}>
      {how.map((h, i) => (
        <HowAnswered key={i} how={h} />
      ))}
      <Stack component="ul" gap={4} m={0} style={{ paddingInlineStart: 18 }}>
        {others.map(([name, r]) => (
          <Text component="li" size="sm" key={name}>
            {r.made_by
              ? t("agents.howRows", {
                  result: readable(name),
                  tool: ranFor(r),
                  count: r.made_by.total_rows,
                })
              : t("agents.howText", { result: readable(name) })}
          </Text>
        ))}
      </Stack>
    </Folded>
  );
}

function StepsBlock({ block, of }: BlockProps) {
  const { t } = useTranslation();
  if (of.version === null) return null;
  return (
    <Folded block={block} of={of} title={t("agents.steps")}>
      {of.made?.plan ? (
        <ChatPlan plan={of.made.plan} />
      ) : (
        <Text size="sm" c="dimmed">
          {t("agents.noSteps")}
        </Text>
      )}
    </Folded>
  );
}

function ConversationBlock({ block, of }: BlockProps) {
  return of.conversation(block.parameters.place as "page" | "follow_up");
}

/** The component of each widget of the layout's list. `inBox`: the blocks a question box draws. */
const BLOCKS: Record<string, (props: BlockProps & { inBox: AgentBlock[] }) => ReactNode> = {
  heading: HeadingBlock,
  guidance: GuidanceBlock,
  question_box: QuestionBox,
  suggested_questions: SuggestedQuestions,
  domains: (props) => <DomainsBlock {...props} inBox={false} />,
  role: RoleBlock,
  setting: (props) => <SettingBlock {...props} inBox={false} />,
  answer_heading: AnswerHeading,
  text: TextBlock,
  table: TableBlock,
  chart: ChartBlock,
  estimates: EstimatesBlock,
  queries: QueriesBlock,
  explanation: ExplanationBlock,
  steps: StepsBlock,
  conversation: ConversationBlock,
};

/** The widgets that draw an answer: what the agent keeps up to date, and how it came to it. */
const PRESENTS_RESULTS = new Set(["text", "table", "chart", "estimates", "explanation", "queries"]);

/** The blocks of a layout that show its answer, for the whole answer inline in Chat (REQ-2465). */
// eslint-disable-next-line react-refresh/only-export-components -- the one list of widgets is here
export const resultBlocks = (layout: AgentBlock[]): AgentBlock[] =>
  layout.filter((b) => PRESENTS_RESULTS.has(b.widget));

export function AgentBlocks({ blocks, of }: { blocks: AgentBlock[]; of: AgentBlocksOf }) {
  const { t } = useTranslation();
  const inBox = blocks.filter((b) => drawnInBox(b, blocks));
  return (
    <div className="agent-blocks-room">
      <div className="agent-blocks" data-testid="agent-blocks">
        {blocks.map((block, i) => {
          if (inBox.includes(block)) return null;
          const Draw = BLOCKS[block.widget];
          return (
            <div key={i} data-width={block.width} data-widget={block.widget}>
              {Draw ? (
                <Draw block={block} of={of} inBox={inBox} />
              ) : (
                <Alert color="yellow">{t("agents.unknownWidget", { widget: block.widget })}</Alert>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
