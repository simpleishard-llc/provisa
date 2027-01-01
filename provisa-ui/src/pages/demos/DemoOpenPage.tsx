// Copyright (c) 2026 Kenneth Stott
// Canary: 25cc2bcf-be82-4587-a71b-a08ec466366b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2006: /demos/<name>, the live demos page's "Open live demo". It opens a visitor's sandbox of
// the demo -- no sign-in -- and goes to it. From cold both of the deployment's machines are off, so
// the page waits through each stage of a start (the server waking or being updated, the demo server
// starting, the demo's stores and template), saying which, for as long as a start takes: it asks the
// demo's status at a steady interval, and at once when its tab is shown again or gets focus, and
// opens it on the first answer that says it is ready, in a background tab too. While an open waits for a
// demo server to start it, the page says the visitor's place in line, asked of the same status with
// the open's ticket. A failure is named as the server words it, with a way to try again where it
// passes with time. The deployment's public invite ("Use your own data") opens the same sandbox
// through it, on the sources page, where the visitor connects their own (lib/publicInvite.ts).

import { Alert, Button, Center, Progress, Stack, Text, Title } from "@mantine/core";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useParams, useSearchParams } from "react-router-dom";
import {
  fetchDemoStatus,
  newOpenTicket,
  openDemoSandbox,
  SandboxRefused,
  type OpenedSandbox,
  type QueuePlace,
} from "../../api/demoSandbox";
import { SandboxLoader } from "../../components/SandboxLoader";
import { loaderTitleKey, pickLoader } from "../../components/sandboxLoaderKind";
import { orgOrigin } from "../../lib/authHost";
import { cameFrom } from "../../lib/demoVisit";
import { opensForOwnData } from "../../lib/publicInvite";
import { sandboxDestination } from "../../lib/sandboxSession";

/** What a refusal says the page is waiting on, and how the page words it: each passes by itself. */
const STAGES: Record<string, string> = {
  "front_door.coordinator_waking": "demoOpenPage.coordinatorWaking",
  "front_door.coordinator_updating": "demoOpenPage.coordinatorUpdating",
  "sandbox.starting": "demoOpenPage.serverStarting",
  "sandbox.demo_not_ready": "demoOpenPage.starting",
  // Its demo's own server waits in line to start: the place is said apart (queuePlaceOf).
  "sandbox.demo_queued": "demoOpenPage.starting",
};
/** Refusals that name a place in line while the demo waits in one. */
const QUEUEING = new Set(["sandbox.demo_queued", "sandbox.demo_not_ready"]);
const NOT_READY = "demoOpenPage.starting";
/** The connection lost, or a gateway's answer: a server restarting, so waited through. */
const CONNECTING = "demoOpenPage.connecting";
const TIMED_OUT = "demo_open.timed_out";
/** Refusals that pass with time: the page offers to try again. Trying again after the demo's
 * stores or template failed asks for them again. */
const TRANSIENT = new Set([
  "sandbox.at_capacity",
  "sandbox.demo_stores_failed",
  "sandbox.demo_failed",
  "sandbox.failed_to_start",
  TIMED_OUT,
]);
/** How often a starting demo's status is asked. */
const STARTING_POLL_MS = 5000;
/** How many status answers pass before the demo is opened anyway: an open is what asks the node
 * for its stores, and its status does not say when that is needed. */
const OPEN_AGAIN_POLLS = 12;
/** What a wait takes at most, which the bar is filled against: the demo server's machine waking, as
 * the front door states it (terraform/gcp-saas/front-door/proxy.py), or, up, an idle demo's start,
 * as the page says it (demoOpenPage.coldStart). */
const MACHINE_START_S = 300;
const DEMO_START_S = 180;
/** The stages of the machine's own start. */
const MACHINE_STAGES = new Set([
  "demoOpenPage.coordinatorWaking",
  "demoOpenPage.coordinatorUpdating",
  "demoOpenPage.serverStarting",
]);
/** Past this an open still under way is called a failure. It is far beyond a cold start: the
 * server names one it knows of (sandbox.failed_to_start, after ten minutes), and a template built
 * for the first time takes longer than a start. */
const GIVE_UP_MIN = 30;
/** An open longer than this is no longer "a few seconds": the page says it is starting the demo. */
const SLOW_OPEN_S = 10;

function go(opened: OpenedSandbox, ownData: boolean): void {
  window.location.assign(
    sandboxDestination(
      opened.org_id,
      opened.token,
      orgOrigin(opened.org_id),
      ownData ? "/sources" : "/",
    ),
  );
}

function asRefusal(e: unknown): SandboxRefused {
  return e instanceof SandboxRefused ? e : new SandboxRefused(String(e), null);
}

/** The stage a failed call says the page is waiting on; null for a refusal that does not pass. */
function stageOf(e: unknown): string | null {
  if (e instanceof TypeError) return CONNECTING;
  const { code, status } = asRefusal(e);
  if (code !== null) return STAGES[code] ?? null;
  return status !== null && status >= 502 ? CONNECTING : null;
}

/** The place in line a failed call says: the demo's own server waiting in line to start, or, up,
 * its turn to be prepared (a demo not ready that names a position); null for any other. */
function queuePlaceOf(e: unknown): QueuePlace | null {
  if (!(e instanceof SandboxRefused) || !QUEUEING.has(e.code ?? "")) return null;
  if (e.params.position === undefined) return null;
  return {
    position: e.params.position as number,
    estimated_seconds: e.params.estimated_seconds as number | null,
  };
}

function clock(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

export function DemoOpenPage() {
  const { t } = useTranslation();
  const { name = "" } = useParams<{ name: string }>();
  const [searchParams] = useSearchParams();
  const ownData = opensForOwnData(searchParams);
  const from = cameFrom(searchParams);
  const [refusal, setRefusal] = useState<SandboxRefused | null>(null);
  // What the page is waiting on, once a refusal or a slow open has said; null while it opens.
  const [stage, setStage] = useState<string | null>(null);
  // Where the visitor's demo waits for a demo server to start it; null once its start has begun.
  const [queued, setQueued] = useState<QueuePlace | null>(null);
  const [seconds, setSeconds] = useState(0);
  const [attempt, setAttempt] = useState(0);
  // Chosen here, once: the title says what the animation under it shows.
  const [loader] = useState(() => pickLoader());

  useEffect(() => {
    let current = true;
    const started = Date.now();
    // The waits between status asks. A browser holds back a hidden tab's timers, and may never fire
    // one, so a wait ends at its own timer, at the elapsed clock's tick once it is due, or at once
    // when the tab is shown or the window gets focus: a ready demo is opened on the first ask after.
    const waits = new Set<{ due: number; end: () => void }>();
    const pause = (ms: number) =>
      new Promise<void>((resolve) => {
        const wait = {
          due: Date.now() + ms,
          end: () => {
            window.clearTimeout(timer);
            waits.delete(wait);
            resolve();
          },
        };
        const timer = window.setTimeout(wait.end, ms);
        waits.add(wait);
      });
    const endDueWaits = () => {
      const now = Date.now();
      for (const wait of [...waits]) if (wait.due <= now) wait.end();
    };
    const askNow = () => {
      if (document.visibilityState !== "visible") return;
      for (const wait of [...waits]) wait.end();
    };
    document.addEventListener("visibilitychange", askNow);
    window.addEventListener("focus", askNow);
    const tick = window.setInterval(() => {
      setSeconds(Math.floor((Date.now() - started) / 1000));
      endDueWaits();
    }, 1000);
    const fail = (refused: SandboxRefused) => {
      window.clearInterval(tick);
      setQueued(null);
      setRefusal(refused);
    };
    // One ticket for this attempt: each status ask names the open it waits on.
    const ticket = newOpenTicket();
    (async () => {
      for (;;) {
        try {
          const opened = await openWatchingItsPlace(ticket);
          if (current) go(opened, ownData);
          return;
        } catch (e: unknown) {
          if (!current) return;
          setQueued(queuePlaceOf(e));
          const waitingOn = stageOf(e);
          if (waitingOn === null) {
            fail(asRefusal(e));
            return;
          }
          setStage(waitingOn);
        }
        for (let polls = 0; polls < OPEN_AGAIN_POLLS; polls += 1) {
          await pause(STARTING_POLL_MS);
          if (!current) return;
          if (Date.now() - started >= GIVE_UP_MIN * 60 * 1000) {
            fail(new SandboxRefused(t("demoOpenPage.gaveUp", { minutes: GIVE_UP_MIN }), TIMED_OUT));
            return;
          }
          try {
            const status = await fetchDemoStatus(name, ticket);
            if (!current) return;
            setQueued(status.queued);
            if (status.ready) break;
            setStage(NOT_READY);
          } catch (e: unknown) {
            if (!current) return;
            setQueued(queuePlaceOf(e));
            const waitingOn = stageOf(e);
            if (waitingOn === null) {
              fail(asRefusal(e));
              return;
            }
            setStage(waitingOn);
          }
        }
      }
    })();

    /** The open, and while it is under way the demo's status asked at the steady interval with
     * its ticket: the place in line it says is shown until the open's start begins. */
    async function openWatchingItsPlace(ticket: string): Promise<OpenedSandbox> {
      let settled = false;
      const opening = openDemoSandbox(name, ticket, from).finally(() => {
        settled = true;
      });
      const asked = (async () => {
        for (;;) {
          await Promise.race([opening.catch(() => undefined), pause(STARTING_POLL_MS)]);
          if (settled || !current) return;
          try {
            const status = await fetchDemoStatus(name, ticket);
            if (settled || !current) return;
            setQueued(status.queued);
          } catch (e: unknown) {
            if (settled || !current) return;
            // The open under way decides whether the page fails: a refused status ask while it
            // waits says only where it waits, if it says that.
            setQueued(queuePlaceOf(e));
            const waitingOn = stageOf(e);
            if (waitingOn !== null) setStage(waitingOn);
          }
        }
      })();
      try {
        return await opening;
      } finally {
        await asked;
      }
    }
    return () => {
      current = false;
      window.clearInterval(tick);
      document.removeEventListener("visibilitychange", askNow);
      window.removeEventListener("focus", askNow);
      for (const wait of [...waits]) wait.end();
    };
  }, [name, ownData, from, attempt, t]);

  const slow = stage !== null || seconds >= SLOW_OPEN_S;
  const opening = ownData ? "demoOpenPage.openingOwnData" : "demoOpenPage.opening";
  const waiting = t(stage ?? (slow ? NOT_READY : opening));
  // Held short of full: past the estimate the page is still only waiting.
  const longest = MACHINE_STAGES.has(stage ?? "") ? MACHINE_START_S : DEMO_START_S;
  const progress = Math.min((seconds * 100) / longest, 95);

  const retry = () => {
    setRefusal(null);
    setStage(null);
    setQueued(null);
    setSeconds(0);
    setAttempt((n) => n + 1);
  };

  return (
    <Center mih="60vh" p="md">
      <Stack align="center" gap="md" w="100%" maw={520}>
        <Title order={2}>{t(ownData ? "demoOpenPage.titleOwnData" : loaderTitleKey(loader))}</Title>
        {refusal === null ? (
          <>
            <SandboxLoader
              size={88}
              label={waiting}
              testId="demo-open-loading"
              kind={loader}
              progress={progress}
            />
            {queued !== null ? (
              <QueueNotice place={queued} />
            ) : (
              <Text
                c="dimmed"
                ta="center"
                data-testid={`demo-open-${slow ? "starting" : "opening"}`}
              >
                {waiting}
              </Text>
            )}
            {slow && queued === null && (
              <>
                <Progress
                  w="100%"
                  value={progress}
                  aria-label={waiting}
                  data-testid="demo-open-progress"
                />
                <Text c="dimmed" size="sm" ta="center" data-testid="demo-open-elapsed">
                  {t("demoOpenPage.elapsed", { time: clock(seconds) })}
                </Text>
                <Text c="dimmed" size="sm" ta="center" data-testid="demo-open-cold-start">
                  {t("demoOpenPage.coldStart")}
                </Text>
              </>
            )}
          </>
        ) : (
          <>
            <Alert
              color={TRANSIENT.has(refusal.code ?? "") ? "yellow" : "red"}
              data-testid="demo-open-refused"
            >
              {refusal.message}
            </Alert>
            {TRANSIENT.has(refusal.code ?? "") && (
              <Button onClick={retry} data-testid="demo-open-retry">
                {t("demoOpenPage.retry")}
              </Button>
            )}
          </>
        )}
      </Stack>
    </Center>
  );
}

/** The visitor's place in line while their demo waits for a demo server to start it: a wait that
 * passes by itself, worded as one, never as a fault. */
function QueueNotice({ place }: { place: QueuePlace }) {
  const { t } = useTranslation();
  const line =
    place.estimated_seconds === null
      ? t("demoOpenPage.queuedPlace", { position: place.position })
      : t("demoOpenPage.queuedPlaceEta", {
          position: place.position,
          count: Math.max(1, Math.ceil(place.estimated_seconds / 60)),
        });
  return (
    <Stack align="center" gap={4} data-testid="demo-open-queued">
      <Text fw={500} ta="center" data-testid="demo-open-queued-headline">
        {t("demoOpenPage.queuedHeadline")}
      </Text>
      <Text ta="center" data-testid="demo-open-queued-place">
        {line}
      </Text>
      <Text c="dimmed" size="sm" ta="center" data-testid="demo-open-queued-keep-open">
        {t("demoOpenPage.queuedKeepOpen")}
      </Text>
    </Stack>
  );
}

export default DemoOpenPage;
