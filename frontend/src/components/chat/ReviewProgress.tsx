import { Check, Loader2 } from "lucide-react";

import { cn } from "@/lib/utils";

/**
 * The Vault | Review progress
 * -----------------------------------------------------------------------------
 * A review runs for minutes across six stages. A spinner for that long tells
 * the reader nothing except that the tab has not crashed, so this shows the
 * stages as they complete and names the one in flight.
 *
 * The final stage streams while this is up, and its tokens are not rendered.
 * They are the structured review being assembled, so what would appear on
 * screen is JSON, and even in its old prose form it would have been a
 * paragraph forming only to be replaced a moment later. The character count is
 * shown instead, as proof the model is still producing rather than stuck.
 */

interface ReviewProgressProps {
  /** Completed stage messages, oldest first. */
  readonly history: readonly string[];
  /** The stage currently running. */
  readonly current: string;
  /** Characters of the final stage's output received so far. */
  readonly streamedChars: number;
}

export function ReviewProgress({
  history,
  current,
  streamedChars,
}: ReviewProgressProps) {
  return (
    <div className="animate-rise flex flex-col gap-3 rounded-xl border border-border bg-surface-raised p-4">
      <div className="flex items-baseline justify-between gap-3">
        <span className="eyebrow">Reviewing</span>
        {streamedChars > 0 ? (
          <span
            data-numeric
            className="font-mono text-[11px] text-tertiary"
            aria-live="polite"
          >
            {streamedChars.toLocaleString()} characters received
          </span>
        ) : null}
      </div>

      <ol className="flex flex-col gap-1.5">
        {history.map((entry, index) => (
          <li
            key={`${entry}-${String(index)}`}
            className="flex items-start gap-2 text-sm text-secondary"
          >
            <Check className="mt-0.5 size-3.5 shrink-0 text-ok" aria-hidden />
            <span>{entry}</span>
          </li>
        ))}

        <li className="flex items-start gap-2 text-sm text-primary">
          <Loader2
            className="mt-0.5 size-3.5 shrink-0 animate-spin text-accent-text"
            aria-hidden
          />
          {/* Announced politely so a screen reader hears each stage without
              interrupting whatever the person is doing. */}
          <span aria-live="polite">{current}</span>
        </li>
      </ol>

      <p className={cn("text-caption text-tertiary")}>
        Reading every document, checking what they claim, then comparing them.
        This takes a few minutes.
      </p>
    </div>
  );
}
