import * as React from "react";

import { AlertTriangle, ArrowUp, Loader2, Wand2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import type { EditOutcome } from "@/lib/proposal-api";
import { cn } from "@/lib/utils";

/**
 * The Vault | Changing a written proposal
 * -----------------------------------------------------------------------------
 * Two steps on purpose, and the pause between them is the feature.
 *
 * "Make it sixteen weeks" and "make the summary shorter" read alike and cost
 * completely different amounts. The first changes a commitment and invalidates
 * every section that reads it; the second changes one section's wording. On a
 * machine where a section takes tens of seconds, quietly doing the expensive
 * one is how a person loses five minutes to a sentence they typed casually.
 *
 * So the instruction is interpreted first, the consequence is stated in
 * sections, and nothing is written until they agree.
 *
 * An instruction that named nothing comes back as a question rather than a
 * guess. Rewriting the wrong section costs more than asking.
 */

export function ProposalEditor({
  labels,
  titles,
  onInterpret,
  onApply,
  busy,
}: {
  /** slot_id to label, for naming what a ledger edit changes. */
  labels: ReadonlyMap<string, string>;
  /** section_id to title, for naming what will be rewritten. */
  titles: ReadonlyMap<string, string>;
  onInterpret: (instruction: string) => Promise<EditOutcome>;
  onApply: (outcome: EditOutcome) => Promise<void>;
  busy: boolean;
}) {
  const [text, setText] = React.useState("");
  const [reading, setReading] = React.useState(false);
  const [pending, setPending] = React.useState<EditOutcome | null>(null);
  const [error, setError] = React.useState<string | null>(null);

  async function read() {
    const instruction = text.trim();
    if (!instruction || reading || busy) return;

    setReading(true);
    setError(null);
    setPending(null);

    try {
      setPending(await onInterpret(instruction));
    } catch (caught) {
      setError(
        caught instanceof Error
          ? caught.message
          : "That instruction could not be read.",
      );
    } finally {
      setReading(false);
    }
  }

  async function apply() {
    if (!pending || pending.kind === "unclear") return;
    const outcome = pending;

    setPending(null);
    setText("");
    await onApply(outcome);
  }

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border bg-surface-raised px-4 py-3">
      <div className="flex items-center gap-1.5">
        <Wand2 className="size-3.5 text-tertiary" aria-hidden />
        <span className="eyebrow text-tertiary">Change something</span>
      </div>

      <div className="relative">
        <Textarea
          value={text}
          onChange={(event) => {
            setText(event.target.value);
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              void read();
            }
          }}
          disabled={busy}
          rows={2}
          placeholder="Make it sixteen weeks. Shorten the summary."
          className="resize-none pr-11 text-sm"
        />

        <button
          type="button"
          onClick={() => {
            void read();
          }}
          disabled={busy || reading || !text.trim()}
          aria-label="Read this instruction"
          className={cn(
            "absolute bottom-2 right-2 grid size-7 place-items-center rounded-md",
            "bg-brand-500 text-white transition-opacity",
            (busy || reading || !text.trim()) && "opacity-40",
          )}
        >
          {reading ? (
            <Loader2 className="size-3.5 animate-spin" aria-hidden />
          ) : (
            <ArrowUp className="size-3.5" aria-hidden />
          )}
        </button>
      </div>

      {error ? <p className="text-caption text-stop">{error}</p> : null}

      {pending ? (
        <Outcome
          outcome={pending}
          labels={labels}
          titles={titles}
          busy={busy}
          onApply={() => {
            void apply();
          }}
          onCancel={() => {
            setPending(null);
          }}
        />
      ) : null}
    </div>
  );
}

/**
 * What the instruction turned out to mean, and what it will cost.
 *
 * The section count is the number that matters. "3 sections will be rewritten"
 * is the difference between a person pressing this and a person wondering why
 * the page has been busy for four minutes.
 */
function Outcome({
  outcome,
  labels,
  titles,
  busy,
  onApply,
  onCancel,
}: {
  outcome: EditOutcome;
  labels: ReadonlyMap<string, string>;
  titles: ReadonlyMap<string, string>;
  busy: boolean;
  onApply: () => void;
  onCancel: () => void;
}) {
  if (outcome.kind === "unclear") {
    return <p className="animate-rise text-caption text-secondary">{outcome.reason}</p>;
  }

  const names = outcome.stale.map((id) => titles.get(id) ?? id);

  return (
    <div className="animate-rise flex flex-col gap-2 border-t border-border-subtle pt-2">
      {outcome.kind === "fact" ? (
        <p className="text-sm text-secondary">
          <span className="text-tertiary">
            {labels.get(outcome.slotId) ?? outcome.slotId} becomes
          </span>{" "}
          {outcome.value}
        </p>
      ) : (
        <p className="text-sm text-secondary">
          <span className="text-tertiary">
            {titles.get(outcome.sectionId) ?? outcome.sectionId}, rewritten:
          </span>{" "}
          {outcome.note}
        </p>
      )}

      {/* A value the model supplied rather than read off the instruction. It
          is allowed through and it is gated: the export refuses until somebody
          has looked at it. Said here, at the moment it happens. */}
      {outcome.kind === "fact" && outcome.needsConfirmation ? (
        <p className="flex items-start gap-2 rounded-md border border-warn-border bg-warn-bg px-2.5 py-1.5 text-caption text-primary">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warn" aria-hidden />
          {outcome.invented.length > 0
            ? `Vault worked out ${outcome.invented.join(", ")} from what you said rather than reading it. Confirm this before the proposal can be exported.`
            : "Vault supplied part of this value. Confirm it before the proposal can be exported."}
        </p>
      ) : null}

      <p className="text-caption text-tertiary">
        {names.length === 0
          ? "Nothing written needs rewriting."
          : `${String(names.length)} ${names.length === 1 ? "section" : "sections"} will be rewritten: ${names.join(", ")}.`}
      </p>

      <div className="flex gap-2">
        <Button size="sm" disabled={busy} onClick={onApply}>
          {names.length === 0
            ? "Apply the change"
            : `Rewrite ${String(names.length)} ${names.length === 1 ? "section" : "sections"}`}
        </Button>
        <Button variant="ghost" size="sm" disabled={busy} onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
