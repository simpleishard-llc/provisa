// Copyright (c) 2026 Kenneth Stott
// Canary: 655467f9-cb8f-4691-bdf0-3ff57cf1f035
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState, useRef, useCallback, useEffect, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation, Trans } from "react-i18next";
import {
  Alert,
  Anchor,
  Button,
  Group,
  Loader,
  Menu,
  Paper,
  Popover,
  Stack,
  Switch,
  Text,
  Textarea,
  Title,
  VisuallyHidden,
} from "@mantine/core";
import { ArrowUp, Check, ChevronDown, Minus } from "lucide-react";
import { CopyButton } from "../components/CopyButton";
import { HelpBubble } from "../components/HelpBubble";
import { NavBarDomainList } from "../components/NavBarDomainList";
import { RoleSelector } from "../components/RoleSelector";
import { ExploreMain, ExploreShell } from "../components/explore/ExploreShell";
import { ResultPanel } from "../components/explore/ResultPanel";
import "./NlPage.css";
import { Tip } from "../components/Tip";
import { ShortcutActionIcon } from "../components/shortcut/ShortcutButton";
import { shortcutLabel } from "../components/shortcut/shortcuts";
import { CapabilityGate } from "../components/CapabilityGate";
import { useAuth } from "../context/AuthContext";
import { useDomainFilter } from "../context/DomainFilterContext";
import {
  fetchNlExamples,
  fetchNlMode,
  submitNlQuery,
  streamNlResult,
  type NlBranchEvent,
} from "../api/admin";
import { useViewDomains } from "../lib/viewDomains";
import { getStored, setStored } from "../lib/browserStorage";
import { kept, restored, type KeptResult } from "../lib/resultWithQuery";
import { readBulk, writeBulk } from "../lib/bulkStorage";
import { explorerHandoff } from "../lib/explorerHandoff";
import { AnswerCard } from "./nl/AnswerCard";
import { askedInPlainEnglish } from "../context/pollyHints";
import { ResultTable } from "./nl/ResultTable";
import {
  EMPTY_BRANCH,
  NOT_APPLICABLE,
  TARGETS,
  answerOf,
  everyBranch,
  tabState,
  type BranchState,
  type TabState,
  type Target,
} from "./nl/answer";

const EXPLORER_ROUTES: Record<Target, { path: string; stateKey: string }> = {
  sql: { path: "/sql", stateKey: "sql" },
  graphql: { path: "/query", stateKey: "query" },
  cypher: { path: "/graph", stateKey: "query" },
  grpc: { path: "/grpc", stateKey: "grpcMethod" },
  jsonapi: { path: "/jsonapi", stateKey: "jsonapiUrl" },
  openapi: { path: "/openapi", stateKey: "openApiUrl" },
};

const LABELS: Record<Target, string> = {
  sql: "SQL",
  graphql: "GraphQL",
  cypher: "Cypher",
  grpc: "gRPC",
  jsonapi: "JSON:API",
  openapi: "OpenAPI",
};

const NL_QUESTION_KEY = "nl-question";
const NL_BRANCHES_KEY = "nl-branches";
const NL_STRICT_KEY = "nl-strict";
const NL_LANGUAGE_KEY = "nl-language";

/** The link that opens how to write a good question. */
function Guidance() {
  const { t } = useTranslation();
  return (
    <Popover width={420} position="bottom-start" withinPortal shadow="md">
      <Popover.Target>
        <Anchor component="button" type="button" size="sm" data-testid="nl-guide-toggle">
          {t("nlPage.guideTitle")}
        </Anchor>
      </Popover.Target>
      <Popover.Dropdown data-testid="nl-guide">
        <Stack gap="sm">
          <Text size="sm">{t("nlPage.guideDesc")}</Text>
          <Stack component="ul" gap={4} m={0} style={{ paddingInlineStart: 18 }}>
            <Text component="li" size="sm">
              <Trans
                i18nKey="nlPage.guideRuleNames"
                t={t}
                values={{ entity: "Orders", synonym: "purchases" }}
              />
            </Text>
            <Text component="li" size="sm">
              {t("nlPage.guideRuleFilters")}
            </Text>
            <Text component="li" size="sm">
              {t("nlPage.guideRuleSchema")}
            </Text>
          </Stack>
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
}

/** The domains the question is answered within: the navbar's own selection, picked here too. */
function DomainChip() {
  const { t } = useTranslation();
  const { domains, checkedDomains, toggleDomain, domainsEnabled } = useDomainFilter();
  if (!domainsEnabled || domains.length === 0) return null;
  return (
    <Menu position="bottom-start" withinPortal transitionProps={{ duration: 0 }}>
      <Menu.Target>
        <Button
          variant="default"
          size="compact-sm"
          radius="xl"
          rightSection={<ChevronDown size={14} aria-hidden />}
          data-testid="nl-domains-trigger"
        >
          {t("navBar.domainsToggle", { checked: checkedDomains.size, total: domains.length })}
        </Button>
      </Menu.Target>
      <Menu.Dropdown>
        <NavBarDomainList
          domains={domains}
          checkedDomains={checkedDomains}
          onToggle={toggleDomain}
        />
      </Menu.Dropdown>
    </Menu>
  );
}

export function NlPage() {
  const { t, i18n } = useTranslation();
  // REQ-1620: the selected roles, the "Role: All" set included, as the question is asked.
  const { actingRoles } = useAuth();
  const navigate = useNavigate();
  const [question, setQuestion] = useState(() => getStored(NL_QUESTION_KEY) ?? "");
  // Strict is the default: an unset key means the user has never toggled it, so only an
  // explicit "0" turns it off. The toggle writes the key on every change (see the Switch below).
  const [strict, setStrict] = useState(() => getStored(NL_STRICT_KEY) !== "0");
  const [submitting, setSubmitting] = useState(false);
  const [globalError, setGlobalError] = useState<string | null>(null);
  // REQ-603: non-strict is a role's that may bypass the relationship guard; any other role uses
  // strict only, so the switch is held on. The server's answer is kept with the role it was asked
  // for: until the acting role has one, the switch is held on.
  const [nlMode, setNlMode] = useState<{ role: string; nonStrict: boolean } | null>(null);
  const actingRoleId = actingRoles;
  useEffect(() => {
    if (actingRoleId === null) return;
    let live = true;
    fetchNlMode(actingRoleId).then(
      (mode) => live && setNlMode({ role: actingRoleId, nonStrict: mode.non_strict }),
      (e) => live && setGlobalError(e instanceof Error ? e.message : String(e)),
    );
    return () => {
      live = false;
    };
  }, [actingRoleId]);
  const strictLocked = !(nlMode?.role === actingRoleId && nlMode.nonStrict);
  const effectiveStrict = strict || strictLocked;
  // REQ-2253: the navbar's selected domains, the only ones the question is answered within.
  const viewDomains = useViewDomains();
  // The examples written for this role, these domains and this language. Until they are here, and
  // where there is no language model to write them, the page offers none.
  const { domainsPending } = useDomainFilter();
  const language = i18n.resolvedLanguage!;
  const [examples, setExamples] = useState<string[]>([]);
  const [examplesError, setExamplesError] = useState<string | null>(null);
  useEffect(() => {
    if (actingRoleId === null || domainsPending) return;
    let live = true;
    fetchNlExamples(actingRoleId, viewDomains, language).then(
      (written) => live && setExamples(written),
      (e) => live && setExamplesError(e instanceof Error ? e.message : String(e)),
    );
    return () => {
      live = false;
      setExamples([]);
      setExamplesError(null);
    };
  }, [actingRoleId, viewDomains, domainsPending, language]);
  // The answers are kept with the question that produced them, and shown only beside it.
  const [branches, setBranches] = useState(() => everyBranch(EMPTY_BRANCH));
  // The question the branches answer: the answer's title, whatever the box holds since. Null: none.
  const [asked, setAsked] = useState<{ question: string; run: number } | null>(null);
  // The language the reader chose, kept across visits; without one, the first to be ready opens.
  const [chosenTab, setChosenTab] = useState(
    () => TARGETS.find((target) => target === getStored(NL_LANGUAGE_KEY)) ?? null,
  );
  const [firstReady, setFirstReady] = useState<Target | null>(null);
  const cancelRef = useRef<(() => void) | null>(null);
  // Counts the questions asked on this visit; 0 is the one the page came back with.
  const runRef = useRef(0);
  // The answers live in IndexedDB: the page renders at once and they arrive just after, unless a
  // question has been asked meanwhile.
  useEffect(() => {
    let live = true;
    const question = getStored(NL_QUESTION_KEY) ?? "";
    void readBulk<KeptResult<Partial<Record<Target, BranchState>>>>(NL_BRANCHES_KEY).then((k) => {
      const saved = restored(k, question);
      if (!live || saved === null || runRef.current > 0) return;
      const next = everyBranch(EMPTY_BRANCH);
      // A language still working when the page was left is answered by no stream now.
      for (const target of TARGETS) {
        const branch = saved[target];
        if (branch && !branch.loading) next[target] = branch;
      }
      if (TARGETS.every((target) => next[target].query === null && next[target].error === null))
        return;
      setBranches(next);
      setAsked({ question: question.trim(), run: 0 });
      setFirstReady(TARGETS.find((target) => tabState(next[target]) === "ready") ?? null);
    });
    return () => {
      live = false;
    };
  }, []);
  const saveBranches = useCallback((asked: string, next: Record<Target, BranchState>) => {
    void writeBulk(NL_BRANCHES_KEY, kept(asked, next));
    setBranches(next);
  }, []);

  const ask = useCallback(
    async (text: string) => {
      const q = text.trim();
      if (!q || submitting) return;
      if (!actingRoles) {
        setGlobalError(t("nlPage.noRole"));
        return;
      }

      cancelRef.current?.();
      cancelRef.current = null;

      // REQ-2432: a similar question asked again this session offers a Polly hint.
      askedInPlainEnglish(q);
      const roleId = actingRoles;
      runRef.current += 1;
      setGlobalError(null);
      setAsked({ question: q, run: runRef.current });
      setFirstReady(null);
      setSubmitting(true);
      saveBranches(q, everyBranch({ ...EMPTY_BRANCH, loading: true }));

      let jobId: string;
      try {
        const res = await submitNlQuery(q, roleId, effectiveStrict, viewDomains);
        jobId = res.job_id;
      } catch (e) {
        setGlobalError(e instanceof Error ? e.message : String(e));
        setSubmitting(false);
        setAsked(null);
        saveBranches(q, everyBranch(EMPTY_BRANCH));
        return;
      }

      const stop = streamNlResult(
        jobId,
        (event: NlBranchEvent) => {
          const { target, ...answered } = event;
          if (event.query) setFirstReady((first) => first ?? target);
          setBranches((prev) => {
            const next = { ...prev, [target]: { ...answered, loading: false } };
            void writeBulk(NL_BRANCHES_KEY, kept(q, next));
            return next;
          });
        },
        (state) => {
          setSubmitting(false);
          if (state === "failed") setGlobalError(t("nlPage.jobFailed"));
          setBranches((prev) => {
            const next = { ...prev };
            for (const target of TARGETS) {
              if (next[target].loading) next[target] = { ...EMPTY_BRANCH };
            }
            void writeBulk(NL_BRANCHES_KEY, kept(q, next));
            return next;
          });
        },
        (msg) => {
          setGlobalError(msg);
          setSubmitting(false);
          setBranches((prev) => {
            const next = { ...prev };
            for (const target of TARGETS) {
              if (next[target].loading) next[target] = { ...EMPTY_BRANCH, error: msg };
            }
            void writeBulk(NL_BRANCHES_KEY, kept(q, next));
            return next;
          });
        },
      );
      cancelRef.current = stop;
    },
    [submitting, actingRoles, effectiveStrict, viewDomains, saveBranches, t],
  );

  const editQuestion = (text: string) => {
    setQuestion(text);
    setStored(NL_QUESTION_KEY, text);
  };

  const openInExplorer = useCallback(
    (target: Target, query: string) => {
      const { path, stateKey } = EXPLORER_ROUTES[target];
      navigate(path, { state: explorerHandoff(path, { [stateKey]: query }, null) });
    },
    [navigate],
  );

  return (
    <ExploreShell testId="nl-page" className="nl-page">
      <ExploreMain className="nl-main">
        <Stack gap="lg" className="nl-column">
          <Stack gap={4}>
            <Title order={2} m={0}>
              {t("nlPage.title")}
            </Title>
            <Group gap={6}>
              <Text size="sm" c="dimmed">
                {t("nlPage.subtitle")}
              </Text>
              <Guidance />
            </Group>
          </Stack>

          <Paper withBorder radius="lg" className="nl-ask" data-testid="nl-ask">
            <Textarea
              variant="unstyled"
              size="md"
              aria-label={t("nlPage.questionLabel")}
              placeholder={t("nlPage.questionPlaceholder")}
              value={question}
              autosize
              minRows={2}
              maxRows={12}
              data-testid="nl-question-input"
              onChange={(e) => editQuestion(e.currentTarget.value)}
            />
            <Group gap="xs">
              <DomainChip />
              <RoleSelector radius="xl" testId="nl-role-trigger" />
              <HelpBubble
                title={t("nlPage.strictHelpTitle")}
                paragraphs={[t("nlPage.strictModeTooltip")]}
                ariaLabel={t("nlPage.strictMode")}
                testId="nl-strict-help"
                target={
                  <Tip text={strictLocked && t("nlPage.strictLocked")}>
                    <span>
                      <Switch
                        size="sm"
                        label={t("nlPage.strictMode")}
                        checked={effectiveStrict}
                        disabled={strictLocked}
                        onChange={(e) => {
                          const next = e.currentTarget.checked;
                          setStrict(next);
                          setStored(NL_STRICT_KEY, next ? "1" : "0");
                        }}
                        data-testid="nl-strict-toggle"
                      />
                    </span>
                  </Tip>
                }
              />
              <Group gap="xs" wrap="nowrap" className="nl-ask__send">
                {/* Hand the same question to the MCP chat assistant, which runs it agentically
                    (REQ-2469: for a holder of the chat right). */}
                <CapabilityGate capability="chat">
                  <HelpBubble
                    title={t("nlPage.mcpChatHelpTitle")}
                    paragraphs={[t("nlPage.mcpChatTooltip")]}
                    ariaLabel={t("nlPage.mcpChat")}
                    testId="nl-mcp-chat-help"
                    target={
                      <Button
                        variant="subtle"
                        size="compact-sm"
                        disabled={!question.trim()}
                        onClick={() =>
                          navigate("/explore", { state: { mcpQuestion: question.trim() } })
                        }
                        data-changes="true" // its agent acts on the question at once
                        data-testid="nl-mcp-chat-button"
                      >
                        {t("nlPage.mcpChat")}
                      </Button>
                    }
                  />
                </CapabilityGate>
                <Text size="xs" c="dimmed">
                  {t("nlPage.sendHint", { keys: shortcutLabel("run") })}
                </Text>
                <ShortcutActionIcon
                  shortcut="run"
                  label={t("nlPage.ask")}
                  size="xl"
                  radius="xl"
                  variant="filled"
                  disabled={!question.trim() || submitting}
                  loading={submitting}
                  onClick={() => void ask(question)}
                  data-changes="true"
                  data-testid="nl-submit-button"
                >
                  <ArrowUp size={20} aria-hidden />
                </ShortcutActionIcon>
              </Group>
            </Group>
          </Paper>

          {examples.length > 0 && (
            <Group gap="xs" data-testid="nl-examples">
              <Text size="sm" c="dimmed">
                {t("nlPage.try")}
              </Text>
              {examples.map((example) => (
                <Button
                  key={example}
                  variant="default"
                  size="compact-sm"
                  radius="xl"
                  fw={400}
                  disabled={submitting}
                  onClick={() => {
                    editQuestion(example);
                    void ask(example);
                  }}
                  data-testid="nl-example"
                >
                  {example}
                </Button>
              ))}
            </Group>
          )}

          {examplesError && (
            <Text size="sm" c="dimmed" role="status" data-testid="nl-examples-error">
              {examplesError}
            </Text>
          )}

          {globalError && (
            <Alert color="red" variant="light" data-testid="nl-global-error">
              {globalError}
            </Alert>
          )}

          {asked && (
            <>
              <AnswerCard key={asked.run} question={asked.question} answer={answerOf(branches)} />
              <QueriesCard
                branches={branches}
                open={chosenTab ?? firstReady ?? TARGETS[0]}
                onChoose={(target) => {
                  setChosenTab(target);
                  setStored(NL_LANGUAGE_KEY, target);
                }}
                onOpen={openInExplorer}
              />
            </>
          )}
        </Stack>
      </ExploreMain>
    </ExploreShell>
  );
}

const STATE_KEYS: Record<TabState, string> = {
  working: "nlPage.stateWorking",
  ready: "nlPage.stateReady",
  unavailable: "nlPage.stateUnavailable",
};

const STATE_ICONS: Record<TabState, ReactNode> = {
  working: <Loader size={12} aria-hidden />,
  ready: <Check size={14} color="var(--mantine-color-green-6)" aria-hidden />,
  unavailable: <Minus size={14} color="var(--mantine-color-dimmed)" aria-hidden />,
};

/** The generated queries, one language at a time: each tab says whether its own is ready. */
function QueriesCard({
  branches,
  open,
  onChoose,
  onOpen,
}: {
  branches: Record<Target, BranchState>;
  open: Target;
  onChoose: (target: Target) => void;
  onOpen: (target: Target, query: string) => void;
}) {
  const { t } = useTranslation();
  const branch = branches[open];
  const label = LABELS[open];
  return (
    <Paper
      component="section"
      withBorder
      radius="md"
      className="nl-queries"
      aria-label={t("nlPage.queries")}
    >
      <ResultPanel
        testId="nl-queries"
        views={TARGETS.map((target) => {
          const state = tabState(branches[target]);
          return {
            value: target,
            testId: `nl-tab-${target}`,
            icon: (
              <span
                className="nl-tab-state"
                data-testid={`nl-tab-state-${target}`}
                data-state={state}
              >
                {STATE_ICONS[state]}
              </span>
            ),
            label: (
              <>
                {LABELS[target]}
                <VisuallyHidden component="span">, {t(STATE_KEYS[state])}</VisuallyHidden>
              </>
            ),
          };
        })}
        view={open}
        onViewChange={(target) => onChoose(target as Target)}
        actions={
          !branch.loading &&
          branch.query && (
            <>
              <CopyButton
                text={branch.query}
                size={14}
                hint={t("nlPage.copyQuery", { label })}
                testId={`nl-copy-button-${open}`}
              />
              <HelpBubble
                title={t("nlPage.openIn", { label })}
                paragraphs={[t("nlPage.openInExplorerHelp", { label })]}
                ariaLabel={t("nlPage.openInExplorer", { label })}
                testId={`nl-open-help-${open}`}
                target={
                  <Button
                    size="compact-sm"
                    variant="light"
                    onClick={() => onOpen(open, branch.query!)}
                    data-testid={`nl-open-button-${open}`}
                  >
                    {t("nlPage.openIn", { label })}
                  </Button>
                }
              />
            </>
          )
        }
      >
        <Stack gap="sm" p="md" data-testid={`nl-branch-panel-${open}`}>
          <BranchContent branch={branch} />
        </Stack>
      </ResultPanel>
    </Paper>
  );
}

function BranchContent({ branch }: { branch: BranchState }) {
  const { t } = useTranslation();
  if (branch.loading)
    return (
      <Group gap={8}>
        <Loader size="xs" />
        <Text size="sm" c="dimmed">
          {t("nlPage.generating")}
        </Text>
      </Group>
    );
  if (branch.error === NOT_APPLICABLE)
    return (
      <Text size="sm" c="dimmed">
        {t("nlPage.notApplicable")}
      </Text>
    );
  if (!branch.query && !branch.error)
    return (
      <Text size="sm" c="dimmed">
        {t("nlPage.noQueryGenerated")}
      </Text>
    );
  return (
    <>
      {branch.error && (
        <Text size="sm" c="red">
          {branch.error}
        </Text>
      )}
      {branch.query && (
        <Text component="pre" size="sm" className="nl-query">
          {branch.query}
        </Text>
      )}
      {branch.result != null && <ResultTable result={branch.result} />}
    </>
  );
}
