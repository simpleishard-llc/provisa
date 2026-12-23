// Copyright (c) 2026 Kenneth Stott
// Canary: e791028e-832d-433a-97b7-8a8a4461cec4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import { CancelButton } from "../components/form/CancelButton";
import type { TourStatus } from "./useTour";

/**
 * The tour's own progress surface, shown whenever the tour is working with no popover on screen.
 *
 * It sits above driver.js's backdrop so a visitor waiting on a slow page sees what is being waited
 * for instead of a dimmed, unresponsive screen; on a stuck step it is also the only way out that
 * keeps the saved position.
 */
export function TourStatusOverlay({
  status,
  onRetry,
  onSkip,
  onExit,
}: {
  status: TourStatus;
  onRetry: () => void;
  onSkip: () => void;
  onExit: () => void;
}) {
  const { t } = useTranslation();
  if (!status) return null;
  if (status.kind === "acting") {
    // A caption, not a card: the screen is what the visitor watches while the step acts.
    return (
      <div className="tour-acting-caption" role="status" aria-live="polite">
        {t(`tour.steps.${status.key}.acting`)}
      </div>
    );
  }
  const stuck = status.kind === "stuck" || status.kind === "startFailed";
  const message =
    status.kind === "startFailed"
      ? t("tour.status.startFailed", { error: status.error })
      : status.kind === "preparing"
        ? status.resuming
          ? t("tour.status.resuming")
          : t("tour.status.starting")
        : status.kind === "waiting"
          ? t("tour.status.waiting")
          : (status.reason ?? t("tour.status.stuck"));
  return (
    <div className="tour-status-overlay" role="status" aria-live="polite">
      <div className="tour-status-card">
        {!stuck && <div className="tour-status-spinner" aria-hidden />}
        <p className="tour-status-message">{message}</p>
        {/* REQ-2052: the selector a stuck step's wait timed out on: which element never came. */}
        {status.kind === "stuck" && status.waitedOn !== undefined && (
          <p className="tour-status-waited-on" data-testid="tour-status-waited-on">
            <code>{status.waitedOn}</code>
          </p>
        )}
        {stuck ? (
          <div className="tour-status-actions">
            <button type="button" className="tour-status-btn primary" onClick={onRetry}>
              {t("tour.status.retry")}
            </button>
            {status.kind === "stuck" && (
              <button type="button" className="tour-status-btn" onClick={onSkip}>
                {t("tour.status.skip")}
              </button>
            )}
            <button type="button" className="tour-status-btn" onClick={onExit}>
              {t("tour.status.exit")}
            </button>
          </div>
        ) : (
          <div className="tour-status-actions">
            {/* A step still waiting can be passed over too: its page may never paint what the
                step points at, and a step that waits on an answer waits a minute before it is
                called stuck. */}
            {status.kind === "waiting" && (
              <button type="button" className="tour-status-btn" onClick={onSkip}>
                {t("tour.status.skip")}
              </button>
            )}
            <CancelButton onClick={onExit} />
          </div>
        )}
      </div>
    </div>
  );
}
