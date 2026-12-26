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
  Textarea,
  Title,
} from "@mantine/core";
import { Play } from "lucide-react";
import { useTranslation } from "react-i18next";
import ReactMarkdown from "react-markdown";
import { useNavigate } from "react-router-dom";
import remarkGfm from "remark-gfm";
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
import { CopyButton } from "../../components/CopyButton";
import { MarkdownLink } from "../../components/DocsLink";
import { MultiSelect } from "../../components/MultiSelect";
import { RelativeTime } from "../../components/RelativeTime";
import { RoleSelector } from "../../components/RoleSelector";
import { useAuth } from "../../context/AuthContext";
import type {
  AgentImage,
  AgentEstimate,
  AgentResultValue,
  ResultsVersion,
} from "../../hooks/useMcpChat";
import { explorerHandoff } from "../../lib/explorerHandoff";
import { ReturnedImage } from "../../components/ReturnedImage";
import { ChartPickers } from "../nl/AnswerCard";
import { AnswerChart } from "../nl/AnswerChart";
import { ResultTable } from "../nl/ResultTable";
import { chartColumns, chartShape, type ChartShape } from "../nl/answer";
import { TOP_LIMIT } from "../nl/bars";
import "../NlPage.css";
import "./agents.css";
import { given, madeFor, questionWith, readable } from "./agentPage";
import { TypedValueInput } from "./TypedValueInput";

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
}

interface BlockProps {
  block: AgentBlock;
  of: AgentBlocksOf;
}

const MARKDOWN = { a: MarkdownLink };

function Written({ text }: { text: string }) {
  return (
    <div className="agent-text">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN}>
        {text}
      </ReactMarkdown>
    </div>
  );
}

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
  return (
    <Paper
      component="section"
      withBorder
      radius="md"
      p="md"
      className="agent-result"
      aria-label={readable(name)}
      data-testid={`agent-result-${name}`}
      data-changed={changed ? "" : undefined}
      onPointerEnter={changed ? () => of.onSeen(name) : undefined}
      onFocus={changed ? () => of.onSeen(name) : undefined}
    >
      <Group gap="xs" mb="xs">
        <Text component="h3" fw={600} size="sm" m={0}>
          {readable(name)}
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

function GuidanceBlock({ block }: BlockProps) {
  return <Written text={String(block.parameters.text)} />;
}

function QuestionBox({ block, of }: BlockProps) {
  const { t } = useTranslation();
  const [question, setQuestion] = useState("");
  const [values, setValues] = useState<Record<string, AgentValue>>(() =>
    Object.fromEntries(of.ask.map((v) => [v.name, v.default])),
  );
  const missing = of.ask.some((v) => v.required && !given(values[v.name]));
  const mayAsk = !of.held && question.trim() !== "" && !missing;
  const ask = () => {
    if (!mayAsk) return;
    of.onAsk(questionWith(question, of.ask, values));
    setQuestion("");
  };
  return (
    <Paper withBorder radius="lg" className="nl-ask" data-testid="agent-question-box">
      <Textarea
        variant="unstyled"
        size="md"
        aria-label={t("agents.question")}
        placeholder={String(block.parameters.placeholder) || t("agents.questionPlaceholder")}
        value={question}
        autosize
        minRows={2}
        maxRows={8}
        onChange={(e) => setQuestion(e.currentTarget.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            ask();
          }
        }}
        data-testid="agent-question"
      />
      <Group gap="sm" align="flex-end">
        {of.ask.map((v) => (
          <TypedValueInput
            key={v.name}
            {...v}
            value={values[v.name]}
            onChange={(value) => setValues((held) => ({ ...held, [v.name]: value }))}
          />
        ))}
        <Button
          leftSection={<Play size={14} fill="currentColor" />}
          disabled={!mayAsk}
          onClick={ask}
          data-changes="true" // the agent acts on the question at once
          data-testid="agent-ask"
        >
          {t("agents.ask")}
        </Button>
      </Group>
    </Paper>
  );
}

/** Questions to start from: the agent's written ones, or ones made from the model. */
// eslint-disable-next-line react-refresh/only-export-components -- read by the Chat view too
export function useSuggestions(
  offer: AgentOffer,
  source: "written" | "model",
): { questions: string[]; error: string | null } {
  const { i18n } = useTranslation();
  const { actingRoles } = useAuth();
  const language = i18n.resolvedLanguage!;
  const [made, setMade] = useState<{ questions: string[]; error: string | null }>({
    questions: [],
    error: null,
  });
  const domains = offer.domains.join("\n");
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

function SuggestedQuestions({ block, of }: BlockProps) {
  const { t } = useTranslation();
  const { questions, error } = useSuggestions(
    of.offer,
    block.parameters.source as "written" | "model",
  );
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

function DomainsBlock({ of }: BlockProps) {
  const { t } = useTranslation();
  return (
    <MultiSelect
      label={t("agents.domains")}
      options={of.offer.domains.map((d) => ({ id: d, label: d }))}
      value={of.domains ?? of.offer.domains}
      onChange={of.onDomains}
    />
  );
}

function RoleBlock() {
  return <RoleSelector radius="xl" testId="agent-role" />;
}

/** A setting. The person changes one that is theirs to set; one its owners set is only shown. */
function SettingBlock({ block, of }: BlockProps) {
  const setting = of.page.settings.find((s) => s.name === block.parameters.setting)!;
  const [draft, setDraft] = useState({ of: of.page, value: setting.value });
  // Each save, kept or refused, gives the page again: its value replaces the one being set.
  if (draft.of !== of.page) setDraft({ of: of.page, value: setting.value });
  const typed = setting.type === "text" || setting.type === "number" || setting.type === "date";
  return (
    <TypedValueInput
      {...setting}
      value={draft.value}
      disabled={setting.setter !== "person" || of.held}
      onChange={(value) => {
        setDraft({ of: of.page, value });
        if (!typed) of.onSetting(setting.name, value);
      }}
      onDone={() => {
        if (draft.value !== setting.value) of.onSetting(setting.name, draft.value);
      }}
    />
  );
}

/** What was run for a result, in a reader's words: a command by its name, else the tool. */
function ranFor({ made_by }: AgentResultValue): string | null {
  if (!made_by) return null;
  return made_by.command ?? made_by.tool.replaceAll("_", " ");
}

function AnswerHeading({ block, of }: BlockProps) {
  const { t } = useTranslation();
  const { version } = of;
  if (version === null) return null;
  const results = Object.values(version.results);
  const made = results.flatMap((r) => (r.made_by ? [r.made_by] : []));
  const facts = [
    block.parameters.rows &&
      made.length > 0 &&
      t("nlPage.rowCount", { count: made.reduce((n, m) => n + m.total_rows, 0) }),
    block.parameters.route && [...new Set(results.map(ranFor).filter(Boolean))].join(", "),
  ].filter(Boolean);
  return (
    <Stack gap={2} data-testid="agent-answer-heading">
      <Text component="h3" fw={600} m={0}>
        {of.made?.question ?? version.shows}
      </Text>
      <Text size="sm" c="dimmed">
        {facts.join(" · ")}
        {block.parameters.time === true && (
          <>
            {facts.length > 0 && " · "}
            <RelativeTime value={version.at} />
          </>
        )}
      </Text>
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

function RowsChart({ result }: { result: RowsResult }) {
  const { t } = useTranslation();
  const [chosen, setChosen] = useState<ChartShape | null>(null);
  const rows = { columns: result.columns, rows: result.value };
  const columns = chartColumns(rows);
  if (columns === null)
    return (
      <Stack gap="xs">
        <Text size="xs" c="dimmed">
          {t("nlPage.chartNeeds")}
        </Text>
        <ResultTable result={rows} />
      </Stack>
    );
  // The reader's choice stands while an update still has its columns.
  const holds =
    chosen !== null &&
    columns.measures.includes(chosen.measure) &&
    columns.categories.includes(chosen.category);
  const shape = holds ? chosen : chartShape(columns);
  return (
    <Stack gap="sm">
      <ChartPickers columns={columns} shape={shape} onChange={setChosen} />
      <AnswerChart rows={rows.rows} type="bar" {...shape} limit={TOP_LIMIT} />
      <PartOfRows result={result} />
    </Stack>
  );
}

function ChartBlock(props: BlockProps) {
  return <ResultCard {...props}>{(r) => <RowsChart result={r as RowsResult} />}</ResultCard>;
}

function ImageBlock(props: BlockProps) {
  return (
    <ResultCard {...props}>{(r) => <ReturnedImage image={r.value as AgentImage} />}</ResultCard>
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

// eslint-disable-next-line react-refresh/only-export-components -- the form names them too
export const LANGUAGE_NAMES: Record<string, string> = {
  sql: "SQL",
  cypher: "Cypher",
  graphql: "GraphQL",
  grpc: "gRPC",
  jsonapi: "JSON:API",
  openapi: "OpenAPI",
};

/** The statements the results came from. Every tool of an agent that runs one runs SQL. */
function QueriesBlock({ block, of }: BlockProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const languages = block.parameters.languages as string[];
  const [chosen, setChosen] = useState<string>(languages[0]);
  if (of.version === null) return null;
  const statements = Object.entries(of.version.results).flatMap(([name, r]) =>
    r.made_by?.statement ? [{ name, text: r.made_by.statement }] : [],
  );
  const shown = chosen === "sql" ? statements : [];
  return (
    <Folded block={block} of={of} title={t("agents.queries")}>
      <Stack gap="sm">
        {languages.length > 1 && (
          <SegmentedControl
            size="xs"
            aria-label={t("agents.queryLanguage")}
            value={chosen}
            onChange={setChosen}
            data={languages.map((l) => ({ value: l, label: LANGUAGE_NAMES[l] }))}
            style={{ alignSelf: "flex-start" }}
          />
        )}
        {shown.length === 0 && (
          <Text size="sm" c="dimmed">
            {t("agents.noQueries", { language: LANGUAGE_NAMES[chosen] })}
          </Text>
        )}
        {shown.map(({ name, text }) => (
          <Stack key={name} gap={4}>
            <Group gap="xs">
              <Text size="sm" fw={600}>
                {readable(name)}
              </Text>
              {block.parameters.copy === true && (
                <CopyButton text={text} size={14} hint={t("agents.copyQuery")} />
              )}
              {block.parameters.open === true && (
                <Button
                  size="compact-xs"
                  variant="light"
                  onClick={() =>
                    navigate("/sql", { state: explorerHandoff("/sql", { sql: text }, null) })
                  }
                >
                  {t("agents.openQuery")}
                </Button>
              )}
            </Group>
            <Text component="pre" size="sm" className="nl-query">
              {text}
            </Text>
          </Stack>
        ))}
      </Stack>
    </Folded>
  );
}

function ExplanationBlock({ block, of }: BlockProps) {
  const { t } = useTranslation();
  if (of.version === null) return null;
  return (
    <Folded block={block} of={of} title={t("agents.how")}>
      <Stack component="ul" gap={4} m={0} style={{ paddingInlineStart: 18 }}>
        {Object.entries(of.version.results).map(([name, r]) => (
          <Text component="li" size="sm" key={name}>
            {r.made_by
              ? t("agents.howRows", {
                  result: readable(name),
                  tool: ranFor(r),
                  count: r.made_by.total_rows,
                })
              : t(r.type === "image" ? "agents.howImage" : "agents.howText", {
                  result: readable(name),
                })}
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

/** The component of each widget of the layout's list. */
const BLOCKS: Record<string, (props: BlockProps) => ReactNode> = {
  heading: HeadingBlock,
  guidance: GuidanceBlock,
  question_box: QuestionBox,
  suggested_questions: SuggestedQuestions,
  domains: DomainsBlock,
  role: RoleBlock,
  setting: SettingBlock,
  answer_heading: AnswerHeading,
  text: TextBlock,
  table: TableBlock,
  chart: ChartBlock,
  estimates: EstimatesBlock,
  image: ImageBlock,
  queries: QueriesBlock,
  explanation: ExplanationBlock,
  steps: StepsBlock,
  conversation: ConversationBlock,
};

/** The widgets that draw what the agent keeps up to date. */
const PRESENTS_RESULTS = new Set(["text", "table", "chart", "image", "estimates"]);

/** The blocks of a layout that show its results, for the results inline in Chat. */
// eslint-disable-next-line react-refresh/only-export-components -- the one list of widgets is here
export const resultBlocks = (layout: AgentBlock[]): AgentBlock[] =>
  layout.filter((b) => PRESENTS_RESULTS.has(b.widget));

export function AgentBlocks({ blocks, of }: { blocks: AgentBlock[]; of: AgentBlocksOf }) {
  const { t } = useTranslation();
  return (
    <div className="agent-blocks-room">
      <div className="agent-blocks" data-testid="agent-blocks">
        {blocks.map((block, i) => {
          const Draw = BLOCKS[block.widget];
          return (
            <div key={i} data-width={block.width} data-widget={block.widget}>
              {Draw ? (
                <Draw block={block} of={of} />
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
