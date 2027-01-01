// Copyright (c) 2026 Kenneth Stott
// Canary: a5dae0ee-e53e-4ba0-be30-b64449a68469
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: an agent, open. Always one conversation, seen two ways: Results shows what the agent
// keeps up to date as it stands now, drawn from its layout, and Chat the whole conversation. The
// conversation is the session every chat has (useChatSession), run as the agent. Only an update the
// agent makes changes the results; anything else, a turn that failed among it, leaves them.

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Alert,
  Button,
  Code,
  Group,
  Indicator,
  Loader,
  SegmentedControl,
  Stack,
  Text,
  VisuallyHidden,
} from "@mantine/core";
import { Pencil, RefreshCw, RotateCcw, Undo2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import ReactMarkdown from "react-markdown";
import { Link } from "react-router-dom";
import remarkGfm from "remark-gfm";
import {
  fetchAgentPage,
  fetchWidgetRows,
  ownValues,
  saveAgentSettings,
  type AgentOpened,
  type AgentPageLayout,
  type AgentValue,
  type AgentView,
} from "../../api/agents";
import type { McpChatStatus } from "../../api/mcpChat";
import { AddToPage } from "../../components/agent-widgets/AddToPage";
import {
  answerQueries,
  keptValues,
  openingValues,
  opensDrawn,
  sameValues,
  type PageValues,
} from "../../components/agent-widgets/pageValues";
import { ChatConversation } from "../../components/ChatConversation";
import type { ChatAuthor } from "../../components/chatAuthor";
import { ChatChoice, ChatDialogs } from "../../components/ChatRequests";
import { MarkdownLink } from "../../components/DocsLink";
import { RelativeTime } from "../../components/RelativeTime";
import { RoutePageHelp } from "../../components/RoutePageHelp";
import { WorkSurfaceHeader } from "../../components/WorkSurfaceHeader";
import { askedInPlainEnglish } from "../../context/pollyHints";
import { useChatSession } from "../../hooks/useChatSession";
import type { ChatAgent, ChatMsg, ResultsVersion } from "../../hooks/useMcpChat";
import { AgentApproval } from "./AgentApproval";
import { AgentAddress } from "./AgentAddress";
import { BackToAgents } from "./BackToAgents";
import {
  AgentBlocks,
  askedWithin,
  resultBlocks,
  useSuggestions,
  type AgentBlocksOf,
} from "./AgentBlocks";
import {
  changedResults,
  keepConversation,
  keepPage,
  keptPage,
  lastExchange,
  madeFor,
  openingDomains,
  openingTyped,
  openingVersion,
  openingView,
  questionBefore,
  questionWith,
  rememberView,
  titled,
  versionsOf,
} from "./agentPage";

const NONE: ReadonlySet<string> = new Set();

export function AgentOpen({
  opened,
  begun,
  onPage,
  model,
  editTo,
}: {
  opened: AgentOpened;
  /** The conversation as this browser last held it. */
  begun: ChatMsg[];
  onPage: (page: AgentPageLayout) => void;
  /** Whether the organization has an AI model for a chat, and why not. */
  model: McpChatStatus;
  /** Its form, for a person who may define it. */
  editTo: { to: string; state: unknown } | null;
}) {
  const { t } = useTranslation();
  const { offer, page, ask } = opened;
  const { title, purpose } = titled(t, offer);
  const [view, setView] = useState<AgentView>(() => openingView(offer.name, page));
  // The page opens as its viewer left it.
  const [kept] = useState(() => keptPage(offer.name));
  const [version, setVersion] = useState(() => openingVersion(begun, kept));
  const [changed, setChanged] = useState(NONE);
  const [domains, setDomains] = useState(() => openingDomains(offer.domains, kept));
  const [typed, setTyped] = useState(() => openingTyped(ask, kept));
  const [charts, setCharts] = useState(kept?.charts ?? {});
  const [refused, setRefused] = useState<string | null>(null);
  // REQ-2465: the page values its filters set. It opens with those it was left with, else their
  // defaults; a message changes them (update_results), and Reset puts back the opening.
  const openValues = useMemo(() => openingValues(page.layout), [page.layout]);
  const [values, setValues] = useState<PageValues>(() =>
    keptValues(openValues, (kept ?? version)?.values),
  );

  // What a request says is read as it is sent: a turn that updated the results and goes on after
  // the browser's part of it says what they show by then.
  const sent = useRef({ version, domains, values });
  const setPageValues = (next: PageValues) => {
    sent.current.values = next;
    setValues(next);
  };
  const show = (next: ResultsVersion | null, marks: ReadonlySet<string>) => {
    sent.current.version = next;
    setVersion(next);
    setChanged(marks);
    // Putting results back puts back the page values they were made under.
    if (next?.values) setPageValues(keptValues(openValues, next.values));
  };
  const agent: ChatAgent = {
    name: offer.name,
    domains: () => sent.current.domains ?? undefined,
    showing: () => sent.current.version,
    onResults: (next) => {
      const differs = changedResults(sent.current.version, next);
      sent.current.version = next;
      setVersion(next);
      setChanged((unseen) => new Set([...unseen, ...differs]));
      if (next.values) setPageValues(keptValues(openValues, next.values));
    },
    values: () => (Object.keys(openValues).length > 0 ? sent.current.values : undefined),
  };
  const session = useChatSession(agent, begun, kept?.draft);
  const { messages, busy, error, draft } = session;
  // Kept while no answer is being made: a person who leaves the page finds it as it was, and one who
  // leaves during an answer finds it as they asked, their question back in its box.
  useEffect(() => {
    if (!busy) keepConversation(offer.name, messages);
  }, [busy, messages, offer.name]);
  useEffect(() => {
    if (busy) return;
    const shown = version === null ? -1 : versionsOf(messages).indexOf(version);
    keepPage(offer.name, {
      shown: shown === -1 ? null : shown,
      values,
      domains,
      typed,
      draft,
      charts,
    });
  }, [busy, messages, version, values, domains, typed, draft, charts, offer.name]);

  const open = (next: AgentView) => {
    // Leaving the results is having seen them.
    if (view === "results" && next === "chat") setChanged(NONE);
    setView(next);
    rememberView(offer.name, next);
  };
  const startOver = () => {
    session.clear();
    show(null, NONE);
    setPageValues(openValues);
  };
  // Reset returns the results to the opening view and keeps the conversation (REQ-2465).
  const drawnAtOpening = opensDrawn(page.layout);
  const atOpening = version === null && sameValues(values, openValues);
  const reset = () => {
    show(null, NONE);
    setPageValues(openValues);
  };
  const readRows = useCallback(
    (at: number, asked: PageValues) => fetchWidgetRows(offer.name, at, asked),
    [offer.name],
  );
  // Asked beside the results, so what they last changed has been seen.
  const askHere = (question: string) => {
    setChanged(NONE);
    // The conversation's box is now the one place to type: what was being written moves there.
    if (typed.question.trim() !== "" && !question.startsWith(typed.question.trim())) {
      session.setDraft(typed.question);
      setTyped({ ...typed, question: "" });
    }
    // REQ-2432: on Ask, a similar question asked again this session offers a Polly hint.
    if (offer.shipped) askedInPlainEnglish(question);
    session.say(question);
  };
  const setSetting = async (name: string, value: AgentValue) => {
    setRefused(null);
    try {
      onPage(await saveAgentSettings(offer.name, ownValues(page, name, value)));
    } catch (e) {
      setRefused(e instanceof Error ? e.message : String(e));
      onPage({ ...page });
    }
  };

  const has = (widget: string) => page.layout.some((b) => b.widget === widget);
  const byAgent: ChatAuthor = { kind: "bot", name: title };
  // "Ask Ask your data" says nothing: the shipped agent's name is itself what is done there.
  const placeholder = offer.shipped
    ? t("agents.questionPlaceholder")
    : t("agents.followUp", { name: title });
  // An answer with a heading of its own is one piece: the heading says what it shows, and none of
  // it is drawn before there is one.
  const headed = has("answer_heading");
  const laidOut =
    headed && version === null
      ? page.layout.filter((b) => !resultBlocks(page.layout, null).includes(b))
      : page.layout;
  const conversation = (place: "page" | "follow_up"): ReactNode => {
    // Until something is said there is nothing to follow, unless it is the one way to ask.
    if (place === "follow_up" && messages.length === 0 && has("question_box")) return null;
    return (
      <div className="agent-conversation" data-place={place} data-testid="agent-conversation">
        <ChatConversation
          session={{
            ...session,
            // Asked with the values set beside it, as the first question was.
            say: (question) => askHere(questionWith(question, ask, typed.values)),
          }}
          messages={place === "page" ? messages : lastExchange(messages)}
          answeredBy={byAgent}
          placeholder={placeholder}
          suggestions={[]}
          under={place === "page" ? under : undefined}
          stepsInline={place === "page"}
        />
      </div>
    );
  };
  const made = useMemo(
    () => (version === null ? null : madeFor(messages, version)),
    [messages, version],
  );
  const onSeen = useCallback(
    (result: string) =>
      setChanged((unseen) => new Set([...unseen].filter((name) => name !== result))),
    [setChanged],
  );
  // Asked for once: the results and the chat show the same questions.
  const suggestions = useSuggestions(offer, page.layout, askedWithin({ offer, page, domains }));
  const blocksOf: AgentBlocksOf = {
    offer,
    page,
    ask,
    version,
    made,
    changed,
    onSeen,
    started: messages.length > 0,
    held: busy || !model.configured,
    onAsk: askHere,
    typed,
    onTyped: setTyped,
    charts: {
      held: charts,
      choose: (at, choice) => setCharts((held) => ({ ...held, [at]: choice })),
    },
    onSetting: (name, value) => void setSetting(name, value),
    domains,
    onDomains: (chosen) => {
      sent.current.domains = chosen;
      setDomains(chosen);
    },
    conversation,
    suggestions,
    values,
    onValue: (name, value) => setPageValues({ ...sent.current.values, [name]: value }),
    readRows,
  };

  /** An update of the results, a line of its own under the reply that made it: what it changed, the
   *  way to them, and the results as they were then. */
  function under(message: ChatMsg): ReactNode {
    const made = message.version;
    // REQ-2465: whoever may change the agent puts a query the answer read on its page.
    const add =
      editTo !== null && !offer.shipped ? (
        <AddToPage
          agent={offer.name}
          question={questionBefore(messages, message)}
          offered={answerQueries(message)}
          onAdded={() => void fetchAgentPage(offer.name).then(onPage)}
        />
      ) : null;
    if (made === undefined) return add;
    const current = made === version;
    return (
      <Stack gap="sm" mt="xs" data-testid="agent-update">
        <Group gap="xs" className="agent-update" role="status">
          <RefreshCw size={14} aria-hidden />
          <Text size="sm" fw={600}>
            {t("agents.updated", { changed: made.changed })}
          </Text>
          {page.views.includes("results") && (
            <Button
              size="compact-xs"
              variant="light"
              onClick={() => {
                if (!current) show(made, NONE);
                open("results");
              }}
              data-testid="agent-open-results"
            >
              {current ? t("agents.openResults") : t("agents.showThese")}
            </Button>
          )}
        </Group>
        <AgentBlocks
          blocks={resultBlocks(page.layout, made)}
          of={{ ...blocksOf, version: made, made: null, changed: NONE, held: true, charts: null }}
        />
        {add}
      </Stack>
    );
  }

  const versions = versionsOf(messages);
  const latest = versions[versions.length - 1];
  const older = version !== null && latest !== undefined && version !== latest;

  const suggested = page.layout.find((b) => b.widget === "suggested_questions");
  const opening = offer.openingMessage !== null && (
    <div className="agent-text" data-testid="agent-opening">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={{ a: MarkdownLink }}>
        {offer.openingMessage}
      </ReactMarkdown>
    </div>
  );

  // A page with the chat alone has its settings and its words above it.
  const aboveChat = page.views.includes("results")
    ? []
    : page.layout.filter((b) =>
        ["heading", "guidance", "domains", "role", "setting"].includes(b.widget),
      );

  return (
    <>
      <WorkSurfaceHeader
        open={
          <Stack gap={0} align="flex-start">
            <BackToAgents />
            <Group gap="xs" wrap="nowrap" maw="100%">
              <Text component="h1" size="lg" fw={600} m={0} truncate title={purpose ?? undefined}>
                {title}
              </Text>
              <RoutePageHelp placement="own" />
            </Group>
            {offer.mcpAddress !== null && <AgentAddress address={offer.mcpAddress} />}
          </Stack>
        }
        status={
          busy
            ? { label: t("agents.stateWorking"), color: "blue" }
            : version !== null
              ? { label: t("agents.stateReadyResults"), color: "green" }
              : { label: t("agents.stateReady"), color: "gray" }
        }
        action={
          <>
            {page.views.length > 1 && (
              <SegmentedControl
                size="xs"
                aria-label={t("agents.view")}
                value={view}
                onChange={(v) => open(v as AgentView)}
                data={[
                  {
                    value: "results",
                    label: (
                      <Indicator disabled={view === "results" || changed.size === 0} size={8}>
                        {t("agents.results")}
                        {view !== "results" && changed.size > 0 && (
                          <VisuallyHidden component="span">, {t("agents.changed")}</VisuallyHidden>
                        )}
                      </Indicator>
                    ),
                  },
                  { value: "chat", label: t("agents.chat") },
                ]}
                data-testid="agent-view"
              />
            )}
            <AgentApproval name={offer.name} busy={busy} />
            {drawnAtOpening && (
              <Button
                size="xs"
                variant="default"
                leftSection={<Undo2 size={14} aria-hidden />}
                disabled={atOpening || busy}
                onClick={reset}
                data-testid="agent-reset"
              >
                {t("agents.reset")}
              </Button>
            )}
            <Button
              size="xs"
              variant="default"
              leftSection={<RotateCcw size={14} aria-hidden />}
              disabled={messages.length === 0 || busy}
              onClick={startOver}
              data-testid="agent-new-conversation"
            >
              {t("agents.newConversation")}
            </Button>
            {editTo && (
              <Button
                size="xs"
                variant="subtle"
                leftSection={<Pencil size={14} aria-hidden />}
                component={Link}
                to={editTo.to}
                state={editTo.state}
                data-testid="agent-edit"
              >
                {t("agents.edit")}
              </Button>
            )}
          </>
        }
      />
      {!model.configured && (
        <Alert color="yellow" m="md" data-testid="agent-no-model">
          <Text size="sm">
            {/* The reason is the organization administrator's to read (McpChatStatus). */}
            {model.reason === null
              ? t("agents.noModelUnsaid")
              : t("agents.noModel", { reason: model.reason })}
          </Text>
          {offer.mcpAddress !== null && (
            <Text size="sm" mt={4}>
              {t("agents.noModelMcp")} <Code>{offer.mcpAddress}</Code>
            </Text>
          )}
        </Alert>
      )}
      {refused !== null && (
        <Alert
          color="red"
          mx="md"
          my="xs"
          withCloseButton
          onClose={() => setRefused(null)}
          data-testid="agent-setting-refused"
        >
          {refused}
        </Alert>
      )}
      {view === "results" ? (
        <div className="agent-view" data-testid="agent-results">
          <Stack gap="md" className="agent-column">
            {messages.length === 0 && opening}
            {messages.length === 0 && suggested === undefined && (
              <AgentBlocks
                blocks={[
                  {
                    widget: "suggested_questions",
                    width: "whole",
                    parameters: { source: "written" },
                  },
                ]}
                of={blocksOf}
              />
            )}
            {error && (
              <Alert color="red" data-testid="agent-failed">
                {error.message}
                {version !== null && ` ${t("agents.lastGood")}`}
              </Alert>
            )}
            {((version !== null && !headed) || busy || older) && (
              <Group gap="sm" role="status" data-testid="agent-showing">
                {busy && <Loader size="xs" aria-label={t("agents.stateWorking")} />}
                {version !== null && !headed && <Text fw={600}>{version.shows}</Text>}
                {older && (
                  <>
                    <Text size="sm" c="dimmed">
                      {t("agents.earlier")} · <RelativeTime value={version.at} />
                    </Text>
                    <Button
                      size="compact-xs"
                      variant="light"
                      onClick={() => show(latest, NONE)}
                      data-testid="agent-show-latest"
                    >
                      {t("agents.showLatest")}
                    </Button>
                  </>
                )}
              </Group>
            )}
            <AgentBlocks
              blocks={
                // A reply that changes no result is still shown beside them.
                has("conversation")
                  ? laidOut
                  : [
                      ...laidOut,
                      {
                        widget: "conversation",
                        width: "whole",
                        parameters: { place: "follow_up" },
                      },
                    ]
              }
              of={blocksOf}
            />
          </Stack>
        </div>
      ) : (
        <div className="agent-chat" data-testid="agent-chat">
          {aboveChat.length > 0 && <AgentBlocks blocks={aboveChat} of={blocksOf} />}
          <ChatConversation
            session={session}
            answeredBy={byAgent}
            placeholder={placeholder}
            suggestions={suggestions.questions}
            opening={opening}
            under={under}
            stepsInline
          />
        </div>
      )}
      <ChatChoice session={session} />
      <ChatDialogs session={session} />
    </>
  );
}
