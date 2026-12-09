import * as React from "react";

import { Check, ChevronRight, Circle, MinusCircle, Sparkles } from "lucide-react";

import {
  factsFor,
  statusOf,
  type ProposalFact,
  type ProposalSlot,
  type ProposalState,
} from "@/lib/proposal-api";
import { cn } from "@/lib/utils";

/**
 * The Vault | Proposal checklist
 * -----------------------------------------------------------------------------
 * The rail beside the conversation. It answers one question at a glance: how
 * much of this proposal is still missing.
 *
 * Three things it deliberately shows that a plain checklist would not.
 *
 * **Required and recommended look different.** Eight slots block the plan and
 * three do not. A consultant who cannot tell them apart either fills in
 * everything or trusts none of it.
 *
 * **Follow-ups are marked as suggested.** They nest under the slot that earned
 * them and carry a different icon, because the consultant needs to know what
 * they must answer versus what Vault thought worth asking.
 *
 * **A commitment says so.** Scope, deliverables, timeline, pricing, assumptions
 * and exclusions are the fields a client can hold the firm to, and the ones the
 * export gate cares about. Marking them here means the flag is not a surprise
 * at the end.
 *
 * Expanding a slot shows what is known and where it came from. That is the
 * correctable surface: extraction from a client's RFP is wrong sometimes, and a
 * silently wrong client name propagates into every section of the document.
 */

const ORIGIN_LABEL: Record<ProposalFact["origin"], string> = {
  from_document: "from the brief",
  from_user: "you said",
  from_vault: "from the Vault",
  model_assumed: "assumed",
};

export function ProposalChecklist({
  state,
  activeSlotIds,
  onDecide,
  busy = false,
}: {
  state: ProposalState;
  /** The slots being asked about right now, highlighted in the rail. */
  activeSlotIds: readonly string[];
  /** Skip, mark not relevant, or put back in play. Absent means read-only. */
  onDecide?: (
    slotId: string,
    override: "deferred" | "dismissed" | null,
  ) => void;
  busy?: boolean;
}) {
  const core = state.slots.filter((slot) => slot.kind === "core");
  const derivedByParent = new Map<string, ProposalSlot[]>();

  for (const slot of state.slots) {
    if (slot.kind !== "derived" || !slot.parent) continue;
    const bucket = derivedByParent.get(slot.parent) ?? [];
    bucket.push(slot);
    derivedByParent.set(slot.parent, bucket);
  }

  const required = core.filter((slot) => slot.required);
  const answeredRequired = required.filter(
    (slot) => statusOf(slot, state.facts) !== "empty",
  ).length;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-2">
        <div className="flex items-baseline justify-between gap-2">
          <span className="eyebrow">Proposal setup</span>
          <span data-numeric className="font-mono text-[10px] text-tertiary">
            {answeredRequired}/{required.length}
          </span>
        </div>

        <div
          className="h-1 w-full overflow-hidden rounded-full bg-surface-inset"
          role="img"
          aria-label={`${String(answeredRequired)} of ${String(required.length)} required items answered`}
        >
          <div
            className="h-full bg-brand-400 transition-[width] duration-500"
            style={{
              width: `${String(
                required.length === 0
                  ? 0
                  : (answeredRequired / required.length) * 100,
              )}%`,
            }}
          />
        </div>
      </div>

      <ul className="flex flex-col">
        {core.map((slot) => (
          <ChecklistRow
            key={slot.slot_id}
            slot={slot}
            state={state}
            active={activeSlotIds.includes(slot.slot_id)}
            followUps={derivedByParent.get(slot.slot_id) ?? []}
            activeSlotIds={activeSlotIds}
            onDecide={onDecide}
            busy={busy}
          />
        ))}
      </ul>

      {state.brief.length > 0 ? (
        <div className="flex flex-col gap-1.5 border-t border-border pt-3">
          <span className="eyebrow text-tertiary">Read from</span>
          {state.brief.map((ref) => (
            <div key={ref.document_id} className="flex flex-col">
              <span className="truncate text-caption text-secondary">
                {ref.name}
              </span>
              <span data-numeric className="font-mono text-[10px] text-tertiary">
                {ref.facts_found}{" "}
                {ref.facts_found === 1 ? "answer" : "answers"} found
              </span>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function ChecklistRow({
  slot,
  state,
  active,
  followUps,
  activeSlotIds,
  onDecide,
  busy,
}: {
  slot: ProposalSlot;
  state: ProposalState;
  active: boolean;
  followUps: readonly ProposalSlot[];
  activeSlotIds: readonly string[];
  onDecide?: (
    slotId: string,
    override: "deferred" | "dismissed" | null,
  ) => void;
  busy: boolean;
}) {
  const status = statusOf(slot, state.facts);
  const facts = factsFor(slot.slot_id, state.facts);
  const [open, setOpen] = React.useState(false);
  const expandable = facts.length > 0 || Boolean(slot.hint) || Boolean(onDecide);

  return (
    <li>
      <button
        type="button"
        onClick={() => {
          if (expandable) setOpen((value) => !value);
        }}
        aria-expanded={expandable ? open : undefined}
        className={cn(
          "flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left transition-colors",
          expandable && "hover:bg-surface-hover",
          active && "bg-surface-selected",
        )}
      >
        <StatusIcon status={status} />

        <span className="flex min-w-0 flex-1 flex-col">
          <span className="flex items-center gap-1.5">
            <span
              className={cn(
                "truncate text-sm",
                status === "answered"
                  ? "text-secondary"
                  : active
                    ? "text-primary"
                    : "text-tertiary",
                status === "dismissed" && "line-through",
              )}
            >
              {slot.label}
            </span>
            {expandable ? (
              <ChevronRight
                className={cn(
                  "size-3 shrink-0 text-tertiary transition-transform",
                  open && "rotate-90",
                )}
                aria-hidden
              />
            ) : null}
          </span>

          <span className="flex items-center gap-1.5">
            {!slot.required ? (
              <span className="font-mono text-[10px] text-tertiary">
                optional
              </span>
            ) : null}
            {slot.commitment ? (
              // The fields the export gate cares about. Said here so the flag
              // is not a surprise at the end.
              <span className="font-mono text-[10px] text-warn">binding</span>
            ) : null}
          </span>
        </span>
      </button>

      {open ? (
        <div className="animate-rise flex flex-col gap-1.5 pb-2 pl-8 pr-2">
          {facts.length === 0 && slot.hint ? (
            <p className="text-caption text-tertiary">{slot.hint}</p>
          ) : null}

          {facts.map((fact) => (
            <div key={fact.fact_id} className="flex flex-col">
              <span className="text-caption text-secondary">{fact.value}</span>
              <span className="font-mono text-[10px] text-tertiary">
                {ORIGIN_LABEL[fact.origin]}
                {fact.evidence ? `, ${fact.evidence}` : ""}
              </span>
            </div>
          ))}

          {/* Decisions are made in the conversation, where the question is
              asked, and changed here, where the whole list is visible. */}
          {onDecide ? (
            <div className="flex flex-wrap gap-x-3">
              {status === "empty" ? (
                <>
                  <Decision
                    label="Skip for now"
                    busy={busy}
                    onClick={() => {
                      onDecide(slot.slot_id, "deferred");
                    }}
                  />
                  {!slot.required ? (
                    <Decision
                      label="Not relevant"
                      busy={busy}
                      onClick={() => {
                        onDecide(slot.slot_id, "dismissed");
                      }}
                    />
                  ) : null}
                </>
              ) : status === "deferred" || status === "dismissed" ? (
                <Decision
                  label="Put it back"
                  busy={busy}
                  onClick={() => {
                    onDecide(slot.slot_id, null);
                  }}
                />
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}

      {followUps.length > 0 ? (
        <ul className="flex flex-col pl-5">
          {followUps.map((followUp) => (
            <FollowUpRow
              key={followUp.slot_id}
              slot={followUp}
              state={state}
              active={activeSlotIds.includes(followUp.slot_id)}
            />
          ))}
        </ul>
      ) : null}
    </li>
  );
}

/**
 * A question Vault added, nested under the slot that earned it.
 *
 * Visually distinct on purpose. It never blocks the plan, and a consultant who
 * cannot tell it apart from a required item will treat the whole checklist as
 * required and resent it.
 */
function FollowUpRow({
  slot,
  state,
  active,
}: {
  slot: ProposalSlot;
  state: ProposalState;
  active: boolean;
}) {
  const status = statusOf(slot, state.facts);

  return (
    <li
      className={cn(
        "flex items-start gap-2 rounded-md px-2 py-1 transition-colors",
        active && "bg-surface-selected",
      )}
    >
      <Sparkles
        className={cn(
          "mt-0.5 size-3 shrink-0",
          status === "answered" ? "text-ok" : "text-tertiary",
        )}
        aria-hidden
      />
      <span className="flex min-w-0 flex-col">
        <span
          className={cn(
            "truncate text-caption",
            status === "answered" ? "text-secondary" : "text-tertiary",
          )}
          title={slot.question}
        >
          {slot.label}
        </span>
        <span className="font-mono text-[10px] text-tertiary">suggested</span>
      </span>
    </li>
  );
}

function Decision({
  label,
  busy,
  onClick,
}: {
  label: string;
  busy: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      disabled={busy}
      onClick={onClick}
      className={cn(
        "text-caption text-tertiary underline-offset-2 transition-colors hover:text-secondary hover:underline",
        busy && "opacity-50",
      )}
    >
      {label}
    </button>
  );
}


function StatusIcon({ status }: { status: string }) {
  if (status === "answered") {
    return (
      <Check className="mt-0.5 size-3.5 shrink-0 text-ok" aria-label="answered" />
    );
  }
  if (status === "deferred" || status === "dismissed") {
    return (
      <MinusCircle
        className="mt-0.5 size-3.5 shrink-0 text-tertiary"
        aria-label={status}
      />
    );
  }
  return (
    <Circle
      className="mt-0.5 size-3.5 shrink-0 text-border-strong"
      aria-label="still needed"
    />
  );
}
